#!/data/data/com.termux/files/usr/bin/env python

"""Manage pre-commit hook configurations across multiple repositories.

Requires Python 3.11+ and ruamel.yaml:
    python -m pip install ruamel.yaml

Optional policy file (hookfleet.toml):
    [hooks.ruff]
    required = true
    allowed_revs = ["v0.7.4"]

    [hooks.check-yaml]
    forbidden = true

Examples:
    python hookfleet.py scan ~/code
    python hookfleet.py drift --root ~/code
    python hookfleet.py sync --all --root ~/code --yes
    python hookfleet.py pin --hook ruff --rev v0.7.4 --root ~/code --yes
    python hookfleet.py report --root ~/code --format markdown
"""

from __future__ import annotations

import argparse
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from ruamel.yaml import YAML
    from ruamel.yaml.comments import CommentedMap, CommentedSeq
except ImportError:
    print(
        "hookfleet requires ruamel.yaml; install it with: python -m pip install ruamel.yaml",
        file=sys.stderr,
    )
    raise SystemExit(2)

CONFIG_NAME: str = ".pre-commit-config.yaml"
SKIP_DIRS: set[str] = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".tox",
    ".mypy_cache",
    ".ruff_cache",
}


@dataclass(frozen=True)
class Hook:
    repo: str
    hook_id: str
    rev: str | None
    details: dict[str, Any]

    @property
    def key(self) -> tuple[str, str]:
        return self.repo, self.hook_id


@dataclass
class Finding:
    path: str
    kind: str
    repo: str
    hook_id: str
    message: str
    baseline_rev: str | None = None
    local_rev: str | None = None


def yaml_instance() -> YAML:
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.width = 100
    return yaml


def load_config(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as file:
        document = yaml_instance().load(file)
    if document is None:
        document = CommentedMap()
    if not isinstance(document, dict):
        raise ValueError(f"{path}: YAML document must be a mapping")
    repos = document.get("repos", [])
    if not isinstance(repos, list):
        raise ValueError(f"{path}: 'repos' must be a list")
    return document


def discover(root: Path, depth_limit: int = 8, follow: bool = False) -> list[Path]:
    """Find config files, skipping common generated and vendored directories."""
    root = root.expanduser().resolve()
    found: list[Path] = []

    def walk(directory: Path, depth: int) -> None:
        import os

        try:
            entries = list(os.scandir(directory))
        except OSError:
            return

        for entry in entries:
            if entry.name == CONFIG_NAME:
                config = Path(entry.path)
                if config.is_symlink() and not follow:
                    # Symlinked configs are commonly vendored from a monorepo.
                    continue
                found.append(config)
                continue

            if entry.name in SKIP_DIRS or entry.name.startswith("."):
                continue
            if depth >= depth_limit:
                continue
            try:
                if entry.is_dir(follow_symlinks=follow):
                    walk(Path(entry.path), depth + 1)
            except OSError:
                continue

    if root.is_file():
        return [root] if root.name == CONFIG_NAME else []
    walk(root, 0)
    return sorted(set(found))


def _normalise_value(value: Any) -> Any:
    """Convert ruamel's YAML objects into stable, comparable Python values."""
    if isinstance(value, dict):
        return {str(key): _normalise_value(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (list, tuple)):
        return [_normalise_value(item) for item in value]
    return value


def extract_hooks(document: dict[str, Any]) -> list[Hook]:
    hooks: list[Hook] = []
    for repo_entry in document.get("repos", []):
        if not isinstance(repo_entry, dict):
            continue
        repo = str(repo_entry.get("repo", ""))
        rev = repo_entry.get("rev")
        rev = str(rev) if rev is not None else None
        for hook_entry in repo_entry.get("hooks", []) or []:
            if not isinstance(hook_entry, dict) or hook_entry.get("id") is None:
                continue
            hook_id = str(hook_entry["id"])
            details = _normalise_value(hook_entry)
            hooks.append(Hook(repo, hook_id, rev, details))
    return hooks


def load_baseline(value: str | None, cwd: Path) -> tuple[Any, str]:
    if not value:
        path = cwd / CONFIG_NAME
        if not path.is_file():
            raise FileNotFoundError(f"No baseline at {path}; pass --baseline PATH_OR_URL")
        return load_config(path), str(path)

    if value.startswith(("https://", "http://")):
        request = urllib.request.Request(value, headers={"User-Agent": "hookfleet/0.1"})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                text = response.read().decode("utf-8")
        except (urllib.error.URLError, TimeoutError) as exc:
            raise OSError(f"Could not fetch baseline {value}: {exc}") from exc
        document = yaml_instance().load(text)
        if document is None:
            document = CommentedMap()
        if not isinstance(document, dict) or not isinstance(document.get("repos", []), list):
            raise ValueError(f"Baseline {value}: expected a mapping with a 'repos' list")
        return document, value

    path = Path(value).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Baseline file not found: {path}")
    return load_config(path), str(path)


def load_policy(root: Path) -> dict[str, Any]:
    import tomllib

    path = root / "hookfleet.toml"
    if not path.is_file():
        return {}

    with path.open("rb") as file:
        data = tomllib.load(file)
    hooks = data.get("hooks", {})
    return hooks if isinstance(hooks, dict) else {}


def compare(
    path: Path,
    document: dict[str, Any],
    baseline_hooks: list[Hook],
    policy: dict[str, Any] | None = None,
) -> list[Finding]:
    local = {hook.key: hook for hook in extract_hooks(document)}
    baseline = {hook.key: hook for hook in baseline_hooks}
    findings: list[Finding] = []
    path_string = str(path)

    for key, expected in sorted(baseline.items()):
        actual = local.get(key)
        if actual is None:
            findings.append(Finding(path_string, "missing", *key, "Hook is missing", baseline_rev=expected.rev))
        elif actual.rev != expected.rev:
            findings.append(
                Finding(
                    path_string,
                    "drifted",
                    *key,
                    f"Revision differs (baseline {expected.rev!r}, local {actual.rev!r})",
                    baseline_rev=expected.rev,
                    local_rev=actual.rev,
                )
            )
        elif actual.details != expected.details:
            findings.append(
                Finding(
                    path_string,
                    "drifted",
                    *key,
                    "Hook configuration differs",
                    baseline_rev=expected.rev,
                    local_rev=actual.rev,
                )
            )

    for key, actual in sorted(local.items()):
        if key not in baseline:
            findings.append(Finding(path_string, "extra", *key, "Hook is not in the baseline", local_rev=actual.rev))

    policy = policy or {}
    hooks_by_id: dict[str, list[Hook]] = {}
    for hook in local.values():
        hooks_by_id.setdefault(hook.hook_id, []).append(hook)

    for hook_id, rules in policy.items():
        if not isinstance(rules, dict):
            continue
        matches = hooks_by_id.get(str(hook_id), [])
        if rules.get("required") and not matches:
            findings.append(Finding(path_string, "required", "*", str(hook_id), "Required hook is missing"))
        if rules.get("forbidden") and matches:
            for hook in matches:
                findings.append(
                    Finding(path_string, "forbidden", hook.repo, hook.hook_id, "Hook is forbidden", local_rev=hook.rev)
                )
        allowed = rules.get("allowed_revs")
        if allowed is not None:
            allowed_revs = {str(rev) for rev in allowed}
            for hook in matches:
                if hook.rev is not None and hook.rev not in allowed_revs:
                    findings.append(
                        Finding(
                            path_string,
                            "stale-rev",
                            hook.repo,
                            hook.hook_id,
                            f"Revision {hook.rev!r} is not in allowed_revs",
                            local_rev=hook.rev,
                        )
                    )

    return findings


def _copy_yaml_value(value: Any) -> Any:
    import copy

    return copy.deepcopy(value)


def _merge_mapping(existing: Any, desired: Any) -> Any:
    """Update an existing YAML mapping in place to retain its attached comments."""
    if not isinstance(existing, dict) or not isinstance(desired, dict):
        return _copy_yaml_value(desired)

    # Delete stale fields, but keep comments attached to keys that remain.
    for key in list(existing):
        if key not in desired:
            del existing[key]
    for key, value in desired.items():
        if key in existing and isinstance(existing[key], dict) and isinstance(value, dict):
            existing[key] = _merge_mapping(existing[key], value)
        else:
            existing[key] = _copy_yaml_value(value)
    return existing


def merge_config(
    target: dict[str, Any],
    baseline: dict[str, Any],
    prune: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """Apply baseline-managed hooks while retaining local hooks and, by default, extras."""
    target_repos = target.setdefault("repos", CommentedSeq())
    baseline_repos = baseline.get("repos", [])
    if not isinstance(target_repos, list):
        raise ValueError("'repos' must be a list")

    warnings: list[str] = []
    baseline_by_repo = {str(entry.get("repo", "")): entry for entry in baseline_repos if isinstance(entry, dict)}
    target_by_repo = {str(entry.get("repo", "")): entry for entry in target_repos if isinstance(entry, dict)}

    # Always preserve local entries. The baseline must not overwrite user scripts.
    for entry in target_repos:
        if isinstance(entry, dict) and entry.get("repo") == "local":
            warnings.extend(
                f"preserved local hook {hook.get('id', '<unknown>')}"
                for hook in entry.get("hooks", [])
                if isinstance(hook, dict)
            )

    for repo_name, desired_repo in baseline_by_repo.items():
        if repo_name == "local":
            continue
        existing_repo = target_by_repo.get(repo_name)
        if existing_repo is None:
            target_repos.append(_copy_yaml_value(desired_repo))
            continue

        existing_hooks = existing_repo.get("hooks", [])
        desired_hooks = desired_repo.get("hooks", [])
        if not isinstance(existing_hooks, list):
            existing_hooks = CommentedSeq()
        if not isinstance(desired_hooks, list):
            desired_hooks = []

        existing_by_id = {
            str(hook.get("id")): hook
            for hook in existing_hooks
            if isinstance(hook, dict) and hook.get("id") is not None
        }
        desired_ids = {
            str(hook.get("id")) for hook in desired_hooks if isinstance(hook, dict) and hook.get("id") is not None
        }
        merged_hooks: list[Any] = []

        for desired_hook in desired_hooks:
            if not isinstance(desired_hook, dict) or desired_hook.get("id") is None:
                merged_hooks.append(_copy_yaml_value(desired_hook))
                continue
            hook_id = str(desired_hook["id"])
            old_hook = existing_by_id.get(hook_id)
            if old_hook is None:
                merged_hooks.append(_copy_yaml_value(desired_hook))
            else:
                merged_hooks.append(_merge_mapping(old_hook, desired_hook))

        for old_hook in existing_hooks:
            if not isinstance(old_hook, dict) or old_hook.get("id") is None:
                if not prune:
                    merged_hooks.append(old_hook)
                continue
            hook_id = str(old_hook["id"])
            if hook_id not in desired_ids:
                if prune:
                    warnings.append(f"pruned extra hook {repo_name} / {hook_id}")
                else:
                    warnings.append(f"preserved extra hook {repo_name} / {hook_id}")
                    merged_hooks.append(old_hook)

        existing_repo["rev"] = _copy_yaml_value(desired_repo.get("rev"))
        for key, value in desired_repo.items():
            if key not in {"repo", "rev", "hooks"}:
                existing_repo[key] = _copy_yaml_value(value)
        existing_repo["hooks"] = CommentedSeq(merged_hooks)

    if prune:
        kept: list[Any] = []
        for entry in target_repos:
            if not isinstance(entry, dict):
                kept.append(entry)
                continue
            repo_name = str(entry.get("repo", ""))
            if repo_name == "local" or repo_name in baseline_by_repo:
                kept.append(entry)
            else:
                warnings.append(f"pruned extra repository {repo_name}")
        target_repos = CommentedSeq(kept)
        target["repos"] = target_repos
    else:
        for entry in target_repos:
            if not isinstance(entry, dict):
                continue
            repo_name = str(entry.get("repo", ""))
            if repo_name not in baseline_by_repo and repo_name != "local":
                warnings.append(f"preserved extra repository {repo_name}")

    # Stable output order makes configs easier to compare and review.
    target_repos.sort(key=lambda entry: str(entry.get("repo", "")) if isinstance(entry, dict) else "")
    for entry in target_repos:
        if isinstance(entry, dict) and isinstance(entry.get("hooks"), list):
            entry["hooks"].sort(key=lambda hook: str(hook.get("id", "")) if isinstance(hook, dict) else "")
    return target, warnings


def write_config(path: Path, document: dict[str, Any]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as file:
        yaml_instance().dump(document, file)


def verify_tag(remote: str, rev: str) -> tuple[bool, str]:
    """Check that the requested revision exists as a remote Git tag."""
    import subprocess

    command = [
        "git",
        "ls-remote",
        "--exit-code",
        "--tags",
        remote,
        f"refs/tags/{rev}",
        f"refs/tags/{rev}^{{}}",
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if result.returncode == 0 and result.stdout.strip():
        return True, "tag verified"
    detail = result.stderr.strip() or f"tag {rev!r} was not found"
    return False, detail


def pin_config(document: dict[str, Any], hook_id: str, rev: str) -> int:
    changed = 0
    for repo_entry in document.get("repos", []):
        if not isinstance(repo_entry, dict) or repo_entry.get("repo") == "local":
            continue
        matching = any(
            isinstance(hook, dict) and str(hook.get("id", "")) == hook_id for hook in repo_entry.get("hooks", [])
        )
        if matching and repo_entry.get("rev") != rev:
            repo_entry["rev"] = rev
            changed += 1
    return changed


def run_precommit(path: Path, autoupdate: bool) -> list[str]:
    """Run post-write maintenance; return human-readable problems or skip notes."""
    import shutil
    import subprocess

    executable = shutil.which("pre-commit")
    if executable is None:
        return ["pre-commit not found; autoupdate/install-hooks skipped"]

    problems: list[str] = []
    commands = []
    if autoupdate:
        commands.append(["autoupdate"])
    commands.append(["install-hooks"])

    for args in commands:
        label = " ".join(["pre-commit", *args])
        try:
            result = subprocess.run(
                [executable, *args],
                cwd=path.parent,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
        except subprocess.TimeoutExpired:
            problems.append(f"{label} timed out")
            continue
        except OSError as exc:
            problems.append(f"{label} could not run: {exc}")
            continue
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            problems.append(f"{label} failed (exit {result.returncode})" + (f": {detail}" if detail else ""))
    return problems


def format_findings(findings: list[Finding], output_format: str) -> str:
    import json
    from dataclasses import asdict

    if output_format == "json":
        return json.dumps([asdict(item) for item in findings], indent=2)

    if output_format == "markdown":
        lines = [
            "| Repository config | Finding | Hook | Details |",
            "|---|---|---|---|",
        ]
        for item in findings:
            hook = f"`{item.repo}` / `{item.hook_id}`"
            detail = item.message.replace("|", r"\|")
            lines.append(f"| `{item.path}` | {item.kind} | {hook} | {detail} |")
        return "\n".join(lines)

    if not findings:
        return "No drift found."
    return "\n".join(f"{item.path}: {item.kind}: {item.repo} / {item.hook_id}: {item.message}" for item in findings)


def add_common_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-r",
        "--root",
        type=Path,
        default=Path.cwd(),
        help="directory to scan (default: current directory)",
    )
    parser.add_argument(
        "-b",
        "--baseline",
        help="baseline YAML path or HTTP(S) URL (default: .pre-commit-config.yaml in the current directory)",
    )
    parser.add_argument("-d", "--depth", type=int, default=8, help="maximum discovery depth")
    parser.add_argument(
        "-f",
        "--follow",
        action="store_true",
        help="follow symlinked directories and include symlinked configs",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hookfleet",
        description="Manage pre-commit hooks across multiple repositories.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan_parser = subparsers.add_parser("scan", help="list discovered configs and hooks")
    add_common_options(scan_parser)

    drift_parser = subparsers.add_parser("drift", help="compare repos with the baseline")
    add_common_options(drift_parser)
    drift_parser.add_argument("-F", "--format", choices=("text", "markdown", "json"), default="text")

    report_parser = subparsers.add_parser("report", help="report hook drift")
    add_common_options(report_parser)
    report_parser.add_argument("-o", "--format", choices=("text", "markdown", "json"), default="markdown")

    sync_parser = subparsers.add_parser("sync", help="merge the baseline into repositories")
    add_common_options(sync_parser)
    sync_parser.add_argument("-a", "--all", action="store_true", help="sync every discovered repository")
    sync_parser.add_argument("-y", "--yes", action="store_true", help="write changes (default is dry-run)")
    sync_parser.add_argument("-p", "--prune", action="store_true", help="remove extra non-local hooks/repos")
    sync_parser.add_argument(
        "-n",
        "--no-autoupdate",
        action="store_true",
        help="skip pre-commit autoupdate after writing (install-hooks still runs)",
    )

    pin_parser = subparsers.add_parser("pin", help="pin a hook revision across repositories")
    add_common_options(pin_parser)
    pin_parser.add_argument("-h", "--hook", required=True, help="hook id to pin")
    pin_parser.add_argument("-R", "--rev", required=True, help="tag/revision to pin")
    pin_parser.add_argument("-Y", "--yes", action="store_true", help="write changes (default is dry-run)")

    args = parser.parse_args(argv)
    root = args.root.expanduser().resolve()
    try:
        paths = discover(root, max(0, args.depth), args.follow)
        if args.command == "sync" and not args.all:
            current_config = Path.cwd() / CONFIG_NAME
            paths = [current_config] if current_config.is_file() else []
        if args.command == "pin" and not paths:
            raise FileNotFoundError(f"No {CONFIG_NAME} files found under {root}")

        if args.command == "scan":
            if not paths:
                print(f"No {CONFIG_NAME} files found under {root}")
                return 0
            for path in paths:
                document = load_config(path)
                hooks = sorted(extract_hooks(document), key=lambda h: (h.repo, h.hook_id))
                print(f"{path} ({len(hooks)} hooks)")
                for hook in hooks:
                    print(f"  {hook.repo}  {hook.hook_id}  rev={hook.rev or '-'}")
            return 0

        if args.command in {"drift", "report"}:
            baseline, baseline_label = load_baseline(args.baseline, Path.cwd())
            baseline_hooks = extract_hooks(baseline)
            policy = load_policy(root)
            findings: list[Finding] = []
            for path in paths:
                try:
                    document = load_config(path)
                    findings.extend(compare(path, document, baseline_hooks, policy))
                except (OSError, ValueError) as exc:
                    findings.append(Finding(str(path), "error", "*", "*", str(exc)))
            print(f"Baseline: {baseline_label}")
            print(format_findings(findings, args.format))
            return (
                1
                if any(
                    item.kind in {"error", "missing", "drifted", "forbidden", "required", "stale-rev"}
                    for item in findings
                )
                else 0
            )

        if args.command == "sync":
            baseline, baseline_label = load_baseline(args.baseline, Path.cwd())
            if not paths:
                print(f"No {CONFIG_NAME} files selected under {root}", file=sys.stderr)
                return 1
            failed = False
            for path in paths:
                try:
                    document = load_config(path)
                    merged, notes = merge_config(document, baseline, args.prune)
                    if args.yes:
                        write_config(path, merged)
                        problems = run_precommit(path, not args.no_autoupdate)
                        print(f"UPDATED {path} (baseline: {baseline_label})")
                        for problem in problems:
                            print(f"  WARNING: {problem}")
                            failed = True
                    else:
                        print(f"DRY-RUN {path}: would merge baseline {baseline_label}")
                    for note in notes:
                        print(f"  NOTE: {note}")
                except (OSError, ValueError) as exc:
                    print(f"FAILED {path}: {exc}", file=sys.stderr)
                    failed = True
            return 1 if failed else 0

        if args.command == "pin":
            candidates: dict[str, list[Path]] = {}
            documents: dict[Path, Any] = {}
            for path in paths:
                try:
                    document = load_config(path)
                    documents[path] = document
                except (OSError, ValueError) as exc:
                    print(f"FAILED {path}: {exc}", file=sys.stderr)
                    continue
                for entry in document.get("repos", []):
                    if not isinstance(entry, dict) or entry.get("repo") == "local":
                        continue
                    if any(
                        isinstance(hook, dict) and str(hook.get("id", "")) == args.hook
                        for hook in entry.get("hooks", [])
                    ):
                        remote = str(entry.get("repo", ""))
                        candidates.setdefault(remote, []).append(path)

            if not candidates:
                print(f"Hook {args.hook!r} was not found in any discovered config.")
                return 1

            # Verify every remote before changing any file.
            invalid: list[str] = []
            for remote in sorted(candidates):
                ok, detail = verify_tag(remote, args.rev)
                if not ok:
                    invalid.append(f"{remote}: {detail}")
            if invalid:
                print("Pin aborted; revision verification failed:", file=sys.stderr)
                for message in invalid:
                    print(f"  {message}", file=sys.stderr)
                return 1

            changed_paths: list[Path] = []
            for path, document in documents.items():
                if pin_config(document, args.hook, args.rev):
                    changed_paths.append(path)

            if not args.yes:
                print(f"DRY-RUN: would pin {args.hook} to {args.rev}")
                for path in changed_paths:
                    print(f"  {path}")
                print("Remote tags verified. Pass --yes to write changes.")
                return 0

            failed = False
            for path in changed_paths:
                try:
                    write_config(path, documents[path])
                    print(f"PINNED {path}: {args.hook} -> {args.rev}")
                except OSError as exc:
                    print(f"FAILED {path}: {exc}", file=sys.stderr)
                    failed = True
            return 1 if failed else 0

    except (OSError, ValueError) as exc:
        print(f"hookfleet: {exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
