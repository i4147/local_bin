#!/data/data/com.termux/files/usr/bin/env python

"""Safely identify and remove local Git branches whose work has landed.

Install dependencies with::

    python -m pip install typer rich loguru

Run directly with::

    python git_trim.py scan
    python git_trim.py delete --yes
    python git_trim.py undo

The script is self-contained. It uses Git's command-line interface for repository
operations and writes deletion records to ``trim-log.jsonl`` in the repository's
common Git directory. By default, ``delete`` is a dry run; pass ``--yes`` to
perform deletions.
"""

from __future__ import annotations

import fnmatch
import json
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import typer
from loguru import logger
from rich.console import Console
from rich.table import Table


app = typer.Typer(
    help="Safely find and remove local branches whose work has landed.",
    no_args_is_help=True,
)
console = Console()
error_console = Console(stderr=True)


class GitError(RuntimeError):
    """Raised when a Git command fails."""


@dataclass(frozen=True)
class Branch:
    """Information about a local branch read from Git."""

    name: str
    sha: str
    upstream: str
    committed_at: datetime


@dataclass(frozen=True)
class Classification:
    """Merge-detection result for a branch."""

    merged: bool | None
    method: str
    detail: str = ""


@dataclass(frozen=True)
class BranchReport:
    """Merge and deletion-safety information for a branch."""

    name: str
    sha: str
    last_commit: str
    merged: bool | None
    method: str
    safe: bool
    reasons: tuple[str, ...]
    warnings: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        """Return a JSON-serializable representation of this report."""
        result = asdict(self)
        result["reasons"] = list(self.reasons)
        result["warnings"] = list(self.warnings)
        return result


class Git:
    """A small, argv-only wrapper around the Git executable.

    Arguments are always passed as a sequence to ``subprocess.run``; branch
    names are never interpolated into a shell command.
    """

    def __init__(self, cwd: Path | None = None) -> None:
        """Create a Git wrapper rooted at ``cwd`` or the current directory."""
        self.cwd = cwd

    def run(
        self,
        args: Sequence[str],
        *,
        check: bool = True,
        input_text: str | None = None,
    ) -> str:
        """Run Git and return stdout, raising :class:`GitError` on failure."""
        command = ["git", *args]
        try:
            completed = subprocess.run(
                command,
                cwd=self.cwd,
                input=input_text,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
        except FileNotFoundError as exc:
            raise GitError("Git was not found on PATH.") from exc

        if check and completed.returncode != 0:
            message = completed.stderr.strip() or completed.stdout.strip()
            raise GitError(f"{' '.join(command)} failed (exit {completed.returncode}): {message}")
        return completed.stdout

    def is_shallow(self) -> bool:
        """Return whether this repository is a shallow clone."""
        return self.run(["rev-parse", "--is-shallow-repository"]).strip().lower() == "true"

    def common_git_dir(self) -> Path:
        """Return the resolved common Git directory, including for worktrees."""
        raw_path = self.run(["rev-parse", "--git-common-dir"]).strip()
        path = Path(raw_path)
        if not path.is_absolute():
            path = (self.cwd or Path.cwd()) / path
        return path.resolve()


def read_branches(git: Git) -> list[Branch]:
    """Read local branch refs using a NUL-delimited ``for-each-ref`` format."""
    format_string = "%(refname:short)%00%(objectname)%00%(upstream)%00%(committerdate:iso-strict)"
    output = git.run(["for-each-ref", f"--format={format_string}", "refs/heads"])

    branches: list[Branch] = []
    for line in output.splitlines():
        fields = line.split("\0")
        if len(fields) != 4:
            logger.warning("Skipping a branch ref with an unexpected format.")
            continue

        name, sha, upstream, date_text = fields
        try:
            committed_at = datetime.fromisoformat(date_text)
        except ValueError:
            logger.warning("Skipping branch {!r} with an invalid commit date.", name)
            continue

        branches.append(
            Branch(
                name=name,
                sha=sha,
                upstream=upstream,
                committed_at=committed_at,
            )
        )
    return branches


def current_branch(git: Git) -> str | None:
    """Return the current branch name, or ``None`` for a detached HEAD."""
    result = git.run(
        ["symbolic-ref", "--quiet", "--short", "HEAD"],
        check=False,
    ).strip()
    return result or None


def checked_out_branches(git: Git) -> set[str]:
    """Return branch names checked out in any worktree of this repository."""
    output = git.run(["worktree", "list", "--porcelain"])
    checked_out: set[str] = set()

    for line in output.splitlines():
        if line.startswith("branch refs/heads/"):
            checked_out.add(line.removeprefix("branch refs/heads/"))
    return checked_out


def local_branch_dependents(git: Git) -> dict[str, list[str]]:
    """Map local branches to local branches that use them as their upstream."""
    dependents: dict[str, list[str]] = {}
    output = git.run([
        "for-each-ref",
        "--format=%(refname:short)%00%(upstream)",
        "refs/heads",
    ])
    for line in output.splitlines():
        fields = line.split("\0")
        if len(fields) != 2:
            continue
        name, upstream = fields
        if upstream.startswith("refs/heads/"):
            target = upstream.removeprefix("refs/heads/")
            dependents.setdefault(target, []).append(name)
    return dependents


def patch_ids(git: Git, revision_range: str) -> set[str]:
    """Return stable patch IDs for non-merge commits in ``revision_range``."""
    diff_text = git.run(["log", "--no-merges", "--format=", "-p", revision_range])
    if not diff_text.strip():
        return set()

    output = git.run(
        ["patch-id", "--stable"],
        input_text=diff_text,
    )
    result: set[str] = set()
    for line in output.splitlines():
        fields = line.split()
        if fields:
            result.add(fields[0])
    return result


def patch_id_for_diff(git: Git, base: str, branch_ref: str) -> str | None:
    """Return one patch ID for the complete diff from ``base`` to a branch."""
    diff_text = git.run(["diff", "--binary", base, branch_ref])
    if not diff_text.strip():
        return None

    output = git.run(
        ["patch-id", "--stable"],
        input_text=diff_text,
    )
    fields = output.split()
    return fields[0] if fields else None


class MergeClassifier:
    """Classify branches using ancestry first, then stable patch IDs."""

    def __init__(self, git: Git, base: str) -> None:
        """Initialize a classifier for the given mainline revision."""
        self.git = git
        self.base = base
        self.shallow = git.is_shallow()
        self._mainline_patch_ids: dict[str, set[str]] = {}

    def classify(self, branch: Branch) -> Classification:
        """Determine whether a branch's work is present on the mainline."""
        branch_ref = f"refs/heads/{branch.name}"

        try:
            merge_base = self.git.run(["merge-base", self.base, branch_ref]).strip()
        except GitError as exc:
            return Classification(None, "unknown", str(exc))

        # If the branch tip is an ancestor of the base, its commits are merged.
        if merge_base == branch.sha:
            return Classification(True, "ancestor")

        if self.shallow:
            return Classification(
                None,
                "unknown",
                "Patch-ID checks are not reliable in a shallow clone.",
            )

        try:
            branch_ids = patch_ids(
                self.git,
                f"{merge_base}..{branch_ref}",
            )
            if not branch_ids:
                return Classification(
                    False,
                    "unmerged",
                    "No non-merge branch commits were available to compare.",
                )

            if merge_base not in self._mainline_patch_ids:
                self._mainline_patch_ids[merge_base] = patch_ids(
                    self.git,
                    f"{merge_base}..{self.base}",
                )
            mainline_ids = self._mainline_patch_ids[merge_base]

            # This detects commits landed individually or as a multi-commit
            # squash whose patch ID is equal to the combined branch diff.
            if branch_ids.issubset(mainline_ids):
                return Classification(True, "patch-id")

            combined_id = patch_id_for_diff(
                self.git,
                merge_base,
                branch_ref,
            )
            if combined_id is not None and combined_id in mainline_ids:
                return Classification(True, "combined-patch-id")

            return Classification(False, "unmerged")
        except GitError as exc:
            return Classification(None, "unknown", str(exc))


def matches_keep_pattern(name: str, patterns: Sequence[str]) -> bool:
    """Return whether a branch matches any keep pattern, case-insensitively."""
    folded_name = name.casefold()
    return any(fnmatch.fnmatchcase(folded_name, pattern.casefold()) for pattern in patterns if pattern)


def branch_reports(
    git: Git,
    *,
    base: str,
    keep: Sequence[str],
    stale_days: int,
) -> list[BranchReport]:
    """Build reports for local branches, including deletion-safety checks."""
    branches = read_branches(git)
    classifier = MergeClassifier(git, base)
    current = current_branch(git)
    checked_out = checked_out_branches(git)
    dependents = local_branch_dependents(git)
    now = datetime.now(timezone.utc)

    reports: list[BranchReport] = []
    for branch in branches:
        classification = classifier.classify(branch)
        reasons: list[str] = []
        warnings: list[str] = []

        if branch.name == current:
            reasons.append("current branch")
        if branch.name in checked_out:
            reasons.append("checked out in a worktree")
        if matches_keep_pattern(branch.name, keep):
            reasons.append("matches --keep")
        if branch.upstream == "" and classification.merged is not True:
            reasons.append("has no upstream and no confirmed merge")
        if classification.merged is not True:
            reasons.append("merge status is unknown" if classification.merged is None else "unmerged work")

        age_days = (now - branch.committed_at.astimezone(timezone.utc)).days
        if classification.merged is not True and age_days < stale_days:
            reasons.append(f"unmerged branch is newer than {stale_days} days")

        dependent_names = dependents.get(branch.name, [])
        if dependent_names:
            warnings.append("local branches use this branch as upstream: " + ", ".join(sorted(dependent_names)))

        reports.append(
            BranchReport(
                name=branch.name,
                sha=branch.sha,
                last_commit=branch.committed_at.isoformat(),
                merged=classification.merged,
                method=classification.method,
                safe=classification.merged is True and not reasons,
                reasons=tuple(dict.fromkeys(reasons)),
                warnings=tuple(warnings),
            )
        )

    return reports


def parse_keep(value: str) -> list[str]:
    """Split a comma-separated keep list into non-empty patterns."""
    return [part.strip() for part in value.split(",") if part.strip()]


def display_reports(reports: Sequence[BranchReport], *, as_json: bool) -> None:
    """Render reports as JSON or as a human-readable Rich table."""
    if as_json:
        console.print_json(json.dumps([report.to_json() for report in reports]))
        return

    table = Table(title="git-trim branch scan")
    table.add_column("Branch", style="cyan")
    table.add_column("Last commit")
    table.add_column("Merged")
    table.add_column("Method")
    table.add_column("Safe")
    table.add_column("Notes")

    for report in reports:
        if report.merged is True:
            merged_text = "yes"
        elif report.merged is False:
            merged_text = "no"
        else:
            merged_text = "unknown"

        notes = "; ".join((*report.reasons, *report.warnings))
        table.add_row(
            report.name,
            report.last_commit,
            merged_text,
            report.method,
            "yes" if report.safe else "no",
            notes,
        )

    console.print(table)


def log_path(git: Git) -> Path:
    """Return the path to the append-only deletion log."""
    return git.common_git_dir() / "trim-log.jsonl"


def append_log_record(path: Path, record: dict[str, str]) -> None:
    """Append one JSON record to the undo log."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as log_file:
        log_file.write(json.dumps(record, sort_keys=True) + "\n")


def valid_branch_ref(git: Git, name: str) -> str:
    """Validate a branch name and return its fully qualified ref."""
    ref = f"refs/heads/{name}"
    git.run(["check-ref-format", ref])
    return ref


def scan_command(
    base: str = typer.Option(
        "main",
        "--base",
        help="Mainline branch or revision to compare against.",
    ),
    keep: str = typer.Option(
        "",
        "--keep",
        help="Comma-separated branch names or glob patterns to protect.",
    ),
    stale: int = typer.Option(
        30,
        "--stale",
        min=0,
        help="Age in days used when describing recent unmerged branches.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Print machine-readable JSON.",
    ),
) -> None:
    """List local branches and report merge status and deletion safety."""
    try:
        git = Git()
        reports = branch_reports(
            git,
            base=base,
            keep=parse_keep(keep),
            stale_days=stale,
        )
        display_reports(reports, as_json=json_output)
        if any(report.safe for report in reports):
            raise typer.Exit(code=10)
    except GitError as exc:
        logger.error("{}", exc)
        error_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc


@app.command("scan")
def scan(
    base: str = typer.Option(
        "main",
        "--base",
        help="Mainline branch or revision to compare against.",
    ),
    keep: str = typer.Option(
        "",
        "--keep",
        help="Comma-separated branch names or glob patterns to protect.",
    ),
    stale: int = typer.Option(
        30,
        "--stale",
        min=0,
        help="Age in days used when describing recent unmerged branches.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Print machine-readable JSON.",
    ),
) -> None:
    """List local branches and report merge status and deletion safety."""
    scan_command(base, keep, stale, json_output)


@app.command("delete")
def delete(
    yes: bool = typer.Option(
        False,
        "--yes",
        help="Actually delete safe branches. Without this option, only preview.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Preview deletions even when --yes is also supplied.",
    ),
    pattern: str = typer.Option(
        "*",
        "--pattern",
        help="Only consider branch names matching this glob pattern.",
    ),
    keep: str = typer.Option(
        "",
        "--keep",
        help="Comma-separated branch names or glob patterns to protect.",
    ),
    base: str = typer.Option(
        "main",
        "--base",
        help="Mainline branch or revision to compare against.",
    ),
    stale: int = typer.Option(
        30,
        "--stale",
        min=0,
        help="Age in days used when describing recent unmerged branches.",
    ),
) -> None:
    """Preview or delete branches confirmed merged and safe to remove."""
    try:
        git = Git()
        reports = branch_reports(
            git,
            base=base,
            keep=parse_keep(keep),
            stale_days=stale,
        )
        candidates = [report for report in reports if report.safe and fnmatch.fnmatchcase(report.name, pattern)]

        if not candidates:
            console.print("No safe branches match the requested pattern.")
            raise typer.Exit(code=0)

        table = Table(title="Branches eligible for deletion")
        table.add_column("Branch", style="cyan")
        table.add_column("SHA")
        table.add_column("Method")
        for report in candidates:
            table.add_row(report.name, report.sha, report.method)
        console.print(table)

        if not yes or dry_run:
            console.print("Dry run: no branches were deleted. Pass [bold]--yes[/bold] to delete them.")
            raise typer.Exit(code=10)

        path = log_path(git)
        for report in candidates:
            # Record first so a failure while deleting cannot lose the SHA
            # needed to recover the branch.
            append_log_record(
                path,
                {
                    "action": "delete",
                    "name": report.name,
                    "sha": report.sha,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
            git.run(["branch", "-D", "--", report.name])
            logger.info("Deleted branch {} at {}", report.name, report.sha)

        console.print(f"Deleted {len(candidates)} branch(es).")
    except GitError as exc:
        logger.error("{}", exc)
        error_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc


@app.command("prune-remote")
def prune_remote(
    yes: bool = typer.Option(
        False,
        "--yes",
        help="Actually prune stale remote-tracking refs.",
    ),
    remote: str | None = typer.Option(
        None,
        "--remote",
        help="Prune only this remote; by default, show all remotes.",
    ),
) -> None:
    """Preview or prune stale remote-tracking refs."""
    try:
        git = Git()
        remotes = [remote] if remote else git.run(["remote"]).splitlines()
        if not remotes:
            console.print("No remotes are configured.")
            return

        for remote_name in remotes:
            args = ["remote", "prune"]
            if not yes:
                args.append("--dry-run")
            args.append(remote_name)
            output = git.run(args)
            if output.strip():
                console.print(output.rstrip())
            else:
                console.print(f"{remote_name}: no stale refs.")

        if not yes:
            console.print("Dry run: pass [bold]--yes[/bold] to prune these refs.")
    except GitError as exc:
        logger.error("{}", exc)
        error_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc


@app.command("undo")
def undo() -> None:
    """Recreate branches removed by the most recent logged deletions."""
    try:
        git = Git()
        path = log_path(git)
        if not path.exists():
            console.print("No git-trim deletion log was found.")
            return

        latest: dict[str, dict[str, str]] = {}
        with path.open("r", encoding="utf-8") as log_file:
            for line_number, line in enumerate(log_file, start=1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                    name = record["name"]
                    action = record["action"]
                    sha = record["sha"]
                    if action == "delete":
                        latest[name] = {"sha": sha, "action": "delete"}
                    elif action == "undo":
                        latest[name] = {"sha": sha, "action": "undo"}
                except (json.JSONDecodeError, KeyError, TypeError) as exc:
                    logger.warning(
                        "Ignoring malformed trim-log.jsonl line {}: {}",
                        line_number,
                        exc,
                    )

        pending = [(name, record["sha"]) for name, record in latest.items() if record["action"] == "delete"]
        if not pending:
            console.print("There are no logged deletions to undo.")
            return

        restored = 0
        for name, sha in pending:
            ref = valid_branch_ref(git, name)
            existing = git.run(["show-ref", "--verify", "--quiet", ref], check=False)
            if existing == "":
                # show-ref emits no stdout both when a ref exists and when it
                # does not; use update-ref's verification for an exact check.
                exists = git.run(
                    ["rev-parse", "--verify", "--quiet", ref],
                    check=False,
                ).strip()
            else:
                exists = ""

            if exists:
                console.print(f"Skipping {name}: branch already exists.")
                continue

            git.run(["update-ref", ref, sha])
            append_log_record(
                path,
                {
                    "action": "undo",
                    "name": name,
                    "sha": sha,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
            console.print(f"Restored {name} at {sha}.")
            restored += 1

        console.print(f"Restored {restored} branch(es).")
    except GitError as exc:
        logger.error("{}", exc)
        error_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc


def configure_logging() -> None:
    """Configure concise Loguru output on stderr."""
    logger.remove()
    logger.add(
        sys.stderr,
        level="INFO",
        format="<level>{level}</level>: {message}",
    )


def main() -> None:
    """Configure logging and run the Typer CLI."""
    configure_logging()
    app()


if __name__ == "__main__":
    main()
