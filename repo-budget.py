#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: repo-budget.py, a git-aware CLI that enforces repository size
budgets defined in a TOML config, checking the working tree or a base..head diff, inspecting
reachable blob history, and emitting GitHub Actions annotations.

PURPOSE & SCOPE
- Implement "repo-budget": configure per-path budget patterns (gitwildmatch pathspecs) with
  size limits, temporary per-file allowances, and history limits (largest reachable blob,
  .git directory size); check the working tree or PR diffs; report as a table, JSON, markdown,
  or GitHub workflow annotations; exit non-zero according to a fail policy.
- Size strings accept decimal units (KB/MB/GB/TB = powers of 1000) and binary units
  (KiB/MiB/GiB/TiB = powers of 1024); displayed sizes always use decimal units. Budget paths
  use pathspec gitwildmatch syntax (e.g. docs/** matches anything below docs/).
- Third-party dependency: pathspec (import PathSpec at top; on ImportError print to stderr
  "repo-budget requires pathspec; install it with `python -m pip install pathspec`" and exit
  with code 2). Lazy stdlib imports: tomllib, subprocess. Python 3.11+.

PUBLIC INTERFACE (exact signatures)
- SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmgt]?i?b)?\s*$", re.IGNORECASE)
- DECIMAL_UNITS: dict[str, int] = {"B": 1, "KB": 1_000, "MB": 1_000_000, "GB": 1_000_000_000,
  "TB": 1_000_000_000_000}; BINARY_UNITS: dict[str, int] = {"KIB": 1 << 10, "MIB": 1 << 20,
  "GIB": 1 << 30, "TIB": 1 << 40}.
- class BudgetError(Exception) - invalid configuration or a failed git operation.
- parse_size(value: Any) -> int - ints pass through (negative -> "size cannot be negative");
  strings must match SIZE_RE (unit optional, default "B"; binary table wins over decimal);
  returns int(amount * multiplier); errors are BudgetError ("expected a size string, got
  {value!r}", "invalid size {value!r}; examples: 2000000, 2MB, 2MiB", "unknown size unit in
  {value!r}").
- human_size(value: int) -> str - decimal: GB/MB/KB two decimals, plain "{n} B" below 1 KB.
- @dataclass Allowance: limit: int; until: dt.date | None = None; why: str = "".
- @dataclass Budget: pattern: str; limit: int; why: str = ""; allows: dict[str, Allowance] =
  field(default_factory=dict); spec: PathSpec | None = None; matches(self, path: str) -> bool
  (bool(self.spec and self.spec.match_file(path))).
- @dataclass Config: fail: str = "error"; excludes: list[str] = field(default_factory=lambda:
  [".git/", "node_modules/", ".venv/"]); budgets: list[Budget] = field(default_factory=list);
  max_commit_bytes: int | None = None; max_repo_bytes: int | None = None;
  case_insensitive: bool = False.
- @dataclass FileInfo: path: str; size: int; allocated: int; lfs: bool = False.
- pathspec_for(patterns: Iterable[str], case_insensitive: bool = False) -> PathSpec -
  lowercases lines when case_insensitive, then PathSpec.from_lines("gitwildmatch", lines).
- load_config(filename: str, case_insensitive: bool = False) -> Config
- run_git(args: list[str], *, cwd: str = ".", input_data: bytes | None = None,
  check: bool = True) -> bytes
- repo_root() -> Path; lfs_patterns(root: Path) -> list[str]; is_lfs_pointer(path: Path) -> bool
- working_tree(root: Path, config: Config) -> dict[str, FileInfo]
- active_allowance(budget: Budget, path: str) -> tuple[Allowance | None, bool]
- budget_findings(files: dict[str, FileInfo], config: Config, *, base_files: dict[str, int] |
  None = None, changed_paths: set[str] | None = None, strict: bool = False)
  -> list[dict[str, Any]]
- git_tree_sizes(revision: str, config: Config) -> dict[str, int]
- changed_paths(base: str, head: str) -> set[str]; git_blob_size(revision: str, path: str) -> int
- pr_check(base: str, head: str, config: Config, strict: bool) -> list[dict[str, Any]]
- history_objects() -> list[dict[str, Any]]; git_dir_size() -> int
- latest_commit(path: str) -> tuple[str, str, int]; enrich_history(objects: list[dict[str,
  Any]]) -> list[dict[str, Any]]
- check_history(config: Config, top: int = 10) -> tuple[list[dict[str, Any]], list[dict[str,
  Any]]]
- print_table(findings: list[dict[str, Any]]) -> None; emit_annotations(findings:
  list[dict[str, Any]]) -> None; report(findings: list[dict[str, Any]], output_format: str)
  -> None
- apply_fail_policy(findings: list[dict[str, Any]], config: Config, *, strict: bool = False)
  -> int
- command_check / command_history / command_explain / command_annotations (each
  (args: argparse.Namespace, config: Config) -> int), build_parser()
  -> argparse.ArgumentParser, main(argv: list[str] | None = None) -> int.

CONFIGURATION FILE (default .repo-budget.toml)
- Missing file -> defaults. Unreadable/invalid TOML -> BudgetError "cannot read {filename}:
  {exc}". Tables: [defaults] with fail ("error"|"warn"|"off", else BudgetError) and excludes
  (array of strings); [[budget]] array-of-tables, each with non-empty string path (required),
  limit (size string, required; missing -> "budget {pattern!r} is missing limit"), optional
  why, and optional allow table mapping path -> {limit (required), until (ISO date),
  why}; [history] with optional max_commit_bytes and max_repo_bytes size strings. Each budget
  compiles spec = pathspec_for([pattern], case_insensitive).

CHECK SEMANTICS
- Working-tree mode (check without --base): walk the repo root with os.scandir, skipping
  symlinks; exclusions = config.excludes plus non-blank .gitignore lines (directories matched
  with a trailing "/"); record per file FileInfo(path, st_size, allocated = st_blocks * 512 or
  st_size, lfs) where lfs is true when the path matches an LFS pattern from .gitattributes
  (lines whose later tokens contain filter=lfs, shlex-split with comments) or the file starts
  with the 45-byte LFS pointer header "version https://git-lfs.github.com/spec/v1". Then
  budget_findings plus history findings (top=1).
- budget_findings per budget over the union of current paths and baseline paths (case-folded
  when config.case_insensitive for matching): a path with an active allowance is excluded from
  the aggregate but flagged individually when its size exceeds the allowance limit; an
  allowance whose until date is before today yields a warning finding "allowance expired
  {date}; remove or renew the exception". Aggregate finding (severity "budget", path None)
  when current_total > limit and (no baseline, or the total grew, or strict): message
  "{pattern} totals {human} (limit {human})", keys total/limit/baseline/why. Per-file
  allowance findings: message "{path} is {human} (allowance {human})", skipped when a baseline
  exists, strict is off, and the size did not grow, or when changed_paths is set and the path
  is untouched.
- PR mode (check/github-annotations with --base): touched = git diff --name-only -z
  {base}...{head}; base and head sizes from git ls-tree -rlz (blobs only, utf-8 with
  surrogateescape); deleted paths resolve to size 0 via git cat-file -s (check off, parse
  failure -> 0); budget_findings runs on the complete head tree with base sizes as baseline
  and touched as changed_paths; findings for touched paths gain a "delta" key
  (after - before).
- History mode: pipe git rev-list --objects --all into git cat-file --batch-check with format
  "%(objecttype) %(objectname) %(objectsize) %(rest)"; keep blobs as {"type", "oid", "size",
  "path"}; failures raise BudgetError. Largest reachable blob above max_commit_bytes ->
  finding mentioning that blob sizes are uncompressed content sizes. .git size (resolving
  worktree "gitdir:" pointer files) above max_repo_bytes -> finding. enriched keeps the
  largest blob per path, stamped with the latest commit touching it (git log --all -1
  --format=%h%x00%an%x00%ct -- path; parse failure -> empty strings and 0).

CLI (argparse prog "repo-budget", description "Enforce repository size budgets. MB means
1,000,000 bytes; MiB means 1,048,576 bytes.")
- Global: -c/--config (default ".repo-budget.toml"); -C/--case-insensitive (flag, case-fold
  paths before matching budget patterns). Subparsers (dest "command", required):
  - check: -b/--base (base revision for PR mode), --head (default "HEAD"), -s/--strict (fail
    on existing budget debt in PR mode), -f/--format choices ("table", "json", "markdown",
    default "table").
  - explain: positional path; -t/--top (int, default 20); -j/--json (flag).
  - history: -T/--top (int, default 10); -J/--json (flag).
  - github-annotations: -B/--base, -H/--head (default "HEAD"), -S/--strict.
- explain command: match reachable blob paths equal to the needle (stripped of leading and
  trailing "/"), starting with needle + "/", or by fnmatch.fnmatch; keep the largest blob per
  path; take top N by size, stamp each with its latest commit, then sort by commit timestamp
  descending; output JSON rows, or "No reachable blobs matched {path!r}." when empty, or a
  table with header columns COMMIT DATE (20, left), SIZE (12, right), COMMIT (10, left),
  AUTHOR (24, left), PATH, dates formatted "%Y-%m-%d %H:%M UTC" in UTC or "unknown". Always
  returns 0.
- history command: with -J print {"findings": ..., "blobs": ...} JSON (indent 2); otherwise
  findings table (when any), then "No reachable blobs found." when empty, else a SIZE/COMMIT/
  AUTHOR/PATH table (author tabs replaced by spaces, truncated to 24 columns).
- github-annotations command: same data selection as check (PR mode when --base, else working
  tree + history top=1), then emit_annotations instead of report (format option not offered).
- Output formats: table - "No budget violations." or header f"{'LEVEL':<9} {'PATH':<36}
  MESSAGE", a 40-dash separator, and rows f"{level:<9} {path:<36} {message}" (severity
  uppercased, path "-" when None). json - json.dumps(findings, indent=2). markdown - header
  "| Level | Path | Message |", separator "|---|---|---|", rows with backtick-quoted path
  (or an em dash, chr(0x2014), when None) and "|" escaped as backslash-pipe. annotations -
  GitHub workflow commands ::{level}{properties}::{message} where level is "warning" for
  severity "warning" else "error", properties is " file={path}" when a path exists, and both
  properties and message are escaped by replacing %, CR, LF, ":", and "," with %25, %0D, %0A,
  %3A, and %2C respectively (in that order).
- Fail policy (exit code of check/history/github-annotations): fail "off" -> 0; no finding
  with severity "budget" -> 0; fail "warn" and not strict -> 0; otherwise 1.
- main: parse, load_config, dispatch args.func; BudgetError and OSError are caught, printed as
  "repo-budget: error: {exc}" to stderr, and return 2.

EDGE CASES & ERROR HANDLING
- Missing git executable -> BudgetError "git executable not found"; failing git commands ->
  BudgetError "git {' '.join(args)} failed: {stderr}" (check=off calls return raw stdout).
- Unreadable directories/files during the walk are silently skipped; allocated size falls
  back to st_size when st_blocks is unavailable or zero.
- Deleted paths in PR mode count as size 0; surrogateescape decoding keeps oddly named paths
  working.
- Malformed config values raise BudgetError with specific messages (see above); the tool never
  partially applies a bad config.

NON-FUNCTIONAL
- Read-only with respect to the repository: it runs git plumbing commands and reads the
  filesystem, never writes. Deterministic ordering (top-N sorts by size then timestamp).
- Symlinks are never followed (walk, git-dir size, working tree).
- Runs on Linux and Termux/Android; requires git on PATH and the pathspec package."""

from __future__ import annotations
import argparse
import contextlib
from dataclasses import dataclass, field
import datetime as dt
import fnmatch
import json
import os
from pathlib import Path
import re
import shlex
import sys
from typing import Any, Iterable


try:
    from pathspec import PathSpec
except ImportError:
    print("repo-budget requires pathspec; install it with `python -m pip install pathspec`", file=sys.stderr)
    raise SystemExit(2)

SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmgt]?i?b)?\s*$", re.IGNORECASE)
DECIMAL_UNITS: dict[str, int] = {"B": 1, "KB": 1_000, "MB": 1_000_000, "GB": 1_000_000_000, "TB": 1_000_000_000_000}
BINARY_UNITS: dict[str, int] = {"KIB": 1 << 10, "MIB": 1 << 20, "GIB": 1 << 30, "TIB": 1 << 40}


class BudgetError(Exception):
    """Invalid configuration or a failed Git operation."""


def parse_size(value: Any) -> int:
    if isinstance(value, int):
        if value < 0:
            msg = "size cannot be negative"
            raise BudgetError(msg)
        return value
    if not isinstance(value, str):
        msg = f"expected a size string, got {value!r}"
        raise BudgetError(msg)
    match = SIZE_RE.match(value)
    if not match:
        msg = f"invalid size {value!r}; examples: 2000000, 2MB, 2MiB"
        raise BudgetError(msg)
    amount = float(match.group(1))
    unit = (match.group(2) or "B").upper()
    multiplier = BINARY_UNITS.get(unit, DECIMAL_UNITS.get(unit))
    if multiplier is None:
        msg = f"unknown size unit in {value!r}"
        raise BudgetError(msg)
    return int(amount * multiplier)


def human_size(value: int) -> str:
    """Format using decimal units, matching the documented MB convention."""
    for unit, divisor in (("GB", 1_000_000_000), ("MB", 1_000_000), ("KB", 1_000), ("B", 1)):
        if value >= divisor or unit == "B":
            if unit == "B":
                return f"{value} B"
            return f"{value / divisor:.2f} {unit}"
    return f"{value} B"


@dataclass
class Allowance:
    limit: int
    until: dt.date | None = None
    why: str = ""


@dataclass
class Budget:
    pattern: str
    limit: int
    why: str = ""
    allows: dict[str, Allowance] = field(default_factory=dict)
    spec: PathSpec | None = None

    def matches(self, path: str) -> bool:
        return bool(self.spec and self.spec.match_file(path))


@dataclass
class Config:
    fail: str = "error"
    excludes: list[str] = field(default_factory=lambda: [".git/", "node_modules/", ".venv/"])
    budgets: list[Budget] = field(default_factory=list)
    max_commit_bytes: int | None = None
    max_repo_bytes: int | None = None
    case_insensitive: bool = False


@dataclass
class FileInfo:
    path: str
    size: int
    allocated: int
    lfs: bool = False


def pathspec_for(patterns: Iterable[str], case_insensitive: bool = False) -> PathSpec:
    lines = list(patterns)
    if case_insensitive:
        lines = [line.lower() for line in lines]
    return PathSpec.from_lines("gitwildmatch", lines)


def load_config(filename: str, case_insensitive: bool = False) -> Config:
    import tomllib

    path = Path(filename)
    if not path.exists():
        return Config(case_insensitive=case_insensitive)

    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        msg = f"cannot read {filename}: {exc}"
        raise BudgetError(msg) from exc

    defaults = raw.get("defaults", {})
    if not isinstance(defaults, dict):
        msg = "[defaults] must be a table"
        raise BudgetError(msg)

    fail = defaults.get("fail", "error")
    if fail not in {"error", "warn", "off"}:
        msg = "[defaults].fail must be error, warn, or off"
        raise BudgetError(msg)

    excludes = defaults.get("excludes", [".git/", "node_modules/", ".venv/"])
    if not isinstance(excludes, list) or not all(isinstance(x, str) for x in excludes):
        msg = "[defaults].excludes must be an array of strings"
        raise BudgetError(msg)

    budgets: list[Budget] = []
    raw_budgets = raw.get("budget", [])
    if not isinstance(raw_budgets, list):
        msg = "each budget must be declared with [[budget]]"
        raise BudgetError(msg)

    for item in raw_budgets:
        if not isinstance(item, dict):
            msg = "each [[budget]] entry must be a table"
            raise BudgetError(msg)
        pattern = item.get("path")
        if not isinstance(pattern, str) or not pattern:
            msg = "each budget needs a non-empty path"
            raise BudgetError(msg)
        try:
            limit = parse_size(item["limit"])
        except KeyError as exc:
            msg = f"budget {pattern!r} is missing limit"
            raise BudgetError(msg) from exc

        allow_table = item.get("allow", {})
        if not isinstance(allow_table, dict):
            msg = f"budget {pattern!r}: allow must be a table"
            raise BudgetError(msg)
        allows: dict[str, Allowance] = {}
        for allowed_path, details in allow_table.items():
            if not isinstance(details, dict) or "limit" not in details:
                msg = f"budget {pattern!r}: allow entry {allowed_path!r} must be a table with limit"
                raise BudgetError(msg)
            until = None
            if details.get("until"):
                try:
                    until = dt.date.fromisoformat(str(details["until"]))
                except ValueError as exc:
                    msg = f"invalid until date for {allowed_path!r}"
                    raise BudgetError(msg) from exc
            allows[allowed_path] = Allowance(
                limit=parse_size(details["limit"]), until=until, why=str(details.get("why", ""))
            )

        budget = Budget(pattern=pattern, limit=limit, why=str(item.get("why", "")), allows=allows)
        budget.spec = pathspec_for([pattern], case_insensitive)
        budgets.append(budget)

    history = raw.get("history", {})
    if not isinstance(history, dict):
        msg = "[history] must be a table"
        raise BudgetError(msg)

    def optional_size(key: str) -> int | None:
        return parse_size(history[key]) if key in history else None

    return Config(
        fail=fail,
        excludes=excludes,
        budgets=budgets,
        max_commit_bytes=optional_size("max_commit_bytes"),
        max_repo_bytes=optional_size("max_repo_bytes"),
        case_insensitive=case_insensitive,
    )


def run_git(args: list[str], *, cwd: str = ".", input_data: bytes | None = None, check: bool = True) -> bytes:
    import subprocess

    try:
        result = subprocess.run(
            ["git", *args], cwd=cwd, input=input_data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False
        )
    except FileNotFoundError as exc:
        msg = "git executable not found"
        raise BudgetError(msg) from exc
    if check and result.returncode:
        message = result.stderr.decode("utf-8", "replace").strip()
        msg = f"git {' '.join(args)} failed: {message}"
        raise BudgetError(msg)
    return result.stdout


def repo_root() -> Path:
    root = run_git(["rev-parse", "--show-toplevel"]).decode().strip()
    return Path(root)


def lfs_patterns(root: Path) -> list[str]:
    """Read patterns marked filter=lfs from the working tree's attributes file."""
    attributes = root / ".gitattributes"
    if not attributes.is_file():
        return []
    patterns: list[str] = []
    try:
        lines = attributes.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            parts = shlex.split(stripped, comments=True)
        except ValueError:
            continue
        if parts and any(part.replace(" ", "") == "filter=lfs" for part in parts[1:]):
            patterns.append(parts[0])
    return patterns


def is_lfs_pointer(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            head = stream.read(200)
        return head.startswith(b"version https://git-lfs.github.com/spec/v1")
    except OSError:
        return False


def working_tree(root: Path, config: Config) -> dict[str, FileInfo]:
    exclude_patterns = list(config.excludes)
    gitignore = root / ".gitignore"
    if gitignore.is_file():
        with contextlib.suppress(OSError):
            exclude_patterns.extend(
                line.rstrip("\n")
                for line in gitignore.read_text(encoding="utf-8", errors="replace").splitlines()
                if line.strip()
            )

    exclude_spec = pathspec_for(exclude_patterns, config.case_insensitive)
    lfs_spec = pathspec_for(lfs_patterns(root), config.case_insensitive)
    result: dict[str, FileInfo] = {}

    def excluded(rel: str, is_dir: bool) -> bool:
        candidate = rel + ("/" if is_dir else "")
        if config.case_insensitive:
            candidate = candidate.lower()
        return exclude_spec.match_file(candidate)

    def visit(directory: Path, relative: str = "") -> None:
        try:
            entries = os.scandir(directory)
        except OSError:
            return
        with entries:
            for entry in entries:
                rel = f"{relative}/{entry.name}" if relative else entry.name
                rel = rel.replace(os.sep, "/")
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if not excluded(rel, True):
                            visit(Path(entry.path), rel)
                        continue
                    if not entry.is_file(follow_symlinks=False) or excluded(rel, False):
                        continue
                    stat = entry.stat(follow_symlinks=False)
                except OSError:
                    continue

                lfs = bool(lfs_spec.match_file(rel.lower() if config.case_insensitive else rel)) or is_lfs_pointer(
                    Path(entry.path)
                )
                allocated = getattr(stat, "st_blocks", 0) * 512 or stat.st_size
                result[rel] = FileInfo(rel, stat.st_size, allocated, lfs)

    visit(root)
    return result


def active_allowance(budget: Budget, path: str) -> tuple[Allowance | None, bool]:
    allowance = budget.allows.get(path)
    if allowance is None:
        return None, False
    if allowance.until and allowance.until < dt.date.today():
        return None, True
    return allowance, False


def budget_findings(
    files: dict[str, FileInfo],
    config: Config,
    *,
    base_files: dict[str, int] | None = None,
    changed_paths: set[str] | None = None,
    strict: bool = False,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []

    for budget in config.budgets:
        current_total = 0
        baseline_total = 0
        per_file_violations: list[tuple[str, int, int]] = []
        expired: list[tuple[str, Allowance]] = []

        all_paths = set(files)
        if base_files is not None:
            all_paths |= set(base_files)

        for path in all_paths:
            folded = path.lower() if config.case_insensitive else path
            if not budget.matches(folded):
                continue
            current_size = files[path].size if path in files else 0
            old_size = (base_files or {}).get(path, 0)
            allowance, is_expired = active_allowance(budget, path)

            if is_expired:
                expired.append((path, budget.allows[path]))
            if allowance:
                if current_size > allowance.limit:
                    per_file_violations.append((path, current_size, allowance.limit))
                # Explicit active exceptions are not counted in the aggregate.
                continue

            current_total += current_size
            baseline_total += old_size

        for path, allowance in expired:
            findings.append({
                "severity": "warning",
                "path": path,
                "message": (f"allowance expired {allowance.until.isoformat()}; remove or renew the exception"),
                "budget": budget.pattern,
            })

        if current_total > budget.limit:
            is_regression = base_files is None or current_total > baseline_total or strict
            if is_regression:
                findings.append({
                    "severity": "budget",
                    "path": None,
                    "message": (
                        f"{budget.pattern} totals {human_size(current_total)} (limit {human_size(budget.limit)})"
                    ),
                    "budget": budget.pattern,
                    "total": current_total,
                    "limit": budget.limit,
                    "baseline": baseline_total if base_files is not None else None,
                    "why": budget.why,
                })

        for path, size, limit in per_file_violations:
            old_size = (base_files or {}).get(path, 0)
            if base_files is not None and not strict and size <= old_size:
                continue
            if changed_paths is not None and path not in changed_paths:
                continue
            findings.append({
                "severity": "budget",
                "path": path,
                "message": (f"{path} is {human_size(size)} (allowance {human_size(limit)})"),
                "budget": budget.pattern,
                "total": size,
                "limit": limit,
                "baseline": old_size if base_files is not None else None,
                "why": budget.allows[path].why,
            })

    return findings


def git_tree_sizes(revision: str, config: Config) -> dict[str, int]:
    """Return tracked regular-file blob sizes for a revision."""
    raw = run_git(["ls-tree", "-rlz", revision])
    files: dict[str, int] = {}
    for record in raw.split(b"\0"):
        if not record:
            continue
        try:
            metadata, name = record.split(b"\t", 1)
            fields = metadata.decode("ascii").split()
            if len(fields) < 4 or fields[1] != "blob":
                continue
            path = name.decode("utf-8", "surrogateescape")
            size = int(fields[3])
        except (ValueError, UnicodeDecodeError):
            continue
        files[path] = size
    return files


def changed_paths(base: str, head: str) -> set[str]:
    raw = run_git(["diff", "--name-only", "-z", f"{base}...{head}"])
    return {item.decode("utf-8", "surrogateescape") for item in raw.split(b"\0") if item}


def git_blob_size(revision: str, path: str) -> int:
    result = run_git(["cat-file", "-s", f"{revision}:{path}"], check=False)
    try:
        return int(result.decode().strip())
    except ValueError:
        return 0


def pr_check(base: str, head: str, config: Config, strict: bool) -> list[dict[str, Any]]:
    touched = changed_paths(base, head)
    base_sizes = git_tree_sizes(base, config)
    head_sizes = git_tree_sizes(head, config)

    # Keep the changed-path blob lookup explicit: deleted paths resolve to size 0.
    changed_head = {path: FileInfo(path, git_blob_size(head, path), git_blob_size(head, path)) for path in touched}
    # For aggregation, include unchanged tracked files as well.
    complete_head = {path: FileInfo(path, size, size) for path, size in head_sizes.items()}
    findings = budget_findings(complete_head, config, base_files=base_sizes, changed_paths=touched, strict=strict)

    # Add per-file delta context for changed paths contributing to a budget.
    for finding in findings:
        path = finding.get("path")
        if path and path in touched:
            before = base_sizes.get(path, 0)
            after = changed_head[path].size
            finding["delta"] = after - before
    return findings


def history_objects() -> list[dict[str, Any]]:
    """Enumerate reachable objects and their uncompressed object sizes."""
    import subprocess

    rev_list = subprocess.Popen(
        ["git", "rev-list", "--objects", "--all"], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    assert rev_list.stdout is not None
    cat = subprocess.run(
        ["git", "cat-file", "--batch-check=%(objecttype) %(objectname) %(objectsize) %(rest)"],
        stdin=rev_list.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    rev_list.stdout.close()
    rev_stderr = rev_list.stderr.read() if rev_list.stderr else b""
    return_code = rev_list.wait()
    if return_code:
        raise BudgetError("git rev-list failed: " + rev_stderr.decode("utf-8", "replace").strip())
    if cat.returncode:
        raise BudgetError("git cat-file failed: " + cat.stderr.decode("utf-8", "replace").strip())

    objects: list[dict[str, Any]] = []
    for line in cat.stdout.decode("utf-8", "surrogateescape").splitlines():
        fields = line.split(" ", 3)
        if len(fields) < 3 or fields[0] != "blob":
            continue
        try:
            size = int(fields[2])
        except ValueError:
            continue
        objects.append({"type": "blob", "oid": fields[1], "size": size, "path": fields[3] if len(fields) == 4 else ""})
    return objects


def git_dir_size() -> int:
    git_dir = Path(run_git(["rev-parse", "--git-dir"]).decode().strip())
    if not git_dir.is_absolute():
        git_dir = Path.cwd() / git_dir
    if git_dir.is_file():  # Worktree .git file: measure the actual git directory.
        text = git_dir.read_text(encoding="utf-8", errors="replace").strip()
        if text.startswith("gitdir:"):
            git_dir = (git_dir.parent / text.split(":", 1)[1].strip()).resolve()

    total = 0
    for directory, _, filenames in os.walk(git_dir, followlinks=False):
        for filename in filenames:
            with contextlib.suppress(OSError):
                total += (Path(directory) / filename).stat(follow_symlinks=False).st_size
    return total


def latest_commit(path: str) -> tuple[str, str, int]:
    raw = (
        run_git(["log", "--all", "-1", "--format=%h%x00%an%x00%ct", "--", path], check=False)
        .decode("utf-8", "replace")
        .strip()
    )
    parts = raw.split("\0")
    if len(parts) != 3:
        return "", "", 0
    try:
        timestamp = int(parts[2])
    except ValueError:
        timestamp = 0
    return parts[0], parts[1], timestamp


def enrich_history(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Keep the largest reachable blob for each path.
    by_path: dict[str, dict[str, Any]] = {}
    for obj in objects:
        path = obj["path"]
        if path and (path not in by_path or obj["size"] > by_path[path]["size"]):
            by_path[path] = dict(obj)

    result = list(by_path.values())
    for item in result:
        commit, author, timestamp = latest_commit(item["path"])
        item.update(commit=commit, author=author, timestamp=timestamp)
    return result


def check_history(config: Config, top: int = 10) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    objects = history_objects()
    largest_commit_blob = max((obj["size"] for obj in objects), default=0)
    enriched = enrich_history(sorted(objects, key=lambda x: x["size"], reverse=True)[:top])

    findings: list[dict[str, Any]] = []
    if config.max_commit_bytes is not None and largest_commit_blob > config.max_commit_bytes:
        largest = max(objects, key=lambda obj: obj["size"])
        findings.append({
            "severity": "budget",
            "path": largest["path"],
            "message": (
                f"reachable blob is {human_size(largest_commit_blob)} "
                f"(max_commit_bytes {human_size(config.max_commit_bytes)}); "
                "blob sizes are uncompressed content sizes"
            ),
            "total": largest_commit_blob,
            "limit": config.max_commit_bytes,
        })

    if config.max_repo_bytes is not None:
        actual = git_dir_size()
        if actual > config.max_repo_bytes:
            findings.append({
                "severity": "budget",
                "path": None,
                "message": (
                    f".git directory is {human_size(actual)} (max_repo_bytes {human_size(config.max_repo_bytes)})"
                ),
                "total": actual,
                "limit": config.max_repo_bytes,
            })
    return findings, enriched


def print_table(findings: list[dict[str, Any]]) -> None:
    if not findings:
        print("No budget violations.")
        return
    print(f"{'LEVEL':<9} {'PATH':<36} MESSAGE")
    print("-" * 40)
    for item in findings:
        level = item.get("severity", "info").upper()
        path = item.get("path") or "-"
        print(f"{level:<9} {path:<36} {item['message']}")


def emit_annotations(findings: list[dict[str, Any]]) -> None:
    for item in findings:
        level = "warning" if item.get("severity") == "warning" else "error"
        message = item["message"]
        path = item.get("path")
        properties = f" file={path}" if path else ""
        for old, new in (("%", "%25"), ("\r", "%0D"), ("\n", "%0A"), (":", "%3A"), (",", "%2C")):
            properties = properties.replace(old, new)
            message = message.replace(old, new)
        print(f"::{level}{properties}::{message}")


def report(findings: list[dict[str, Any]], output_format: str) -> None:
    if output_format == "json":
        print(json.dumps(findings, indent=2))
    elif output_format == "markdown":
        if not findings:
            print("No budget violations.")
            return
        print("| Level | Path | Message |")
        print("|---|---|---|")
        for item in findings:
            path = item.get("path") or "—"
            message = item["message"].replace("|", r"\|")
            print(f"| {item.get('severity', 'info')} | `{path}` | {message} |")
    else:
        print_table(findings)


def apply_fail_policy(findings: list[dict[str, Any]], config: Config, *, strict: bool = False) -> int:
    if config.fail == "off":
        return 0
    has_budget = any(item.get("severity") == "budget" for item in findings)
    if not has_budget:
        return 0
    if config.fail == "warn" and not strict:
        return 0
    return 1


def command_check(args: argparse.Namespace, config: Config) -> int:
    if args.base:
        findings = pr_check(args.base, args.head, config, args.strict)
    else:
        root = repo_root()
        files = working_tree(root, config)
        findings = budget_findings(files, config)
        history_findings, _ = check_history(config, top=1)
        findings.extend(history_findings)

    report(findings, args.format)
    return apply_fail_policy(findings, config, strict=args.strict)


def command_history(args: argparse.Namespace, config: Config) -> int:
    findings, blobs = check_history(config, top=args.top)
    if args.json:
        print(json.dumps({"findings": findings, "blobs": blobs}, indent=2))
        return apply_fail_policy(findings, config)

    if findings:
        print_table(findings)
        print()
    if not blobs:
        print("No reachable named blobs found.")
        return apply_fail_policy(findings, config)
    print(f"{'SIZE':>12}  {'COMMIT':<10} {'AUTHOR':<24} PATH")
    print("-" * 40)
    for item in blobs:
        author = item["author"].replace("\t", " ")
        print(f"{human_size(item['size']):>12}  {item['commit']:<10} {author[:24]:<24} {item['path']}")
    return apply_fail_policy(findings, config)


def command_explain(args: argparse.Namespace, config: Config) -> int:
    objects = history_objects()
    needle = args.path.strip("/")
    selected: dict[str, dict[str, Any]] = {}
    for obj in objects:
        path = obj["path"]
        if path == needle or path.startswith(needle + "/") or fnmatch.fnmatch(path, needle):
            if path not in selected or obj["size"] > selected[path]["size"]:
                selected[path] = dict(obj)

    rows = sorted(selected.values(), key=lambda obj: obj["size"], reverse=True)[: args.top]
    for item in rows:
        commit, author, timestamp = latest_commit(item["path"])
        item.update(commit=commit, author=author, timestamp=timestamp)
    rows.sort(key=lambda item: item["timestamp"], reverse=True)

    if args.json:
        print(json.dumps(rows, indent=2))
    elif not rows:
        print(f"No reachable blobs matched {args.path!r}.")
    else:
        print(f"{'COMMIT DATE':<20} {'SIZE':>12} {'COMMIT':<10} {'AUTHOR':<24} PATH")
        print("-" * 40)
        for item in rows:
            date = (
                dt.datetime.fromtimestamp(item["timestamp"], dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                if item["timestamp"]
                else "unknown"
            )
            print(
                f"{date:<20} {human_size(item['size']):>12} "
                f"{item['commit']:<10} {item['author'][:24]:<24} {item['path']}"
            )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-budget",
        description=("Enforce repository size budgets. MB means 1,000,000 bytes; MiB means 1,048,576 bytes."),
    )
    parser.add_argument(
        "-c", "--config", default=".repo-budget.toml", help="configuration file (default: .repo-budget.toml)"
    )
    parser.add_argument(
        "-C", "--case-insensitive", action="store_true", help="case-fold paths before matching budget patterns"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="check the working tree or a base/head diff")
    check.add_argument("-b", "--base", help="base revision for PR mode")
    check.add_argument("--head", default="HEAD", help="head revision (default: HEAD)")
    check.add_argument("-s", "--strict", action="store_true", help="fail on existing budget debt in PR mode")
    check.add_argument("-f", "--format", choices=("table", "json", "markdown"), default="table")
    check.set_defaults(func=command_check)

    explain = sub.add_parser("explain", help="show largest reachable blobs for a path")
    explain.add_argument("path")
    explain.add_argument("-t", "--top", type=int, default=20)
    explain.add_argument("-j", "--json", action="store_true")
    explain.set_defaults(func=command_explain)

    history = sub.add_parser("history", help="inspect largest reachable blobs")
    history.add_argument("-T", "--top", type=int, default=10)
    history.add_argument("-J", "--json", action="store_true")
    history.set_defaults(func=command_history)

    annotations = sub.add_parser("github-annotations", help="emit GitHub Actions workflow annotations")
    annotations.add_argument("-B", "--base", help="base revision for PR mode")
    annotations.add_argument("-H", "--head", default="HEAD", help="head revision")
    annotations.add_argument("-S", "--strict", action="store_true")
    annotations.set_defaults(func=command_annotations)

    return parser


def command_annotations(args: argparse.Namespace, config: Config) -> int:
    if args.base:
        findings = pr_check(args.base, args.head, config, args.strict)
    else:
        root = repo_root()
        findings = budget_findings(working_tree(root, config), config)
        history_findings, _ = check_history(config, top=1)
        findings.extend(history_findings)
    emit_annotations(findings)
    return apply_fail_policy(findings, config, strict=args.strict)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config, args.case_insensitive)
        return args.func(args, config)
    except (BudgetError, OSError) as exc:
        print(f"repo-budget: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
