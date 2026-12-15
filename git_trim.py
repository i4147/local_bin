#!/data/data/com.termux/files/usr/bin/env python
"""git-trim — bulk-safe local branch cleanup.

Finds branches whose work has already landed on the mainline (via ancestor,
patch-id, or combined-diff / squash detection) and refuses to delete anything
unsafe (current branch, checked out elsewhere, rebasing/bisecting, matched by
--keep, unmerged and active, pinned by a superproject, or referenced as an
upstream by another local branch).  Every deletion is journaled to
`.git/trim-log.jsonl` so `git-trim undo` can restore it.

Exit codes: 0 ok, 1 error, 10 candidates found (scan/dry-run).
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from loguru import logger
from rich.console import Console
from rich.table import Table
from rich.text import Text

__all__: list[str] = [
    "Branch",
    "BranchReport",
    "Classification",
    "DeleteOutcome",
    "GitError",
    "Mainline",
    "Method",
    "PruneOutcome",
    "ScanResult",
    "UndoOutcome",
    "Verdict",
    "app",
    "classify_branches",
    "delete_branches",
    "list_branches",
    "main",
    "prune_remote",
    "scan_branches",
    "undo_deletions",
]

__version__: str = "2.0.0"
APP_NAME: str = "git-trim"

EXIT_OK: int = 0
EXIT_ERROR: int = 1
EXIT_CANDIDATES: int = 10

DEFAULT_KEEP: tuple[str, ...] = ("main", "master", "develop")
DEFAULT_STALE_DAYS: int = 30
DEFAULT_KEEP_OPTION: str = ",".join(DEFAULT_KEEP)
TRIM_LOG_NAME: str = "trim-log.jsonl"

_DIFF_OPTS: tuple[str, ...] = (
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--full-index",
    "--submodule=short",
    "--ignore-submodules=none",
)
_GIT_CONFIG: tuple[str, ...] = ("-c", "diff.relative=false")

logger.disable(__name__)


class GitError(RuntimeError):
    pass


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    env["LANGUAGE"] = "C"
    return env


def run_git(
    repo: Path,
    args: Sequence[str],
    *,
    check: bool = True,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    logger.debug("$ git {}", " ".join(args))
    try:
        proc = subprocess.run(
            ["git", *_GIT_CONFIG, *args],
            cwd=repo,
            input=stdin,
            stdin=subprocess.DEVNULL if stdin is None else None,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=_git_env(),
            check=False,
        )
    except OSError as exc:
        raise GitError(f"cannot run git in {repo}: {exc}") from exc
    if check and proc.returncode != 0:
        message = proc.stderr.strip() or proc.stdout.strip() or "no output"
        raise GitError(f"git {' '.join(args)} failed (exit {proc.returncode}): {message}")
    return proc


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def ensure_repository(repo: Path) -> None:
    if not repo.is_dir():
        raise GitError(f"{repo} is not a directory")
    if run_git(repo, ["rev-parse", "--git-dir"], check=False).returncode != 0:
        raise GitError(f"{repo} is not inside a git repository")


def git_common_dir(repo: Path) -> Path:
    raw = run_git(repo, ["rev-parse", "--git-common-dir"]).stdout.strip()
    path = Path(raw)
    if not path.is_absolute():
        path = repo / path
    return path.resolve()


def is_shallow(repo: Path) -> bool:
    out = run_git(repo, ["rev-parse", "--is-shallow-repository"]).stdout.strip()
    return out == "true"


# ---------------------------------------------------------------------------
# patch-id plumbing
# ---------------------------------------------------------------------------


def _patch_id_pipeline(
    repo: Path,
    producer_args: Sequence[str],
    stdin_lines: Iterable[str] | None = None,
) -> list[tuple[str, str]]:
    logger.debug("$ git {} | git patch-id --stable", " ".join(producer_args))
    env = _git_env()
    with tempfile.TemporaryFile() as stdin_file, tempfile.TemporaryFile() as producer_err:
        if stdin_lines is not None:
            stdin_file.write("".join(f"{line}\n" for line in stdin_lines).encode("utf-8"))
            stdin_file.seek(0)
        try:
            producer = subprocess.Popen(
                ["git", *_GIT_CONFIG, *producer_args],
                cwd=repo,
                stdin=stdin_file,
                stdout=subprocess.PIPE,
                stderr=producer_err,
                env=env,
            )
        except OSError as exc:
            raise GitError(f"cannot run git in {repo}: {exc}") from exc
        assert producer.stdout is not None
        try:
            consumer = subprocess.Popen(
                ["git", "patch-id", "--stable"],
                cwd=repo,
                stdin=producer.stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
            )
        except OSError as exc:
            producer.kill()
            producer.wait()
            raise GitError(f"cannot run git patch-id in {repo}: {exc}") from exc
        finally:
            producer.stdout.close()
        out, err = consumer.communicate()
        producer_code = producer.wait()
        producer_err.seek(0)
        producer_message = producer_err.read().decode("utf-8", "replace").strip()
    if producer_code != 0:
        raise GitError(f"git {' '.join(producer_args)} failed (exit {producer_code}): {producer_message}")
    if consumer.returncode != 0:
        message = err.decode("utf-8", "replace").strip()
        raise GitError(f"git patch-id failed (exit {consumer.returncode}): {message}")
    pairs: list[tuple[str, str]] = []
    for line in out.decode("ascii", "replace").splitlines():
        parts = line.split()
        if len(parts) == 2:
            pairs.append((parts[0], parts[1]))
    return pairs


# ---------------------------------------------------------------------------
# Branch model
# ---------------------------------------------------------------------------

_FOR_EACH_REF_FORMAT = "%00".join([
    "%(refname)",
    "%(objectname)",
    "%(committerdate:iso-strict)",
    "%(upstream)",
    "%(upstream:track)",
])

_AHEAD_RE = re.compile(r"ahead (\d+)")
_BEHIND_RE = re.compile(r"behind (\d+)")


@dataclass(frozen=True)
class Branch:
    name: str
    sha: str
    last_commit_at: datetime
    upstream: str = ""
    upstream_gone: bool = False
    ahead: int = 0
    behind: int = 0

    @property
    def ref(self) -> str:
        return f"refs/heads/{self.name}"

    @property
    def upstream_short(self) -> str:
        for prefix in ("refs/remotes/", "refs/heads/"):
            if self.upstream.startswith(prefix):
                return self.upstream.removeprefix(prefix)
        return self.upstream


def list_branches(repo: Path) -> list[Branch]:
    out = run_git(repo, ["for-each-ref", f"--format={_FOR_EACH_REF_FORMAT}", "refs/heads/"]).stdout
    branches: list[Branch] = []
    for line in out.splitlines():
        parts = line.split("\x00")
        if len(parts) != 5:
            continue
        refname, sha, date, upstream, track = parts
        ahead = _AHEAD_RE.search(track)
        behind = _BEHIND_RE.search(track)
        branches.append(
            Branch(
                name=refname.removeprefix("refs/heads/"),
                sha=sha,
                last_commit_at=datetime.fromisoformat(date),
                upstream=upstream,
                upstream_gone="gone" in track,
                ahead=int(ahead.group(1)) if ahead else 0,
                behind=int(behind.group(1)) if behind else 0,
            )
        )
    return sorted(branches, key=lambda branch: branch.name)


def current_branch(repo: Path) -> str | None:
    proc = run_git(repo, ["symbolic-ref", "--quiet", "HEAD"], check=False)
    ref = proc.stdout.strip()
    if proc.returncode != 0 or not ref.startswith("refs/heads/"):
        return None
    return ref.removeprefix("refs/heads/")


_OPERATION_FILES: tuple[tuple[str, str], ...] = (
    ("rebase-merge/head-name", "being rebased"),
    ("rebase-apply/head-name", "being rebased"),
    ("BISECT_START", "being bisected"),
)


def _operation_branches(worktree: Path) -> list[tuple[str, str]]:
    if not worktree.is_dir():
        return []
    proc = run_git(worktree, ["rev-parse", "--absolute-git-dir"], check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    git_dir = Path(proc.stdout.strip())
    found: list[tuple[str, str]] = []
    for relative, state in _OPERATION_FILES:
        try:
            content = (git_dir / relative).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        name = content.strip().removeprefix("refs/heads/")
        if name:
            found.append((name, state))
    return found


def worktree_branches(repo: Path) -> dict[str, str]:
    out = run_git(repo, ["worktree", "list", "--porcelain"]).stdout
    held: dict[str, str] = {}
    paths: list[str] = []
    for line in out.splitlines():
        if line.startswith("worktree "):
            paths.append(line.removeprefix("worktree "))
        elif line.startswith("branch refs/heads/") and paths:
            held[line.removeprefix("branch refs/heads/")] = f"checked out in worktree {paths[-1]}"
    for path in paths:
        for name, state in _operation_branches(Path(path)):
            held.setdefault(name, f"{state} in worktree {path}")
    return held


def superproject_pins(repo: Path) -> tuple[str, list[str]] | None:
    proc = run_git(repo, ["rev-parse", "--show-superproject-working-tree"], check=False)
    superproject = proc.stdout.strip()
    if proc.returncode != 0 or not superproject:
        return None
    top = run_git(repo, ["rev-parse", "--show-toplevel"], check=False).stdout.strip()
    if not top:
        return None
    relative = Path(os.path.relpath(top, superproject)).as_posix()
    pins: list[str] = []
    for spec in (f"HEAD:{relative}", f":{relative}"):
        found = run_git(Path(superproject), ["rev-parse", "--verify", "--quiet", spec], check=False)
        sha = found.stdout.strip()
        if found.returncode == 0 and sha and sha not in pins:
            pins.append(sha)
    return superproject, pins


def _pinned_branches(repo: Path, mainline: Mainline) -> dict[str, str]:
    pinned: dict[str, str] = {}
    found = superproject_pins(repo)
    if found is None:
        return pinned
    superproject, pins = found
    for sha in pins:
        on_mainline = run_git(repo, ["merge-base", "--is-ancestor", sha, mainline.sha], check=False)
        if on_mainline.returncode == 0:
            continue
        refs = run_git(
            repo,
            ["for-each-ref", f"--contains={sha}", "--format=%(refname)", "refs/heads/"],
            check=False,
        )
        for ref in _lines(refs.stdout):
            pinned.setdefault(
                ref.removeprefix("refs/heads/"),
                f"superproject {superproject} pins {sha[:8]}, which is not on {mainline.label}",
            )
    return pinned


# ---------------------------------------------------------------------------
# Mainline resolution
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Mainline:
    label: str
    sha: str
    branch: str | None


def resolve_mainline(repo: Path, requested: str | None, branches: Sequence[Branch]) -> Mainline:
    by_name = {branch.name: branch for branch in branches}
    if requested:
        if requested in by_name:
            return Mainline(requested, by_name[requested].sha, requested)
        proc = run_git(repo, ["rev-parse", "--verify", "--quiet", f"{requested}^{{commit}}"], check=False)
        sha = proc.stdout.strip()
        if proc.returncode == 0 and sha:
            return Mainline(requested, sha, None)
        raise GitError(f"mainline {requested!r} is neither a local branch nor a known commit")
    candidates: list[str] = []
    proc = run_git(repo, ["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], check=False)
    target = proc.stdout.strip()
    if proc.returncode == 0 and target.startswith("refs/remotes/origin/"):
        candidates.append(target.removeprefix("refs/remotes/origin/"))
    for fallback in ("main", "master"):
        if fallback not in candidates:
            candidates.append(fallback)
    for name in candidates:
        if name in by_name:
            logger.debug("mainline auto-detected: {}", name)
            return Mainline(name, by_name[name].sha, name)
    raise GitError(f"cannot find a mainline branch (tried {', '.join(candidates)}); pass --main <branch>")


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


class Classification(StrEnum):
    MERGED = "merged"
    UNMERGED = "unmerged"
    UNKNOWN = "unknown"


class Method(StrEnum):
    ANCESTOR = "ancestor"
    PATCH_ID = "patch-id"
    SQUASH = "squash"


@dataclass(frozen=True)
class Verdict:
    classification: Classification
    method: Method | None = None
    detail: str = ""


@dataclass
class _BranchSide:
    commits: list[str] = field(default_factory=list)
    merges: list[str] = field(default_factory=list)
    boundaries: set[str] = field(default_factory=set)


def _branch_side_graph(repo: Path, tips: Sequence[str], mainline_sha: str) -> dict[str, tuple[str, ...]]:
    stdin = "".join(f"{tip}\n" for tip in tips) + f"^{mainline_sha}\n"
    out = run_git(repo, ["rev-list", "--parents", "--stdin"], stdin=stdin).stdout
    graph: dict[str, tuple[str, ...]] = {}
    for line in out.splitlines():
        sha, *parents = line.split()
        graph[sha] = tuple(parents)
    return graph


def _walk_branch_side(graph: dict[str, tuple[str, ...]], tip: str) -> _BranchSide:
    side = _BranchSide()
    seen = {tip}
    stack = [tip]
    while stack:
        commit = stack.pop()
        parents = graph[commit]
        (side.merges if len(parents) > 1 else side.commits).append(commit)
        for parent in parents:
            if parent not in graph:
                side.boundaries.add(parent)
            elif parent not in seen:
                seen.add(parent)
                stack.append(parent)
    return side


def _reachable_within(graph: dict[str, tuple[str, ...]], start: str) -> set[str]:
    seen = {start}
    stack = [start]
    while stack:
        for parent in graph[stack.pop()]:
            if parent in graph and parent not in seen:
                seen.add(parent)
                stack.append(parent)
    return seen


def _squash_heads(graph: dict[str, tuple[str, ...]], tip: str, uncovered: set[str]) -> list[str]:
    heads = [tip]
    commit: str | None = tip
    while commit is not None and commit in graph and commit not in uncovered:
        parents = graph[commit]
        commit = parents[0] if parents else None
    if commit is not None and commit in graph and commit != tip and uncovered <= _reachable_within(graph, commit):
        heads.append(commit)
    return heads


def _commit_patch_ids(repo: Path, commits: Sequence[str]) -> dict[str, str]:
    if not commits:
        return {}
    pairs = _patch_id_pipeline(
        repo,
        ["log", "--no-walk", "--no-merges", "-p", "--format=commit %H", *_DIFF_OPTS, "--stdin"],
        stdin_lines=commits,
    )
    return {commit: patch_id for patch_id, commit in pairs}


def _combined_patch_id(repo: Path, mainline_sha: str, head: str) -> str | None:
    pairs = _patch_id_pipeline(repo, ["diff", *_DIFF_OPTS, f"{mainline_sha}...{head}"])
    return pairs[0][0] if pairs else None


def _merges_with_own_changes(repo: Path, merges: Sequence[str]) -> set[str]:
    if not merges:
        return set()
    out = run_git(
        repo,
        ["log", "--no-walk", "--cc", "-p", "--format=commit %H", *_DIFF_OPTS, "--stdin"],
        stdin="".join(f"{merge}\n" for merge in merges),
    ).stdout
    dirty: set[str] = set()
    current = ""
    for line in out.splitlines():
        if line.startswith("commit "):
            current = line.removeprefix("commit ").strip()
        elif line.startswith(("diff --cc ", "diff --combined ")) and current:
            dirty.add(current)
    return dirty


class _MainlineIndex:
    def __init__(self, repo: Path, mainline_sha: str, boundaries: Sequence[str]) -> None:
        self._repo = repo
        self._by_patch_id: dict[str, list[str]] = {}
        self._reachable: dict[tuple[str, str], bool] = {}
        proc = run_git(repo, ["merge-base", "--octopus", mainline_sha, *boundaries], check=False)
        roots = _lines(proc.stdout) if proc.returncode == 0 else []
        if not roots:
            logger.debug("no common fork point; walking the whole mainline history")
        pairs = _patch_id_pipeline(
            repo,
            [
                "log",
                "--no-merges",
                "-p",
                "--format=commit %H",
                *_DIFF_OPTS,
                mainline_sha,
                *[f"^{root}" for root in roots],
            ],
        )
        for patch_id, commit in pairs:
            self._by_patch_id.setdefault(patch_id, []).append(commit)
        logger.debug("indexed {} mainline commit(s) by patch-id", len(pairs))

    def find(self, patch_id: str, source: str) -> str | None:
        for commit in self._by_patch_id.get(patch_id, ()):
            if not self._is_reachable(commit, source):
                return commit
        return None

    def _is_reachable(self, commit: str, source: str) -> bool:
        key = (commit, source)
        if key not in self._reachable:
            proc = run_git(self._repo, ["merge-base", "--is-ancestor", commit, source], check=False)
            if proc.returncode not in (0, 1):
                raise GitError(f"git merge-base --is-ancestor failed: {proc.stderr.strip()}")
            self._reachable[key] = proc.returncode == 0
        return self._reachable[key]


def _plural(count: int, noun: str) -> str:
    if count == 1:
        return f"{count} {noun}"
    return f"{count} {noun}{'es' if noun.endswith(('s', 'x', 'ch', 'sh')) else 's'}"


def _judge(
    repo: Path,
    branch: Branch,
    side: _BranchSide,
    graph: dict[str, tuple[str, ...]],
    branch_ids: dict[str, str],
    dirty_merges: set[str],
    index: _MainlineIndex,
    mainline: Mainline,
) -> Verdict:
    label = mainline.label
    with_changes = [commit for commit in side.commits if commit in branch_ids]
    if not with_changes:
        return Verdict(Classification.UNKNOWN, None, f"commits ahead of {label} change no files")
    missing = [c for c in with_changes if index.find(branch_ids[c], c) is None]
    evil = [merge for merge in side.merges if merge in dirty_merges]
    if not missing and not evil:
        return Verdict(
            Classification.MERGED,
            Method.PATCH_ID,
            f"{_plural(len(with_changes), 'commit')} found on {label} by patch-id",
        )
    if len(side.commits) > 1 or side.merges:
        for head in _squash_heads(graph, branch.sha, {*missing, *evil}):
            combined = _combined_patch_id(repo, mainline.sha, head)
            match = index.find(combined, head) if combined else None
            if match:
                return Verdict(
                    Classification.MERGED,
                    Method.SQUASH,
                    f"combined diff equals {match[:8]} on {label}",
                )
    if missing:
        detail = f"{len(missing)} of {_plural(len(with_changes), 'commit')} not on {label}"
    else:
        detail = f"a merge commit carries changes that are not on {label}"
    return Verdict(Classification.UNMERGED, None, detail)


def classify_branches(
    repo: Path,
    branches: Sequence[Branch],
    mainline: Mainline,
    *,
    shallow: bool = False,
) -> dict[str, Verdict]:
    verdicts: dict[str, Verdict] = {}
    if not branches:
        return verdicts
    label = mainline.label
    merged_refs = set(
        _lines(
            run_git(
                repo,
                ["for-each-ref", f"--merged={mainline.sha}", "--format=%(refname)", "refs/heads/"],
            ).stdout
        )
    )
    pending: list[Branch] = []
    for branch in branches:
        if branch.ref in merged_refs:
            verdicts[branch.name] = Verdict(Classification.MERGED, Method.ANCESTOR, f"tip is reachable from {label}")
        elif shallow:
            verdicts[branch.name] = Verdict(Classification.UNKNOWN, None, "shallow clone: history is incomplete")
        else:
            pending.append(branch)
    if not pending:
        return verdicts
    graph = _branch_side_graph(repo, [branch.sha for branch in pending], mainline.sha)
    sides = {branch.name: _walk_branch_side(graph, branch.sha) for branch in pending}
    comparable: list[Branch] = []
    for branch in pending:
        side = sides[branch.name]
        if not side.boundaries:
            verdicts[branch.name] = Verdict(Classification.UNKNOWN, None, f"no common history with {label}")
        elif not side.commits:
            verdicts[branch.name] = Verdict(Classification.UNKNOWN, None, f"only merge commits ahead of {label}")
        else:
            comparable.append(branch)
    if not comparable:
        return verdicts
    commits = sorted({commit for branch in comparable for commit in sides[branch.name].commits})
    merges = sorted({merge for branch in comparable for merge in sides[branch.name].merges})
    branch_ids = _commit_patch_ids(repo, commits)
    dirty_merges = _merges_with_own_changes(repo, merges)
    boundaries = sorted({b for branch in comparable for b in sides[branch.name].boundaries})
    index = _MainlineIndex(repo, mainline.sha, boundaries)
    for branch in comparable:
        verdict = _judge(repo, branch, sides[branch.name], graph, branch_ids, dirty_merges, index, mainline)
        logger.debug("{}: {} ({})", branch.name, verdict.classification.value, verdict.detail)
        verdicts[branch.name] = verdict
    return verdicts


# ---------------------------------------------------------------------------
# Reports and safety assessment
# ---------------------------------------------------------------------------


@dataclass
class BranchReport:
    branch: Branch
    verdict: Verdict
    age_days: int
    safe: bool = False
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def classification(self) -> Classification:
        return self.verdict.classification

    @property
    def method(self) -> Method | None:
        return self.verdict.method

    def to_dict(self) -> dict[str, Any]:
        merged = {
            Classification.MERGED: True,
            Classification.UNMERGED: False,
            Classification.UNKNOWN: None,
        }[self.classification]
        return {
            "branch": self.branch.name,
            "sha": self.branch.sha,
            "last_commit": self.branch.last_commit_at.isoformat(),
            "age_days": self.age_days,
            "upstream": self.branch.upstream_short or None,
            "upstream_gone": self.branch.upstream_gone,
            "unpushed_commits": self.branch.ahead,
            "classification": self.classification.value,
            "merged": merged,
            "method": self.method.value if self.method else None,
            "detail": self.verdict.detail,
            "safe": self.safe,
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
        }


def parse_keep(value: str) -> list[str]:
    return [entry.strip() for entry in value.split(",") if entry.strip()]


def matches_keep(name: str, keep: Iterable[str]) -> bool:
    lowered = name.lower()
    return any(fnmatch.fnmatchcase(lowered, entry.strip().lower()) for entry in keep if entry.strip())


def assess_safety(
    report: BranchReport,
    *,
    current: str | None,
    in_use: dict[str, str],
    keep: Iterable[str],
    stale_days: int,
    dependents: Sequence[str] = (),
    pinned: str | None = None,
) -> None:
    branch = report.branch
    reasons: list[str] = []
    warnings: list[str] = []
    if branch.name == current:
        reasons.append("current branch")
    elif branch.name in in_use:
        reasons.append(in_use[branch.name])
    if matches_keep(branch.name, keep):
        reasons.append("protected by --keep")
    if pinned:
        reasons.append(pinned)
    if report.classification is Classification.UNKNOWN:
        reasons.append(f"merge status unknown ({report.verdict.detail})")
    elif report.classification is Classification.UNMERGED:
        if not branch.upstream.startswith("refs/remotes/"):
            reasons.append("unmerged and has no remote upstream")
        elif branch.upstream_gone:
            reasons.append(f"unmerged and its upstream {branch.upstream_short} is gone")
        elif branch.ahead:
            reasons.append(f"unmerged with {_plural(branch.ahead, 'commit')} not pushed to {branch.upstream_short}")
        if report.age_days < stale_days:
            reasons.append(f"unmerged and active (last commit {report.age_days}d ago, --stale {stale_days})")
        if not reasons:
            warnings.append(
                f"not merged: once deleted, the work exists only on {branch.upstream_short} "
                f"(prune-remote checks that it is still there)"
            )
    if dependents:
        warnings.append(f"deleting it leaves {', '.join(dependents)} without an upstream")
    report.reasons = reasons
    report.warnings = warnings
    report.safe = not reasons


@dataclass
class ScanResult:
    mainline: str
    shallow: bool
    stale_days: int
    reports: list[BranchReport] = field(default_factory=list)

    @property
    def candidates(self) -> list[BranchReport]:
        return [report for report in self.reports if report.safe]

    def to_dict(self) -> dict[str, Any]:
        return {
            "mainline": self.mainline,
            "shallow": self.shallow,
            "stale_days": self.stale_days,
            "candidates": len(self.candidates),
            "branches": [report.to_dict() for report in self.reports],
        }


def scan_branches(
    repo: Path,
    *,
    mainline: str | None = None,
    stale_days: int = DEFAULT_STALE_DAYS,
    keep: Iterable[str] = DEFAULT_KEEP,
    pattern: str | None = None,
    now: datetime | None = None,
) -> ScanResult:
    if stale_days < 0:
        raise ValueError("stale_days must not be negative")
    ensure_repository(repo)
    keep = list(keep)
    branches = list_branches(repo)
    main = resolve_mainline(repo, mainline, branches)
    current = current_branch(repo)
    in_use = worktree_branches(repo)
    pinned = _pinned_branches(repo, main)
    shallow = is_shallow(repo)
    moment = now or datetime.now(UTC)
    dependents: dict[str, list[str]] = {}
    for branch in branches:
        if branch.upstream.startswith("refs/heads/"):
            dependents.setdefault(branch.upstream.removeprefix("refs/heads/"), []).append(branch.name)
    examined = [
        branch
        for branch in branches
        if branch.name != main.branch and (not pattern or fnmatch.fnmatchcase(branch.name, pattern))
    ]
    verdicts = classify_branches(repo, examined, main, shallow=shallow)
    result = ScanResult(mainline=main.label, shallow=shallow, stale_days=stale_days)
    for branch in examined:
        report = BranchReport(
            branch=branch,
            verdict=verdicts[branch.name],
            age_days=max((moment - branch.last_commit_at).days, 0),
        )
        assess_safety(
            report,
            current=current,
            in_use=in_use,
            keep=keep,
            stale_days=stale_days,
            dependents=dependents.get(branch.name, ()),
            pinned=pinned.get(branch.name),
        )
        result.reports.append(report)
    return result


# ---------------------------------------------------------------------------
# Deletion journal (undo support)
# ---------------------------------------------------------------------------


def trim_log_path(repo: Path) -> Path:
    return git_common_dir(repo) / TRIM_LOG_NAME


def _read_trim_log(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    entries: list[dict[str, Any]] = []
    unreadable: list[str] = []
    if not path.exists():
        return entries, unreadable
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            entry = None
        if isinstance(entry, dict) and isinstance(entry.get("branch"), str) and isinstance(entry.get("sha"), str):
            entries.append(entry)
        else:
            logger.warning("ignoring unreadable line in {}: {!r}", path, line)
            unreadable.append(line)
    return entries, unreadable


def _write_trim_log(path: Path, entries: Sequence[dict[str, Any]], unreadable: Sequence[str]) -> None:
    if not entries and not unreadable:
        path.unlink(missing_ok=True)
        return
    lines = [*unreadable, *(json.dumps(entry, sort_keys=True) for entry in entries)]
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


@dataclass
class DeleteOutcome:
    deleted: list[BranchReport] = field(default_factory=list)
    failed: list[tuple[BranchReport, str]] = field(default_factory=list)
    log_path: Path | None = None


def delete_branches(repo: Path, reports: Iterable[BranchReport]) -> DeleteOutcome:
    outcome = DeleteOutcome()
    targets = [report for report in reports if report.safe]
    if not targets:
        return outcome
    log_path = trim_log_path(repo)
    run_id = datetime.now(UTC).isoformat(timespec="microseconds")
    logged_failures: set[str] = set()
    for report in targets:
        branch = report.branch
        proc = run_git(repo, ["rev-parse", "--verify", "--quiet", branch.ref], check=False)
        tip = proc.stdout.strip()
        if proc.returncode != 0 or tip != branch.sha:
            outcome.failed.append((report, "branch changed since it was scanned"))
            continue
        entry = {
            "run": run_id,
            "branch": branch.name,
            "sha": branch.sha,
            "upstream": branch.upstream_short if not branch.upstream_gone else "",
            "classification": report.classification.value,
            "method": report.method.value if report.method else None,
            "deleted_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
        proc = run_git(repo, ["branch", "-D", "--", branch.name], check=False)
        if proc.returncode == 0:
            outcome.deleted.append(report)
            outcome.log_path = log_path
            logger.info("deleted {} (was {})", branch.name, branch.sha[:8])
        else:
            logged_failures.add(branch.name)
            outcome.failed.append((report, proc.stderr.strip() or "git branch -D failed"))
    if logged_failures:
        entries, unreadable = _read_trim_log(log_path)
        kept = [entry for entry in entries if not (entry.get("run") == run_id and entry["branch"] in logged_failures)]
        _write_trim_log(log_path, kept, unreadable)
    return outcome


@dataclass
class UndoOutcome:
    restored: list[tuple[str, str]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.restored or self.skipped or self.failed)


def undo_deletions(repo: Path, *, all_runs: bool = False) -> UndoOutcome:
    ensure_repository(repo)
    outcome = UndoOutcome()
    log_path = trim_log_path(repo)
    entries, unreadable = _read_trim_log(log_path)
    if not entries:
        return outcome
    last_run = entries[-1].get("run")
    existing = {branch.name: branch.sha for branch in list_branches(repo)}
    remaining: list[dict[str, Any]] = []
    for entry in entries:
        if not all_runs and entry.get("run") != last_run:
            remaining.append(entry)
            continue
        name, sha = entry["branch"], entry["sha"]
        if name in existing:
            if existing[name] == sha:
                outcome.skipped.append(name)
            else:
                outcome.failed.append((name, f"exists at {existing[name][:8]}; the deleted tip was {sha}"))
                remaining.append(entry)
            continue
        proc = run_git(repo, ["branch", "--", name, sha], check=False)
        if proc.returncode != 0:
            outcome.failed.append((name, proc.stderr.strip() or "git branch failed"))
            remaining.append(entry)
            continue
        existing[name] = sha
        outcome.restored.append((name, sha))
        logger.info("restored {} at {}", name, sha[:8])
        upstream = entry.get("upstream")
        if isinstance(upstream, str) and upstream:
            tracked = run_git(repo, ["branch", f"--set-upstream-to={upstream}", "--", name], check=False)
            if tracked.returncode != 0:
                logger.info("{}: upstream {} could not be restored", name, upstream)
    _write_trim_log(log_path, remaining, unreadable)
    return outcome


# ---------------------------------------------------------------------------
# Remote pruning
# ---------------------------------------------------------------------------


@dataclass
class PruneOutcome:
    command: str
    executed: bool
    pruned: list[str] = field(default_factory=list)
    orphaned: list[str] = field(default_factory=list)


def _tracking_refs(repo: Path, remote: str) -> set[str]:
    prefix = f"refs/remotes/{remote}/"
    out = run_git(repo, ["for-each-ref", "--format=%(refname)", prefix]).stdout
    return {ref.removeprefix(prefix) for ref in _lines(out)} - {"HEAD"}


def prune_remote(repo: Path, remote: str = "origin", *, execute: bool = False) -> PruneOutcome:
    ensure_repository(repo)
    if remote not in _lines(run_git(repo, ["remote"]).stdout):
        raise GitError(f"no remote named {remote!r}")
    outcome = PruneOutcome(command=f"git fetch --prune {remote}", executed=execute)
    before = _tracking_refs(repo, remote)
    if execute:
        run_git(repo, ["fetch", "--prune", "--", remote])
        pruned = before - _tracking_refs(repo, remote)
    else:
        out = run_git(repo, ["ls-remote", "--heads", "--", remote]).stdout
        on_remote = {line.split("\t", 1)[1].removeprefix("refs/heads/") for line in out.splitlines() if "\t" in line}
        pruned = before - on_remote
    outcome.pruned = sorted(pruned)
    stale_refs = {f"refs/remotes/{remote}/{name}" for name in pruned}
    outcome.orphaned = [b.name for b in list_branches(repo) if b.upstream in stale_refs]
    return outcome


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

_MERGED_CELL: dict[Classification, tuple[str, str]] = {
    Classification.MERGED: ("yes", "green"),
    Classification.UNMERGED: ("no", "yellow"),
    Classification.UNKNOWN: ("?", "magenta"),
}


def _say(console: Console, message: str, style: str = "") -> None:
    console.print(Text(message, style=style), soft_wrap=True)


def _notes(report: BranchReport) -> str:
    parts = list(report.reasons) if report.reasons else [report.verdict.detail]
    parts.extend(f"warning: {warning}" for warning in report.warnings)
    return "; ".join(part for part in parts if part) or "-"


def render_scan_table(result: ScanResult, console: Console) -> None:
    if not result.reports:
        _say(console, f"No branches to examine (mainline: {result.mainline}).")
        return
    table = Table(
        title=Text(f"{APP_NAME} scan - mainline: {result.mainline}"),
        title_justify="left",
        header_style="bold",
    )
    table.add_column("Branch", overflow="fold")
    table.add_column("Last commit", no_wrap=True)
    table.add_column("Merged?", no_wrap=True)
    table.add_column("Method", no_wrap=True)
    table.add_column("Safe?", no_wrap=True)
    table.add_column("Notes", overflow="fold")
    for report in result.reports:
        merged_text, merged_style = _MERGED_CELL[report.classification]
        table.add_row(
            Text(report.branch.name, style="bold" if report.safe else ""),
            Text(f"{report.branch.last_commit_at:%Y-%m-%d} ({report.age_days}d)"),
            Text(merged_text, style=merged_style),
            Text(report.method.value if report.method else "-"),
            Text("yes", style="bold green") if report.safe else Text("NO", style="bold red"),
            Text(_notes(report)),
        )
    console.print(table)
    if result.shallow:
        _say(console, "Shallow clone: only plain merges can be detected here.", "yellow")
    count = len(result.candidates)
    if count:
        _say(
            console,
            f"{count} of {_plural(len(result.reports), 'branch')} can be deleted safely "
            f"(`{APP_NAME} delete` previews, `{APP_NAME} delete --yes` deletes).",
        )
    else:
        _say(console, f"Nothing to trim ({_plural(len(result.reports), 'branch')} examined).")


def render_delete_plan(candidates: Sequence[BranchReport], kept: int, console: Console) -> None:
    _say(
        console,
        f"Dry run - nothing was deleted. Would delete {_plural(len(candidates), 'branch')}:",
    )
    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_column("Branch", overflow="fold")
    table.add_column("Tip", no_wrap=True)
    table.add_column("Why", overflow="fold")
    for report in candidates:
        table.add_row(
            Text(f"  {report.branch.name}", style="bold"),
            Text(report.branch.sha[:8], style="dim"),
            Text(_notes(report)),
        )
    console.print(table)
    _say(
        console,
        f"Re-run with --yes to delete ({_plural(kept, 'branch')} kept; `{APP_NAME} scan` explains why).",
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

app = typer.Typer(
    name=APP_NAME,
    help="Bulk-safe branch cleanup: finds squash/rebase merges, refuses unsafe deletions.",
    no_args_is_help=True,
    add_completion=False,
)

RepoOption = Annotated[
    Path,
    typer.Option(
        "--repo",
        "-C",
        help="Repository to work on (any directory inside it).",
        show_default="current directory",
    ),
]
MainOption = Annotated[
    str | None,
    typer.Option(
        "--main",
        "--base",
        help="Mainline branch or ref to compare against.",
        show_default="origin/HEAD's branch, else main, else master",
    ),
]
StaleOption = Annotated[
    int,
    typer.Option(
        "--stale",
        min=0,
        help="Unmerged branches with a commit in the last N days are never deleted.",
    ),
]
KeepOption = Annotated[
    str,
    typer.Option(
        "--keep",
        help="Comma-separated branch names or globs that are never deleted (case-insensitive).",
    ),
]
PatternOption = Annotated[
    str | None,
    typer.Option("--pattern", help="Only consider branches matching this glob, e.g. 'feat/*'."),
]
JsonOption = Annotated[bool, typer.Option("--json", help="Print machine-readable JSON instead of text.")]
YesOption = Annotated[bool, typer.Option("--yes", "-y", help="Really do it. Without this flag nothing is changed.")]
DryRunOption = Annotated[
    bool,
    typer.Option("--dry-run", "-n", help="Only show what would happen (the default; wins over --yes)."),
]


def _stderr_sink(message: str) -> None:
    sys.stderr.write(message)


def configure_logging(verbosity: int) -> None:
    level = "WARNING" if verbosity <= 0 else "INFO" if verbosity == 1 else "DEBUG"
    logger.remove()
    logger.add(
        _stderr_sink,
        level=level,
        format="<level>{level: <7}</level> {message}",
        colorize=sys.stderr.isatty(),
    )
    logger.enable(__name__)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"{APP_NAME} {__version__}")
        raise typer.Exit(EXIT_OK)


@contextmanager
def _cli_errors() -> Iterator[None]:
    try:
        yield
    except GitError as exc:
        _say(Console(stderr=True), f"error: {exc}", "bold red")
        raise typer.Exit(EXIT_ERROR) from exc


@app.callback()
def _root(
    verbose: Annotated[
        int,
        typer.Option("--verbose", "-v", count=True, help="More logging on stderr (-v info, -vv debug)."),
    ] = 0,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Show the version and exit.",
        ),
    ] = False,
) -> None:
    del version
    configure_logging(verbose)


@app.command("scan")
def cmd_scan(
    repo: RepoOption = Path(),
    mainline: MainOption = None,
    stale: StaleOption = DEFAULT_STALE_DAYS,
    keep: KeepOption = DEFAULT_KEEP_OPTION,
    pattern: PatternOption = None,
    json_output: JsonOption = False,
) -> None:
    with _cli_errors():
        result = scan_branches(repo, mainline=mainline, stale_days=stale, keep=parse_keep(keep), pattern=pattern)
    if json_output:
        typer.echo(json.dumps(result.to_dict(), indent=2))
    else:
        render_scan_table(result, Console())
    raise typer.Exit(EXIT_CANDIDATES if result.candidates else EXIT_OK)


@app.command("delete")
def cmd_delete(
    repo: RepoOption = Path(),
    mainline: MainOption = None,
    stale: StaleOption = DEFAULT_STALE_DAYS,
    keep: KeepOption = DEFAULT_KEEP_OPTION,
    pattern: PatternOption = None,
    yes: YesOption = False,
    dry_run: DryRunOption = False,
    json_output: JsonOption = False,
) -> None:
    console = Console()
    act = yes and not dry_run
    with _cli_errors():
        result = scan_branches(repo, mainline=mainline, stale_days=stale, keep=parse_keep(keep), pattern=pattern)
        candidates = result.candidates
        kept = len(result.reports) - len(candidates)
        outcome = delete_branches(repo, candidates) if act else DeleteOutcome()
    if json_output:
        payload: dict[str, Any] = {
            "dry_run": not act,
            "mainline": result.mainline,
            "kept": kept,
            "would_delete": [] if act else [report.to_dict() for report in candidates],
            "deleted": [report.to_dict() for report in outcome.deleted],
            "failed": [{"branch": report.branch.name, "error": error} for report, error in outcome.failed],
            "undo_log": str(outcome.log_path) if outcome.log_path else None,
        }
        typer.echo(json.dumps(payload, indent=2))
    elif not candidates:
        _say(console, "Nothing safe to delete.")
    elif not act:
        render_delete_plan(candidates, kept, console)
    else:
        for report in outcome.deleted:
            _say(console, f"deleted {report.branch.name} (was {report.branch.sha[:8]})", "green")
        for report, error in outcome.failed:
            _say(console, f"FAILED  {report.branch.name}: {error}", "bold red")
        _say(
            console,
            f"Deleted {_plural(len(outcome.deleted), 'branch')}. Undo with `{APP_NAME} undo`.",
        )
    if not candidates:
        raise typer.Exit(EXIT_OK)
    if not act:
        raise typer.Exit(EXIT_CANDIDATES)
    raise typer.Exit(EXIT_ERROR if outcome.failed else EXIT_OK)


@app.command("undo")
def cmd_undo(
    repo: RepoOption = Path(),
    all_runs: Annotated[
        bool, typer.Option("--all", help="Restore every logged branch, not just the last delete.")
    ] = False,
) -> None:
    console = Console()
    with _cli_errors():
        outcome = undo_deletions(repo, all_runs=all_runs)
    if outcome.empty:
        _say(console, "Nothing to undo.")
        raise typer.Exit(EXIT_OK)
    for name, sha in outcome.restored:
        _say(console, f"restored {name} at {sha[:8]}", "green")
    for name in outcome.skipped:
        _say(console, f"skipped  {name}: already exists at the logged commit", "dim")
    for name, reason in outcome.failed:
        _say(console, f"FAILED   {name}: {reason}", "bold red")
    raise typer.Exit(EXIT_ERROR if outcome.failed else EXIT_OK)


@app.command("prune-remote")
def cmd_prune_remote(
    repo: RepoOption = Path(),
    remote: Annotated[str, typer.Option("--remote", help="Remote to refresh.")] = "origin",
    yes: YesOption = False,
    dry_run: DryRunOption = False,
) -> None:
    console = Console()
    act = yes and not dry_run
    with _cli_errors():
        outcome = prune_remote(repo, remote, execute=act)
    verb = "pruned" if act else "would prune"
    if act:
        _say(console, f"Ran: {outcome.command}")
    else:
        _say(console, f"Dry run - would run: {outcome.command} (re-run with --yes)")
    for name in outcome.pruned:
        _say(console, f"{verb} {remote}/{name}", "yellow")
    if not outcome.pruned:
        _say(console, "No stale remote-tracking branches.")
    if outcome.orphaned:
        intro = "Local branches left without an upstream" if act else "Would lose their upstream"
        _say(console, f"{intro}: {', '.join(outcome.orphaned)}")


def main() -> None:
    app()


if __name__ == "__main__":
    raise SystemExit(main())
