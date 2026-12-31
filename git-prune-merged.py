#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: git-prune-merged.py lists and bulk-deletes merged git branches.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ CLI that scans local and/or remote branches of a git
  repository, identifies those fully merged into a detected or explicit base ref (optionally
  also squash/rebase-merged via git merge-tree), shows a table, and optionally deletes them
  after confirmation, printing restore commands and optionally writing an undo shell script.
- Targets Linux and Termux/Android; shebang "#!/data/data/com.termux/files/usr/bin/env python".
- Stdlib: argparse, dataclasses (asdict, dataclass), fnmatch, json, os, pathlib.Path, re,
  shlex, shutil, subprocess, sys, time, typing (TYPE_CHECKING, Literal); under TYPE_CHECKING
  import Sequence from collections.abc.
- Third-party: loguru (from loguru import logger). At import time call logger.remove() then
  logger.add(sys.stderr, level=os.environ.get("LOGURU_LEVEL", "INFO"), format= a loguru
  template string equal to "<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> |
  <level>{message}</level>" (single line, no embedded newlines). No log calls are emitted
  elsewhere; the logger setup must still run.
- Helper dependency: from dh import atomic_write (personal helper module, not part of this
  file). Contract used: atomic_write(path, text_data, encoding="utf-8") writes the string to
  path atomically (temp file in the same directory then rename/replace). If the dh package is
  unavailable, an inline helper with identical semantics is acceptable.

FUNCTIONAL REQUIREMENTS
- Behavior without --delete: print the base/scope header, the candidate table, a summary
  line, optional skipped list and squash note, then "listing only; re-run with --delete to
  remove these branches." and exit 0.
- With --delete: confirm (see prompts), delete chosen branches, print per-branch
  "deleted  {display} ({sha[:8]})" (two spaces after "deleted"), a final blank-line-prefixed
  "{n} deleted, {m} failed." line, restore commands under "restore with:" (each prefixed by
  two spaces), and exit 0 on success or 1 if any deletion failed.
- With --dry-run (implies yes at the prompt): print "would run: {git command}" per branch and
  exit 0 without touching anything.
- With --json: print {"base": ..., "candidates": [branch dicts], "skipped": [branch dict +
  "reason"], "unmerged": int, "filtered": int} as json.dumps(..., indent=2) and exit 0; no
  deletion (parser rejects --json with --delete).
- Exit codes: 0 success/nothing to do; 1 any deletion failed; 2 GitError (message printed as
  "error: {msg}" to stderr); 130 on KeyboardInterrupt/EOFError with "\naborted" on stderr.
- Confirmation prompts (only when deleting, not dry-run, not --yes): if sys.stdin is not a
  tty, raise GitError("refusing to prompt without a terminal; pass --yes"). Bulk prompt:
  "Delete {n} branch(es)? [y/N/i=pick each] " (accepts y/yes -> all, i/interactive -> per
  branch, anything else -> none). Per-branch prompt: "  delete {display} ({sha[:8]})?
  [y/n/a/q] " (y/yes -> delete this, n/no/empty -> skip, a/all -> this plus all remaining,
  q/quit -> stop). Answers are strip().lower()ed.
- Base detection (detect_base, returns (ref, short_name)): explicit --base must resolve via
  rev-parse --verify --quiet "{ref}^{commit}" else GitError("base ref not found: {ref}");
  short name = ref with "{remote}/" prefix removed. Otherwise: symbolic-ref --quiet --short
  "refs/remotes/{remote}/HEAD" if it resolves; else the first existing of ("main","master",
  "trunk") tried as "{remote}/{name}" then bare "{name}" (return that ref and the bare name);
  else the current branch via symbolic-ref --quiet --short HEAD; else GitError("cannot
  determine the base branch; pass --base").
- Scan semantics per scope (local, remote, or both): list branches via
  "git for-each-ref --format={FIELDS} {prefix}" where prefix is refs/heads (local) or
  refs/remotes/{remote} (remote); FIELDS joins %(refname), %(objectname),
  %(committerdate:unix), %(authorname), %(upstream:track), %(subject) with the unit-separator
  character chr(0x1f) (constant SEP); lines not splitting into exactly 6 fields are skipped;
  remote entry named HEAD is skipped; gone = (track == "[gone]"). A branch is protected from
  deletion when: it is the base branch (reason "base branch"), is checked out in any worktree
  (reason "checked out in a worktree", from "git worktree list --porcelain" lines starting
  with "branch "), or is the current branch (reason "current branch", overriding worktree
  reason), or matches a protected glob (reason "protected pattern"). Filter (not counted as
  skipped, tallied in Scan.filtered): include globs (positional patterns) not matched, exclude
  globs matched, --regex not matching (re.search on the branch name), last commit younger
  than --older-than DAYS (now - committed < days * 86400), or --author substring (case
  insensitive) absent from the author name. Merged test: refname appears in
  "git for-each-ref --merged={base} --format=%(refname) {prefix}". Squash test (only with
  --squash and git >= 2.38, verified by "git merge-tree --write-tree base base" succeeding):
  "git merge-tree --write-tree {base} {branch.refname}" exits 0 with non-empty stdout whose
  first whitespace token equals "git rev-parse {base}^{tree}". If --squash was requested but
  unsupported, warn "squash detection needs git 2.38+; continuing without it". Unmerged
  branches tally Scan.unmerged. Candidates sort by (committed, display).
- Table rendering: columns BRANCH, AGE, AUTHOR, STATUS, SUBJECT; per-column width caps
  (50, 8, 22, 28) applied as min(cap, max(len(header), longest cell)); the subject column
  gets room = max(12, terminal_width - sum(widths) - 2 * number_of_columns) where terminal
  width comes from shutil.get_terminal_size((100, 24)).columns. Cells are clip()ed (truncate
  to width, keeping at most size-1 chars plus "~"; never empty) and ljust()ed, joined by two
  spaces, trailing spaces stripped. Header row painted with code "1" (bold); data rows paint
  AGE and SUBJECT with "2", STATUS with "32" (green) when kind == "merged" else "33"
  (yellow). paint(text, code, enabled) wraps as ESC "[" code "m" text ESC "[0m" only when
  enabled and code non-empty. age(stamp, now): days = max(0, (now - stamp) // 86400);
  "today" < 1 day; "{days}d" < 60; "{days//30}mo" < 730; "{days//365}y" otherwise.
  status(branch): "squash-merged" or "merged", plus ", upstream gone" when branch.gone.
- Deletion (remove): local -> re-verify "git rev-parse --verify --quiet {refname}" equals the
  scanned sha, else GitError("branch moved since the scan; left untouched"); then
  "git branch -D {name}". Remote -> "git push {remote} :refs/heads/{name}".
- Commands shown for dry-run/restore (shlex.quote all user-visible names):
  delete local: "git branch -D {name}"; delete remote:
  "git push {remote} :refs/heads/{name}" (the colon ref quoted as one argument);
  restore local: "git branch {name} {sha}"; restore remote:
  "git push {remote} {sha}:refs/heads/{name}".
- Undo script (only with -u/--undo-file and real deletions): a POSIX shell script starting
  "#!/bin/sh", then "cd {shlex.quote(str(opts.repo.resolve()))}", then one restore command
  per line, trailing newline; written via atomic_write(path, script, encoding="utf-8");
  success prints "undo script written to {path}"; OSError prints warning
  "could not write undo file: {exc}" and continues.
- Startup validation in run(): repo path must be a directory ("not a directory: {path}"),
  "git rev-parse --git-dir" must succeed ("not a git repository: {path}"); if scope includes
  remote or --fetch is set, opts.remote must appear in "git remote" output ("remote not
  found: {remote}"); --fetch runs "git fetch --prune {remote}" first.
- Git subprocess wrapper (class Git): env = os.environ plus GIT_TERMINAL_PROMPT=0; every
  call is subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
  encoding="utf-8", errors="replace", check=False); missing git binary raises
  GitError("git executable not found"); run() raises GitError(stderr.strip() or
  "git {args joined by space} failed") on non-zero exit; ok() returns exit status;
  text() returns stripped stdout on success else "".

PUBLIC INTERFACE (exact)
- Type aliases: Scope = Literal["local", "remote"]; Kind = Literal["merged", "squash"].
- Constants: DEFAULT_PROTECTED: tuple[str, ...] = ("main","master","develop","dev","trunk",
  "release/*"); SEP: str = chr(0x1f); FIELDS: str = the %(refname)/%(objectname)/
  %(committerdate:unix)/%(authorname)/%(upstream:track)/%(subject) format joined by %1f
  in that order.
- class GitError(Exception): pass.
- @dataclass(slots=True) Branch: scope: Scope; name: str; display: str; refname: str;
  sha: str; committed: int; author: str; subject: str; gone: bool; kind: Kind | None = None.
- @dataclass(frozen=True, slots=True) Policy: protected: tuple[str, ...];
  include: tuple[str, ...]; exclude: tuple[str, ...]; pattern: re.Pattern[str] | None;
  older_than: int | None; author: str | None.
- @dataclass(frozen=True, slots=True) Options: repo: Path; remote: str;
  scopes: tuple[Scope, ...]; base: str | None; policy: Policy; squash: bool; fetch: bool;
  delete: bool; yes: bool; dry_run: bool; show_skipped: bool; as_json: bool;
  undo_file: Path | None; color: bool.
- @dataclass(slots=True) Scan: candidates: list[Branch]; skipped: list[tuple[Branch, str]];
  unmerged: int = 0; filtered: int = 0.
- def paint(text: str, code: str, enabled: bool) -> str.
- @dataclass(frozen=True, slots=True) Console: color: bool; methods say(text: str = "")
  -> print to stdout; warn(text: str) -> "warning: {text}" painted "33" to stderr;
  fail(text: str) -> "error: {text}" painted "31" to stderr.
- class Git: __init__(self, cwd: Path) -> None; exec(self, *args: str) ->
  subprocess.CompletedProcess[str]; run(self, *args: str) -> str; ok(self, *args: str) ->
  bool; text(self, *args: str) -> str.
- def ref_exists(git: Git, ref: str) -> bool.
- def detect_base(git: Git, remote: str, explicit: str | None) -> tuple[str, str].
- def worktree_branches(git: Git) -> set[str].
- def list_branches(git: Git, scope: Scope, remote: str) -> list[Branch].
- def merged_refs(git: Git, base: str, scope: Scope, remote: str) -> set[str].
- def matches(name: str, patterns: Sequence[str]) -> bool (fnmatch.fnmatchcase, any).
- def protect_reason(branch: Branch, locked: dict[str, str], policy: Policy) -> str | None.
- def passes(branch: Branch, policy: Policy, now: float) -> bool.
- def squash_merged(git: Git, base: str, base_tree: str, branch: Branch) -> bool.
- def scan(git: Git, opts: Options, con: Console, base: str,
  locked: dict[Scope, dict[str, str]]) -> Scan.
- def age(stamp: int, now: float) -> str; def status(branch: Branch) -> str;
  def clip(text: str, size: int) -> str.
- def render(branches: Sequence[Branch], now: float, color: bool, width: int) -> list[str].
- def command(branch: Branch, remote: str) -> str;
  def restore_command(branch: Branch, remote: str) -> str.
- def remove(git: Git, remote: str, branch: Branch) -> None.
- def pick(candidates: Sequence[Branch]) -> list[Branch];
  def choose(candidates: Sequence[Branch], assume_yes: bool) -> list[Branch].
- def execute(git: Git, opts: Options, con: Console, chosen: Sequence[Branch]) -> int.
- def run(opts: Options) -> int.
- def build_parser() -> argparse.ArgumentParser with, in order: positional "patterns"
  nargs="*" metavar="PATTERN" help "only consider branches matching these globs";
  -C/--repo type=Path default=Path() help "repository path (default: current directory)";
  -b/--base default=None help "base ref to compare against (default: remote HEAD, main or
  master)"; -s/--scope choices=["local","remote","both"] default="local" help "which
  branches to consider"; -r/--remote default="origin" help "remote name (default: origin)";
  -x/--exclude action="append" default=[] metavar="GLOB" help "skip branches matching this
  glob (repeatable)"; -e/--regex default=None help "only consider branch names matching this
  regular expression"; -o/--older-than type=int default=None metavar="DAYS" help "only
  branches whose last commit is older than DAYS"; -a/--author default=None help "only
  branches whose last commit author contains this text"; -p/--protect action="append"
  default=[] metavar="GLOB" help "extra protected branch globs (repeatable)";
  -N/--no-default-protect store_true help "do not protect {DEFAULT_PROTECTED joined by ', '}";
  -S/--squash store_true help "also detect squash/rebase-merged branches (git 2.38+)";
  -F/--fetch store_true help "run 'git fetch --prune' on the remote first"; -d/--delete
  store_true help "delete the listed branches after confirmation"; -y/--yes store_true help
  "skip the confirmation prompt"; -n/--dry-run store_true help "with --delete, print the
  commands without running them"; --show-skipped store_true help "list protected and
  checked-out branches that were kept"; -j/--json dest="as_json" store_true help
  "print machine-readable output (no deletion)"; -u/--undo-file type=Path default=None help
  "write a shell script that restores the deleted branches"; -O/--no-color store_true help
  "disable colored output".
- def build_options(parser: argparse.ArgumentParser, args: argparse.Namespace) -> Options:
  reject --json with --delete via parser.error("--json cannot be combined with --delete");
  reject negative --older-than via parser.error("--older-than must be zero or greater");
  compile --regex, on re.error parser.error(f"invalid --regex: {exc}"); scope word maps to
  ("local",) / ("remote",) / ("local","remote"); protected = extra --protect globs followed
  by DEFAULT_PROTECTED unless --no-default-protect; color = not --no-color AND
  sys.stdout.isatty() AND "NO_COLOR" not in os.environ.
- def main(argv: Sequence[str] | None = None) -> int: build parser, options, then
  reconfigure sys.stdout and sys.stderr with errors="replace" when they support it; run(opts)
  inside try; GitError -> "error: {exc}" on stderr, return 2; (KeyboardInterrupt, EOFError)
  -> "\naborted" on stderr, return 130. Entry guard: raise SystemExit(main()).

EDGE CASES & ERROR HANDLING
- Missing git binary: GitError("git executable not found") -> exit 2.
- Non-repository directory, missing remote, unresolvable base: GitError -> exit 2.
- Branch moved between scan and delete: that branch fails with
  "branch moved since the scan; left untouched", others proceed, exit 1.
- Prompting with piped stdin: refuse with GitError unless --yes (dry-run implies yes).
- Remote HEAD pseudo-branch is never listed; worktree/current/base branches never deleted.
- Unknown or malformed for-each-ref lines are silently skipped (must split into 6 SEP
  fields).
- Undo-file write failure is a warning, not an error.

NON-FUNCTIONAL
- Never deletes without explicit --delete plus confirmation (or --yes); dry-run prints
  commands only. Colors auto-disabled when not a tty or NO_COLOR is set.
- All git output decoded utf-8 with errors="replace"; stdout/stderr streams reconfigured to
  errors="replace" so odd author names never crash printing.
- Deterministic ordering: candidates by (commit date, display name); skipped in scan order.
- Deletions are one branch per git invocation; local deletes re-verify the sha to avoid
  races. The undo script is written atomically."""

from __future__ import annotations
import argparse
from dataclasses import asdict, dataclass
import fnmatch
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Literal

from dh import atomic_write
from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Sequence


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)
Scope = Literal["local", "remote"]
Kind = Literal["merged", "squash"]
DEFAULT_PROTECTED: tuple[str, ...] = ("main", "master", "develop", "dev", "trunk", "release/*")
SEP: str = "\x1f"
FIELDS: str = "%(refname)%1f%(objectname)%1f%(committerdate:unix)%1f%(authorname)%1f%(upstream:track)%1f%(subject)"


class GitError(Exception):
    pass


@dataclass(slots=True)
class Branch:
    scope: Scope
    name: str
    display: str
    refname: str
    sha: str
    committed: int
    author: str
    subject: str
    gone: bool
    kind: Kind | None = None


@dataclass(frozen=True, slots=True)
class Policy:
    protected: tuple[str, ...]
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    pattern: re.Pattern[str] | None
    older_than: int | None
    author: str | None


@dataclass(frozen=True, slots=True)
class Options:
    repo: Path
    remote: str
    scopes: tuple[Scope, ...]
    base: str | None
    policy: Policy
    squash: bool
    fetch: bool
    delete: bool
    yes: bool
    dry_run: bool
    show_skipped: bool
    as_json: bool
    undo_file: Path | None
    color: bool


@dataclass(slots=True)
class Scan:
    candidates: list[Branch]
    skipped: list[tuple[Branch, str]]
    unmerged: int = 0
    filtered: int = 0


def paint(text: str, code: str, enabled: bool) -> str:
    return f"\x1b[{code}m{text}\x1b[0m" if enabled and code else text


@dataclass(frozen=True, slots=True)
class Console:
    color: bool

    def say(self, text: str = "") -> None:
        print(text)

    def warn(self, text: str) -> None:
        print(paint(f"warning: {text}", "33", self.color), file=sys.stderr)

    def fail(self, text: str) -> None:
        print(paint(f"error: {text}", "31", self.color), file=sys.stderr)


class Git:
    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd
        self.env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}

    def exec(self, *args: str) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                ["git", *args],
                cwd=self.cwd,
                env=self.env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except FileNotFoundError as exc:
            msg = "git executable not found"
            raise GitError(msg) from exc

    def run(self, *args: str) -> str:
        proc = self.exec(*args)
        if proc.returncode != 0:
            raise GitError(proc.stderr.strip() or f"git {' '.join(args)} failed")
        return proc.stdout

    def ok(self, *args: str) -> bool:
        return self.exec(*args).returncode == 0

    def text(self, *args: str) -> str:
        proc = self.exec(*args)
        return proc.stdout.strip() if proc.returncode == 0 else ""


def ref_exists(git: Git, ref: str) -> bool:
    return git.ok("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")


def detect_base(git: Git, remote: str, explicit: str | None) -> tuple[str, str]:
    if explicit:
        if not ref_exists(git, explicit):
            msg = f"base ref not found: {explicit}"
            raise GitError(msg)
        return explicit, explicit.removeprefix(f"{remote}/")
    head = git.text("symbolic-ref", "--quiet", "--short", f"refs/remotes/{remote}/HEAD")
    if head and ref_exists(git, head):
        return head, head.removeprefix(f"{remote}/")
    for name in ("main", "master", "trunk"):
        for ref in (f"{remote}/{name}", name):
            if ref_exists(git, ref):
                return ref, name
    current = git.text("symbolic-ref", "--quiet", "--short", "HEAD")
    if current:
        return current, current
    msg = "cannot determine the base branch; pass --base"
    raise GitError(msg)


def worktree_branches(git: Git) -> set[str]:
    found: set[str] = set()
    for line in git.text("worktree", "list", "--porcelain").splitlines():
        if line.startswith("branch "):
            found.add(line.removeprefix("branch ").removeprefix("refs/heads/"))
    return found


def list_branches(git: Git, scope: Scope, remote: str) -> list[Branch]:
    prefix = "refs/heads" if scope == "local" else f"refs/remotes/{remote}"
    branches: list[Branch] = []
    for line in git.run("for-each-ref", f"--format={FIELDS}", prefix).splitlines():
        parts = line.split(SEP)
        if len(parts) != 6:
            continue
        refname, sha, stamp, author, track, subject = parts
        name = refname.removeprefix(f"{prefix}/")
        if scope == "remote" and name == "HEAD":
            continue
        display = name if scope == "local" else f"{remote}/{name}"
        branches.append(Branch(scope, name, display, refname, sha, int(stamp or 0), author, subject, track == "[gone]"))
    return branches


def merged_refs(git: Git, base: str, scope: Scope, remote: str) -> set[str]:
    prefix = "refs/heads" if scope == "local" else f"refs/remotes/{remote}"
    return set(git.run("for-each-ref", f"--merged={base}", "--format=%(refname)", prefix).split())


def matches(name: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def protect_reason(branch: Branch, locked: dict[str, str], policy: Policy) -> str | None:
    if branch.name in locked:
        return locked[branch.name]
    if matches(branch.name, policy.protected):
        return "protected pattern"
    return None


def passes(branch: Branch, policy: Policy, now: float) -> bool:
    if policy.include and not matches(branch.name, policy.include):
        return False
    if policy.exclude and matches(branch.name, policy.exclude):
        return False
    if policy.pattern is not None and not policy.pattern.search(branch.name):
        return False
    if policy.older_than is not None and now - branch.committed < policy.older_than * 86400:
        return False
    return not (policy.author and policy.author.lower() not in branch.author.lower())


def squash_merged(git: Git, base: str, base_tree: str, branch: Branch) -> bool:
    proc = git.exec("merge-tree", "--write-tree", base, branch.refname)
    if proc.returncode != 0 or not proc.stdout.strip():
        return False
    return proc.stdout.split()[0] == base_tree


def scan(git: Git, opts: Options, con: Console, base: str, locked: dict[Scope, dict[str, str]]) -> Scan:
    result = Scan([], [])
    base_tree = git.text("rev-parse", f"{base}^{{tree}}")
    use_squash = opts.squash and bool(base_tree) and git.ok("merge-tree", "--write-tree", base, base)
    if opts.squash and not use_squash:
        con.warn("squash detection needs git 2.38+; continuing without it")
    now = time.time()
    for scope in opts.scopes:
        merged = merged_refs(git, base, scope, opts.remote)
        for branch in list_branches(git, scope, opts.remote):
            reason = protect_reason(branch, locked[scope], opts.policy)
            if reason:
                result.skipped.append((branch, reason))
                continue
            if not passes(branch, opts.policy, now):
                result.filtered += 1
                continue
            if branch.refname in merged:
                branch.kind = "merged"
            elif use_squash and squash_merged(git, base, base_tree, branch):
                branch.kind = "squash"
            else:
                result.unmerged += 1
                continue
            result.candidates.append(branch)
    result.candidates.sort(key=lambda item: (item.committed, item.display))
    return result


def age(stamp: int, now: float) -> str:
    days = max(0, int((now - stamp) // 86400))
    if days < 1:
        return "today"
    if days < 60:
        return f"{days}d"
    if days < 730:
        return f"{days // 30}mo"
    return f"{days // 365}y"


def status(branch: Branch) -> str:
    label = "squash-merged" if branch.kind == "squash" else "merged"
    return label + (", upstream gone" if branch.gone else "")


def clip(text: str, size: int) -> str:
    return text if len(text) <= size else text[: max(1, size - 1)] + "~"


def render(branches: Sequence[Branch], now: float, color: bool, width: int) -> list[str]:
    headers = ("BRANCH", "AGE", "AUTHOR", "STATUS", "SUBJECT")
    caps = (50, 8, 22, 28)
    cells = [(b.display, age(b.committed, now), b.author, status(b), b.subject) for b in branches]
    widths = [min(cap, max(len(headers[i]), *(len(row[i]) for row in cells))) for i, cap in enumerate(caps)]
    room = max(12, width - sum(widths) - 2 * len(widths))

    def line(row: Sequence[str], codes: Sequence[str]) -> str:
        parts = [paint(clip(row[i], widths[i]).ljust(widths[i]), codes[i], color) for i in range(4)]
        parts.append(paint(clip(row[4], room), codes[4], color))
        return "  ".join(parts).rstrip()

    lines = [line(headers, ("1",) * 5)]
    for branch, row in zip(branches, cells):
        lines.append(line(row, ("", "2", "", "32" if branch.kind == "merged" else "33", "2")))
    return lines


def command(branch: Branch, remote: str) -> str:
    if branch.scope == "local":
        return f"git branch -D {shlex.quote(branch.name)}"
    return f"git push {shlex.quote(remote)} {shlex.quote(':refs/heads/' + branch.name)}"


def restore_command(branch: Branch, remote: str) -> str:
    if branch.scope == "local":
        return f"git branch {shlex.quote(branch.name)} {branch.sha}"
    target = shlex.quote("refs/heads/" + branch.name)
    return f"git push {shlex.quote(remote)} {branch.sha}:{target}"


def remove(git: Git, remote: str, branch: Branch) -> None:
    if branch.scope == "local":
        current = git.text("rev-parse", "--verify", "--quiet", branch.refname)
        if current != branch.sha:
            msg = "branch moved since the scan; left untouched"
            raise GitError(msg)
        git.run("branch", "-D", branch.name)
    else:
        git.run("push", remote, f":refs/heads/{branch.name}")


def pick(candidates: Sequence[Branch]) -> list[Branch]:
    chosen: list[Branch] = []
    for index, branch in enumerate(candidates):
        while True:
            answer = input(f"  delete {branch.display} ({branch.sha[:8]})? [y/n/a/q] ").strip().lower()
            if answer in {"y", "yes"}:
                chosen.append(branch)
                break
            if answer in {"n", "no", ""}:
                break
            if answer in {"a", "all"}:
                chosen.extend(candidates[index:])
                return chosen
            if answer in {"q", "quit"}:
                return chosen
    return chosen


def choose(candidates: Sequence[Branch], assume_yes: bool) -> list[Branch]:
    if assume_yes:
        return list(candidates)
    if not sys.stdin.isatty():
        msg = "refusing to prompt without a terminal; pass --yes"
        raise GitError(msg)
    answer = input(f"Delete {len(candidates)} branch(es)? [y/N/i=pick each] ").strip().lower()
    if answer in {"y", "yes"}:
        return list(candidates)
    if answer in {"i", "interactive"}:
        return pick(candidates)
    return []


def execute(git: Git, opts: Options, con: Console, chosen: Sequence[Branch]) -> int:
    done: list[Branch] = []
    failed = 0
    for branch in chosen:
        if opts.dry_run:
            con.say(f"would run: {command(branch, opts.remote)}")
            continue
        try:
            remove(git, opts.remote, branch)
        except GitError as exc:
            failed += 1
            con.fail(f"{branch.display}: {exc}")
            continue
        done.append(branch)
        con.say(f"deleted  {branch.display} ({branch.sha[:8]})")
    if opts.dry_run:
        return 0
    con.say(f"\n{len(done)} deleted, {failed} failed.")
    if done:
        restore = [restore_command(branch, opts.remote) for branch in done]
        con.say("restore with:")
        for item in restore:
            con.say(f"  {item}")
        if opts.undo_file is not None:
            script = f"#!/bin/sh\ncd {shlex.quote(str(opts.repo.resolve()))}\n" + "\n".join(restore) + "\n"
            try:
                atomic_write(opts.undo_file, script, encoding="utf-8")
                con.say(f"undo script written to {opts.undo_file}")
            except OSError as exc:
                con.warn(f"could not write undo file: {exc}")
    return 1 if failed else 0


def run(opts: Options) -> int:
    con = Console(opts.color)
    if not opts.repo.is_dir():
        msg = f"not a directory: {opts.repo}"
        raise GitError(msg)
    git = Git(opts.repo)
    if not git.ok("rev-parse", "--git-dir"):
        msg = f"not a git repository: {opts.repo}"
        raise GitError(msg)
    if ("remote" in opts.scopes or opts.fetch) and opts.remote not in git.text("remote").split():
        msg = f"remote not found: {opts.remote}"
        raise GitError(msg)
    if opts.fetch:
        git.run("fetch", "--prune", opts.remote)
    base, short = detect_base(git, opts.remote, opts.base)
    local_locked = {short: "base branch"}
    for name in worktree_branches(git):
        local_locked.setdefault(name, "checked out in a worktree")
    current = git.text("symbolic-ref", "--quiet", "--short", "HEAD")
    if current:
        local_locked[current] = "current branch"
    locked: dict[Scope, dict[str, str]] = {"local": local_locked, "remote": {short: "base branch"}}
    result = scan(git, opts, con, base, locked)
    candidates = result.candidates
    if opts.as_json:
        payload = {
            "base": base,
            "candidates": [asdict(item) for item in candidates],
            "skipped": [{**asdict(item), "reason": reason} for item, reason in result.skipped],
            "unmerged": result.unmerged,
            "filtered": result.filtered,
        }
        print(json.dumps(payload, indent=2))
        return 0
    now = time.time()
    con.say(f"base: {base}   scope: {' + '.join(opts.scopes)}\n")
    if candidates:
        width = shutil.get_terminal_size((100, 24)).columns
        for line in render(candidates, now, opts.color, width):
            con.say(line)
        con.say()
    squash_count = sum(1 for item in candidates if item.kind == "squash")
    con.say(
        f"{len(candidates)} deletable ({len(candidates) - squash_count} merged, {squash_count} squash-merged); "
        f"kept {len(result.skipped)} protected, {result.unmerged} unmerged, {result.filtered} filtered out"
    )
    if opts.show_skipped:
        for item, reason in result.skipped:
            con.say(f"  keep  {item.display}  ({reason})")
    if squash_count:
        con.say("note: squash-merged means the changes already exist in base (heuristic); double-check them.")
    if not opts.delete:
        if candidates:
            con.say("listing only; re-run with --delete to remove these branches.")
        return 0
    if not candidates:
        return 0
    chosen = choose(candidates, opts.yes or opts.dry_run)
    if not chosen:
        con.say("nothing deleted.")
        return 0
    return execute(git, opts, con, chosen)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="List and bulk-delete branches that are already merged into the base branch."
    )
    parser.add_argument("patterns", nargs="*", metavar="PATTERN", help="only consider branches matching these globs")
    parser.add_argument("-C", "--repo", type=Path, default=Path(), help="repository path (default: current directory)")
    parser.add_argument(
        "-b", "--base", default=None, help="base ref to compare against (default: remote HEAD, main or master)"
    )
    parser.add_argument(
        "-s", "--scope", choices=["local", "remote", "both"], default="local", help="which branches to consider"
    )
    parser.add_argument("-r", "--remote", default="origin", help="remote name (default: origin)")
    parser.add_argument(
        "-x",
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="skip branches matching this glob (repeatable)",
    )
    parser.add_argument(
        "-e", "--regex", default=None, help="only consider branch names matching this regular expression"
    )
    parser.add_argument(
        "-o",
        "--older-than",
        type=int,
        default=None,
        metavar="DAYS",
        help="only branches whose last commit is older than DAYS",
    )
    parser.add_argument(
        "-a", "--author", default=None, help="only branches whose last commit author contains this text"
    )
    parser.add_argument(
        "-p", "--protect", action="append", default=[], metavar="GLOB", help="extra protected branch globs (repeatable)"
    )
    parser.add_argument(
        "-N",
        "--no-default-protect",
        action="store_true",
        default=False,
        help=f"do not protect {', '.join(DEFAULT_PROTECTED)}",
    )
    parser.add_argument(
        "-S",
        "--squash",
        action="store_true",
        default=False,
        help="also detect squash/rebase-merged branches (git 2.38+)",
    )
    parser.add_argument(
        "-F", "--fetch", action="store_true", default=False, help="run 'git fetch --prune' on the remote first"
    )
    parser.add_argument(
        "-d", "--delete", action="store_true", default=False, help="delete the listed branches after confirmation"
    )
    parser.add_argument("-y", "--yes", action="store_true", default=False, help="skip the confirmation prompt")
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        default=False,
        help="with --delete, print the commands without running them",
    )
    parser.add_argument(
        "--show-skipped",
        action="store_true",
        default=False,
        help="list protected and checked-out branches that were kept",
    )
    parser.add_argument(
        "-j",
        "--json",
        dest="as_json",
        action="store_true",
        default=False,
        help="print machine-readable output (no deletion)",
    )
    parser.add_argument(
        "-u", "--undo-file", type=Path, default=None, help="write a shell script that restores the deleted branches"
    )
    parser.add_argument("-O", "--no-color", action="store_true", default=False, help="disable colored output")
    return parser


def build_options(parser: argparse.ArgumentParser, args: argparse.Namespace) -> Options:
    if args.as_json and args.delete:
        parser.error("--json cannot be combined with --delete")
    if args.older_than is not None and args.older_than < 0:
        parser.error("--older-than must be zero or greater")
    try:
        pattern = re.compile(str(args.regex)) if args.regex else None
    except re.error as exc:
        parser.error(f"invalid --regex: {exc}")
    scopes: dict[str, tuple[Scope, ...]] = {"local": ("local",), "remote": ("remote",), "both": ("local", "remote")}
    protected = tuple(args.protect) + (() if args.no_default_protect else DEFAULT_PROTECTED)
    policy = Policy(
        protected=protected,
        include=tuple(args.patterns),
        exclude=tuple(args.exclude),
        pattern=pattern,
        older_than=args.older_than,
        author=args.author,
    )
    color = not args.no_color and sys.stdout.isatty() and "NO_COLOR" not in os.environ
    return Options(
        repo=args.repo,
        remote=args.remote,
        scopes=scopes[args.scope],
        base=args.base,
        policy=policy,
        squash=args.squash,
        fetch=args.fetch,
        delete=args.delete,
        yes=args.yes,
        dry_run=args.dry_run,
        show_skipped=args.show_skipped,
        as_json=args.as_json,
        undo_file=args.undo_file,
        color=color,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    opts = build_options(parser, parser.parse_args(argv))
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(errors="replace")
    try:
        return run(opts)
    except GitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("\naborted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
