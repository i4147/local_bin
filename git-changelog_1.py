#!/data/data/com.termux/files/usr/bin/env python

"""Generate user-focused Markdown release notes from a Git repository.

The script uses only the Python standard library. It can parse conventional and
non-conventional commits, surface breaking changes, optionally enrich commits
with pull request bodies through ``gh``, and compare public Python API symbols
between two Git refs.

Examples:
    python git_changelog.py --from v1.4.0 --to v1.5.0
    python git_changelog.py --unreleased
    python git_changelog.py --unreleased --check
    python git_changelog.py --api-diff v1.4.0..v1.5.0

``--check`` verifies that every breaking commit has migration guidance in its
``BREAKING CHANGE:`` footer or that ``MIGRATION.md`` contains non-empty content.
It does not modify ``CHANGELOG.md``.
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Sequence


DEFAULT_LOG_FORMAT: Final[str] = "%H%x00%aI%x00%an%x00%s%x00%b%x1e"
CONVENTIONAL_COMMIT_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?P<type>[a-zA-Z][a-zA-Z0-9_-]*)"
    r"(?:\((?P<scope>[^()\r\n]+)\))?"
    r"(?P<breaking>!)?:\s*(?P<description>.+)$"
)
ISSUE_REFERENCE_RE: Final[re.Pattern[str]] = re.compile(r"(?<![\w/])#(\d+)\b")
RELEASE_COMMIT_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:chore|build|ci)(?:\([^)]*\))?:\s*release\b",
    re.IGNORECASE,
)
DEPENDENCY_COMMIT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:chore|build)(?:\((?:deps?|dependencies)\))?:|"
    r"\bdependabot\b|\brenovate\b",
    re.IGNORECASE,
)
BREAKING_FOOTER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?im)^\s*BREAKING CHANGE:\s*(.*(?:\n(?![A-Z][A-Z ]{1,30}:).*)*)"
)
MIGRATION_INSTRUCTION_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(migrate|migration|replace|instead|update|use|requires?|must|"
    r"switch|remove|rename|upgrade|before|after)\b",
    re.IGNORECASE,
)

CATEGORY_TITLES: Final[dict[str, str]] = {
    "breaking": "Breaking changes",
    "security": "Security",
    "feature": "Features",
    "fix": "Fixes",
    "performance": "Performance",
    "docs": "Documentation",
    "other": "Other changes",
    "maintenance": "Maintenance",
}
CATEGORY_PRIORITY: Final[dict[str, int]] = {
    "breaking": 0,
    "security": 1,
    "feature": 2,
    "fix": 3,
    "performance": 4,
    "docs": 5,
    "other": 6,
    "maintenance": 7,
}


class ChangelogError(RuntimeError):
    """Raised when a Git operation or requested changelog operation fails."""


@dataclass(frozen=True)
class Commit:
    """A commit and the parsed metadata used to create its release-note entry."""

    sha: str
    authored_at: str
    author: str
    subject: str
    body: str
    category: str
    description: str
    scope: str | None
    breaking: bool
    breaking_note: str | None
    issue_refs: tuple[str, ...]


@dataclass(frozen=True)
class ApiSymbol:
    """A public top-level Python symbol and a simplified signature."""

    name: str
    kind: str
    signature: str


def run_git(arguments: Sequence[str], *, cwd: Path | None = None) -> str:
    """Run Git and return stdout, raising a useful error on failure."""
    try:
        result = subprocess.run(
            ["git", *arguments],
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as error:
        raise ChangelogError("Git executable was not found.") from error

    if result.returncode != 0:
        detail = result.stderr.strip() or "Git command failed."
        raise ChangelogError(detail)
    return result.stdout


def ensure_repository() -> None:
    """Fail unless the current working directory is inside a Git repository."""
    run_git(["rev-parse", "--show-toplevel"])


def parse_commit_record(record: str) -> Commit | None:
    """Parse one record from ``git log``; return None for excluded commits."""
    fields = record.split("\x00", maxsplit=4)
    if len(fields) != 5:
        return None

    sha, authored_at, author, subject, body = fields
    subject = subject.strip()
    body = body.strip()

    if not subject or RELEASE_COMMIT_RE.match(subject):
        return None

    match = CONVENTIONAL_COMMIT_RE.match(subject)
    commit_type = match.group("type").lower() if match else ""
    scope = match.group("scope") if match else None
    description = match.group("description").strip() if match else subject
    explicit_breaking = bool(match and match.group("breaking"))
    footer_match = BREAKING_FOOTER_RE.search(body)
    breaking_note = footer_match.group(1).strip() if footer_match else None
    breaking = explicit_breaking or footer_match is not None

    lowered = f"{subject}\n{body}".lower()
    if breaking:
        category = "breaking"
    elif "security" in lowered or "cve-" in lowered:
        category = "security"
    elif commit_type == "feat":
        category = "feature"
    elif commit_type == "fix":
        category = "fix"
    elif commit_type in {"perf", "performance"}:
        category = "performance"
    elif commit_type in {"docs", "doc"}:
        category = "docs"
    elif commit_type in {"chore", "build", "ci", "test", "refactor"}:
        category = "maintenance"
    else:
        category = "other"

    refs = tuple(dict.fromkeys(ISSUE_REFERENCE_RE.findall(f"{subject}\n{body}")))
    return Commit(
        sha=sha,
        authored_at=authored_at,
        author=author,
        subject=subject,
        body=body,
        category=category,
        description=description,
        scope=scope,
        breaking=breaking,
        breaking_note=breaking_note,
        issue_refs=refs,
    )


def read_commits(revision_range: str) -> list[Commit]:
    """Read commits in a Git revision range, excluding merge commits."""
    output = run_git([
        "log",
        "--no-merges",
        f"--format={DEFAULT_LOG_FORMAT}",
        revision_range,
    ])
    commits: list[Commit] = []
    for record in output.split("\x1e"):
        parsed = parse_commit_record(record.strip("\n"))
        if parsed is not None:
            commits.append(parsed)
    return commits


def latest_version_tag() -> str | None:
    """Return the highest version-sorted tag, or None if the repo has no tags."""
    tags = run_git([
        "for-each-ref",
        "--sort=-v:refname",
        "--format=%(refname:short)",
        "refs/tags",
    ])
    candidates = [tag.strip() for tag in tags.splitlines() if tag.strip()]
    return candidates[0] if candidates else None


def get_pull_request_body(number: str) -> str | None:
    """Fetch a PR body via GitHub CLI when available; return None offline."""
    try:
        result = subprocess.run(
            ["gh", "pr", "view", number, "--json", "body", "--jq", ".body"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def enrich_commit(commit: Commit) -> Commit:
    """Use the first referenced PR body as fallback detail, if ``gh`` can fetch it.

    GitHub CLI is optional. This best-effort enrichment does not affect output
    when ``gh`` is absent, unauthenticated, offline, or cannot find the number.
    """
    if commit.body.strip():
        return commit

    for number in commit.issue_refs:
        pr_body = get_pull_request_body(number)
        if pr_body:
            footer_match = BREAKING_FOOTER_RE.search(pr_body)
            note = footer_match.group(1).strip() if footer_match else None
            return Commit(
                sha=commit.sha,
                authored_at=commit.authored_at,
                author=commit.author,
                subject=commit.subject,
                body=pr_body,
                category="breaking" if commit.breaking or note else commit.category,
                description=commit.description,
                scope=commit.scope,
                breaking=commit.breaking or note is not None,
                breaking_note=commit.breaking_note or note,
                issue_refs=commit.issue_refs,
            )
    return commit


def commit_is_dependency_update(commit: Commit) -> bool:
    """Return whether a commit looks like a dependency-bot/update commit."""
    return bool(DEPENDENCY_COMMIT_RE.search(commit.subject))


def format_commit(commit: Commit, *, include_author: bool) -> str:
    """Render a commit as one concise Markdown bullet."""
    text = commit.description
    if commit.scope:
        text = f"**{commit.scope}:** {text}"
    if commit.issue_refs:
        references = ", ".join(f"#{number}" for number in commit.issue_refs)
        text = f"{text} ({references})"
    if include_author and commit.author:
        text = f"{text} — {commit.author}"
    return f"- {text}"


def render_changelog(
    commits: Sequence[Commit],
    *,
    audience: str = "users",
    title: str = "Release notes",
) -> str:
    """Render commits as Markdown, omitting empty sections and low-value noise."""
    prepared = [enrich_commit(commit) for commit in commits]
    dependency_updates = [commit for commit in prepared if commit_is_dependency_update(commit)]
    visible = [
        commit
        for commit in prepared
        if not commit_is_dependency_update(commit) and not (audience == "users" and commit.category == "maintenance")
    ]

    sections: dict[str, list[Commit]] = {}
    for commit in visible:
        sections.setdefault(commit.category, []).append(commit)

    lines = [f"# {title}", ""]
    if dependency_updates and audience == "maintainers":
        major_count = sum("major" in item.subject.lower() for item in dependency_updates)
        suffix = f", including {major_count} major" if major_count else ""
        lines.extend([
            "## Maintenance",
            "",
            f"- {len(dependency_updates)} dependency updates{suffix}.",
            "",
        ])

    if not visible:
        if not dependency_updates or audience == "users":
            lines.extend(["No user-facing changes.", ""])
        elif audience == "maintainers":
            lines.extend(["No other changes.", ""])

    for category in sorted(sections, key=lambda value: CATEGORY_PRIORITY.get(value, 99)):
        lines.extend([f"## {CATEGORY_TITLES.get(category, category.title())}", ""])
        for commit in sections[category]:
            lines.append(format_commit(commit, include_author=audience == "maintainers"))
            if commit.breaking:
                note = commit.breaking_note
                if note:
                    lines.append(f"  - Migration: {note}")
                else:
                    lines.append("  - Migration guidance: **Not provided.**")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def has_migration_instruction(commit: Commit) -> bool:
    """Check that the breaking-change footer contains actionable guidance."""
    if not commit.breaking_note:
        return False
    note = commit.breaking_note.strip()
    return len(note) >= 12 and bool(MIGRATION_INSTRUCTION_RE.search(note))


def check_breaking_migrations(commits: Sequence[Commit]) -> list[Commit]:
    """Return breaking commits without footer guidance or a MIGRATION.md entry."""
    migration_path = Path("MIGRATION.md")
    migration_exists = migration_path.is_file() and bool(
        migration_path.read_text(encoding="utf-8", errors="replace").strip()
    )
    return [
        commit
        for commit in commits
        if commit.breaking and not has_migration_instruction(commit) and not migration_exists
    ]


def python_files_at_revision(revision: str) -> list[str]:
    """List tracked Python files at a Git revision."""
    output = run_git(["ls-tree", "-r", "--name-only", revision])
    return [path for path in output.splitlines() if path.endswith(".py") and not Path(path).name.startswith("test_")]


def source_at_revision(revision: str, path: str) -> str | None:
    """Read a file from a Git tree without checking it out."""
    result = subprocess.run(
        ["git", "show", f"{revision}:{path}"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return result.stdout if result.returncode == 0 else None


def _function_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """Create a stable signature string without evaluating annotations."""
    arguments = ast.unparse(node.args)
    returns = ast.unparse(node.returns) if node.returns else ""
    prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
    return f"{prefix}({arguments}) -> {returns}"


def extract_public_symbols(source: str, *, filename: str = "<unknown>") -> dict[str, ApiSymbol]:
    """Extract public top-level functions, classes, and assigned names from Python."""
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError:
        return {}

    symbols: dict[str, ApiSymbol] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("_"):
                symbols[node.name] = ApiSymbol(
                    name=node.name,
                    kind="function",
                    signature=_function_signature(node),
                )
        elif isinstance(node, ast.ClassDef):
            if node.name.startswith("_"):
                continue
            bases = ", ".join(ast.unparse(base) for base in node.bases)
            methods = [
                _function_signature(child)
                for child in node.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and not child.name.startswith("_")
            ]
            signature = f"({bases})" if bases else "()"
            if methods:
                signature += " {" + "; ".join(methods) + "}"
            symbols[node.name] = ApiSymbol(
                name=node.name,
                kind="class",
                signature=signature,
            )
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and not target.id.startswith("_"):
                    symbols[target.id] = ApiSymbol(
                        name=target.id,
                        kind="constant",
                        signature="",
                    )
    return symbols


def api_symbols_at_revision(revision: str) -> dict[str, ApiSymbol]:
    """Collect public symbols from every tracked Python file at a Git ref."""
    symbols: dict[str, ApiSymbol] = {}
    for path in python_files_at_revision(revision):
        source = source_at_revision(revision, path)
        if source is None:
            continue
        for name, symbol in extract_public_symbols(source, filename=path).items():
            qualified_name = f"{path}:{name}"
            symbols[qualified_name] = ApiSymbol(
                name=qualified_name,
                kind=symbol.kind,
                signature=symbol.signature,
            )
    return symbols


def render_api_diff(from_ref: str, to_ref: str) -> str:
    """Compare public Python API symbols and report removals and likely renames."""
    before = api_symbols_at_revision(from_ref)
    after = api_symbols_at_revision(to_ref)
    removed_names = set(before) - set(after)
    added_names = set(after) - set(before)

    # A same-kind, identical-signature pair is a rename candidate, not proof.
    rename_candidates: list[tuple[str, str]] = []
    for old_name in sorted(removed_names):
        old_symbol = before[old_name]
        matches = [
            new_name
            for new_name in sorted(added_names)
            if after[new_name].kind == old_symbol.kind and after[new_name].signature == old_symbol.signature
        ]
        if len(matches) == 1:
            new_name = matches[0]
            rename_candidates.append((old_name, new_name))
            removed_names.remove(old_name)
            added_names.remove(new_name)

    lines = [f"# API changes: `{from_ref}` → `{to_ref}`", ""]
    if rename_candidates:
        lines.extend(["## Possible renames", ""])
        lines.extend(f"- `{old}` may have been renamed to `{new}`." for old, new in rename_candidates)
        lines.append("")
    if removed_names:
        lines.extend(["## Removed public symbols", ""])
        lines.extend(f"- `{name}`" for name in sorted(removed_names))
        lines.append("")
    if added_names:
        lines.extend(["## Added public symbols", ""])
        lines.extend(f"- `{name}`" for name in sorted(added_names))
        lines.append("")
    if not rename_candidates and not removed_names and not added_names:
        lines.extend(["No public API changes detected.", ""])
    return "\n".join(lines).rstrip() + "\n"


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Build and parse command-line arguments."""
    parser = argparse.ArgumentParser(description="Generate audience-focused release notes from Git commits.")
    parser.add_argument("-f", "--from", dest="from_ref", help="Starting tag or Git ref.")
    parser.add_argument("-t", "--to", dest="to_ref", default="HEAD", help="Ending tag or Git ref (default: HEAD).")
    parser.add_argument(
        "-u",
        "--unreleased",
        action="store_true",
        help="Generate notes since the highest version-sorted tag through HEAD.",
    )
    parser.add_argument(
        "-a",
        "--audience",
        choices=("users", "maintainers"),
        default="users",
        help="Choose the level of detail for the release notes.",
    )
    parser.add_argument("-F", "--format", choices=("md",), default="md", help="Output format (currently md).")
    parser.add_argument(
        "-c",
        "--check",
        action="store_true",
        help="Fail if an unreleased breaking change lacks migration guidance.",
    )
    parser.add_argument(
        "-A",
        "--api-diff",
        metavar="FROM..TO",
        help="Compare public Python APIs between two refs and exit.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return a process exit code."""
    args = parse_args(argv)
    try:
        ensure_repository()

        if args.api_diff:
            if ".." not in args.api_diff:
                raise ChangelogError("--api-diff expects FROM..TO.")
            from_ref, to_ref = args.api_diff.split("..", maxsplit=1)
            if not from_ref or not to_ref:
                raise ChangelogError("--api-diff expects non-empty refs on both sides.")
            print(render_api_diff(from_ref, to_ref), end="")
            return 0

        if args.check and not args.unreleased:
            raise ChangelogError("--check must be used with --unreleased.")

        if args.unreleased:
            from_ref = latest_version_tag()
            if from_ref is None:
                raise ChangelogError("No tags found; create a tag or specify --from and --to.")
            to_ref = args.to_ref
        else:
            if not args.from_ref:
                raise ChangelogError("Specify --from, or use --unreleased.")
            from_ref = args.from_ref
            to_ref = args.to_ref

        revision_range = f"{from_ref}..{to_ref}"
        commits = read_commits(revision_range)

        if args.check:
            missing = check_breaking_migrations(commits)
            if missing:
                print(
                    "Breaking changes need migration guidance:",
                    file=sys.stderr,
                )
                for commit in missing:
                    print(
                        f"- {commit.sha[:12]} {commit.subject}",
                        file=sys.stderr,
                    )
                return 1
            print("Breaking-change migration check passed.", file=sys.stderr)

        title = f"Release notes: {from_ref} → {to_ref}"
        print(
            render_changelog(
                commits,
                audience=args.audience,
                title=title,
            ),
            end="",
        )
        return 0
    except (ChangelogError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
