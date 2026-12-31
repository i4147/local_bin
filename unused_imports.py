#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: unused_imports.py - an unused-import finder/remover CLI.

PURPOSE & SCOPE
- Implement a single-file CLI (Python 3.11+; shebang
  "#!/data/data/com.termux/files/usr/bin/env python"; Linux and Termux/Android)
  that scans Python files or directory trees, reports unused imports, and
  optionally removes them in place with lossless, formatting-preserving libcst
  rewrites.
- Key features: fast ast-based detection; libcst rewriting; parallel worker
  processes; result caching between runs; colored unified diffs; an undo journal
  for --apply sessions; optional filesystem backups; TYPE_CHECKING /
  conditional / try-except awareness; explicit re-export detection ("from x
  import y as y"); JSON output for tooling integration.
- argparse prog name is "unused-imports"; VERSION = "2.0.0".

DEPENDENCIES
- libcst (imported as cst, with MetadataWrapper and PositionProvider from
  libcst.metadata) is a hard dependency used for the rewrite engine.
- loguru is imported as "from loguru import logger"; when ImportError, fall back
  to a minimal stdlib-logging shim class _FallbackLogger bound to the name
  "logger": lazily creates logging.getLogger("unused-imports") with a
  StreamHandler and Formatter "%(levelname)-8s | %(message)s" at INFO; remove()
  and add() are no-ops; opt(exception=...) returns a new instance carrying
  exc_info; debug/info/warning/error(msg, *args) format the message with the
  args, strip tags matching a "<" ... ">" pattern, and emit through stdlib
  logging.
- Everything else is stdlib: argparse, ast, base64, contextlib, dataclasses,
  difflib, fnmatch, hashlib, io, json, os, pathlib, re, shutil, sys, time,
  tokenize, typing; multiprocessing.Pool and tempfile are imported lazily.

CLI SURFACE (build_parser() -> argparse.ArgumentParser; exact)
- ArgumentParser(prog="unused-imports", description=DESCRIPTION, epilog=_EPILOG,
  formatter_class=argparse.RawDescriptionHelpFormatter).
- DESCRIPTION: "Find unused imports in Python files and (optionally) remove
  them: fast ast analysis, lossless libcst rewrites, parallel workers, result
  caching, colored diffs, undo journal."
- Positional: paths, nargs="*", metavar="PATH", help "Python file(s) and/or
  directory tree(s); default: '.'".
- Mutually exclusive mode group, all dest="mode", action="store_const":
  -d/--dry-run const "dry"; -w/--write const "apply"; -c/--check const "check";
  -u/--undo const "undo"; parser.set_defaults(mode="dry").
- -D/--diff: argparse.BooleanOptionalAction, default None.
- -b/--backup: nargs="?", const="", default=None, metavar="DIR".
- -x/--exclude: action="append", default=[], metavar="GLOB" (repeatable).
- -n/--no-default-excludes: action="store_true".
- -i/--include-init: action="store_true".
- -s/--scan-strings: action="store_true".
- -j/--workers: type=int, default=DEFAULT_WORKERS (4), metavar="N".
- -m/--max-file-size: type=int, default=DEFAULT_MAX_FILE_BYTES (8 MiB),
  metavar="BYTES".
- -S/--state-dir: default=STATE_DIR_NAME (".cache"), metavar="DIR".
- -C/--cache: argparse.BooleanOptionalAction, default=True.
- -o/--color: choices=("auto", "always", "never"), default="auto".
- -q/--quiet: action="store_true".
- -J/--json (dest="json_output"): action="store_true" - machine-readable JSON
  report on stdout.
- -e/--debug: action="store_true" (DEBUG logging).
- -l/--log-file: default=None, metavar="FILE".
- -v/--version: action="version", version "%(prog)s {VERSION}".
- _EPILOG (literal beginning with a newline; every line shifted two spaces
  right here):
  examples:
    %(prog)s                        dry-run on the current directory (preview + diff)
    %(prog)s src/ app.py            report unused imports in a tree and in one file
    %(prog)s src/ -q --check        CI gate: exit 1 if removable imports are found
    %(prog)s src/ --apply --backup  clean files, keep originals in the backup dir
    %(prog)s --undo                 revert the most recent --apply session
    %(prog)s src/ -x 'tests/*' -j 8 scan, skipping tests/, with 8 workers
    %(prog)s src/ --json            machine-readable JSON report on stdout

  exit status:
    0    no findings (or successfully applied / undone)
    1    --check found removable unused imports (or --undo had nothing to do)
    2    errors: unreadable/invalid files, write failures, or no valid targets
    130  aborted with Ctrl-C

FUNCTIONAL REQUIREMENTS
- Modes: dry (default; preview with colored diff unless quiet), apply (validated
  in-place rewrites + undo journal + optional backups), check (report only; CI
  gate), undo (revert the most recent apply session).
- main(argv: list[str] | None = None) -> int: parse; args.workers < 1 ->
  parser.error("--workers must be >= 1"); args.max_file_size < 1 ->
  parser.error("--max-file-size must be positive"); show_diff = args.diff when
  given, else (mode == "dry" and not quiet); excludes = tuple(DEFAULT_EXCLUDES)
  + tuple(args.exclude), or only the user globs when --no-default-excludes;
  Config with state_dir=os.path.abspath(args.state_dir), log_level "DEBUG" if
  --debug else "INFO"; setup_logging; --backup with mode != "apply" logs the
  warning "--backup is only meaningful with --apply; ignoring it" and is dropped;
  mode "undo" -> _run_undo(cfg); targets, missing = _resolve_targets(args.paths
  or ["."]); empty targets -> 2; _scan inside try/except KeyboardInterrupt ->
  log "interrupted", return 130. __main__ guard: raise SystemExit(main()).
- Per-file stdout report (suppressed entirely in --json mode; in quiet mode only
  error lines print): error: "{display}  error: {error}" (display bold, "error:"
  red); skipped __init__.py: "- {display} (skipped: __init__.py; use
  --include-init)" dim; clean: "+ {display} (clean)" dim; with findings: header
  "{display}  ({n} removable, {m} skipped)" (display bold, parenthetical dim),
  then one line per finding: "  line {lineno:>5}  {display}  {detail}{ctx}" with
  lineno cyan and display yellow; detail = red "remove '{bound}'" when fixable,
  else yellow "skipped: {reason}"; ctx = two spaces plus a dim "[{context}]"
  when the finding carries a context tag. With show_diff on: blank line,
  colored diff, blank line.
- Summary (skipped in --json mode): blank line, bold "Summary", rows
  "  {label:<{width}}  {value:>6}" with labels "files scanned", "clean files",
  "__init__.py skipped", "files with unused imports", "unused imports found",
  "  ... removable", "  ... skipped (informational)", then "files modified"
  (apply) or "files that would be modified" (dry), then "errors"; width =
  longest label; errors red when nonzero; the two "  ..." rows yellow when
  nonzero.
- JSON output (_print_json, after processing): {"version", "mode",
  "files_scanned", "files_with_unused", "unused_imports", "removable",
  "skipped", "files_modified", "files_to_modify", "errors", "details"} printed
  with json.dumps(..., indent=2); each detail is {"path", "unused", "changed",
  "skipped_init", "error"} where "unused" lists fixable findings as {"name",
  "line", "reason", "context"} and "changed" is true only when new_source was
  written in apply mode; files with errors report "unused": [], "changed":
  false and the error string.
- Exit codes: 0 ok; 1 check found removable imports, or undo had nothing to do;
  2 any file error / missing target / no valid targets; 130 Ctrl-C.
- Undo final line: "undo: {restored} restored, {unchanged} already at original
  state, {changed} skipped (changed), {failed} failed"; exit 2 when any restore
  failed, 1 when restored + unchanged == 0, else 0.
- Logging via setup_logging(level, log_file): logger.remove();
  logger.add(sys.stderr, level=level, format "<dim>{time:HH:mm:ss}</dim> |
  <level>{level:<8}</level> | <level>{message}</level>"); a log file adds a
  DEBUG-level sink with rotation "10 MB" and utf-8 encoding. All logs go to
  stderr, never stdout.

PUBLIC INTERFACE (module top level; exact)
- Constants: VERSION="2.0.0"; STATE_DIR_NAME=".cache"; CACHE_NAME=".cache.json";
  UNDO_NAME=".undo.json"; JOURNAL_KEEP_SESSIONS=10; DEFAULT_WORKERS=4;
  DEFAULT_MAX_FILE_BYTES=8*1024*1024; STR_TYPING_CALLS = frozenset({"cast",
  "TypeVar", "ParamSpec", "TypeVarTuple", "NewType", "NamedTuple", "TypedDict",
  "TypeAliasType"}); _TRY_NODES = (ast.Try, ast.TryStar) when ast.TryStar
  exists, else (ast.Try,).
- DEFAULT_EXCLUDES: tuple[str, ...] = (".git", ".hg", ".svn", "__pycache__",
  ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", ".nox", ".venv",
  "venv", "env", "node_modules", "build", "dist", ".eggs", "site-packages",
  ".idea", ".vscode", STATE_DIR_NAME).
- @dataclass(frozen=True, slots=True) Finding: lineno: int; display: str;
  bound: str; fixable: bool; reason: str | None = None; context: str | None =
  None (context tags: "TYPE_CHECKING", "conditional", "try/except",
  "re-export").
- @dataclass(frozen=True, slots=True) Plan: drop_all: bool; drop_names:
  frozenset[str]; sole: bool.
- @dataclass(slots=True) Analysis: findings: list[Finding]; plans:
  dict[tuple[int, int], Plan] (keyed by (lineno, codepoint column)); property
  removable -> count of fixable findings.
- @dataclass(slots=True) FileResult: path: str; error: str | None = None;
  findings: list[Finding] = []; new_source: str | None = None; diff: str | None
  = None; encoding: str = "utf-8"; sha: str = ""; mtime_ns: int = 0; size: int
  = 0; is_init: bool = False; skipped_init: bool = False.
- @dataclass(slots=True) Totals: scanned, clean, with_issues, found, removable,
  skipped, modified, errors, init_skipped, to_modify (ints, default 0).
- @dataclass(frozen=True, slots=True) Config: mode: str = "dry" (dry|apply|
  check|undo); excludes: tuple[str, ...] = (); include_init: bool = False;
  scan_strings: bool = False; show_diff: bool = False; quiet: bool = False;
  color: str = "auto"; workers: int = DEFAULT_WORKERS; max_file_size: int =
  DEFAULT_MAX_FILE_BYTES; state_dir: str = STATE_DIR_NAME; cache_enabled: bool
  = True; backup: str | None = None; log_file: str | None = None; log_level:
  str = "INFO"; json_output: bool = False.
- @dataclass(slots=True) CacheEntry: sha: str; mtime_ns: int; size: int;
  findings: list[Finding] = []; @dataclass(slots=True) AppliedFile: path: str;
  original_b64: str; original_sha: str; new_sha: str.
- class Style: __slots__ ("enabled",); bold/dim/red/green/yellow/cyan wrap text
  in chr(27) + "[{code}m{text}" + chr(27) + "[0m" when enabled (codes 1, 2, 31,
  32, 33, 36).
- class _UsageVisitor(ast.NodeVisitor), class _ImportRemover(cst.CSTTransformer),
  class AnalysisCache (VERSION = 2), class UndoJournal - see below.
- Functions (exact signatures): atomic_write(path: Path | str, data: bytes) ->
  None; color_enabled(mode: str) -> bool; setup_logging(level: str, log_file:
  str | None) -> None; display_path(path: Path | str) -> str; make_diff(display:
  str, old: str, new: str) -> str; print_diff(diff: str, style: Style) -> None;
  sha256_file(path: Path) -> str; decode_source(data: bytes) -> tuple[str, str];
  analyze_source(source: str, *, is_init: bool, scan_strings: bool) -> Analysis;
  transform_source(source: str, plans: dict[tuple[int, int], Plan]) ->
  tuple[str | None, str | None]; validate_result(new_source: str, *, is_init:
  bool, scan_strings: bool) -> str | None; iter_python_files(targets: list[Path],
  cfg: Config) -> Iterator[Path]; backup_file(path: Path, backup_root: Path) ->
  None; worker_analyze(path_str: str) -> FileResult; _analyze_one; _scan(cfg,
  targets, missing) -> int; _run_undo(cfg: Config) -> int; build_parser() ->
  argparse.ArgumentParser; main(argv: list[str] | None = None) -> int.

ARCHITECTURE & ALGORITHMS
- Analysis (analyze_source): ast.parse; parent map id(child) -> parent; a
  _UsageVisitor pass; used = visitor.used + __all__ exports; line texts from
  io.StringIO(source, newline="").readlines(). Per import statement, in order:
  from __future__ import -> skipped entirely; star import -> one unfixable
  finding (bound "*", reason "star import (never removed)"); noqa (case-
  insensitive substring on any line from lineno to end_lineno) -> unfixable
  "marked with # noqa"; then _import_context walks the ancestors and yields
  (inside_try, inside_other_conditional, inside_type_checking) where a TYPE_
  CHECKING test is an ast.Name "TYPE_CHECKING" or an ast.Attribute whose attr is
  "TYPE_CHECKING": inside try (ast.Try/ast.TryStar) -> one unfixable finding
  PER ALIAS (bound name, reason "inside try/except (possible optional import)",
  context "try/except"); inside a non-TYPE_CHECKING conditional -> per-alias
  unfixable findings (reason "inside conditional block", context
  "conditional"); is_init with a relative from-import (level > 0) -> per-alias
  unfixable findings (reason "relative re-export in __init__.py", context
  "re-export"); otherwise each alias whose bound name is unused is either an
  explicit re-export (from-import with asname == name -> unfixable finding,
  reason "explicit re-export (``as`` alias)", context "re-export") or collected
  as unused. When any are unused: one Plan is stored keyed by (lineno,
  _codepoint_column(line, node.col_offset)) with drop_all = all aliases unused,
  drop_names = frozenset of bound names, sole = _is_sole_statement; each unused
  alias yields a fixable Finding (context "TYPE_CHECKING" when applicable).
  Findings sort by lineno. Bound name: alias.asname, else for plain Import the
  first dotted segment, else the alias name.
- Usage collection (_UsageVisitor): Name nodes in Load/Del contexts; global and
  nonlocal declarations; string annotations (arg annotations, function/async
  returns, AnnAssign annotations) parsed with ast.parse(mode="eval"), falling
  back to the identifier regex [A-Za-z_][A-Za-z0-9_]* on SyntaxError/ValueError/
  RecursionError; calls named cast (first positional arg) or in
  STR_TYPING_CALLS (all args and keyword values) treated as annotations; with
  scan_strings, every string constant contributes regex identifiers.
- Exports (_collect_exports): string constants in values assigned/augmented/
  annotated to __all__, plus string constants in args of .append/.extend/
  .insert attribute calls.
- Rewrite engine (libcst): transform_source parses with cst.parse_module
  (ParserSyntaxError -> (None, "libcst could not parse file: {exc}")), then
  MetadataWrapper(module).visit(_ImportRemover(plans)); unmatched plans log a
  warning ("{} plan(s) did not match an import statement; leaving them
  untouched"); output equal to input -> (None, "transformation produced no
  changes"); else (new_source, None).
- _ImportRemover (METADATA_DEPENDENCIES = (PositionProvider,)): plans are
  matched by the (line, column) of the original import statement via
  PositionProvider; matched keys leave a pending set (property "unmatched").
  leave_Import / leave_ImportFrom: no plan -> unchanged; drop_all (or every
  alias dropped) -> cst.RemoveFromParent() remembering sole; otherwise keep the
  aliases whose cst bound name (_cst_alias_bound: asname name, else the root
  Name of the dotted attribute) is not in drop_names, fixing trailing commas
  (_fix_trailing_comma resets a non-default comma only for unparenthesized
  lists; a shortened parenthesized from-import moves the original trailing
  comma onto the new last alias). leave_SimpleStatementLine: an emptied line
  becomes [Pass()] when the drop was sole, else RemoveFromParent; a line whose
  import was dropped has its last statement's semicolon reset to the sentinel
  default.
- validate_result: compile(new_source, "<unused-imports-transformed>", "exec")
  and re-run analyze_source; must report zero fixable findings; error strings
  "validation failed (compile): {exc}", "validation failed (re-analysis):
  {exc!r}", "validation failed: {n} unused import(s) remain after transform".
- Discovery (iter_python_files): os.walk(onerror=_walk_error) with excluded
  directories pruned in flight; dirnames and filenames processed sorted; explicit
  files must end ".py" (warning "not a Python file, skipping: {p}") and bypass
  exclude filtering; dedupe by os.path.normpath(os.path.abspath(str(path)));
  missing targets log "target not found: {p}"; walk errors log "walk error:
  {exc}". _is_excluded: exact name match; pattern equal to any path component;
  fnmatch.fnmatchcase of the pattern (trailing "/" stripped) against the
  relative posix path, the file name, or any component.
- Cache (AnalysisCache): JSON file {state_dir}/.cache.json shaped {"version": 2,
  "entries": {abspath: {"sha", "mtime_ns", "size", "findings": [...]}}};
  lookup hits when mtime_ns and size match, else re-hashes (sha256 streamed at
  64 KiB) and refreshes the stat fields when the sha matches; save() drops
  entries for nonexistent files and writes json.dumps(..., indent=1) via
  atomic_write only when dirty; unreadable caches are ignored with a warning.
- Scan driver (_scan): no files -> log "no Python files found under the given
  targets", exit 2. Cached entries are reused unless they have findings and the
  mode is apply or show_diff. Pending files go through multiprocessing.Pool(
  processes=cfg.workers, initializer=_worker_init, initargs=(cfg,)).imap(
  worker_analyze, pending, chunk) with chunk = max(1, len(pending) // (workers
  * 4)); workers <= 1 run serially in-process. Successful results (sha set, no
  error, not skipped_init) are cached. Log "analyzing {n} file(s), {m} served
  from cache, with {w} worker(s)" or "all {n} file(s) served from cache". Then
  cache.save(); apply writes; JSON or summary output; exit code.
- Worker (_analyze_one): stat -> "cannot stat file: {exc}"; size > max ->
  "file exceeds --max-file-size ({n} bytes)"; read + decode (tokenize.
  detect_encoding) -> "cannot read/decode file: {exc}"; sha256 of the raw
  bytes; is_init = filename == "__init__.py" -> skipped_init unless
  include_init; SyntaxError -> "syntax error (line {n}): {msg}"; ValueError/
  RecursionError/MemoryError -> "cannot parse file: {exc!r}"; then
  _finish_analysis runs transform_source + validate_result and attaches
  new_source and (when show_diff) the diff (make_diff with fromfile
  "a/{display}", tofile "b/{display}"). worker_analyze never raises: any
  exception is logged with its traceback (logger.opt(exception=True).error(
  "internal error while analyzing {}", path_str)) and becomes FileResult(error
  "internal error: {exc!r}").
- Apply (_apply_results): candidates = results with new_source; empty -> log
  "nothing to write". Per candidate: re-read original bytes ("cannot read {p}
  before writing: {exc}"), encode new_source with the detected encoding ("cannot
  re-encode {p}: {exc}"), optional backup (backup_file copies with copy2 under
  backup root mirroring the absolute path; failure -> "backup failed for {p}:
  {exc}"), atomic_write ("write failed for {p}: {exc}"); success increments
  modified, logs "cleaned {p}", records AppliedFile(path, base64 original,
  sha256 original, sha256 new) and refreshes the cache entry with empty
  findings. Backup root = DIR when given else {state_dir}/backup plus a
  strftime("%Y%m%d-%H%M%S") subdirectory. After writes log "{n} file(s)
  written; undo journal updated (--undo reverts)" and "originals backed up
  under {dir}".
- Undo journal: {"sessions": [{"time": strftime("%Y-%m-%dT%H:%M:%S"), "files":
  [asdict(AppliedFile)...]}...]} at {state_dir}/.undo.json, indent=1, atomic;
  keep at most JOURNAL_KEEP_SESSIONS sessions; an empty journal file is
  removed. _run_undo: empty -> warning "nothing to undo: the journal is empty",
  exit 1; for the last session per record: missing file -> warning "undo: {p}
  no longer exists, skipping"; current sha256 == recorded new_sha ->
  atomic_write of the base64-decoded original, cache.drop, log "restored {p}";
  == original_sha -> already unchanged; else warning "undo: {p} changed since
  --apply, skipping"; failed restores keep their records; a fully consumed
  session is dropped.

EDGE CASES & ERROR HANDLING
- Never touched: __future__ imports, star imports, noqa-marked imports, imports
  inside try/except or other conditionals, relative re-exports in __init__.py,
  explicit re-exports. TYPE_CHECKING-guarded imports are still removable but
  tagged with the "TYPE_CHECKING" context. __init__.py files are skipped unless
  --include-init (counted as init_skipped).
- Sole statement of an indented block becomes "pass" instead of disappearing.
- Per-file failures (missing, oversized, undecodable, unparsable, libcst parse
  errors, worker crashes) never abort the run; they are counted as errors and
  force exit code 2.
- atomic_write(path, data): create parent directories, mkstemp in the target
  directory (prefix ".{name}.", suffix ".tmp"), write + flush + fsync,
  os.replace; unlink the temp file on any failure and re-raise.
- Undo restores only files whose current sha256 equals the recorded post-apply
  sha256; everything else is skipped safely.
- KeyboardInterrupt: the pool run logs "interrupted - shutting down workers"
  and re-raises; main catches it, logs "interrupted", returns 130.
- Encoding: decode honors BOM/PEP 263; re-encode uses the same detected
  encoding; encode failures are per-file errors. _codepoint_column converts ast
  byte columns to codepoint columns for plan keys.
- display_path falls back to the original string outside the CWD.

NON-FUNCTIONAL
- Determinism: sorted directory iteration, findings sorted by lineno, libcst
  preserves all other formatting; repeated runs produce identical output.
- Performance: parallel analysis via imap with adaptive chunksize; sha256
  streamed at 64 KiB; cache short-circuits on mtime_ns + size before hashing.
- Portability: stdlib plus libcst (+ optional loguru with a stdlib fallback);
  runs on Termux and Linux; color auto-disabled on non-TTY, under NO_COLOR, or
  TERM=dumb (color_enabled); --color always/never override."""

from __future__ import annotations
import argparse
import ast
import base64
import contextlib
from dataclasses import asdict, dataclass, field, replace
import difflib
import fnmatch
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
import tokenize
from typing import Any, Iterator

import libcst as cst
from libcst.metadata import MetadataWrapper, PositionProvider


# ---------------------------------------------------------------------------
# Optional loguru import with a small stdlib-logging fallback
# ---------------------------------------------------------------------------
try:
    from loguru import logger
except ImportError:  # pragma: no cover - fallback path
    import logging
    import re as _re

    class _FallbackLogger:
        _lg: logging.Logger | None = None

        def __init__(self, exc_info: bool = False) -> None:
            self._exc_info = exc_info
            if _FallbackLogger._lg is None:
                lg = logging.getLogger("unused-imports")
                if not lg.handlers:
                    h = logging.StreamHandler()
                    h.setFormatter(logging.Formatter("%(levelname)-8s | %(message)s"))
                    lg.addHandler(h)
                lg.setLevel(logging.INFO)
                _FallbackLogger._lg = lg
            self._lg = _FallbackLogger._lg

        def remove(self, *a: Any, **k: Any) -> None:
            pass

        def add(self, *a: Any, **k: Any) -> None:
            pass

        def opt(self, exception: bool = False, **kwargs: Any) -> _FallbackLogger:
            return _FallbackLogger(exc_info=exception)

        def _emit(self, level: str, msg: str, args: list[Any]) -> None:
            text = msg.format(*args) if args else msg
            text = _re.sub(r"<[^>]+>", "", text)
            getattr(self._lg, level)(text, exc_info=self._exc_info)

        def debug(self, msg: str, *a: Any, **k: Any) -> None:
            self._emit("debug", msg, a)

        def info(self, msg: str, *a: Any, **k: Any) -> None:
            self._emit("info", msg, a)

        def warning(self, msg: str, *a: Any, **k: Any) -> None:
            self._emit("warning", msg, a)

        def error(self, msg: str, *a: Any, **k: Any) -> None:
            self._emit("error", msg, a)

    logger = _FallbackLogger()


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
VERSION: str = "2.0.0"

STATE_DIR_NAME: str = ".cache"
CACHE_NAME: str = ".cache.json"
UNDO_NAME: str = ".undo.json"
JOURNAL_KEEP_SESSIONS: int = 10
DEFAULT_WORKERS: int = 4
DEFAULT_MAX_FILE_BYTES: int = 8 * 1024 * 1024

DEFAULT_EXCLUDES: tuple[str, ...] = (
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "build",
    "dist",
    ".eggs",
    "site-packages",
    ".idea",
    ".vscode",
    STATE_DIR_NAME,
)

STR_TYPING_CALLS = frozenset({
    "cast",
    "TypeVar",
    "ParamSpec",
    "TypeVarTuple",
    "NewType",
    "NamedTuple",
    "TypedDict",
    "TypeAliasType",
})

_TRY_NODES: tuple[type, ...] = (ast.Try, ast.TryStar) if hasattr(ast, "TryStar") else (ast.Try,)

_EPILOG: str = """
examples:
  %(prog)s                        dry-run on the current directory (preview + diff)
  %(prog)s src/ app.py            report unused imports in a tree and in one file
  %(prog)s src/ -q --check        CI gate: exit 1 if removable imports are found
  %(prog)s src/ --apply --backup  clean files, keep originals in the backup dir
  %(prog)s --undo                 revert the most recent --apply session
  %(prog)s src/ -x 'tests/*' -j 8 scan, skipping tests/, with 8 workers
  %(prog)s src/ --json            machine-readable JSON report on stdout

exit status:
  0    no findings (or successfully applied / undone)
  1    --check found removable unused imports (or --undo had nothing to do)
  2    errors: unreadable/invalid files, write failures, or no valid targets
  130  aborted with Ctrl-C
"""


# ---------------------------------------------------------------------------
# Atomic write helper (replaces the external ``dh`` dependency)
# ---------------------------------------------------------------------------
def atomic_write(path: Path | str, data: bytes) -> None:
    """Write *data* to *path* atomically (write-temp, fsync, os.replace)."""
    import tempfile

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------------------
# Styling
# ---------------------------------------------------------------------------
class Style:
    __slots__ = ("enabled",)

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.enabled else text

    def bold(self, t: Any) -> str:
        return self._wrap("1", t)

    def dim(self, t: Any) -> str:
        return self._wrap("2", t)

    def red(self, t: Any) -> str:
        return self._wrap("31", t)

    def green(self, t: Any) -> str:
        return self._wrap("32", t)

    def yellow(self, t: Any) -> str:
        return self._wrap("33", t)

    def cyan(self, t: Any) -> str:
        return self._wrap("36", t)


def color_enabled(mode: str) -> bool:
    if mode == "always":
        return True
    if mode == "never":
        return False
    if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb":
        return False
    return sys.stdout.isatty()


def setup_logging(level: str, log_file: str | None) -> None:
    logger.remove()
    logger.add(
        sys.stderr,
        level=level,
        format="<dim>{time:HH:mm:ss}</dim> | <level>{level:<8}</level> | <level>{message}</level>",
    )
    if log_file:
        logger.add(log_file, level="DEBUG", rotation="10 MB", encoding="utf-8")


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------
def display_path(path: Path | str) -> str:
    try:
        return str(Path(path).relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def make_diff(display: str, old: str, new: str) -> str:
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True), fromfile=f"a/{display}", tofile=f"b/{display}"
        )
    )


def print_diff(diff: str, style: Style) -> None:
    for line in diff.splitlines():
        if line.startswith(("--- ", "+++ ")):
            print(style.bold(line))
        elif line.startswith("@@"):
            print(style.cyan(line))
        elif line.startswith("+"):
            print(style.green(line))
        elif line.startswith("-"):
            print(style.red(line))
        else:
            print(line)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def decode_source(data: bytes) -> tuple[str, str]:
    encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    return data.decode(encoding), encoding


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Finding:
    lineno: int
    display: str
    bound: str
    fixable: bool
    reason: str | None = None
    context: str | None = None  # "TYPE_CHECKING", "conditional", "try/except", "re-export"


@dataclass(frozen=True, slots=True)
class Plan:
    drop_all: bool
    drop_names: frozenset[str]
    sole: bool


@dataclass(slots=True)
class Analysis:
    findings: list[Finding] = field(default_factory=list)
    plans: dict[tuple[int, int], Plan] = field(default_factory=dict)

    @property
    def removable(self) -> int:
        return sum(1 for item in self.findings if item.fixable)


@dataclass(slots=True)
class FileResult:
    path: str
    error: str | None = None
    findings: list[Finding] = field(default_factory=list)
    new_source: str | None = None
    diff: str | None = None
    encoding: str = "utf-8"
    sha: str = ""
    mtime_ns: int = 0
    size: int = 0
    is_init: bool = False
    skipped_init: bool = False


@dataclass(slots=True)
class Totals:
    scanned: int = 0
    clean: int = 0
    with_issues: int = 0
    found: int = 0
    removable: int = 0
    skipped: int = 0
    modified: int = 0
    errors: int = 0
    init_skipped: int = 0
    to_modify: int = 0


@dataclass(frozen=True, slots=True)
class Config:
    mode: str = "dry"
    excludes: tuple[str, ...] = ()
    include_init: bool = False
    scan_strings: bool = False
    show_diff: bool = False
    quiet: bool = False
    color: str = "auto"
    workers: int = DEFAULT_WORKERS
    max_file_size: int = DEFAULT_MAX_FILE_BYTES
    state_dir: str = STATE_DIR_NAME
    cache_enabled: bool = True
    backup: str | None = None
    log_file: str | None = None
    log_level: str = "INFO"
    json_output: bool = False


@dataclass(slots=True)
class CacheEntry:
    sha: str
    mtime_ns: int
    size: int
    findings: list[Finding] = field(default_factory=list)


@dataclass(slots=True)
class AppliedFile:
    path: str
    original_b64: str
    original_sha: str
    new_sha: str


# ---------------------------------------------------------------------------
# AST usage visitor (with string-annotation support)
# ---------------------------------------------------------------------------
class _UsageVisitor(ast.NodeVisitor):
    __slots__ = ("scan_strings", "used")

    def __init__(self, scan_strings: bool) -> None:
        self.scan_strings = scan_strings
        self.used: set[str] = set()

    # ---- helpers ---------------------------------------------------------
    def _add_text(self, text: str) -> None:
        try:
            parsed = ast.parse(text.strip(), mode="eval")
        except (SyntaxError, ValueError, RecursionError):
            self.used.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text))
            return
        for child in ast.walk(parsed):
            if isinstance(child, ast.Name):
                self.used.add(child.id)

    def _add_annotation(self, node: ast.AST | None) -> None:
        if node is None:
            return
        for child in ast.walk(node):
            if isinstance(child, ast.Constant) and isinstance(child.value, str):
                self._add_text(child.value)

    # ---- visitors --------------------------------------------------------
    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Load, ast.Del)):
            self.used.add(node.id)

    def visit_Global(self, node: ast.Global) -> None:
        self.used.update(node.names)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self.used.update(node.names)

    def visit_arg(self, node: ast.arg) -> None:
        self._add_annotation(node.annotation)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._add_annotation(node.returns)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._add_annotation(node.returns)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._add_annotation(node.annotation)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Attribute):
            target = func.attr
        elif isinstance(func, ast.Name):
            target = func.id
        else:
            target = ""
        if target == "cast":
            if node.args:
                self._add_annotation(node.args[0])
        elif target in STR_TYPING_CALLS:
            for arg in node.args:
                self._add_annotation(arg)
            for kw in node.keywords:
                self._add_annotation(kw.value)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if self.scan_strings and isinstance(node.value, str):
            self.used.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", node.value))
        self.generic_visit(node)


# ---------------------------------------------------------------------------
# AST helpers
# ---------------------------------------------------------------------------
def _collect_exports(tree: ast.AST) -> set[str]:
    exports: set[str] = set()
    for node in ast.walk(tree):
        targets = value = None
        if isinstance(node, ast.Assign):
            targets, value = tuple(node.targets), node.value
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets, value = (node.target,), node.value
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {"append", "extend", "insert"}:
                for arg in node.args:
                    for child in ast.walk(arg):
                        if isinstance(child, ast.Constant) and isinstance(child.value, str):
                            exports.add(child.value)
            continue
        if targets is None or value is None:
            continue
        if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
            for child in ast.walk(value):
                if isinstance(child, ast.Constant) and isinstance(child.value, str):
                    exports.add(child.value)
    return exports


def _build_parents(tree: ast.AST) -> dict[int, ast.AST]:
    parents: dict[int, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[id(child)] = parent
    return parents


def _inside_try(node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    current = parents.get(id(node))
    while current is not None:
        if isinstance(current, _TRY_NODES):
            return True
        current = parents.get(id(current))
    return False


def _is_type_checking_test(node: ast.AST) -> bool:
    if isinstance(node, ast.Name) and node.id == "TYPE_CHECKING":
        return True
    return bool(isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING")


def _import_context(node: ast.AST, parents: dict[int, ast.AST]) -> tuple[bool, bool, bool]:
    """Return (inside_try, inside_other_conditional, inside_type_checking)."""
    inside_try = inside_conditional = inside_tc = False
    current = parents.get(id(node))
    while current is not None:
        if isinstance(current, _TRY_NODES):
            inside_try = True
        elif isinstance(current, ast.If):
            if _is_type_checking_test(current.test):
                inside_tc = True
            else:
                inside_conditional = True
        current = parents.get(id(current))
    return inside_try, inside_conditional, inside_tc


def _containing_body(node: ast.AST, parents: dict[int, ast.AST]) -> list | None:
    parent = parents.get(id(node))
    if parent is None:
        return None
    for _, value in ast.iter_fields(parent):
        if isinstance(value, list) and any(item is node for item in value):
            return value
    return None


def _is_sole_statement(node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    parent = parents.get(id(node))
    if parent is None or isinstance(parent, ast.Module):
        return False
    body = _containing_body(node, parents)
    return body is not None and len(body) == 1


def _import_display(node: ast.Import | ast.ImportFrom) -> str:
    parts = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            parts.append(alias.name if not alias.asname else f"{alias.name} as {alias.asname}")
        return "import " + ", ".join(parts)
    prefix = "." * node.level + (node.module or "")
    for alias in node.names:
        name = "*" if alias.name == "*" else alias.name
        parts.append(name if not alias.asname else f"{name} as {alias.asname}")
    return f"from {prefix} import {', '.join(parts)}"


def _alias_bound(node: ast.Import | ast.ImportFrom, alias: ast.alias) -> str:
    if alias.asname:
        return alias.asname
    if isinstance(node, ast.Import):
        return alias.name.split(".")[0]
    return alias.name


def _is_explicit_reexport(node: ast.AST, alias: ast.alias) -> bool:
    """``from x import y as y`` is a deliberate PEP 484 re-export."""
    return isinstance(node, ast.ImportFrom) and alias.asname is not None and alias.asname == alias.name


def _line_texts(source: str) -> list[str]:
    return io.StringIO(source, newline="").readlines()


def _codepoint_column(line: str, byte_offset: int) -> int:
    return len(line.encode("utf-8")[:byte_offset].decode("utf-8", errors="ignore"))


def _has_noqa(line_texts: list[str], node: ast.AST) -> bool:
    end = getattr(node, "end_lineno", None) or node.lineno
    return any("noqa" in line.lower() for line in line_texts[node.lineno - 1 : end])


# ---------------------------------------------------------------------------
# Core analysis
# ---------------------------------------------------------------------------
def analyze_source(source: str, *, is_init: bool, scan_strings: bool) -> Analysis:
    tree = ast.parse(source)
    parents = _build_parents(tree)

    visitor = _UsageVisitor(scan_strings)
    visitor.visit(tree)
    used = visitor.used | _collect_exports(tree)

    line_texts = _line_texts(source)
    analysis = Analysis()

    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        # Skip __future__ imports entirely
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue

        display = _import_display(node)

        # Star imports are never touched
        if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
            analysis.findings.append(Finding(node.lineno, display, "*", False, "star import (never removed)"))
            continue

        # noqa
        if _has_noqa(line_texts, node):
            analysis.findings.append(Finding(node.lineno, display, "", False, "marked with # noqa"))
            continue

        inside_try, inside_conditional, inside_tc = _import_context(node, parents)

        # Optional / conditional imports are kept untouched
        if inside_try:
            for alias in node.names:
                analysis.findings.append(
                    Finding(
                        node.lineno,
                        display,
                        _alias_bound(node, alias),
                        False,
                        "inside try/except (possible optional import)",
                        "try/except",
                    )
                )
            continue
        if inside_conditional:
            for alias in node.names:
                analysis.findings.append(
                    Finding(
                        node.lineno,
                        display,
                        _alias_bound(node, alias),
                        False,
                        "inside conditional block",
                        "conditional",
                    )
                )
            continue

        # __init__.py relative re-exports
        if is_init and isinstance(node, ast.ImportFrom) and node.level > 0:
            for alias in node.names:
                analysis.findings.append(
                    Finding(
                        node.lineno,
                        display,
                        _alias_bound(node, alias),
                        False,
                        "relative re-export in __init__.py",
                        "re-export",
                    )
                )
            continue

        # Decide which aliases are unused
        unused: list[ast.alias] = []
        for alias in node.names:
            bound = _alias_bound(node, alias)
            if bound in used:
                continue
            # Explicit ``from x import y as y`` is a deliberate re-export
            if _is_explicit_reexport(node, alias):
                analysis.findings.append(
                    Finding(node.lineno, display, bound, False, "explicit re-export (``as`` alias)", "re-export")
                )
                continue
            unused.append(alias)

        if not unused:
            continue

        drop_names = frozenset(_alias_bound(node, alias) for alias in unused)
        drop_all = len(unused) == len(node.names)
        sole = _is_sole_statement(node, parents)
        line = line_texts[node.lineno - 1]
        key = (node.lineno, _codepoint_column(line, node.col_offset))
        analysis.plans[key] = Plan(drop_all=drop_all, drop_names=drop_names, sole=sole)
        context = "TYPE_CHECKING" if inside_tc else None
        for alias in unused:
            analysis.findings.append(Finding(node.lineno, display, _alias_bound(node, alias), True, None, context))

    analysis.findings.sort(key=lambda item: item.lineno)
    return analysis


# ---------------------------------------------------------------------------
# libcst transformation
# ---------------------------------------------------------------------------
def _cst_alias_bound(alias: cst.ImportAlias) -> str:
    if alias.asname is not None:
        name = alias.asname.name
        return name.value if isinstance(name, cst.Name) else ""
    node = alias.name
    while isinstance(node, cst.Attribute):
        node = node.value
    return node.value if isinstance(node, cst.Name) else ""


def _fix_trailing_comma(kept: list, *, parenthesized: bool) -> list:
    if parenthesized or not kept:
        return kept
    last = kept[-1]
    if last.comma is not cst.MaybeSentinel.DEFAULT:
        kept[-1] = last.with_changes(comma=cst.MaybeSentinel.DEFAULT)
    return kept


class _ImportRemover(cst.CSTTransformer):
    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, plans: dict[tuple[int, int], Plan]) -> None:
        self._plans = plans
        self._pending = set(plans)
        self._sole_drop = False
        self._dropped_here = False

    @property
    def unmatched(self) -> int:
        return len(self._pending)

    def on_visit_SimpleStatementLine(self, node: cst.CSTNode) -> None:  # noqa: N802
        self._sole_drop = False
        self._dropped_here = False
        return None

    def _match(self, original_node: cst.CSTNode):
        position = self.get_metadata(PositionProvider, original_node)
        key = (position.start.line, position.start.column)
        plan = self._plans.get(key)
        if plan is not None:
            self._pending.discard(key)
        return plan

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import) -> cst.CSTNode:  # noqa: N802
        plan = self._match(original_node)
        if plan is None:
            return updated_node
        if plan.drop_all:
            self._sole_drop = plan.sole
            self._dropped_here = True
            return cst.RemoveFromParent()
        kept = [a for a in updated_node.names if _cst_alias_bound(a) not in plan.drop_names]
        if not kept:
            self._sole_drop = plan.sole
            self._dropped_here = True
            return cst.RemoveFromParent()
        return updated_node.with_changes(names=_fix_trailing_comma(kept, parenthesized=False))

    def leave_ImportFrom(self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom) -> cst.CSTNode:  # noqa: N802
        plan = self._match(original_node)
        if plan is None or isinstance(updated_node.names, cst.ImportStar):
            return updated_node
        if plan.drop_all:
            self._sole_drop = plan.sole
            self._dropped_here = True
            return cst.RemoveFromParent()
        names = list(updated_node.names)
        kept = [a for a in names if _cst_alias_bound(a) not in plan.drop_names]
        if not kept:
            self._sole_drop = plan.sole
            self._dropped_here = True
            return cst.RemoveFromParent()
        parenthesized = isinstance(updated_node.lpar, cst.LeftParen)
        if len(kept) < len(names) and kept[-1] is not names[-1]:
            kept[-1] = kept[-1].with_changes(comma=names[-1].comma)
        return updated_node.with_changes(names=_fix_trailing_comma(kept, parenthesized=parenthesized))

    def leave_SimpleStatementLine(
        self, original_node: cst.SimpleStatementLine, updated_node: cst.SimpleStatementLine
    ) -> cst.CSTNode:  # noqa: N802
        body = updated_node.body
        if not body:
            if self._sole_drop:
                return updated_node.with_changes(body=[cst.Pass()])
            return cst.RemoveFromParent()
        if self._dropped_here:
            last = body[-1]
            body = [*body[:-1], last.with_changes(semicolon=cst.MaybeSentinel.DEFAULT)]
        return updated_node.with_changes(body=body)


def transform_source(source: str, plans: dict[tuple[int, int], Plan]) -> tuple[str | None, str | None]:
    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        return None, f"libcst could not parse file: {exc}"
    remover = _ImportRemover(plans)
    new_module = MetadataWrapper(module).visit(remover)
    if remover.unmatched:
        logger.warning("{} plan(s) did not match an import statement; leaving them untouched", remover.unmatched)
    new_source = new_module.code
    if new_source == source:
        return None, "transformation produced no changes"
    return new_source, None


def validate_result(new_source: str, *, is_init: bool, scan_strings: bool) -> str | None:
    try:
        compile(new_source, "<unused-imports-transformed>", "exec")
    except (SyntaxError, ValueError) as exc:
        return f"validation failed (compile): {exc}"
    try:
        recheck = analyze_source(new_source, is_init=is_init, scan_strings=scan_strings)
    except (SyntaxError, ValueError, RecursionError) as exc:
        return f"validation failed (re-analysis): {exc!r}"
    remaining = [f for f in recheck.findings if f.fixable]
    if remaining:
        return f"validation failed: {len(remaining)} unused import(s) remain after transform"
    return None


# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------
def _is_excluded(rel_posix: str, name: str, excludes: tuple[str, ...]) -> bool:
    if name in excludes:
        return True
    parts = rel_posix.split("/")
    for pattern in excludes:
        if pattern in parts:
            return True
        cleaned = pattern.rstrip("/")
        if not cleaned:
            continue
        if fnmatch.fnmatchcase(rel_posix, cleaned):
            return True
        if fnmatch.fnmatchcase(name, cleaned):
            return True
        if any(fnmatch.fnmatchcase(part, cleaned) for part in parts):
            return True
    return False


def _walk_error(exc: OSError) -> None:
    logger.warning("walk error: {}", exc)


def iter_python_files(targets: list[Path], cfg: Config) -> Iterator[Path]:
    seen: set[str] = set()

    def dedupe(path: Path) -> Path | None:
        key = os.path.normpath(os.path.abspath(str(path)))
        if key in seen:
            return None
        seen.add(key)
        return path

    for target in targets:
        try:
            if target.is_file():
                if target.suffix != ".py":
                    logger.warning("not a Python file, skipping: {}", display_path(target))
                    continue
                unique = dedupe(target)
                if unique is not None:
                    yield unique
                continue
            if not target.is_dir():
                logger.error("target not found: {}", target)
                continue
            for dirpath, dirnames, filenames in os.walk(target, onerror=_walk_error):
                dirpath_p = Path(dirpath)
                rel_dir = dirpath_p.relative_to(target)
                dirnames[:] = [
                    n for n in sorted(dirnames) if not _is_excluded((rel_dir / n).as_posix(), n, cfg.excludes)
                ]
                for filename in sorted(filenames):
                    if not filename.endswith(".py"):
                        continue
                    rel = (rel_dir / filename).as_posix()
                    if _is_excluded(rel, filename, cfg.excludes):
                        continue
                    unique = dedupe(dirpath_p / filename)
                    if unique is not None:
                        yield unique
        except OSError as exc:
            logger.error("cannot access {}: {}", target, exc)


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------
def _finding_from_json(raw: dict) -> Finding:
    return Finding(
        lineno=raw["lineno"],
        display=raw["display"],
        bound=raw["bound"],
        fixable=raw["fixable"],
        reason=raw.get("reason"),
        context=raw.get("context"),
    )


def _finding_to_json(item: Finding) -> dict:
    return {
        "lineno": item.lineno,
        "display": item.display,
        "bound": item.bound,
        "fixable": item.fixable,
        "reason": item.reason,
        "context": item.context,
    }


class AnalysisCache:
    VERSION = 2

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.entries: dict[str, dict] = {}
        self.dirty = False
        if path is not None and path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if payload.get("version") == self.VERSION:
                    self.entries = payload.get("entries", {})
            except (OSError, ValueError, AttributeError) as exc:
                logger.warning("ignoring unreadable cache {}: {}", path, exc)

    def lookup(self, path_str: str) -> CacheEntry | None:
        raw = self.entries.get(path_str)
        if raw is None:
            return None
        try:
            stats = os.stat(path_str)
        except OSError:
            return None
        if raw.get("mtime_ns") == stats.st_mtime_ns and raw.get("size") == stats.st_size:
            return self._to_entry(raw)
        digest = sha256_file(Path(path_str))
        if digest == raw.get("sha"):
            raw["mtime_ns"] = stats.st_mtime_ns
            raw["size"] = stats.st_size
            self.dirty = True
            return self._to_entry(raw)
        return None

    @staticmethod
    def _to_entry(raw: dict) -> CacheEntry:
        return CacheEntry(
            sha=raw["sha"],
            mtime_ns=raw["mtime_ns"],
            size=raw["size"],
            findings=[_finding_from_json(item) for item in raw.get("findings", [])],
        )

    def store(self, path_str: str, sha: str, mtime_ns: int, size: int, findings: list[Finding]) -> None:
        self.entries[path_str] = {
            "sha": sha,
            "mtime_ns": mtime_ns,
            "size": size,
            "findings": [_finding_to_json(item) for item in findings],
        }
        self.dirty = True

    def drop(self, path_str: str) -> None:
        if path_str in self.entries:
            del self.entries[path_str]
            self.dirty = True

    def save(self) -> None:
        if self.path is None or not self.dirty:
            return
        self.entries = {k: v for k, v in self.entries.items() if os.path.exists(k)}
        payload = {"version": self.VERSION, "entries": self.entries}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.path, json.dumps(payload, indent=1).encode("utf-8"))
            self.dirty = False
        except OSError as exc:
            logger.warning("could not save cache {}: {}", self.path, exc)


# ---------------------------------------------------------------------------
# Undo journal
# ---------------------------------------------------------------------------
class UndoJournal:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.sessions: list[dict] = []

    @classmethod
    def load(cls, path: Path) -> "UndoJournal":
        journal = cls(path)
        if path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    journal.sessions = payload.get("sessions", [])
            except (OSError, ValueError, AttributeError) as exc:
                logger.warning("ignoring unreadable undo journal {}: {}", path, exc)
        return journal

    def record(self, applied: list[AppliedFile]) -> None:
        self.sessions.append({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "files": [asdict(item) for item in applied]})
        del self.sessions[:-JOURNAL_KEEP_SESSIONS]
        self.save()

    def drop_last(self) -> None:
        if self.sessions:
            self.sessions.pop()
            self.save()

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.sessions:
                payload = json.dumps({"sessions": self.sessions}, indent=1)
                atomic_write(self.path, payload.encode("utf-8"))
            elif self.path.exists():
                self.path.unlink()
        except OSError as exc:
            logger.warning("could not save undo journal {}: {}", self.path, exc)


# ---------------------------------------------------------------------------
# Backup helper
# ---------------------------------------------------------------------------
def backup_file(path: Path, backup_root: Path) -> None:
    relative = path.resolve().as_posix().lstrip("/")
    destination = backup_root / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, destination)


# ---------------------------------------------------------------------------
# Worker plumbing
# ---------------------------------------------------------------------------
_CFG: Config | None = None


def _worker_init(cfg: Config) -> None:
    global _CFG
    _CFG = cfg
    setup_logging(cfg.log_level, cfg.log_file)


def _worker_cfg() -> Config:
    assert _CFG is not None, "worker was not initialised"
    return _CFG


def worker_analyze(path_str: str) -> FileResult:
    try:
        return _analyze_one(path_str)
    except Exception as exc:  # noqa: BLE001 - we want to survive any worker error
        logger.opt(exception=True).error("internal error while analyzing {}", path_str)
        return FileResult(path=path_str, error=f"internal error: {exc!r}")


def _analyze_one(path_str: str) -> FileResult:
    cfg = _worker_cfg()
    result = FileResult(path=path_str)
    try:
        stats = os.stat(path_str)
    except OSError as exc:
        result.error = f"cannot stat file: {exc}"
        logger.error("{}: {}", display_path(path_str), result.error)
        return result
    result.size = stats.st_size
    result.mtime_ns = stats.st_mtime_ns
    if stats.st_size > cfg.max_file_size:
        result.error = f"file exceeds --max-file-size ({cfg.max_file_size} bytes)"
        logger.error("{}: {}", display_path(path_str), result.error)
        return result
    try:
        data = Path(path_str).read_bytes()
        source, encoding = decode_source(data)
    except (OSError, SyntaxError, ValueError, LookupError) as exc:
        result.error = f"cannot read/decode file: {exc}"
        logger.error("{}: {}", display_path(path_str), result.error)
        return result
    result.sha = hashlib.sha256(data).hexdigest()
    result.encoding = encoding
    result.is_init = Path(path_str).name == "__init__.py"
    if result.is_init and not cfg.include_init:
        result.skipped_init = True
        return result
    try:
        analysis = analyze_source(source, is_init=result.is_init, scan_strings=cfg.scan_strings)
    except SyntaxError as exc:
        result.error = f"syntax error (line {exc.lineno}): {exc.msg}"
    except (ValueError, RecursionError, MemoryError) as exc:
        result.error = f"cannot parse file: {exc!r}"
    else:
        return _finish_analysis(cfg, result, source, analysis)
    logger.error("{}: {}", display_path(path_str), result.error)
    return result


def _finish_analysis(cfg: Config, result: FileResult, source: str, analysis: Analysis) -> FileResult:
    result.findings = analysis.findings
    if not analysis.plans:
        return result
    new_source, error = transform_source(source, analysis.plans)
    if error is not None or new_source is None:
        result.error = error or "transformation failed"
        logger.error("{}: {}", display_path(result.path), result.error)
        return result
    error = validate_result(new_source, is_init=result.is_init, scan_strings=cfg.scan_strings)
    if error is not None:
        result.error = error
        logger.error("{}: {}", display_path(result.path), result.error)
        return result
    result.new_source = new_source
    if cfg.show_diff:
        result.diff = make_diff(display_path(result.path), source, new_source)
    return result


def _run_pool(cfg: Config, pending: list[str], chunk: int) -> Iterator[FileResult]:
    from multiprocessing import Pool

    if cfg.workers <= 1:
        _worker_init(cfg)
        yield from map(worker_analyze, pending)
        return
    try:
        with Pool(processes=cfg.workers, initializer=_worker_init, initargs=(cfg,)) as pool:
            yield from pool.imap(worker_analyze, pending, chunk)
    except KeyboardInterrupt:
        logger.error("interrupted - shutting down workers")
        raise


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------
def _resolve_targets(raw_paths: list[str]) -> tuple[list[Path], int]:
    targets: list[Path] = []
    missing = 0
    for raw in raw_paths:
        path = Path(raw)
        try:
            exists = path.exists()
        except OSError as exc:
            exists = False
            logger.error("cannot access {}: {}", raw, exc)
        if not exists:
            logger.error("path does not exist: {}", raw)
            missing += 1
            continue
        targets.append(path)
    return targets, missing


def _report_result(cfg: Config, result: FileResult, totals: Totals, style: Style) -> None:
    totals.scanned += 1
    display = display_path(result.path)

    if result.error is not None:
        totals.errors += 1
        if not cfg.json_output:
            print(style.bold(display) + "  " + style.red("error:") + " " + result.error)
        return
    if result.skipped_init:
        totals.init_skipped += 1
        if not cfg.quiet and not cfg.json_output:
            print(style.dim(f"- {display} (skipped: __init__.py; use --include-init)"))
        return

    fixable = [f for f in result.findings if f.fixable]
    skipped = [f for f in result.findings if not f.fixable]
    totals.found += len(result.findings)
    totals.removable += len(fixable)
    totals.skipped += len(skipped)

    if not result.findings:
        totals.clean += 1
        if not cfg.quiet and not cfg.json_output:
            print(style.dim(f"+ {display} (clean)"))
        return

    totals.with_issues += 1
    if result.new_source is not None or fixable:
        totals.to_modify += 1
    if cfg.quiet or cfg.json_output:
        return

    header = style.bold(display) + style.dim(f"  ({len(fixable)} removable, {len(skipped)} skipped)")
    print(header)
    for item in result.findings:
        if item.fixable:
            detail = style.red(f"remove '{item.bound}'")
        else:
            detail = style.yellow(f"skipped: {item.reason}")
        ctx = f"  {style.dim('[' + item.context + ']')}" if item.context else ""
        print(f"  line {style.cyan(f'{item.lineno:>5}')}  {style.yellow(item.display)}  {detail}{ctx}")
    if cfg.show_diff and result.diff:
        print()
        print_diff(result.diff, style)
        print()


def _print_summary(cfg: Config, totals: Totals, style: Style) -> None:
    rows = [
        ("files scanned", totals.scanned, False),
        ("clean files", totals.clean, False),
        ("__init__.py skipped", totals.init_skipped, False),
        ("files with unused imports", totals.with_issues, False),
        ("unused imports found", totals.found, False),
        ("  ... removable", totals.removable, False),
        ("  ... skipped (informational)", totals.skipped, False),
    ]
    if cfg.mode == "apply":
        rows.append(("files modified", totals.modified, False))
    elif cfg.mode == "dry":
        rows.append(("files that would be modified", totals.to_modify, False))
    rows.append(("errors", totals.errors, True))

    width = max(len(label) for label, _, _ in rows)
    print()
    print(style.bold("Summary"))
    for label, value, is_error in rows:
        number = f"{value:>6}"
        if is_error and value:
            number = style.red(number)
        elif label.startswith("  ...") and value:
            number = style.yellow(number)
        print(f"  {label:<{width}}  {number}")


def _print_json(cfg: Config, results: list[FileResult], totals: Totals) -> None:
    details = []
    for r in results:
        if r.error:
            details.append({
                "path": r.path,
                "unused": [],
                "changed": False,
                "skipped_init": r.skipped_init,
                "error": r.error,
            })
            continue
        unused = [
            {"name": f.bound, "line": f.lineno, "reason": f.reason, "context": f.context}
            for f in r.findings
            if f.fixable
        ]
        details.append({
            "path": r.path,
            "unused": unused,
            "changed": r.new_source is not None and cfg.mode == "apply",
            "skipped_init": r.skipped_init,
            "error": None,
        })
    payload = {
        "version": VERSION,
        "mode": cfg.mode,
        "files_scanned": totals.scanned,
        "files_with_unused": totals.with_issues,
        "unused_imports": totals.found,
        "removable": totals.removable,
        "skipped": totals.skipped,
        "files_modified": totals.modified,
        "files_to_modify": totals.to_modify,
        "errors": totals.errors,
        "details": details,
    }
    print(json.dumps(payload, indent=2))


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------
def _apply_results(cfg: Config, results: list[FileResult], totals: Totals, cache: AnalysisCache) -> None:
    candidates = [item for item in results if item.new_source is not None]
    if not candidates:
        logger.info("nothing to write")
        return
    backup_root: Path | None = None
    if cfg.backup is not None:
        base = Path(cfg.backup) if cfg.backup else Path(cfg.state_dir) / "backup"
        backup_root = base / time.strftime("%Y%m%d-%H%M%S")
    journal = UndoJournal(Path(cfg.state_dir) / UNDO_NAME)
    applied: list[AppliedFile] = []

    for item in candidates:
        path = Path(item.path)
        assert item.new_source is not None
        try:
            original = path.read_bytes()
        except OSError as exc:
            totals.errors += 1
            logger.error("cannot read {} before writing: {}", display_path(item.path), exc)
            continue
        try:
            new_bytes = item.new_source.encode(item.encoding)
        except (UnicodeEncodeError, LookupError) as exc:
            totals.errors += 1
            logger.error("cannot re-encode {}: {}", display_path(item.path), exc)
            continue
        if backup_root is not None:
            try:
                backup_file(path, backup_root)
            except OSError as exc:
                totals.errors += 1
                logger.error("backup failed for {}: {}", display_path(item.path), exc)
                continue
        try:
            atomic_write(path, new_bytes)
        except OSError as exc:
            totals.errors += 1
            logger.error("write failed for {}: {}", display_path(item.path), exc)
            continue
        totals.modified += 1
        logger.info("cleaned {}", display_path(item.path))
        applied.append(
            AppliedFile(
                path=str(path),
                original_b64=base64.b64encode(original).decode("ascii"),
                original_sha=hashlib.sha256(original).hexdigest(),
                new_sha=hashlib.sha256(new_bytes).hexdigest(),
            )
        )
        try:
            stats = path.stat()
            cache.store(item.path, hashlib.sha256(new_bytes).hexdigest(), stats.st_mtime_ns, stats.st_size, [])
        except OSError:
            pass

    if applied:
        journal.record(applied)
        logger.info("{} file(s) written; undo journal updated (--undo reverts)", len(applied))
    if backup_root is not None:
        logger.info("originals backed up under {}", backup_root)


# ---------------------------------------------------------------------------
# Scan driver
# ---------------------------------------------------------------------------
def _scan(cfg: Config, targets: list[Path], missing: int) -> int:
    files = list(iter_python_files(targets, cfg))
    if not files:
        logger.error("no Python files found under the given targets")
        return 2

    cache = AnalysisCache(Path(cfg.state_dir) / CACHE_NAME if cfg.cache_enabled else None)
    style = Style(color_enabled(cfg.color))
    totals = Totals()
    results: list[FileResult] = []
    pending: list[str] = []

    for path in files:
        key = str(path)
        entry = cache.lookup(key)
        if entry is None:
            pending.append(key)
            continue
        if entry.findings and (cfg.mode == "apply" or cfg.show_diff):
            pending.append(key)
        else:
            results.append(
                FileResult(
                    path=key, findings=list(entry.findings), sha=entry.sha, mtime_ns=entry.mtime_ns, size=entry.size
                )
            )

    for result in results:
        _report_result(cfg, result, totals, style)

    if pending:
        logger.info(
            "analyzing {} file(s), {} served from cache, with {} worker(s)", len(pending), len(results), cfg.workers
        )
        chunk = max(1, len(pending) // (cfg.workers * 4))
        for result in _run_pool(cfg, pending, chunk):
            _report_result(cfg, result, totals, style)
            results.append(result)
            if result.sha and result.error is None and not result.skipped_init:
                cache.store(result.path, result.sha, result.mtime_ns, result.size, result.findings)
    elif totals.scanned:
        logger.info("all {} file(s) served from cache", totals.scanned)

    cache.save()

    if cfg.mode == "apply":
        _apply_results(cfg, results, totals, cache)

    if cfg.json_output:
        _print_json(cfg, results, totals)
    else:
        _print_summary(cfg, totals, style)

    if totals.errors + missing:
        return 2
    if cfg.mode == "check" and totals.removable:
        return 1
    return 0


# ---------------------------------------------------------------------------
# Undo driver
# ---------------------------------------------------------------------------
def _run_undo(cfg: Config) -> int:
    journal = UndoJournal.load(Path(cfg.state_dir) / UNDO_NAME)
    if not journal.sessions:
        logger.warning("nothing to undo: the journal is empty")
        return 1
    session = journal.sessions[-1]
    records = list(session.get("files", []))
    cache = AnalysisCache(Path(cfg.state_dir) / CACHE_NAME if cfg.cache_enabled else None)
    restored = unchanged = changed = failed = 0
    remaining: list[dict] = []

    for record in records:
        path = Path(record["path"])
        if not path.exists():
            changed += 1
            logger.warning("undo: {} no longer exists, skipping", record["path"])
            continue
        current = sha256_file(path)
        if current == record["new_sha"]:
            try:
                atomic_write(path, base64.b64decode(record["original_b64"]))
            except (OSError, ValueError) as exc:
                failed += 1
                logger.error("undo: failed to restore {}: {}", display_path(str(path)), exc)
                remaining.append(record)
                continue
            restored += 1
            logger.info("restored {}", display_path(str(path)))
            cache.drop(record["path"])
        elif current == record["original_sha"]:
            unchanged += 1
        else:
            changed += 1
            logger.warning("undo: {} changed since --apply, skipping", display_path(str(path)))

    cache.save()
    if remaining:
        session["files"] = remaining
        journal.save()
    else:
        journal.drop_last()

    print(
        f"undo: {restored} restored, {unchanged} already at original state, "
        f"{changed} skipped (changed), {failed} failed"
    )
    if failed:
        return 2
    if restored + unchanged == 0:
        return 1
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="unused-imports",
        description=(
            "Find unused imports in Python files and (optionally) remove them: "
            "fast ast analysis, lossless libcst rewrites, parallel workers, "
            "result caching, colored diffs, undo journal."
        ),
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "paths", nargs="*", metavar="PATH", help="Python file(s) and/or directory tree(s); default: '.'"
    )

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "-d",
        "--dry-run",
        dest="mode",
        action="store_const",
        const="dry",
        help="preview removals with a colored diff; writes nothing (default)",
    )
    mode.add_argument(
        "-w",
        "--write",
        dest="mode",
        action="store_const",
        const="apply",
        help="remove unused imports in place (validated writes + undo journal)",
    )
    mode.add_argument(
        "-c",
        "--check",
        dest="mode",
        action="store_const",
        const="check",
        help="CI gate: report only; exit 1 when removable unused imports exist",
    )
    mode.add_argument(
        "-u", "--undo", dest="mode", action="store_const", const="undo", help="revert the most recent --apply session"
    )
    parser.set_defaults(mode="dry")

    parser.add_argument(
        "-D",
        "--diff",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="show a colored unified diff (default: on for dry-run)",
    )
    parser.add_argument(
        "-b",
        "--backup",
        nargs="?",
        const="",
        default=None,
        metavar="DIR",
        help="with --apply: copy originals to DIR before modifying",
    )
    parser.add_argument(
        "-x",
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="glob matched against relative paths and path components; repeatable",
    )
    parser.add_argument(
        "-n",
        "--no-default-excludes",
        action="store_true",
        help="do not skip .git, __pycache__, venv, node_modules, ... by default",
    )
    parser.add_argument(
        "-i",
        "--include-init",
        action="store_true",
        help="analyze __init__.py files too (relative re-exports inside are kept)",
    )
    parser.add_argument(
        "-s",
        "--scan-strings",
        action="store_true",
        help="conservative mode: identifiers inside ANY string literal count as usage",
    )
    parser.add_argument(
        "-j",
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        metavar="N",
        help="parallel worker processes (default: %(default)s)",
    )
    parser.add_argument(
        "-m",
        "--max-file-size",
        type=int,
        default=DEFAULT_MAX_FILE_BYTES,
        metavar="BYTES",
        help="skip files larger than this (default: %(default)s)",
    )
    parser.add_argument(
        "-S",
        "--state-dir",
        default=STATE_DIR_NAME,
        metavar="DIR",
        help="directory for cache, undo journal and default backups",
    )
    parser.add_argument(
        "-C",
        "--cache",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="cache analysis results between runs (default: on)",
    )
    parser.add_argument(
        "-o", "--color", choices=("auto", "always", "never"), default="auto", help="colorize output (default: auto)"
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="only errors and the final summary")
    parser.add_argument(
        "-J", "--json", dest="json_output", action="store_true", help="emit a machine-readable JSON report on stdout"
    )
    parser.add_argument("-e", "--debug", action="store_true", help="verbose (DEBUG) logging")
    parser.add_argument("-l", "--log-file", default=None, metavar="FILE", help="also write logs to FILE")
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {VERSION}")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.workers < 1:
        parser.error("--workers must be >= 1")
    if args.max_file_size < 1:
        parser.error("--max-file-size must be positive")

    show_diff = (args.mode == "dry" and not args.quiet) if args.diff is None else args.diff
    excludes = tuple(args.exclude) if args.no_default_excludes else tuple(DEFAULT_EXCLUDES) + tuple(args.exclude)

    cfg = Config(
        mode=args.mode,
        excludes=excludes,
        include_init=args.include_init,
        scan_strings=args.scan_strings,
        show_diff=show_diff,
        quiet=args.quiet,
        color=args.color,
        workers=args.workers,
        max_file_size=args.max_file_size,
        state_dir=os.path.abspath(args.state_dir),
        cache_enabled=args.cache,
        backup=args.backup,
        log_file=args.log_file,
        log_level="DEBUG" if args.debug else "INFO",
        json_output=args.json_output,
    )

    setup_logging(cfg.log_level, cfg.log_file)

    if cfg.backup is not None and cfg.mode != "apply":
        logger.warning("--backup is only meaningful with --apply; ignoring it")
        cfg = replace(cfg, backup=None)

    if cfg.mode == "undo":
        return _run_undo(cfg)

    targets, missing = _resolve_targets(args.paths or ["."])
    if not targets:
        return 2
    try:
        return _scan(cfg, targets, missing)
    except KeyboardInterrupt:
        logger.error("interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
