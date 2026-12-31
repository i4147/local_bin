#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: git_rewrite_history.py -- "rewrite-plan", a safety-first
git history-rewrite planner and executor: it inspects a bare mirror clone for everything a
rewrite breaks (open PRs, release tags, signed commits, leaked secrets, large blobs,
stale/shallow mirrors, contributors, forks), renders a human-readable plan with blocking
consequences that require double acknowledgement, then -- never rewriting in place --
creates a verified mirror backup, rewrites a scratch clone via git-filter-repo, runs
post-checks (fsck, commit-count bound, tag map, author diff) and prints a report; it never
pushes.

PURPOSE & SCOPE
- Single-file CLI, Python 3.11+ (shebang "#!/data/data/com.termux/files/usr/bin/env
  python"), stdlib only. All git access goes through subprocess ("git" + args) with a
  controlled environment; the rewrite itself is delegated to the external
  git-filter-repo executable.
- Safety model: working trees are refused (only bare mirrors, or --backup-only/--bare);
  rewriting happens in a scratch clone; blocking consequences (signed commits,
  release-like tags, secrets, stale or shallow mirrors) require --i-know --i-know (twice,
  on a TTY); --dry-run guarantees zero writes; the tool never pushes and only contacts a
  forge via optional read-only "git ls-remote" (--fresh) and best-effort "gh pr list".
- Exit codes: EXIT_OK = 0, EXIT_ERROR = 1, EXIT_USAGE = 2, EXIT_REFUSED = 3.
- __version__ = "2.0.0"; DEFAULT_KEEP_BACKUP = "30d"; __all__ exports every public name
  (constants, classes and the ~45 functions listed below).
- Messages use an em dash chr(0x2014) in ~20 user-visible strings (plan header, REFUSED
  line, consequence titles/remedies, error texts).

CLI SURFACE (argparse.ArgumentParser(prog="rewrite-plan", RawDescriptionHelpFormatter,
description "Safe bulk Git history rewriting: plan, analyse, then execute via
git-filter-repo.", epilog "Exit codes: 0 ok, 1 error, 2 usage error, 3 refused. See
--docs-only."))
- positional: target (nargs="?") -- bare mirror clone (dir.git) or working tree (refused
  unless --backup-only).
- -a/--analyze (print plan and consequences only); -d/--dry-run (print plan, zero
  writes); -b/--backup-only (create mirror backup and stop).
- -r/--remove PATH (append, default []) -- drop path/prefix from all history.
- -B/--bigger-than SIZE (e.g. 5M, 1.5G); -R/--rename OLD:NEW (append, default []);
  -s/--subdirectory-filter DIR (keep only DIR/); -e/--replace-text FILE
  (git-filter-repo expressions file, must exist).
- -p/--prune-empty {always, auto, never} default "never"; -E/--refs RANGE (e.g.
  "main~50..main"); -A/--acknowledge-signatures (flag; signatures still need --i-know
  twice when present).
- -i/--i-know (action="count", default 0; must be given TWICE for blocking
  consequences, only on a TTY).
- -j/--junit-xml and -P/--report (same dest junit_xml) FILE -- JUnit XML consequences.
- -f/--fresh FORGE:OWNER/REPO (github|gitlab|bitbucket or full URL) -- verify the
  mirror matches the forge via ls-remote.
- -k/--keep-backup DURATION default "30d"; -u/--prune-backups (actually delete expired
  backups); -S/--strict (exit 3 when any blocking OR warning consequence exists);
  -F/--filter-repo BIN default "git-filter-repo"; -g/--gh-remote NAME default "origin";
  --bare (force bare treatment); -D/--docs-only (print the DOCS text, exit 0);
  -v/--version ("rewrite-plan 2.0.0").
- main(argv=None) -> int: catches argparse SystemExit and returns its code. Usage errors
  (exit 2): missing target ("a TARGET repository is required (see --docs-only)"),
  ValueError from option parsing ("rewrite-plan: error: {error}"),
  --analyze/--dry-run with --backup-only (mutually exclusive), and a non-analyze run
  with an empty policy ("nothing to do" listing the rewrite options). --i-know > 0
  without a TTY raises RewriteRefused ("--i-know refuses to run without a terminal: a
  human must see the consequences first.") -> exit 3. Flow: build_plan -> print
  render_plan -> optional JUnit report ("JUnit report written to {path}") -> analyze
  path returns 0 (or 3 under --strict with a "STRICT: N blocking / M warning
  consequence(s)" note) -> --backup-only creates the backup and prints "BACKUP CREATED"
  + restore line + retention hint (pruning is opt-in) -> otherwise execute_plan and
  print report.render(); return 0 when fsck passed else 1. RewriteRefused -> stderr
  reason, 3; GitError/OSError -> "rewrite-plan: error: {error}", 1.

MODULE CONSTANTS & VALIDATORS
- _SECRET_PATH_RE (IGNORECASE): (?:^|/)(?:\.env(?:rc)?|\.npmrc|\.pypirc|\.netrc|id_rsa|
  id_dsa|id_ecdsa|id_ed25519|secrets?|credentials?|\.aws|\.ssh|private)(?:\.\w+)?(?:$|/).
- _SECRET_CONTENT_PATTERNS (name, bytes-regex) applied to the first 256 KiB:
  aws-access-key (?:AKIA|ASIA)[0-9A-Z]{16}; private-key "-----BEGIN [A-Z ]*PRIVATE
  KEY-----"; github-token \b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,});
  slack-token \bxox[abprs]-[A-Za-z0-9-]{10,}; google-api-key \bAIza[0-9A-Za-z_\-]{35};
  generic-assignment (?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|
  client[_-]?secret)\b\s*[:=]\s*['\"]?[^\s'\"#]{6,}.
- _OBJECT_KINDS = (commit, tree, blob, tag); _DURATION_UNITS = {s: 1, m: 60, h: 3600,
  d: 86400, w: 604800}; _REF_SIDE_RE = [A-Za-z0-9_@+./-]+(?:[~^]\d*)*; _REF_BAD_CHARS =
  ("@{", "\\", ":", "?", "*", "[", "]", chr(0), " ", "\t", "\n"); _SHA_RE =
  ^[0-9a-f]{40}(?:[0-9a-f]{24})?$ (SHA-1 or SHA-256); _SIZE_RE = ^(\d+(?:\.\d+)?)\s*
  ([kmgt]?)(?:i?b?)?$ IGNORECASE; _DURATION_RE = ^(\d+)([smhdw])$ IGNORECASE;
  _FORGE_PR_RE = ^refs/(?:pull/(\d+)/head|merge-requests/(\d+)/head)$; _BAR = "-" * 100.
- _check_choice(value, allowed, what) raises ValueError(f"invalid {what}: {value!r}
  (expected one of {sorted(allowed)})").
- validate_ref(ref): rejects empty refs, leading "-", three-dot ranges, any
  _REF_BAD_CHARS, more than one "..", empty range sides, "//" or trailing "/", empty/
  ./.. path components, ".lock"-suffixed components, and sides not fullmatching
  _REF_SIDE_RE; each error is ValueError(f"invalid ref: {ref!r} (reason)").
- parse_size(text) -> int bytes (1024-based k/m/g/t, fractional ok) else
  ValueError("invalid size: ... (expected e.g. 1024, 5M, 1.5G)").
- parse_duration(text) -> dt.timedelta via _DURATION_RE else ValueError("invalid
  duration: ... (expected e.g. 30d, 48h, 90m)").
- parse_i_know(text) -> non-negative int. parse_rename_spec(spec) -> (old, new) split on
  the first ":", rejecting empty parts, absolute paths and ".." components.
- is_secret_path(path) -> bool; is_secret_blob(blob, sample=256*1024) -> bool;
  classify_secret(blob, sample=256*1024) -> kind name or None.
- parse_signature_status(text): one of G/B/U/X/Y/R/E (stripped) else "N".
- _human_bytes(count): decimal units ("B" integer, then "KB"/"MB"/"GB"/"TB" with one
  decimal, 1000-based).

GIT PLUMBING LAYER
- _GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C",
  "LANG": "C"} layered over os.environ (+ optional extra) for every invocation.
- run_git(args: Sequence[str], cwd: Path | None = None, *, check: bool = True,
  input_bytes: bytes | None = None, env: Mapping[str, str] | None = None, timeout:
  float = 300.0) -> subprocess.CompletedProcess[bytes]: subprocess.run(["git", *args],
  capture_output=True, check=False); FileNotFoundError -> GitError("git executable not
  found on PATH"); TimeoutExpired -> GitError(f"git timed out after {timeout}s"); when
  check and rc != 0 -> GitError(f"git {' '.join(args)} failed ({rc}): {stderr[:2000]}")
  carrying args_run, returncode and stderr.
- _git_text(args, cwd, check=True) -> stripped stdout; _rev_parse(repo, rev) -> sha or
  None (rev-parse --verify --quiet, must match _SHA_RE).
- resolve_target(path, *, allow_worktree=False) -> Target: bare repos (rev-parse
  --is-bare-repository == "true") yield Target(kind="bare", mode="in-place",
  forge_url from config remote.forge.url, plus a SHALLOW warning when
  --is-shallow-repository is true: "SHALLOW mirror: history before the shallow boundary
  is invisible; the rewrite may silently truncate history. Re-clone with --mirror.");
  non-bare repos need allow_worktree (set for --backup-only/--bare) else RewriteRefused
  with a multi-line message refusing working trees and suggesting "git clone --mirror"
  (kind="worktree", mode="detached"); anything else -> RewriteRefused("not a git
  repository: {path}").
- @dataclass(frozen=True) Target: repo: Path; kind: str; mode: str; forge_url: str |
  None = None; warnings: tuple[str, ...] = (); @property scratch_root = sibling
  directory "{anchor}.rewrite-plan" where anchor is the repo for bare targets else
  repo/.git.
- set_forge_remote(repo, url) (git config remote.forge.url). _ls_remote(url) -> {ref:
  sha} (git ls-remote). _local_refs(repo) -> {ref: sha} (for-each-ref).
- verify_fresh_mirror(mirror, forge_url) -> (ok, problems): compares every ref except
  HEAD; problems "missing in mirror: {ref} (remote {sha12})", "not on remote: {ref}
  (mirror {sha12})", "stale ref {ref}: mirror {a12} != remote {b12}".
- collect_forge_pull_refs(repo, limit=1000): for-each-ref over refs/pull/ and
  refs/merge-requests/ filtered by _FORGE_PR_RE -> [{"number", "ref", "source":
  "local"}] capped at limit.
- discover_forge_pull_requests(repo, remote="origin", runner=None) -> (prs, status):
  runs "gh pr list --state=open --json number,author,title --limit 200" in the repo
  (runner injectable for tests); no gh on PATH -> ([], "unavailable: gh CLI not
  installed"); non-zero rc or bad JSON -> ([], "unavailable: gh exited {rc}" /
  "unavailable: gh returned invalid JSON"); else PR dicts (number, author login,
  title[:120], ref f"refs/pull/{n}/head", source "gh") and status "gh".
- fetch_pull_refs(repo, remote="origin"): git fetch {remote} +refs/pull/*:refs/pull/*.
- count_objects(repo) -> {commit, tree, blob, tag: int} (cat-file
  --batch-all-objects --batch-check=%(objecttype)). count_commits(repo, revs=None)
  (rev-list --count, default --all).
- git_dir_digest(repo) -> sha256 hex: walks the git dir (bare repo itself, else
  rev-parse --absolute-git-dir), hashing each file's relative posix path + NUL + 1 MiB
  content chunks + NUL (unreadable files contribute b"<unreadable>").
- collect_authors(repo, revs=None) -> [(name, email, count)] from "git log --format=%an
  <%ae>" counts, sorted (-count, name lower, email lower).
- blob_sizes(repo) -> {oid: size} (batch-check); blob_paths(repo, revs) -> {oid:
  set(paths)} (rev-list --objects, only known blobs); first_touch_by_path(repo, paths,
  revs) -> {path: (unix ts, sha)} using the LAST line of "git log {revs} --format=%H
  chr(31) %ct -- path" (oldest commit).
- classify_secret/scan_removed_blobs(repo, policy, revs=None) -> list[RemovedBlob]:
  candidates are blobs whose every path is policy-removed or whose size exceeds
  policy.bigger_than; secrets classified only for blobs with 0 < size <= 4 MiB (git
  cat-file blob); each RemovedBlob carries oid, size, first path (sorted min), first
  commit, sorted introducing tags (tags pointing at that commit), secret_kind,
  secret_path, oversized, path_removed; sorted by severity rank (SECRET=0,
  SECRET-PATH=1, LARGE=2, BLOB=3) then -size then path.

DATA MODEL
- GitError(RuntimeError) with args_run/returncode/stderr; RewriteRefused(Exception)
  with reason and optional plan.
- @dataclass(frozen=True) TagInfo: name, ref, object_type, commit; @property
  published: not under refs/tags/dev/, tmp/ or test/. collect_tags parses
  for-each-ref "%(refname) %(objecttype) %(objectname) %(*objectname)" (peeled
  object wins as commit).
- @dataclass(frozen=True) RemovedBlob: oid, size, path, first_commit, introducing_tags,
  secret_kind, secret_path, oversized, path_removed; @property severity: "SECRET"
  (classified secret), "SECRET-PATH", "LARGE" (oversized) or "BLOB".
- @dataclass(frozen=True) Policy: remove: tuple = (); bigger_than: int | None = None;
  rename: tuple[tuple[str, str], ...] = (); subdirectory_filter: str | None = None;
  replace_text: Path | None = None; prune_empty: str = "never"; refs: str | None =
  None; acknowledge_signatures: bool = False. __post_init__ validates prune-empty
  choices and that remove/rename paths are relative without "..". @property is_empty
  (nothing requested). removes_path(path): with subdirectory_filter everything
  outside DIR/ is removed; plus each --remove prefix (path == target or startswith
  target + "/"). filter_repo_args(*, target_dir) -> ["filter-repo", optional
  --refs=..., --path each + --invert-paths, --subdirectory-filter=..., --path-rename=
  old:new each, --strip-blobs-bigger-than=N, --replace-text=FILE, --prune-empty=MODE,
  "--force", "--prune-degenerate=never"]. describe(): human summary or "analyze only
  (no rewrite requested)".
- @dataclass(frozen=True) Consequence: code, severity in (blocking, warning, info),
  title, details = (), remedy = ""; render() -> ["  [BLOCKING|WARNING|info] {title}",
  "      - {detail}"..., "      -> {remedy}"].
- @dataclass(frozen=True) Plan: target, policy, commits_before, objects_before,
  tags, rewritten_commits (frozenset), authors, removed, signed_count, consequences,
  head_sha = None, fresh_url = None, stamp (UTC "%Y%m%dT%H%M%SZ") and created_at
  ("%Y-%m-%dT%H:%M:%SZ") default factories. Properties: blocking / warnings subsets;
  backup_path = scratch_root/"backup-{stamp}"; scratch_path =
  scratch_root/"scratch-{stamp}"; planned_args = policy.filter_repo_args(...);
  consequence(code); has(code) (blocking or warning).
- @dataclass(frozen=True) ExecutionReport: plan, backup, scratch, command,
  commits_before/after, objects_before/after, fsck_ok, fsck_output, tag_map,
  authors_after, warnings = (), pruned_backups = (); @property authors_lost (emails
  gone); render() -> the multi-section report.

CONSEQUENCE ANALYSIS (build_consequences(target, policy, *, commits_before,
rewritten_commits, tags, authors, removed, signed_count, fresh_result=None, pull_refs=(),
gh_prs=(), gh_status=...) -> tuple of 11 Consequences in fixed order)
- rot-secret: nothing removed -> info; no secret-ish blobs -> info; else BLOCKING "N
  removed blob(s) look like credentials chr(0x2014) ROTATE THEM, a rewrite does not
  un-leak" with per-kind counts; remedy: rotate at the provider.
- signed-commits: any signed commit -> BLOCKING "N of M commit(s) are signed
  chr(0x2014) signatures will become INVALID (git-filter-repo rebuilds commits;
  signatures cannot survive)"; else info.
- tags: tags whose commit is in the rewritten set; BLOCKING when any is published
  (release-like), else warning; details "name (annotated|lightweight) -> {sha12}",
  first 25.
- pull-requests: local PR refs or gh PRs -> WARNING "N open PR/MR head ref(s) will
  need rebasing onto the rewritten history" (first 20 rows "PR #n @author
  chr(0x2014) title");
  gh unavailable and no refs -> info carrying the status; none -> info.
- storage: WARNING about force-push invalidating CI caches and immutable release
  archives. contributors: WARNING "N author identit(y/ies) / M email(s) must be
  notified before the push" (first 15 rows). forks: info (not derivable locally).
  shas: info "all N commit hash(es) will change, including untouched commits". links:
  info about permalinks 404ing. freshness: no check -> info "freshness NOT verified";
  ok -> info "mirror refs match the forge"; stale -> BLOCKING "mirror is STALE
  relative to {url}" with the problem list. shallow: BLOCKING when the target carries
  a SHALLOW warning, else info.
- Signed-commit detection (_signed_count): feeds rev-list SHAs to "git cat-file
  --batch" and counts commits whose header block contains a gpgsig line.

PLANNING & EXECUTION
- forge_url_from_spec(spec, host_override=None): URLs ("://" or git@) pass through;
  "github:OWNER/REPO" / "gitlab:" / "bitbucket:" map to https://github.com/
  gitlab.com / bitbucket.org + path (+ ".git" unless present); else ValueError.
- build_plan(target_path, policy, *, allow_worktree=False, fresh_check=False,
  fresh_url=None, gh_runner=None, gh_remote="origin", verify_fresh=None) -> Plan:
  resolves the target; revs = [policy.refs] or ["--all"]; gathers commits_before,
  object counts, tags, authors, rewritten commit set, signed count, removed blobs,
  local PR refs (bare only) with gh fallback; freshness check via verify_fresh_mirror
  (or injected verifier) when --fresh given and a URL is known (else ValueError);
  stale problems are appended to target warnings; builds consequences and returns the
  Plan (head_sha = rev-parse HEAD).
- render_plan(plan, command="rewrite-plan") -> str: sections separated by _BAR:
  "PLAN  rewrite {repo} chr(0x2014) {N} commit(s)"; policy description; "objects before:" counts;
  removed-content block (up to 12 blobs as "{severity:<11} {path}  ({size})" with
  optional tags, then "... and N more blob(s)"); "tags: N   authors: M   HEAD:
  {sha12}"; "CONSEQUENCES" (rendered, or "  (none)"); "SAFE PROCEDURE (generated,
  reviewed, then executed by YOU or by execute_plan)" numbered steps: mirror-clone
  backup, cp to scratch, "(cd scratch && git filter-repo {args})", a "ROTATE NOW:
  revoke and re-issue every credential..." step when secret-ish blobs are removed,
  fsck --full --no-dangling, commit-count expectation, tag re-creation, announce,
  "push --mirror --force-with-lease <forge-url>", CI-cache/PR cleanup; "ROLLBACK"
  (backup location + mv/push restore commands); final "REFUSED: N blocking
  consequence(s) chr(0x2014) acknowledge with --i-know --i-know (twice) to proceed" when
  blocking. Paths are printed relative to cwd when possible (_rel) and shell-quoted
  (_shell_quote: safe char class [A-Za-z0-9_@%+=:,./->~^]+ unquoted, else POSIX
  single-quote escaping).
- write_junit_report(plan, path) -> Path: JUnit XML testsuite "git-rewrite-history"
  (tests = consequence count, failures = blocking, skipped = warnings, timestamp =
  created_at); one testcase per consequence (classname "consequences.{code}", name =
  title; failure/skipped child with message and details+remedy text) plus a
  "plan.removed" testcase when blobs are removed; ET.indent two spaces; utf-8 with XML
  declaration; parent dirs created.
- check_authorization(plan, *, acknowledged, interactive): no blocking -> pass;
  otherwise refuse unless acknowledged >= 2 AND interactive, with distinct messages
  for zero acknowledgements, non-interactive sessions, and a single --i-know.
- create_mirror_backup(plan) -> Path: scratch_root created; refuses to overwrite an
  existing backup (GitError); "git clone --mirror" (timeout 1800 s); verifies the
  backup's refs equal the source's, else removes it and raises GitError("backup
  verification failed chr(0x2014) refs differ between source and backup: ...").
- prune_old_backups(scratch_root, keep, now=None) -> [Path]: removes
  "backup-YYYYMMDDTHHMMSSZ" directories older than keep.
- execute_plan(plan, *, acknowledged=0, interactive=None, filter_repo="git-filter-
  repo", keep_backup=None, prune_backups=False, timeout=1800.0) -> ExecutionReport:
  interactive defaults to stdin.isatty(); authorization check; resolves the
  git-filter-repo executable (shutil.which or explicit path, else GitError carrying
  FILTER_REPO_INSTALL_HINT which explains pip/brew/apt install and that rewriting is
  never re-implemented here); mirror backup; scratch must not exist; mirror-clone to
  scratch; runs [executable, *planned args minus "filter-repo"] in the scratch (OSError
  and TimeoutExpired become GitError mentioning the preserved backup; non-zero rc ->
  GitError "git-filter-repo failed ({rc}); the source mirror is untouched, backup at
  {backup}" plus stderr[:4000]); post-checks: "git fsck --full --no-dangling" (failure
  -> GitError "post-rewrite ... do not use this scratch clone ..."), commit count must
  not exceed commits_before (warning "commit count grew chr(0x2014) this should be
  impossible; do NOT push this scratch clone"), signed-commit drop warning; builds the
  ExecutionReport (commits/objects after, tag map via _tag_map, authors after);
  optionally prunes expired backups. fsck failure aborts before the report is used.
- _tag_map(plan): when the scratch does not exist yet, every tag maps to None;
  otherwise old->new SHAs are matched by (committer timestamp %ct, subject %s) of the
  tag's commit in the source vs all scratch commits.
- ExecutionReport.render(): "EXECUTED  rewrite in {scratch}", "COMMAND   git
  filter-repo {args}", BEFORE/AFTER commit+object counts, "POST-CHECKS" ([ok/FAIL]
  fsck, [ok/FAIL] commit count within pre-rewrite count, [ok/warn] tags resolved X/Y
  with unresolved names, [ok/warn] authors preserved N e-mail(s), M lost), warnings,
  "TAG MAP (old -> new; re-create these on the forge)" rows "{name:<28} {old12} ->
  {new12 or (gone)}", pruned backups, BACKUP restore line, and NEXT: "this tool never
  pushes. After review: announce to the authors, then `git -C {scratch} push --mirror
  --force-with-lease <forge-url>`" (plus a ROTATE reminder when secrets were removed).
- DOCS: a module-level multi-line string (printed by --docs-only) summarizing the
  commands, the five-point safety model and the exit codes.
- __main__ guard: raise SystemExit(main()).

EDGE CASES & ERROR HANDLING
- Refs from --refs/--fresh are strictly validated (no injection into git commands;
  every git call uses argument lists, never shell strings).
- Working trees, missing repos, existing backup/scratch paths, git-filter-repo
  absence, fsck failures and timeout all raise typed errors mapped to exit codes 3 or
  1; the source mirror is never modified by a failed execution.
- parse errors of size/duration/ref/rename/replace-text options exit 2 before any git
  command runs; --replace-text must reference an existing file.
- Shallow mirrors and stale mirrors are detected and BLOCKING; freshness problems are
  capped in display (first 20) but complete in the JUnit report.
- gh CLI is optional and its failure degrades to an informational consequence, never
  an error.

NON-FUNCTIONAL
- Deterministic, read-only analysis: all inspection commands use check=False where a
  non-zero exit is informative; byte-oriented parsing assumes LC_ALL=C output.
- All long-running git operations carry timeouts (default 300 s, clone/rewrite 1800 s)
  and GIT_TERMINAL_PROMPT=0 so nothing hangs on credentials.
- Backups are verified ref-by-ref before the rewrite proceeds; retention/pruning is
  opt-in and time-bounded.
- Performance: batch object enumeration (cat-file --batch-all-objects), single
  rev-list walks, 1 MiB hashing chunks; git_dir_digest is O(repository size)."""

from __future__ import annotations
import argparse
from dataclasses import dataclass, field
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence


__all__: list[str] = [
    "EXIT_ERROR",
    "EXIT_OK",
    "EXIT_REFUSED",
    "EXIT_USAGE",
    "Consequence",
    "ExecutionReport",
    "GitError",
    "Plan",
    "Policy",
    "RemovedBlob",
    "RewriteRefused",
    "TagInfo",
    "Target",
    "blob_paths",
    "blob_sizes",
    "build_consequences",
    "build_plan",
    "check_authorization",
    "classify_secret",
    "collect_authors",
    "collect_forge_pull_refs",
    "collect_tags",
    "count_commits",
    "count_objects",
    "create_mirror_backup",
    "discover_forge_pull_requests",
    "execute_plan",
    "fetch_pull_refs",
    "first_touch_by_path",
    "forge_url_from_spec",
    "git_dir_digest",
    "is_secret_blob",
    "is_secret_path",
    "main",
    "parse_duration",
    "parse_i_know",
    "parse_rename_spec",
    "parse_signature_status",
    "parse_size",
    "prune_old_backups",
    "render_plan",
    "resolve_target",
    "run_git",
    "scan_removed_blobs",
    "set_forge_remote",
    "validate_ref",
    "verify_fresh_mirror",
    "write_junit_report",
]

__version__: str = "2.0.0"

EXIT_OK: int = 0
EXIT_ERROR: int = 1
EXIT_USAGE: int = 2
EXIT_REFUSED: int = 3

DEFAULT_KEEP_BACKUP: str = "30d"

_SECRET_PATH_RE: re.Pattern[str] = re.compile(
    r"(?:^|/)(?:\.env(?:rc)?|\.npmrc|\.pypirc|\.netrc|id_rsa|id_dsa|id_ecdsa|"
    r"id_ed25519|secrets?|credentials?|\.aws|\.ssh|private)(?:\.\w+)?(?:$|/)",
    re.IGNORECASE,
)

_SECRET_CONTENT_PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    ("aws-access-key", re.compile(rb"(?:AKIA|ASIA)[0-9A-Z]{16}")),
    ("private-key", re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("github-token", re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("slack-token", re.compile(rb"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("google-api-key", re.compile(rb"\bAIza[0-9A-Za-z_\-]{35}")),
    (
        "generic-assignment",
        re.compile(
            rb"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|"
            rb"client[_-]?secret)\b\s*[:=]\s*['\"]?[^\s'\"#]{6,}"
        ),
    ),
)

_OBJECT_KINDS: tuple[str, ...] = ("commit", "tree", "blob", "tag")

_DURATION_UNITS: dict[str, int] = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}

_REF_SIDE_RE: re.Pattern[str] = re.compile(r"[A-Za-z0-9_@+./-]+(?:[~^]\d*)*")
_REF_BAD_CHARS: tuple[str, ...] = ("@{", "\\", ":", "?", "*", "[", "]", "\x00", " ", "\t", "\n")
_SHA_RE: re.Pattern[str] = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")


class GitError(RuntimeError):
    def __init__(
        self, message: str, args: Sequence[str] | None = None, returncode: int | None = None, stderr: str = ""
    ) -> None:
        super().__init__(message)
        self.args_run: tuple[str, ...] = tuple(args or ())
        self.returncode: int | None = returncode
        self.stderr: str = stderr


class RewriteRefused(Exception):
    def __init__(self, reason: str, plan: Plan | None = None) -> None:
        super().__init__(reason)
        self.reason: str = reason
        self.plan: Plan | None = plan


def _check_choice(value: str, allowed: Iterable[str], what: str) -> str:
    if value not in tuple(allowed):
        msg = f"invalid {what}: {value!r} (expected one of {sorted(allowed)})"
        raise ValueError(msg)
    return value


def validate_ref(ref: str) -> str:
    if not ref:
        msg = "invalid ref: '' (empty)"
        raise ValueError(msg)
    if ref.startswith("-"):
        msg = f"invalid ref: {ref!r} (may not start with '-')"
        raise ValueError(msg)
    if ".." in ref.replace("...", "..") and "..." in ref:
        msg = f"invalid ref: {ref!r} (three-dot ranges not supported)"
        raise ValueError(msg)
    for bad in _REF_BAD_CHARS:
        if bad in ref:
            msg = f"invalid ref: {ref!r} (may not contain {bad!r})"
            raise ValueError(msg)
    parts = ref.split("..")
    if len(parts) == 1:
        if not parts[0]:
            msg = "invalid ref: '' (empty)"
            raise ValueError(msg)
    elif len(parts) == 2:
        if not parts[0] and not parts[1]:
            msg = f"invalid ref: {ref!r} (empty range)"
            raise ValueError(msg)
    else:
        msg = f"invalid ref: {ref!r} (malformed range)"
        raise ValueError(msg)
    for side in parts:
        if not side:
            continue
        if "//" in side or side.endswith("/"):
            msg = f"invalid ref: {ref!r} (empty path component)"
            raise ValueError(msg)
        for component in side.split("/"):
            if component in ("", ".", ".."):
                msg = f"invalid ref: {ref!r} (path traversal)"
                raise ValueError(msg)
            if component.endswith(".lock"):
                msg = f"invalid ref: {ref!r} ('.lock' suffix)"
                raise ValueError(msg)
        if not _REF_SIDE_RE.fullmatch(side):
            msg = f"invalid ref: {ref!r} (unexpected characters)"
            raise ValueError(msg)
    return ref


_SIZE_RE: re.Pattern[str] = re.compile(r"^(\d+(?:\.\d+)?)\s*([kmgt]?)(?:i?b?)?$", re.IGNORECASE)


def parse_size(text: str) -> int:
    match = _SIZE_RE.match(text.strip().replace(" ", ""))
    if not match:
        msg = f"invalid size: {text!r} (expected e.g. 1024, 5M, 1.5G)"
        raise ValueError(msg)
    number: float = float(match.group(1))
    exponent = {"": 0, "k": 1, "m": 2, "g": 3, "t": 4}[match.group(2).lower()]
    return int(number * (1024**exponent))


_DURATION_RE: re.Pattern[str] = re.compile(r"^(\d+)([smhdw])$", re.IGNORECASE)


def parse_duration(text: str) -> dt.timedelta:
    match = _DURATION_RE.match(text.strip())
    if not match:
        msg = f"invalid duration: {text!r} (expected e.g. 30d, 48h, 90m)"
        raise ValueError(msg)
    return dt.timedelta(seconds=int(match.group(1)) * _DURATION_UNITS[match.group(2).lower()])


def parse_i_know(text: str) -> int:
    try:
        count = int(text)
    except (TypeError, ValueError) as exc:
        msg = f"invalid --i-know count: {text!r}"
        raise ValueError(msg) from exc
    if count < 0:
        msg = "--i-know count may not be negative"
        raise ValueError(msg)
    return count


def parse_rename_spec(spec: str) -> tuple[str, str]:
    if ":" not in spec:
        msg = f"invalid rename spec {spec!r} (need OLD:NEW)"
        raise ValueError(msg)
    old, new = spec.split(":", 1)
    if not old and not new:
        msg = f"invalid rename spec {spec!r} (need OLD:NEW)"
        raise ValueError(msg)
    for part in (old, new):
        if part.startswith("/") or ".." in part.split("/"):
            msg = f"invalid rename spec {spec!r} (absolute or '..' path)"
            raise ValueError(msg)
    return old, new


def is_secret_path(path: str) -> bool:
    return bool(_SECRET_PATH_RE.search(path))


def is_secret_blob(blob: bytes, *, sample: int = 256 * 1024) -> bool:
    head = blob[:sample]
    return any(pattern.search(head) for _, pattern in _SECRET_CONTENT_PATTERNS)


def classify_secret(blob: bytes, *, sample: int = 256 * 1024) -> str | None:
    head = blob[:sample]
    for kind, pattern in _SECRET_CONTENT_PATTERNS:
        if pattern.search(head):
            return kind
    return None


def parse_signature_status(text: str) -> str:
    value = text.strip()
    if value in ("G", "B", "U", "X", "Y", "R", "E"):
        return value
    return "N"


def _human_bytes(count: int) -> str:
    size = float(count)
    for suffix in ("B", "KB", "MB", "GB", "TB"):
        if size < 1000.0 or suffix == "TB":
            return f"{size:.0f} {suffix}" if suffix == "B" else f"{size:.1f} {suffix}"
        size /= 1000.0
    return f"{count} B"


_GIT_ENV: dict[str, str] = {"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C", "LANG": "C"}


def _git_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.update(_GIT_ENV)
    if extra:
        env.update(extra)
    return env


def run_git(
    args: Sequence[str],
    cwd: Path | None = None,
    *,
    check: bool = True,
    input_bytes: bytes | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = 300.0,
) -> subprocess.CompletedProcess[bytes]:
    argv = ["git", *args]
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd) if cwd is not None else None,
            input=input_bytes,
            capture_output=True,
            env=_git_env(env),
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        msg = "git executable not found on PATH"
        raise GitError(msg) from exc
    except subprocess.TimeoutExpired as exc:
        msg = f"git timed out after {timeout}s"
        raise GitError(msg, args=argv) from exc
    if check and proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace").strip()
        msg = f"git {' '.join(args)} failed ({proc.returncode}): {stderr[:2000]}"
        raise GitError(msg, args=argv, returncode=proc.returncode, stderr=stderr)
    return proc


def _git_text(args: Sequence[str], cwd: Path, *, check: bool = True) -> str:
    return run_git(args, cwd, check=check).stdout.decode("utf-8", "replace").strip()


def _rev_parse(repo: Path, rev: str) -> str | None:
    proc = run_git(["rev-parse", "--verify", "--quiet", rev], repo, check=False)
    value = proc.stdout.decode("ascii", "replace").strip()
    return value if proc.returncode == 0 and _SHA_RE.match(value) else None


@dataclass(frozen=True)
class Target:
    repo: Path
    kind: str
    mode: str
    forge_url: str | None = None
    warnings: tuple[str, ...] = ()

    @property
    def scratch_root(self) -> Path:
        anchor = self.repo if self.kind == "bare" else (self.repo / ".git")
        return anchor.parent / (anchor.name + ".rewrite-plan")


def _is_git_repo(path: Path) -> bool:
    if not path.exists():
        return False
    proc = run_git(["rev-parse", "--git-dir"], path, check=False)
    return proc.returncode == 0


def _is_bare_repo(path: Path) -> bool:
    if not path.is_dir():
        return False
    proc = run_git(["rev-parse", "--is-bare-repository"], path, check=False)
    return proc.returncode == 0 and proc.stdout.decode("ascii", "replace").strip() == "true"


def resolve_target(path: Path, *, allow_worktree: bool = False) -> Target:
    if _is_bare_repo(path):
        warnings: list[str] = []
        shallow = _git_text(["rev-parse", "--is-shallow-repository"], path, check=False)
        if shallow == "true":
            warnings.append(
                "SHALLOW mirror: history before the shallow boundary is invisible; "
                "the rewrite may silently truncate history. Re-clone with --mirror."
            )
        remote = run_git(["config", "--get", "remote.forge.url"], path, check=False)
        forge_url = remote.stdout.decode("utf-8", "replace").strip() or None
        return Target(repo=path, kind="bare", mode="in-place", forge_url=forge_url, warnings=tuple(warnings))
    if _is_git_repo(path):
        if not allow_worktree:
            msg = (
                f"refusing to rewrite a working tree: {path}\n"
                "  History rewriting is only safe inside a fresh bare mirror clone.\n"
                "  Do this instead:\n"
                f"    git clone --mirror <forge-url> {path.name}.git\n"
                f"    rewrite-plan {path.name}.git --analyze <options>\n"
                f"  (--backup-only {path.name}.git creates a backup but never rewrites; "
                "--bare overrides detection.)"
            )
            raise RewriteRefused(msg)
        remote = run_git(["config", "--get", "remote.forge.url"], path, check=False)
        forge_url = remote.stdout.decode("utf-8", "replace").strip() or None
        return Target(repo=path, kind="worktree", mode="detached", forge_url=forge_url)
    msg = f"not a git repository: {path}"
    raise RewriteRefused(msg)


def set_forge_remote(repo: Path, url: str) -> None:
    run_git(["config", "remote.forge.url", url], repo)


def _ls_remote(url: str) -> dict[str, str]:
    proc = run_git(["ls-remote", url], check=False)
    refs: dict[str, str] = {}
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        if "\t" in line:
            sha, name = line.split("\t", 1)
            refs[name.strip()] = sha.strip()
    return refs


def _local_refs(repo: Path) -> dict[str, str]:
    out = _git_text(["for-each-ref", "--format=%(objectname) %(refname)"], repo)
    refs: dict[str, str] = {}
    for line in out.splitlines():
        sha, _, name = line.partition(" ")
        if name:
            refs[name.strip()] = sha.strip()
    return refs


def verify_fresh_mirror(mirror: Path, forge_url: str) -> tuple[bool, list[str]]:
    remote = _ls_remote(forge_url)
    local = _local_refs(mirror)
    problems: list[str] = []
    for name in sorted(set(remote) | set(local)):
        if name == "HEAD":
            continue
        if name not in local:
            problems.append(f"missing in mirror: {name} (remote {remote[name][:12]})")
        elif name not in remote:
            problems.append(f"not on remote: {name} (mirror {local[name][:12]})")
        elif local[name] != remote[name]:
            problems.append(f"stale ref {name}: mirror {local[name][:12]} != remote {remote[name][:12]}")
    return (not problems, problems)


_FORGE_PR_RE: re.Pattern[str] = re.compile(r"^refs/(?:pull/(\d+)/head|merge-requests/(\d+)/head)$")


def collect_forge_pull_refs(repo: Path, *, limit: int | None = 1000) -> list[dict[str, str]]:
    names = _git_text(
        ["for-each-ref", "--format=%(refname)", "refs/pull/", "refs/merge-requests/"], repo, check=False
    ).splitlines()
    found: list[dict[str, str]] = []
    for name in names:
        match = _FORGE_PR_RE.match(name.strip())
        if match:
            found.append({"number": match.group(1) or match.group(2) or "?", "ref": name.strip(), "source": "local"})
    if limit is not None:
        return found[:limit]
    return found


def discover_forge_pull_requests(
    repo: Path, *, remote: str = "origin", runner: Callable[[Path], subprocess.CompletedProcess[bytes]] | None = None
) -> tuple[list[dict[str, str]], str]:
    if runner is None:
        if shutil.which("gh") is None:
            return [], "unavailable: gh CLI not installed"
        proc = subprocess.run(
            ["gh", "pr", "list", "--state=open", "--json", "number,author,title", "--limit", "200"],
            cwd=str(repo),
            capture_output=True,
            env=_git_env(),
            check=False,
        )
    else:
        proc = runner(repo)
    if proc.returncode != 0:
        return [], f"unavailable: gh exited {proc.returncode}"
    try:
        payload = json.loads(proc.stdout.decode("utf-8", "replace") or "[]")
    except ValueError:
        return [], "unavailable: gh returned invalid JSON"
    prs: list[dict[str, str]] = []
    for item in payload:
        author = item.get("author") or {}
        prs.append({
            "number": str(item.get("number", "?")),
            "author": str(author.get("login", "?")) if isinstance(author, dict) else str(author),
            "title": str(item.get("title", ""))[:120],
            "ref": f"refs/pull/{item.get('number', '?')}/head",
            "source": "gh",
        })
    return prs, "gh"


def fetch_pull_refs(repo: Path, remote: str = "origin") -> None:
    run_git(["fetch", remote, "+refs/pull/*:refs/pull/*"], repo, check=False)


def count_objects(repo: Path) -> dict[str, int]:
    proc = run_git(["cat-file", "--batch-all-objects", "--batch-check=%(objecttype)"], repo, check=False)
    counts = dict.fromkeys(_OBJECT_KINDS, 0)
    for line in proc.stdout.decode("ascii", "replace").splitlines():
        kind = line.strip()
        if kind in counts:
            counts[kind] += 1
    return counts


def count_commits(repo: Path, revs: Sequence[str] | None = None) -> int:
    args = ["rev-list", "--count"]
    args.extend(revs or ["--all"])
    out = _git_text(args, repo)
    return int(out or "0")


def git_dir_digest(repo: Path) -> str:
    if _is_bare_repo(repo):
        git_dir = repo
    else:
        git_dir = Path(_git_text(["rev-parse", "--absolute-git-dir"], repo))
    digest = hashlib.sha256()
    for root, _dirs, files in os.walk(git_dir):
        for name in sorted(files):
            full = Path(root) / name
            rel = full.relative_to(git_dir).as_posix()
            digest.update(rel.encode("utf-8", "replace") + b"\0")
            try:
                with open(full, "rb") as handle:
                    for chunk in iter(lambda: handle.read(1 << 20), b""):
                        digest.update(chunk)
            except OSError:
                digest.update(b"<unreadable>")
            digest.update(b"\0")
    return digest.hexdigest()


def collect_authors(repo: Path, revs: Sequence[str] | None = None) -> list[tuple[str, str, int]]:
    args = ["log", r"--format=%an <%ae>"]
    args.extend(revs or ["--all"])
    out = _git_text(args, repo, check=False)
    counts: dict[str, int] = {}
    for line in out.splitlines():
        who = line.strip()
        if who:
            counts[who] = counts.get(who, 0) + 1
    rows: list[tuple[str, str, int]] = []
    for who, count in counts.items():
        name, _, email = who.partition(" <")
        rows.append((name.strip(), email.rstrip(">").strip(), count))
    rows.sort(key=lambda row: (-row[2], row[0].lower(), row[1].lower()))
    return rows


@dataclass(frozen=True)
class TagInfo:
    name: str
    ref: str
    object_type: str
    commit: str

    @property
    def published(self) -> bool:
        try:
            return not self.ref.startswith(("refs/tags/dev/", "refs/tags/tmp/", "refs/tags/test/"))
        except AttributeError:
            return True


def collect_tags(repo: Path) -> list[TagInfo]:
    out = _git_text(
        ["for-each-ref", "--format=%(refname) %(objecttype) %(objectname) %(*objectname)", "refs/tags/"],
        repo,
        check=False,
    )
    tags: list[TagInfo] = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        ref, obj_type, obj_sha = parts[0], parts[1], parts[2]
        commit = parts[3] if len(parts) > 3 and parts[3] else obj_sha
        tags.append(TagInfo(ref.removeprefix("refs/tags/"), ref, obj_type, commit))
    return tags


@dataclass(frozen=True)
class RemovedBlob:
    oid: str
    size: int
    path: str
    first_commit: str | None
    introducing_tags: tuple[str, ...]
    secret_kind: str | None
    secret_path: bool
    oversized: bool
    path_removed: bool

    @property
    def severity(self) -> str:
        if self.secret_kind and self.secret_kind != "large-blob":
            return "SECRET"
        if self.secret_path:
            return "SECRET-PATH"
        if self.oversized:
            return "LARGE"
        return "BLOB"


def blob_sizes(repo: Path) -> dict[str, int]:
    sizes: dict[str, int] = {}
    proc = run_git(
        ["cat-file", "--batch-all-objects", "--batch-check=%(objectname) %(objecttype) %(objectsize)"],
        repo,
        check=False,
    )
    for line in proc.stdout.decode("ascii", "replace").splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1] == "blob":
            try:
                sizes[parts[0]] = int(parts[2])
            except ValueError:
                continue
    return sizes


def blob_paths(repo: Path, revs: Sequence[str]) -> dict[str, set[str]]:
    known = set(blob_sizes(repo))
    mapping: dict[str, set[str]] = {}
    out = run_git(["rev-list", "--objects", *revs], repo, check=False).stdout.decode("utf-8", "replace")
    for line in out.splitlines():
        oid, _, path = line.partition(" ")
        if oid in known and path:
            mapping.setdefault(oid, set()).add(path)
    return mapping


def first_touch_by_path(repo: Path, paths: Iterable[str], revs: Sequence[str]) -> dict[str, tuple[int, str]]:
    tracked = sorted(set(paths))
    earliest: dict[str, tuple[int, str]] = {}
    for path in tracked:
        out = run_git(["log", *revs, "--format=%H%x1f%ct", "--", path], repo, check=False).stdout.decode(
            "utf-8", "replace"
        )
        lines = [line for line in out.splitlines() if line.strip()]
        if not lines:
            continue
        sha, _, raw_ts = lines[-1].partition("\x1f")
        sha = sha.strip()
        if sha:
            try:
                ts = int(raw_ts.strip())
            except ValueError:
                ts = 0
            earliest[path] = (ts, sha)
    return earliest


def _tag_names_by_commit(repo: Path) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for tag in collect_tags(repo):
        mapping.setdefault(tag.commit, []).append(tag.name)
    return mapping


def scan_removed_blobs(repo: Path, policy: Policy, *, revs: Sequence[str] | None = None) -> list[RemovedBlob]:
    rev_list = list(revs) if revs else ["--all"]
    sizes = blob_sizes(repo)
    paths = blob_paths(repo, rev_list)
    tag_map = _tag_names_by_commit(repo)
    size_limit = policy.bigger_than
    candidates: list[tuple[str, set[str], int]] = []
    for oid, blob_path_set in paths.items():
        size = sizes.get(oid, 0)
        path_removed = bool(blob_path_set) and all(policy.removes_path(p) for p in sorted(blob_path_set))
        oversized = size_limit is not None and size > size_limit
        if path_removed or oversized:
            candidates.append((oid, blob_path_set, size))
    earliest = first_touch_by_path(repo, (min(paths_) for _, paths_, _ in candidates), rev_list)
    removed: list[RemovedBlob] = []
    for oid, blob_path_set, size in candidates:
        ordered = sorted(blob_path_set)
        path_removed = bool(blob_path_set) and all(policy.removes_path(p) for p in ordered)
        oversized = size_limit is not None and size > size_limit
        secret_kind: str | None = None
        if 0 < size <= 4 * 1024 * 1024:
            blob_proc = run_git(["cat-file", "blob", oid], repo, check=False)
            if blob_proc.returncode == 0:
                secret_kind = classify_secret(blob_proc.stdout)
        _committed_at, commit = earliest.get(ordered[0], (0, ""))
        removed.append(
            RemovedBlob(
                oid=oid,
                size=size,
                path=ordered[0],
                first_commit=commit or None,
                introducing_tags=tuple(sorted(tag_map.get(commit, ()))) if commit else (),
                secret_kind=secret_kind,
                secret_path=any(is_secret_path(p) for p in ordered),
                oversized=oversized,
                path_removed=path_removed,
            )
        )
    severity_rank = {"SECRET": 0, "SECRET-PATH": 1, "LARGE": 2, "BLOB": 3}
    removed.sort(key=lambda rb: (severity_rank[rb.severity], -rb.size, rb.path))
    return removed


@dataclass(frozen=True)
class Policy:
    remove: tuple[str, ...] = ()
    bigger_than: int | None = None
    rename: tuple[tuple[str, str], ...] = ()
    subdirectory_filter: str | None = None
    replace_text: Path | None = None
    prune_empty: str = "never"
    refs: str | None = None
    acknowledge_signatures: bool = False

    def __post_init__(self) -> None:
        _check_choice(self.prune_empty, ("always", "auto", "never"), "prune-empty mode")
        for path in self.remove:
            if not path or path.startswith("/") or ".." in path.split("/"):
                msg = f"invalid removal path: {path!r} (relative, no '..')"
                raise ValueError(msg)
        for old, new in self.rename:
            for part in (old, new):
                if part.startswith("/") or ".." in part.split("/"):
                    msg = f"invalid rename path: {part!r} (relative, no '..')"
                    raise ValueError(msg)

    @property
    def is_empty(self) -> bool:
        return not (
            self.remove or self.bigger_than is not None or self.rename or self.subdirectory_filter or self.replace_text
        )

    def removes_path(self, path: str) -> bool:
        if self.subdirectory_filter is not None:
            base = self.subdirectory_filter.strip("/")
            if not (path == base or path.startswith(base + "/")):
                return True
        for item in self.remove:
            target = item.strip("/")
            if path == target or path.startswith(target + "/"):
                return True
        return False

    def filter_repo_args(self, *, target_dir: Path) -> list[str]:
        args: list[str] = ["filter-repo"]
        if self.refs is not None:
            args.append(f"--refs={validate_ref(self.refs)}")
        if self.remove:
            for path in self.remove:
                args.extend(["--path", path])
            args.append("--invert-paths")
        if self.subdirectory_filter is not None:
            args.append(f"--subdirectory-filter={self.subdirectory_filter}")
        for old, new in self.rename:
            args.append(f"--path-rename={old}:{new}")
        if self.bigger_than is not None:
            args.append(f"--strip-blobs-bigger-than={self.bigger_than}")
        if self.replace_text is not None:
            args.append(f"--replace-text={self.replace_text}")
        args.append(f"--prune-empty={self.prune_empty}")
        args.extend(["--force", "--prune-degenerate=never"])
        return args

    def describe(self) -> str:
        bits: list[str] = []
        if self.remove:
            bits.append(f"drop {len(self.remove)} path(s): {', '.join(self.remove)}")
        if self.bigger_than is not None:
            bits.append(f"strip blobs > {_human_bytes(self.bigger_than)}")
        if self.rename:
            bits.append("rename " + ", ".join(f"{o}->{n}" for o, n in self.rename))
        if self.subdirectory_filter is not None:
            bits.append(f"keep only {self.subdirectory_filter}/")
        if self.replace_text is not None:
            bits.append(f"replace text from {self.replace_text}")
        if self.refs is not None:
            bits.append(f"only refs {self.refs}")
        return "; ".join(bits) if bits else "analyze only (no rewrite requested)"


@dataclass(frozen=True)
class Consequence:
    code: str
    severity: str
    title: str
    details: tuple[str, ...] = ()
    remedy: str = ""

    def __post_init__(self) -> None:
        _check_choice(self.severity, ("blocking", "warning", "info"), "severity")

    def render(self) -> list[str]:
        tag = {"blocking": "BLOCKING", "warning": "WARNING", "info": "info"}[self.severity]
        lines = [f"  [{tag}] {self.title}"]
        lines.extend(f"      - {d}" for d in self.details)
        if self.remedy:
            lines.append(f"      -> {self.remedy}")
        return lines


def _consequences_pull_requests(
    local: Sequence[dict[str, str]], forge_prs: Sequence[dict[str, str]], gh_status: str
) -> Consequence:
    rows = list(local) or list(forge_prs)
    details = [
        f"#{pr['number']}"
        + (f" @{pr['author']}" if pr.get("author") else "")
        + (f" — {pr['title']}" if pr.get("title") else "")
        for pr in rows[:20]
    ]
    if len(rows) > 20:
        details.append(f"... and {len(rows) - 20} more")
    if rows:
        return Consequence(
            code="pull-requests",
            severity="warning",
            title=f"{len(rows)} open PR/MR head ref(s) will need rebasing onto the rewritten history",
            details=tuple(f"PR {d}" for d in details),
            remedy="comment on each PR and have the authors run `git rebase --onto <new-base> <old-base>`; "
            "otherwise the PR shows duplicated commits and phantom diffs",
        )
    if gh_status.startswith("unavailable"):
        return Consequence(
            code="pull-requests",
            severity="info",
            title="open PRs: unknown (no refs/pull/* in the mirror; gh unavailable)",
            details=(gh_status,),
            remedy="run `gh pr list --state=open` yourself before pushing — the count belongs in the announcement",
        )
    return Consequence(code="pull-requests", severity="info", title="no open PR/MR heads found")


def _consequences_tags(tags: Sequence[TagInfo], rewritten: set[str]) -> Consequence:
    affected = [t for t in tags if t.commit in rewritten]
    published = [t for t in affected if t.published]
    if not affected:
        return Consequence(code="tags", severity="info", title="no tags point into the rewritten range")
    details = [
        f"{t.name} ({'annotated' if t.object_type == 'tag' else 'lightweight'}) -> {t.commit[:12]}"
        for t in affected[:25]
    ]
    if len(affected) > 25:
        details.append(f"... and {len(affected) - 25} more")
    return Consequence(
        code="tags",
        severity="blocking" if published else "warning",
        title=f"{len(affected)} tag(s) point into rewritten history"
        + (f" ({len(published)} release-like: immutable artifacts)" if published else ""),
        details=tuple(details),
        remedy="re-create each tag at its *rewritten* commit and delete the old refs on the server; "
        "published artifacts keep old checksums forever — cut new versions instead of re-uploading",
    )


def _consequences_signatures(signed: int, total: int, policy: Policy) -> Consequence:
    if signed == 0:
        return Consequence(code="signed-commits", severity="info", title="no signed commits in the rewritten range")
    action = "signatures will become INVALID (git-filter-repo rebuilds commits; signatures cannot survive)"
    return Consequence(
        code="signed-commits",
        severity="blocking",
        title=f"{signed} of {total} commit(s) are signed — {action}",
        details=(
            "signing identity is per-commit; a rewrite can never preserve the originals",
            "some projects (kernel-style DCO/signature policies) treat this as a hard no",
        ),
        remedy="acknowledge explicitly with --i-know --i-know (twice, interactively): no supported tool "
        "re-signs third-party commits, so the honest options are accept, or do not rewrite",
    )


def _consequences_storage(tags: Sequence[TagInfo], *, commits_before: int) -> Consequence:
    pushed = [t for t in tags if t.published]
    details = [
        f"{commits_before} commit SHA(s) become unreachable; CI caches keyed by SHA are invalidated",
        "GitHub auto-generated release archives (zip/tar) are immutable and keep the old tree",
    ]
    if pushed:
        details.append(f"{len(pushed)} release-like tag(s) will keep serving old archive hashes")
    return Consequence(
        code="storage",
        severity="warning",
        title="force-push consequences for CI caches and release archives",
        details=tuple(details),
        remedy="after the push run `gh cache delete --all` (or your CI's cache purge) and note in the "
        "release announcement that archives are pinned to old hashes",
    )


def _consequences_links(policy: Policy, removed: Sequence[RemovedBlob]) -> Consequence:
    dropped_paths = len({r.path for r in removed if r.path_removed})
    details = [f"{dropped_paths} removed blob path(s) will stop resolving in permalinks"]
    if policy.rename:
        details.append(f"{len(policy.rename)} rename rule(s) will change file URLs in old links")
    return Consequence(
        code="links",
        severity="info",
        title="absolute commit permalinks on the forge will point at dropped paths or 404",
        details=tuple(details),
        remedy="prefer tag-based links in docs; grep issue templates and README for 40-hex SHAs",
    )


def _consequences_contributors(authors: Sequence[tuple[str, str, int]]) -> Consequence:
    emails = sorted({email for _, email, _ in authors if email})
    if not authors:
        return Consequence(code="contributors", severity="info", title="no authors in the rewritten range")
    details = [f"{name} <{email}> ({count} commits)" for name, email, count in authors[:15]]
    if len(authors) > 15:
        details.append(f"... and {len(authors) - 15} more identities")
    return Consequence(
        code="contributors",
        severity="warning",
        title=f"{len(authors)} author identit(y/ies) / {len(emails)} email(s) must be notified before the push",
        details=tuple(details),
        remedy="announce first: every existing clone diverges silently after the force-push; "
        "if identity history should be normalised, add a --mailmap rewrite to the same pass",
    )


def _consequences_secrets(removed: Sequence[RemovedBlob]) -> Consequence:
    secretish = [r for r in removed if r.severity in ("SECRET", "SECRET-PATH")]
    if not removed:
        return Consequence(code="rot-secret", severity="info", title="nothing is being removed — nothing to rotate")
    if not secretish:
        return Consequence(
            code="rot-secret", severity="info", title="no credential-looking content detected in the removed blobs"
        )
    kinds: dict[str, int] = {}
    for item in secretish:
        key = item.secret_kind if item.secret_kind and item.secret_kind != "large-blob" else "secret-looking-path"
        kinds[key] = kinds.get(key, 0) + 1
    return Consequence(
        code="rot-secret",
        severity="blocking",
        title=f"{len(secretish)} removed blob(s) look like credentials — ROTATE THEM, a rewrite does not un-leak",
        details=tuple(f"{kind}: {count} blob(s)" for kind, count in sorted(kinds.items())),
        remedy="revoke/rotate every secret that ever lived in those blobs at the provider; "
        "assume every clone, fork and CI log already has a copy (GitHub keeps unreferenced objects "
        "reachable for a while after a force-push)",
    )


def _consequences_shallow(target: Target) -> Consequence:
    if any("SHALLOW" in w for w in target.warnings):
        return Consequence(
            code="shallow",
            severity="blocking",
            title="target is a SHALLOW mirror — history before the boundary is invisible",
            remedy="re-clone with `git clone --mirror <forge-url> dir.git`",
        )
    return Consequence(code="shallow", severity="info", title="history is complete (not shallow)")


def _consequences_freshness(target: Target, fresh_result: tuple[bool, list[str]] | None) -> Consequence:
    if fresh_result is None:
        return Consequence(
            code="freshness",
            severity="info",
            title="freshness NOT verified (no `forge` remote, or no --fresh) — run this before executing",
            remedy="run with `--fresh github:OWNER/REPO` (or set remote.forge.url) so the plan can compare "
            "every ref with the server; a stale mirror undoes others' deletions",
        )
    fresh, problems = fresh_result
    if fresh:
        return Consequence(code="freshness", severity="info", title="mirror refs match the forge")
    return Consequence(
        code="freshness",
        severity="blocking",
        title=f"mirror is STALE relative to {target.forge_url}",
        details=tuple(problems[:20]) + (("...",) if len(problems) > 20 else ()),
        remedy="re-clone the mirror from the forge; pushing a stale rewrite resurrects deleted commits",
    )


def _consequences_shas(*, commits_before: int) -> Consequence:
    return Consequence(
        code="shas",
        severity="info",
        title=f"all {commits_before} commit hash(es) will change, including untouched commits",
        details=("any SHA pinned in issues, CI configs, submodules or vendored manifests goes dangling",),
        remedy="grep the tree for 40-hex SHAs and migrate pinned references in the same announcement",
    )


def _consequences_forks() -> Consequence:
    return Consequence(
        code="forks",
        severity="info",
        title="forks: not derivable from a local mirror — they diverge silently",
        remedy="list forks on the forge (GitHub: /network/members or the API) and include them in the announcement",
    )


def build_consequences(
    target: Target,
    policy: Policy,
    *,
    commits_before: int,
    rewritten_commits: set[str],
    tags: Sequence[TagInfo],
    authors: Sequence[tuple[str, str, int]],
    removed: Sequence[RemovedBlob],
    signed_count: int,
    fresh_result: tuple[bool, list[str]] | None = None,
    pull_refs: Sequence[dict[str, str]] = (),
    gh_prs: Sequence[dict[str, str]] = (),
    gh_status: str = "not queried (local mirror has PR refs)",
) -> tuple[Consequence, ...]:
    return (
        _consequences_secrets(removed),
        _consequences_signatures(signed_count, commits_before, policy),
        _consequences_tags(tags, rewritten_commits),
        _consequences_pull_requests(pull_refs, gh_prs, gh_status),
        _consequences_storage(tags, commits_before=commits_before),
        _consequences_contributors(authors),
        _consequences_forks(),
        _consequences_shas(commits_before=commits_before),
        _consequences_links(policy, removed),
        _consequences_freshness(target, fresh_result),
        _consequences_shallow(target),
    )


def _stamp(now: dt.datetime | None = None) -> str:
    moment = now or dt.datetime.now(dt.UTC)
    return moment.strftime("%Y%m%dT%H%M%SZ")


@dataclass(frozen=True)
class Plan:
    target: Target
    policy: Policy
    commits_before: int
    objects_before: Mapping[str, int]
    tags: tuple[TagInfo, ...]
    rewritten_commits: frozenset[str]
    authors: tuple[tuple[str, str, int], ...]
    removed: tuple[RemovedBlob, ...]
    signed_count: int
    consequences: tuple[Consequence, ...]
    head_sha: str | None = None
    fresh_url: str | None = None
    stamp: str = field(default_factory=_stamp)
    created_at: str = field(default_factory=lambda: dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))

    @property
    def blocking(self) -> tuple[Consequence, ...]:
        return tuple(c for c in self.consequences if c.severity == "blocking")

    @property
    def warnings(self) -> tuple[Consequence, ...]:
        return tuple(c for c in self.consequences if c.severity == "warning")

    @property
    def backup_path(self) -> Path:
        return self.target.scratch_root / f"backup-{self.stamp}"

    @property
    def scratch_path(self) -> Path:
        return self.target.scratch_root / f"scratch-{self.stamp}"

    @property
    def planned_args(self) -> list[str]:
        return self.policy.filter_repo_args(target_dir=self.scratch_path)

    def consequence(self, code: str) -> Consequence | None:
        for item in self.consequences:
            if item.code == code:
                return item
        return None

    def has(self, code: str) -> bool:
        item = self.consequence(code)
        return item is not None and item.severity in ("blocking", "warning")


def forge_url_from_spec(spec: str, *, host_override: str | None = None) -> str:
    if "://" in spec or spec.startswith("git@"):
        return spec
    host, _, path = spec.partition(":")
    if not path or host not in ("github", "gitlab", "bitbucket"):
        msg = f"invalid --fresh spec {spec!r}: use FORGE:OWNER/REPO (github|gitlab|bitbucket) or a full URL"
        raise ValueError(msg)
    base = {"github": "https://github.com", "gitlab": "https://gitlab.com", "bitbucket": "https://bitbucket.org"}[
        host if host_override is None else host_override
    ]
    url = f"{base}/{path.strip('/')}"
    return url if url.endswith(".git") else url + ".git"


def _signed_count(repo: Path, revs: Sequence[str]) -> int:
    shas = _git_text(["rev-list", *revs], repo, check=False).split()
    if not shas:
        return 0
    proc = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=str(repo),
        input=("\n".join(shas) + "\n").encode("ascii"),
        capture_output=True,
        env=_git_env(),
        check=False,
    )
    data = proc.stdout
    signed = 0
    pos = 0
    while pos < len(data):
        header_end = data.find(b"\n", pos)
        if header_end < 0:
            break
        header = data[pos:header_end].split()
        pos = header_end + 1
        if len(header) < 3 or header[1] != b"commit":
            continue
        size = int(header[2])
        body = data[pos : pos + size]
        pos += size + 1
        head = body.split(b"\n\n", 1)[0]
        if b"\ngpgsig " in b"\n" + head:
            signed += 1
    return signed


def _rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve()))
    except (ValueError, OSError):
        return str(path)


def build_plan(
    target_path: Path,
    policy: Policy,
    *,
    allow_worktree: bool = False,
    fresh_check: bool = False,
    fresh_url: str | None = None,
    gh_runner: Callable[[Path], subprocess.CompletedProcess[bytes]] | None = None,
    gh_remote: str = "origin",
    verify_fresh: Callable[[Path, str], tuple[bool, list[str]]] | None = None,
) -> Plan:
    import dataclasses

    target = resolve_target(target_path, allow_worktree=allow_worktree)
    checker = verify_fresh or verify_fresh_mirror
    repo = target.repo
    if fresh_check and not (fresh_url or target.forge_url):
        msg = "freshness check requested but no forge URL is known (use --fresh FORGE:OWNER/REPO)"
        raise ValueError(msg)
    revs = [policy.refs] if policy.refs else ["--all"]
    if policy.refs:
        validate_ref(policy.refs)
    commits_before = count_commits(repo, revs)
    objects_before = count_objects(repo)
    tags = tuple(collect_tags(repo))
    authors = tuple(collect_authors(repo, revs))
    rewritten = frozenset(
        _git_text(["rev-list", *revs], repo, check=False).split()
        if policy.refs
        else (_git_text(["rev-list", "--all"], repo, check=False).split())
    )
    signed = _signed_count(repo, revs)
    removed = tuple(scan_removed_blobs(repo, policy, revs=None if policy.refs is None else [policy.refs]))
    pull_refs = tuple(collect_forge_pull_refs(repo)) if target.kind == "bare" else ()
    gh_prs: tuple[dict[str, str], ...] = ()
    if not pull_refs and target.kind == "bare":
        found, gh_status = discover_forge_pull_requests(repo, remote=gh_remote, runner=gh_runner)
        gh_prs = tuple(found)
    else:
        gh_status = "not queried (mirror already contains PR refs)"
    url = fresh_url or target.forge_url
    fresh_result: tuple[bool, list[str]] | None = None
    if fresh_check and url:
        fresh_result = checker(repo, url)
        target = dataclasses.replace(target, forge_url=url)
    effective_target = dataclasses.replace(
        target, warnings=target.warnings + (tuple(fresh_result[1]) if fresh_result and fresh_result[1] else ())
    )
    consequences = build_consequences(
        effective_target,
        policy,
        commits_before=commits_before,
        rewritten_commits=set(rewritten),
        tags=tags,
        authors=authors,
        removed=removed,
        signed_count=signed,
        fresh_result=fresh_result,
        pull_refs=pull_refs,
        gh_prs=gh_prs,
        gh_status=gh_status,
    )
    return Plan(
        target=effective_target,
        policy=policy,
        commits_before=commits_before,
        objects_before=objects_before,
        tags=tags,
        rewritten_commits=rewritten,
        authors=authors,
        removed=removed,
        signed_count=signed,
        consequences=consequences,
        head_sha=_rev_parse(repo, "HEAD"),
        fresh_url=url,
    )


_BAR = "-" * 100


def _tag_map(plan: Plan) -> list[tuple[str, str, str | None]]:
    rows: list[tuple[str, str, str | None]] = []
    if not plan.scratch_path.exists():
        return [(t.name, t.commit, None) for t in plan.tags]
    scratch = plan.scratch_path
    index: dict[tuple[str, str], list[str]] = {}
    for line in _git_text(["log", "--all", "--format=%ct%x1f%s%x1f%H"], scratch, check=False).splitlines():
        parts = line.split("\x1f")
        if len(parts) == 3:
            index.setdefault((parts[0], parts[1]), []).append(parts[2])
    for tag in plan.tags:
        old = _git_text(["log", "-1", "--format=%ct%x1f%s", tag.commit], plan.target.repo, check=False).split("\x1f")
        new_key = (old[0], old[1]) if len(old) == 2 else None
        candidates = index.get(new_key, []) if new_key else []
        rows.append((tag.name, tag.commit, candidates[0] if candidates else None))
    return rows


def _safe_procedure(plan: Plan, backup: Path) -> list[str]:
    args = plan.planned_args[1:]
    command = "git filter-repo " + " ".join(_shell_quote(a) for a in args)
    steps = [
        f"git clone --mirror {_shell_quote(str(plan.target.repo))} {_shell_quote(_rel(backup))}"
        + (
            "   # or: rewrite-plan ran this for you (auto-backup)" if backup.exists() else "   # never rewrite in place"
        ),
        f"cp -r {_shell_quote(_rel(backup))} {_shell_quote(_rel(plan.scratch_path))}",
        f"(cd {_shell_quote(_rel(plan.scratch_path))} && {command})",
    ]
    if any(r.severity in ("SECRET", "SECRET-PATH") for r in plan.removed):
        kinds = sorted({
            r.secret_kind or "secret-path" for r in plan.removed if r.severity in ("SECRET", "SECRET-PATH")
        })
        steps.append(
            f"ROTATE NOW: revoke and re-issue every credential that lived in the removed blobs ({', '.join(kinds)}) "
            "— the rewrite does not un-leak them"
        )
    steps.extend([
        f"(cd {_shell_quote(_rel(plan.scratch_path))} && git fsck --full --no-dangling)   # expect no errors",
        (
            f"git -C {_shell_quote(_rel(plan.scratch_path))} log --oneline --all | wc -l   "
            f"# expect {plan.commits_before} or fewer (prune-empty={plan.policy.prune_empty})"
        ),
        "re-create tags at their new SHAs (see TAG MAP below); delete old tag refs on the server",
        "announce to the authors listed above **before** pushing",
        f"git -C {_shell_quote(_rel(plan.scratch_path))} push --mirror --force-with-lease <forge-url>",
        "invalidate CI caches keyed by old SHAs; close/rebase every open PR listed above",
    ])
    return steps


def _shell_quote(token: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_@%+=:,./->~^]+", token):
        return token
    return "'" + token.replace("'", "'\\''") + "'"


def render_plan(plan: Plan, *, command: str = "rewrite-plan") -> str:
    backup = plan.backup_path
    lines: list[str] = []
    policy = plan.policy
    target = plan.target
    lines.append(f"PLAN  rewrite {target.repo} — {plan.commits_before} commit(s)")
    lines.append(f"      {policy.describe()}")
    lines.append(f"      objects before: {', '.join(f'{v} {k}' for k, v in plan.objects_before.items())}")
    if plan.removed:
        lines.append(
            f"      removed content: {len(plan.removed)} blob(s), "
            f"{_human_bytes(sum(r.size for r in plan.removed))} total"
        )
        for item in plan.removed[:12]:
            lines.append(
                f"        {item.severity:<11} {item.path}  ({_human_bytes(item.size)})"
                + (f"  tags: {', '.join(item.introducing_tags)}" if item.introducing_tags else "")
            )
        if len(plan.removed) > 12:
            lines.append(f"        ... and {len(plan.removed) - 12} more blob(s)")
    lines.append(f"      tags: {len(plan.tags)}   authors: {len(plan.authors)}   HEAD: {(plan.head_sha or '?')[:12]}")
    lines.append(_BAR)
    lines.append("CONSEQUENCES")
    if not plan.consequences:
        lines.append("  (none)")
    for consequence in plan.consequences:
        lines.extend(consequence.render())
    lines.append(_BAR)
    lines.append("SAFE PROCEDURE (generated, reviewed, then executed by YOU or by execute_plan)")
    for number, step in enumerate(_safe_procedure(plan, backup), start=1):
        lines.append(f"  {number}. {step}")
    lines.append(_BAR)
    lines.append("ROLLBACK")
    restore = (
        f"mv {_shell_quote(_rel(backup))} {_shell_quote(_rel(target.repo))}.restored   "
        f"# then re-point the forge at it, or: git -C {_shell_quote(_rel(backup))} push --mirror <forge-url>"
    )
    lines.append(f"  original mirror preserved at {_rel(backup)}")
    lines.append(f"  restore: {restore}")
    if not backup.exists():
        lines.append("  (backup does not exist yet — execute_plan creates it before touching anything)")
    if plan.blocking:
        lines.append(_BAR)
        lines.append(
            f"REFUSED: {len(plan.blocking)} blocking consequence(s) — acknowledge with "
            "--i-know --i-know (twice) to proceed"
        )
    return "\n".join(lines)


def write_junit_report(plan: Plan, path: Path) -> Path:
    import xml.etree.ElementTree as ET

    suite = ET.Element(
        "testsuite",
        {
            "name": "git-rewrite-history",
            "tests": str(len(plan.consequences)),
            "failures": str(len(plan.blocking)),
            "skipped": str(len(plan.warnings)),
            "timestamp": plan.created_at,
        },
    )
    for consequence in plan.consequences:
        case = ET.SubElement(
            suite, "testcase", {"classname": f"consequences.{consequence.code}", "name": consequence.title}
        )
        text = "\n".join(consequence.details + ((consequence.remedy,) if consequence.remedy else ()))
        if consequence.severity == "blocking":
            failure = ET.SubElement(case, "failure", {"message": consequence.title})
            failure.text = text
        elif consequence.severity == "warning":
            skipped = ET.SubElement(case, "skipped", {"message": consequence.title})
            skipped.text = text
    if plan.removed:
        case = ET.SubElement(
            suite, "testcase", {"classname": "plan.removed", "name": f"{len(plan.removed)} blob(s) will be removed"}
        )
    tree = ET.ElementTree(suite)
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(tree, space="  ")
    tree.write(str(path), encoding="utf-8", xml_declaration=True)
    return path


FILTER_REPO_INSTALL_HINT: str = (
    "git-filter-repo is required to execute rewrites (the planning commands work without it).\n"
    "  install: python3 -m pip install git-filter-repo\n"
    "  or:      brew install git-filter-repo / apt install git-filter-repo\n"
    "This tool never re-implements history rewriting: writing a correct fast-export/import "
    "stream filter is a multi-week project, and a subtly wrong one is a data-loss incident."
)


def check_authorization(plan: Plan, *, acknowledged: int, interactive: bool) -> None:
    blocking = plan.blocking
    if not blocking:
        return
    listing = "\n".join(line for c in blocking for line in c.render())
    if acknowledged <= 0:
        msg = (
            "refusing: the plan has blocking consequences that must be acknowledged:\n"
            f"{listing}\n"
            "Re-run with --i-know --i-know (twice) if you accept them."
        )
        raise RewriteRefused(msg, plan=plan)
    if not interactive:
        msg = (
            "refusing: --i-know cannot be given in a non-interactive session — "
            "a human must read and accept these consequences:\n"
            f"{listing}\nRun this command from an interactive terminal."
        )
        raise RewriteRefused(msg, plan=plan)
    if acknowledged < 2:
        msg = f"refusing: --i-know given once; this acknowledgement requires it twice:\n{listing}"
        raise RewriteRefused(msg, plan=plan)


def create_mirror_backup(plan: Plan) -> Path:
    plan.target.scratch_root.mkdir(parents=True, exist_ok=True)
    backup = plan.backup_path
    if backup.exists():
        msg = f"backup path already exists, refusing to overwrite: {backup}"
        raise GitError(msg)
    run_git(["clone", "--mirror", str(plan.target.repo), str(backup)], timeout=1800.0)
    source_refs = _local_refs(plan.target.repo)
    backup_refs = _local_refs(backup)
    if source_refs != backup_refs:
        shutil.rmtree(backup, ignore_errors=True)
        differing = sorted(
            name for name in set(source_refs) | set(backup_refs) if source_refs.get(name) != backup_refs.get(name)
        )
        raise GitError(
            "backup verification failed — refs differ between source and backup: " + ", ".join(differing[:10])
        )
    return backup


def prune_old_backups(scratch_root: Path, keep: dt.timedelta, *, now: dt.datetime | None = None) -> list[Path]:
    pruned: list[Path] = []
    if not scratch_root.is_dir():
        return pruned
    reference = now or dt.datetime.now(dt.UTC)
    for child in sorted(scratch_root.iterdir()):
        match = re.fullmatch(r"backup-(\d{8}T\d{6}Z)", child.name)
        if not match or not child.is_dir():
            continue
        try:
            made = dt.datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.UTC)
        except ValueError:
            continue
        if reference - made > keep:
            shutil.rmtree(child, ignore_errors=True)
            pruned.append(child)
    return pruned


@dataclass(frozen=True)
class ExecutionReport:
    plan: Plan
    backup: Path
    scratch: Path
    command: tuple[str, ...]
    commits_before: int
    commits_after: int
    objects_before: Mapping[str, int]
    objects_after: Mapping[str, int]
    fsck_ok: bool
    fsck_output: str
    tag_map: tuple[tuple[str, str, str | None], ...]
    authors_after: tuple[tuple[str, str, int], ...]
    warnings: tuple[str, ...] = ()
    pruned_backups: tuple[Path, ...] = ()

    @property
    def authors_lost(self) -> int:
        before = {email for _, email, _ in self.plan.authors}
        after = {email for _, email, _ in self.authors_after}
        return len(before - after)

    def render(self) -> str:
        lines: list[str] = [f"EXECUTED  rewrite in {_rel(self.scratch)}", ""]
        lines.append("COMMAND   " + self.command[0] + " " + " ".join(_shell_quote(t) for t in self.command[1:]))
        lines.append(
            f"BEFORE    {self.commits_before} commit(s)   "
            + ", ".join(f"{v} {k}" for k, v in self.objects_before.items())
        )
        lines.append(
            f"AFTER     {self.commits_after} commit(s)   "
            + ", ".join(f"{v} {k}" for k, v in self.objects_after.items())
        )
        lines.append("")
        lines.append("POST-CHECKS")
        lines.append(
            f"  [{'ok' if self.fsck_ok else 'FAIL'}] git fsck --full"
            + ("" if self.fsck_ok else ":\n" + self.fsck_output)
        )
        bounded = 0 <= self.commits_after <= self.commits_before
        lines.append(
            f"  [{'ok' if bounded else 'FAIL'}] commit count {self.commits_after} "
            f"{'within' if bounded else 'ABOVE'} the pre-rewrite count {self.commits_before}"
        )
        gone = [name for name, _old, new in self.tag_map if new is None]
        lines.append(
            f"  [{'ok' if not gone else 'warn'}] tags resolved: "
            f"{len(self.tag_map) - len(gone)}/{len(self.tag_map)}"
            + (f" (unresolved: {', '.join(gone)})" if gone else "")
        )
        lines.append(
            f"  [{'ok' if self.authors_lost == 0 else 'warn'}] authors preserved: "
            f"{len({e for _, e, _ in self.authors_after})} e-mail(s), {self.authors_lost} lost"
        )
        for warning in self.warnings:
            lines.append(f"  [warn] {warning}")
        if self.tag_map:
            lines.append("")
            lines.append("TAG MAP (old -> new; re-create these on the forge)")
            for name, old, new in self.tag_map:
                lines.append(f"  {name:<28} {old[:12]} -> {(new or '(gone)')[:12]}")
        if self.pruned_backups:
            lines.append("")
            lines.append("PRUNED BACKUPS  " + ", ".join(_rel(p) for p in self.pruned_backups))
        lines.append("")
        lines.append(
            f"BACKUP    {_rel(self.backup)}   (restore: git -C {_shell_quote(_rel(self.backup))} "
            f"push --mirror <forge-url>)"
        )
        lines.append(
            "NEXT      this tool never pushes. After review: announce to the authors, then "
            f"`git -C {_shell_quote(_rel(self.scratch))} push --mirror --force-with-lease <forge-url>`"
        )
        if any(r.severity in ("SECRET", "SECRET-PATH") for r in self.plan.removed):
            lines.append("          and ROTATE the leaked credentials — a rewrite does not un-leak them")
        return "\n".join(lines)


def execute_plan(
    plan: Plan,
    *,
    acknowledged: int = 0,
    interactive: bool | None = None,
    filter_repo: str = "git-filter-repo",
    keep_backup: dt.timedelta | None = None,
    prune_backups: bool = False,
    timeout: float = 1800.0,
) -> ExecutionReport:
    import dataclasses

    if interactive is None:
        interactive = sys.stdin.isatty()
    check_authorization(plan, acknowledged=acknowledged, interactive=interactive)
    executable = filter_repo if os.sep in filter_repo else (shutil.which(filter_repo) or "")
    if not executable:
        raise GitError(FILTER_REPO_INSTALL_HINT)
    backup = create_mirror_backup(plan)
    scratch = plan.scratch_path
    if scratch.exists():
        msg = f"scratch path already exists: {scratch}"
        raise GitError(msg)
    run_git(["clone", "--mirror", str(plan.target.repo), str(scratch)], timeout=timeout)
    args = plan.policy.filter_repo_args(target_dir=scratch)
    command = ("git filter-repo", *args[1:])
    try:
        proc = subprocess.run(
            [executable, *args[1:]], cwd=str(scratch), capture_output=True, env=_git_env(), timeout=timeout, check=False
        )
    except OSError as exc:
        msg = f"could not execute {executable!r}: {exc}\n{FILTER_REPO_INSTALL_HINT}"
        raise GitError(msg, args=command) from exc
    except subprocess.TimeoutExpired as exc:
        msg = f"git-filter-repo timed out after {timeout}s; backup preserved at {backup}"
        raise GitError(msg, args=command) from exc
    if proc.returncode != 0:
        msg = (
            f"git-filter-repo failed ({proc.returncode}); the source mirror is untouched, "
            f"backup at {backup}\n{proc.stderr.decode('utf-8', 'replace').strip()[:4000]}"
        )
        raise GitError(msg, args=command, returncode=proc.returncode, stderr=proc.stderr.decode("utf-8", "replace"))
    fsck = run_git(["fsck", "--full", "--no-dangling"], scratch, check=False)
    fsck_output = (fsck.stdout + fsck.stderr).decode("utf-8", "replace").strip()
    warnings: list[str] = []
    if not plan.policy.is_empty and plan.commits_before and count_commits(scratch, ["--all"]) > plan.commits_before:
        warnings.append("commit count grew — this should be impossible; do NOT push this scratch clone")
    if plan.signed_count:
        warnings.append(
            f"{plan.signed_count} commit signature(s) were dropped — re-sign only if your policy requires it"
        )
    report = ExecutionReport(
        plan=plan,
        backup=backup,
        scratch=scratch,
        command=command,
        commits_before=plan.commits_before,
        commits_after=count_commits(scratch, ["--all"]),
        objects_before=plan.objects_before,
        objects_after=count_objects(scratch),
        fsck_ok=fsck.returncode == 0,
        fsck_output=fsck_output,
        tag_map=tuple(_tag_map(plan)),
        authors_after=tuple(collect_authors(scratch)),
        warnings=tuple(warnings),
    )
    if fsck.returncode != 0:
        msg = (
            f"post-rewrite `git fsck --full` failed; do not use this scratch clone "
            f"(backup preserved at {backup})\n{fsck_output[:4000]}"
        )
        raise GitError(msg)
    pruned: tuple[Path, ...] = ()
    if keep_backup is not None:
        pruned = tuple(prune_old_backups(plan.target.scratch_root, keep_backup))
    return dataclasses.replace(report, pruned_backups=pruned)


DOCS: str = """\
git-rewrite-history — plan a safe bulk git history rewrite, then let you execute it.
  rewrite-plan REPO.git --analyze                       what breaks? (PRs, tags, signatures, secrets, forks)
  rewrite-plan REPO.git --remove secrets/ --dry-run     exact blob list + exact command, writes NOTHING
  rewrite-plan REPO.git --remove secrets/ --bigger-than 5M
                                                        back up -> rewrite a SCRATCH clone -> fsck -> report
  rewrite-plan REPO.git --backup-only                   only snapshot the mirror (never rewrites)
Safety model
  1. A working tree is refused (exit 3); only a `git clone --mirror` target is
     rewritten, and even then the rewrite happens in a scratch clone, never in place.
  2. Signed commits, release-like tags, stale mirrors, secret-looking blobs and
     shallow mirrors are BLOCKING; each needs --i-know --i-know (twice, on a TTY).
  3. --dry-run prints before/after counts, consequences and the exact command;
     it cannot write to the repository.
  4. Rewriting is delegated to git-filter-repo; this tool adds the guardrails,
     the backup, the post-checks and the loud "ROTATE your secrets" line.
  5. It never pushes and never contacts a forge (except an optional `git ls-remote`
     freshness check and an optional best-effort `gh pr list`, both read-only).
Exit codes: 0 ok, 1 error, 2 usage error, 3 refused.
"""


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rewrite-plan",
        description="Safe bulk Git history rewriting: plan, analyse, then execute via git-filter-repo.",
        epilog="Exit codes: 0 ok, 1 error, 2 usage error, 3 refused. See --docs-only.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "target", nargs="?", help="bare mirror clone (dir.git) or working tree (refused unless --backup-only)"
    )
    parser.add_argument("-a", "--analyze", action="store_true", help="print the plan and consequences only")
    parser.add_argument("-d", "--dry-run", action="store_true", help="print the plan; guarantees zero writes")
    parser.add_argument(
        "-b", "--backup-only", action="store_true", help="create the mirror backup and stop (never rewrites)"
    )
    parser.add_argument(
        "-r",
        "--remove",
        action="append",
        default=[],
        metavar="PATH",
        help="drop this path/prefix from all history (repeatable)",
    )
    parser.add_argument("-B", "--bigger-than", metavar="SIZE", help="strip blobs larger than SIZE (e.g. 5M, 1.5G)")
    parser.add_argument(
        "-R",
        "--rename",
        action="append",
        default=[],
        metavar="OLD:NEW",
        help="rename a path prefix in history (repeatable)",
    )
    parser.add_argument("-s", "--subdirectory-filter", metavar="DIR", help="keep only DIR/ in history")
    parser.add_argument("-e", "--replace-text", metavar="FILE", help="git-filter-repo replacement expressions file")
    parser.add_argument(
        "-p",
        "--prune-empty",
        default="never",
        choices=("always", "auto", "never"),
        help="empty-commit policy (default: never)",
    )
    parser.add_argument("-E", "--refs", metavar="RANGE", help="restrict to a rev range, e.g. 'main~50..main'")
    parser.add_argument(
        "-A",
        "--acknowledge-signatures",
        action="store_true",
        help="state that losing GPG signatures is accepted (still needs --i-know twice when they exist)",
    )
    parser.add_argument(
        "-i", "--i-know", action="count", default=0, help="acknowledge blocking consequences; must be given TWICE"
    )
    parser.add_argument(
        "-j", "--junit-xml", "-P", "--report", dest="junit_xml", metavar="FILE", help="write consequences as JUnit XML"
    )
    parser.add_argument(
        "-f", "--fresh", metavar="FORGE:OWNER/REPO", help="verify the mirror is a fresh copy (github:, gitlab:, or URL)"
    )
    parser.add_argument(
        "-k",
        "--keep-backup",
        default=DEFAULT_KEEP_BACKUP,
        metavar="DURATION",
        help="backup retention hint, e.g. 30d (default: %(default)s)",
    )
    parser.add_argument(
        "-u",
        "--prune-backups",
        action="store_true",
        help="actually delete expired backups (default: keep and print the rm line)",
    )
    parser.add_argument(
        "-S", "--strict", action="store_true", help="exit 3 when any blocking or warning consequence exists"
    )
    parser.add_argument(
        "-F",
        "--filter-repo",
        default="git-filter-repo",
        metavar="BIN",
        help="git-filter-repo executable (default: %(default)s)",
    )
    parser.add_argument(
        "-g", "--gh-remote", default="origin", metavar="NAME", help="remote for `gh pr list` (default: %(default)s)"
    )
    parser.add_argument("--bare", action="store_true", help="force bare-repo treatment of TARGET")
    parser.add_argument("-D", "--docs-only", action="store_true", help="print the safety model and exit 0")
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _policy_from_args(args: argparse.Namespace) -> Policy:
    bigger = parse_size(args.bigger_than) if args.bigger_than else None
    renames = tuple(parse_rename_spec(spec) for spec in args.rename)
    replace_text = Path(args.replace_text).expanduser() if args.replace_text else None
    if replace_text is not None and not replace_text.is_file():
        msg = f"--replace-text file not found: {replace_text}"
        raise ValueError(msg)
    refs = validate_ref(args.refs) if args.refs else None
    return Policy(
        remove=tuple(args.remove),
        bigger_than=bigger,
        rename=renames,
        subdirectory_filter=args.subdirectory_filter,
        replace_text=replace_text,
        prune_empty=args.prune_empty,
        refs=refs,
        acknowledge_signatures=args.acknowledge_signatures,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exit_:
        return int(exit_.code or 0)

    if args.docs_only:
        sys.stdout.write(DOCS)
        return EXIT_OK

    if not args.target:
        parser.print_usage(sys.stderr)
        sys.stderr.write("rewrite-plan: error: a TARGET repository is required (see --docs-only)\n")
        return EXIT_USAGE

    target_path = Path(args.target).expanduser()

    try:
        policy = _policy_from_args(args)
        fresh_url = forge_url_from_spec(args.fresh) if args.fresh else None
        keep_backup = parse_duration(args.keep_backup)
    except ValueError as error:
        sys.stderr.write(f"rewrite-plan: error: {error}\n")
        return EXIT_USAGE

    analyze_only = args.analyze or args.dry_run

    if analyze_only and args.backup_only:
        sys.stderr.write("rewrite-plan: error: --analyze/--dry-run and --backup-only are mutually exclusive\n")
        return EXIT_USAGE

    if not analyze_only and not args.backup_only and policy.is_empty:
        sys.stderr.write(
            "rewrite-plan: error: nothing to do — pass --analyze, --dry-run or at least one of "
            "--remove/--bigger-than/--rename/--subdirectory-filter/--replace-text\n"
        )
        return EXIT_USAGE

    try:
        plan = build_plan(
            target_path,
            policy,
            allow_worktree=bool(args.backup_only or args.bare),
            fresh_check=args.fresh is not None,
            fresh_url=fresh_url,
        )

        if args.i_know > 0 and not sys.stdin.isatty():
            msg = "--i-know refuses to run without a terminal: a human must see the consequences first."
            raise RewriteRefused(msg, plan=plan)

        sys.stdout.write(render_plan(plan) + "\n")

        if args.junit_xml:
            path = write_junit_report(plan, Path(args.junit_xml).expanduser())
            sys.stdout.write(f"\nJUnit report written to {path}\n")

        if analyze_only:
            if args.strict and (plan.blocking or plan.warnings):
                sys.stdout.write(
                    f"\nSTRICT: {len(plan.blocking)} blocking / {len(plan.warnings)} warning consequence(s)\n"
                )
                return EXIT_REFUSED
            return EXIT_OK

        if args.backup_only:
            backup = create_mirror_backup(plan)
            sys.stdout.write(
                f"\nBACKUP CREATED  {_rel(backup)}\n"
                f"  restore: git -C {_shell_quote(_rel(backup))} push --mirror <forge-url>\n"
                f"  keep for: {args.keep_backup}"
                + ("" if args.prune_backups else " (pruning is opt-in: --prune-backups)")
                + "\n"
            )
            return EXIT_OK

        report = execute_plan(
            plan,
            acknowledged=args.i_know,
            interactive=sys.stdin.isatty(),
            filter_repo=args.filter_repo,
            keep_backup=keep_backup if args.prune_backups else None,
            prune_backups=args.prune_backups,
        )
        sys.stdout.write("\n" + report.render() + "\n")
        return EXIT_OK if report.fsck_ok else EXIT_ERROR

    except RewriteRefused as refusal:
        sys.stderr.write(str(refusal.reason) + "\n")
        return EXIT_REFUSED
    except (GitError, OSError) as error:
        sys.stderr.write(f"rewrite-plan: error: {error}\n")
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
