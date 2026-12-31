#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: zfk.py - a stdlib-only unused-import finder/remover CLI.

PURPOSE & SCOPE
- Implement a single-file Python CLI that scans Python files or directory trees, reports
  unused imports, and optionally removes them in place with validated, formatting-
  preserving rewrites. Targets Linux and Termux/Android (shebang
  "#!/data/data/com.termux/files/usr/bin/env python").
- argparse prog name is "unused-imports" (the file is named zfk.py); VERSION = "2.0.0".
- Zero third-party dependencies: stdlib only - argparse, ast, base64, contextlib,
  difflib, fnmatch, hashlib, io, json, os, re, shutil, stat (imported as stat_module),
  sys, time, tokenize, dataclasses (asdict, dataclass, field, replace), pathlib,
  typing (TYPE_CHECKING, Any; collections.abc Iterator/Sequence under TYPE_CHECKING).
  tempfile and multiprocessing.Pool are imported lazily inside the functions using them.
- Uses pathlib.Path.walk for discovery, so Python 3.12+ is required in practice.

CLI SURFACE (build_parser() -> argparse.ArgumentParser; exact)
- ArgumentParser(prog="unused-imports", description=DESCRIPTION, epilog=_EPILOG,
  formatter_class=argparse.RawDescriptionHelpFormatter).
- DESCRIPTION: "Find unused imports in Python files and (optionally) remove them:
  dependency-free (stdlib only), fast ast analysis, hand-built lossless span rewrites,
  parallel workers, result caching, colored diffs, undo journal."
- Positional: paths, nargs="*", metavar="PATH", help "Python file(s) and/or directory
  tree(s); default: '.'".
- Mutually exclusive mode group, all dest="mode", action="store_const": -d/--dry-run
  const "dry"; -w/--write const "apply"; -c/--check const "check"; -u/--undo const
  "undo"; then parser.set_defaults(mode="dry").
- -D/--diff: argparse.BooleanOptionalAction, default None.
- -b/--backup: nargs="?", const="", default=None, metavar="DIR".
- -e/--exclude: action="append", default=[], metavar="GLOB" (repeatable).
- -n/--no-default-excludes: action="store_true".
- -i/--include-init: action="store_true".
- -s/--scan-strings: action="store_true".
- -j/--workers: type=int, default=DEFAULT_WORKERS, metavar="N".
- -m/--max-file-size: type=int, default=DEFAULT_MAX_FILE_BYTES, metavar="BYTES".
- -S/--state-dir: default=STATE_DIR_NAME, metavar="DIR".
- -C/--cache: argparse.BooleanOptionalAction, default=True.
- -o/--color: choices=("auto", "always", "never"), default="auto".
- -q/--quiet: action="store_true"; -E/--debug: action="store_true".
- -l/--log-file: default=None, metavar="FILE".
- -v/--version: action="version", version="%(prog)s {VERSION}".
- _EPILOG (string literal beginning with a newline, shown verbatim by --help; every
  line below is shifted right by two extra spaces):
  examples:
    %(prog)s                        dry-run on the current directory (preview + diff)
    %(prog)s src/ app.py            report unused imports in a tree and in one file
    %(prog)s src/ -q --check        CI gate: exit 1 if removable unused imports are found
    %(prog)s src/ --apply --backup  clean files, keep originals in the backup dir
    %(prog)s --undo                 revert the most recent --apply session
    %(prog)s src/ -x 'tests/*' -j 8 scan, skipping tests/, with 8 workers

  exit status:
    0    no findings (or successfully applied / undone)
    1    --check found removable unused imports (or --undo had nothing to do)
    2    errors: unreadable/invalid files, write failures, or no valid targets
    130  aborted with Ctrl-C

FUNCTIONAL REQUIREMENTS
- Modes: dry (default; preview with colored diff unless quiet), apply (validated
  in-place rewrites + undo journal + optional backups), check (report only; CI gate),
  undo (revert the most recent apply session).
- main(argv: Sequence[str] | None = None) -> int: parse args; args.workers < 1 ->
  parser.error("--workers must be >= 1"); args.max_file_size < 1 ->
  parser.error("--max-file-size must be positive"); show_diff = args.diff when given,
  else (mode == "dry" and not quiet); excludes = tuple(DEFAULT_EXCLUDES) +
  tuple(args.exclude), or only user globs when --no-default-excludes; build Config with
  state_dir=os.path.abspath(args.state_dir), log_level "DEBUG" if --debug else "INFO";
  setup_logging(...); --backup with mode != "apply" -> warning "--backup is only
  meaningful with --apply; ignoring it" and the option dropped; mode "undo" ->
  _run_undo(cfg); targets = _resolve_targets(args.paths or ["."]); no targets -> 2;
  _scan(...) wrapped in try/except KeyboardInterrupt -> log "interrupted", return 130.
- __main__ guard: raise SystemExit(main()).
- Per-file stdout report (quiet mode prints only the error lines and the summary):
  - error: "{display}  error: {error}" (display bold, "error:" red).
  - skipped __init__.py: "- {display} (skipped: __init__.py; use --include-init)" dim.
  - clean: "+ {display} (clean)" dim.
  - with findings: header "{display}  ({n} removable, {m} skipped)" (display bold,
    parenthetical dim) then one line per finding:
    "  line {lineno:>5}  {display}  {detail}" (lineno cyan, import display yellow;
    detail = red "remove '{bound}'" when fixable, else yellow "skipped: {reason}").
  - when show_diff is on and a diff exists: blank line, colored diff, blank line.
- Summary (stdout): blank line, bold "Summary", rows "  {label:<{width}}  {value:>6}"
  with labels in order "files scanned", "clean files", "__init__.py skipped", "files
  with unused imports", "unused imports found", "  ... removable", "  ... skipped
  (informational)", then "files modified" (apply) or "files that would be modified"
  (dry), then "errors"; width = longest label; errors red when nonzero; the two "  ..."
  rows yellow when nonzero.
- Exit codes: 0 ok; 1 check found removable imports, or undo had nothing to do; 2 any
  file error / missing target / no valid targets; 130 Ctrl-C.
- Undo final line: "undo: {restored} restored, {unchanged} already at original state,
  {changed} skipped (changed), {failed} failed"; exit 2 if failed > 0, 1 if
  restored + unchanged == 0, else 0.
- Logs go to stderr (leveled, timestamped), never stdout.

PUBLIC INTERFACE (module top level; exact)
- Constants: VERSION="2.0.0"; STATE_DIR_NAME=".cache"; CACHE_NAME=".cache.json";
  UNDO_NAME=".undo.json"; JOURNAL_KEEP_SESSIONS=10; DEFAULT_WORKERS=4;
  DEFAULT_MAX_FILE_BYTES=8*1024*1024; log = Log().
- DEFAULT_EXCLUDES: tuple[str, ...] = (".git", ".hg", ".svn", "__pycache__",
  ".mypy_cache", ".pytest_cache", ".ruff_cache", ".afk_cache", ".nox", ".venv", "venv",
  "env", "node_modules", "build", "dist", ".eggs", "site-packages", ".idea", ".vscode",
  STATE_DIR_NAME).
- STR_TYPING_CALLS: frozenset[str] = {"cast", "TypeVar", "ParamSpec", "TypeVarTuple",
  "NewType", "NamedTuple", "TypedDict", "TypeAliasType"}; TRY_NODES = (ast.Try,
  ast.TryStar).
- def color_enabled(mode: str) -> bool - "always" True; "never" False; NO_COLOR in env
  or TERM == "dumb" False; else sys.stdout.isatty().
- def setup_logging(level: str, log_file: str | None) -> None - configure the module
  log with color = sys.stderr.isatty().
- def display_path(path: str | Path) -> str - path relative to CWD when possible.
- def print_diff(diff: str, style: Style) -> None - color "--- "/"+++ " bold, "@@" cyan,
  "+" green, "-" red, context plain.
- def make_diff(display: str, old: str, new: str) -> str - difflib.unified_diff with
  keepends, fromfile "a/{display}", tofile "b/{display}".
- def atomic_write(path: Path, data: bytes) -> None - mkstemp in path.parent (prefix
  ".{name}.", suffix ".tmp"), write+flush+fsync, chmod to S_IMODE of existing file
  (fallback 0o644), os.replace; unlink temp on any failure.
- def sha256_file(path: Path) -> str - SHA-256 streamed in 65536-byte chunks.
- def decode_source(data: bytes) -> tuple[str, str] - tokenize.detect_encoding (BOM /
  PEP 263), returns (text, encoding).
- def analyze_source(source: str, *, is_init: bool, scan_strings: bool) -> Analysis -
  ast-based findings + StmtEdit list; raises SyntaxError/ValueError/RecursionError.
- def transform_source(source: str, edits: list[StmtEdit]) -> tuple[str | None,
  str | None] - span surgery; returns (new_source, None) or (None, error).
- def validate_result(new_source: str, *, is_init: bool, scan_strings: bool) ->
  str | None - compile + re-analyze; None when valid.
- def iter_python_files(targets: Sequence[Path], cfg: Config) -> Iterator[Path] -
  deduplicated .py discovery honoring excludes.
- def backup_file(path: Path, backup_root: Path) -> None - copy2 mirroring the
  absolute path under backup_root.
- def worker_analyze(path_str: str) -> FileResult - pool entry point; never raises.
- def build_parser() -> argparse.ArgumentParser; def main(argv: Sequence[str] | None =
  None) -> int.
- class Log - minimal leveled logger: LEVELS {"DEBUG":10,"INFO":20,"WARNING":30,
  "ERROR":40}, colors {"DEBUG":"2","INFO":"36","WARNING":"33","ERROR":"31"};
  configure(level, file_path, color) uppercases the level (unknown -> 20) and opens an
  append-mode UTF-8 file sink; messages use "{}" slots filled positionally from *args;
  every record is stamped time.strftime("%H:%M:%S") and formatted
  "{stamp} | {name:<8} | {message}"; the file sink is flushed and its OSError swallowed;
  the stderr line is colored via chr(27) + "[2m{stamp}" + chr(27) + "[0m " + chr(27) +
  "[{code}m{name:<8}" + chr(27) + "[0m {message}" when color is on; debug/info/warning/
  error(message, *args) methods.
- class Style - ANSI wrapper returning chr(27) + "[{code}m{text}" + chr(27) + "[0m" when
  enabled else plain text; bold 1, dim 2, red 31, green 32, yellow 33, cyan 36.
- @dataclass(frozen=True, slots=True) Finding: lineno: int; display: str; bound: str;
  fixable: bool; reason: str | None = None.
- @dataclass(frozen=True, slots=True) StmtEdit: start: tuple[int, int]; end:
  tuple[int, int]; aliases: tuple of per-alias ((line,col),(end_line,end_col)) corners;
  alias_bounds: tuple[str, ...]; drop_all: bool; drop_names: frozenset[str];
  sole: bool.
- @dataclass(slots=True) Analysis: findings: list[Finding]; edits: list[StmtEdit];
  property removable -> count of fixable findings.
- @dataclass(slots=True) FileResult: path: str; error: str | None = None; findings:
  list[Finding] = []; new_source: str | None = None; diff: str | None = None;
  encoding: str = "utf-8"; sha: str = ""; mtime_ns: int = 0; size: int = 0;
  is_init: bool = False; skipped_init: bool = False (picklable).
- @dataclass(slots=True) Totals: scanned, clean, with_issues, found, removable,
  skipped, modified, errors, init_skipped, to_modify (ints, default 0).
- @dataclass(frozen=True, slots=True) Config: mode: str = "dry" (dry|apply|check|undo);
  excludes: tuple[str, ...] = (); include_init: bool = False; scan_strings: bool =
  False; show_diff: bool = False; quiet: bool = False; color: str = "auto"; workers:
  int = DEFAULT_WORKERS; max_file_size: int = DEFAULT_MAX_FILE_BYTES; state_dir: str =
  STATE_DIR_NAME; cache_enabled: bool = True; backup: str | None = None; log_file:
  str | None = None; log_level: str = "INFO".
- @dataclass(slots=True) CacheEntry: sha: str; mtime_ns: int; size: int; findings:
  list[Finding].
- class AnalysisCache: VERSION = 2; __init__(path: Path | None); lookup(path_str) ->
  CacheEntry | None; store(path_str, sha, mtime_ns, size, findings); drop(path_str);
  save(); staticmethod _to_entry(raw).
- @dataclass(slots=True) AppliedFile: path: str; original_b64: str; original_sha: str;
  new_sha: str.
- class UndoJournal: __init__(path: Path); classmethod load(path: Path); record(applied:
  Sequence[AppliedFile]); drop_last(); save().
- class LineIndex: __init__(source: str); offset(line: int, byte_col: int) -> int;
  line_start(line: int) -> int; line_end(line: int) -> int.
- Internal helpers (grouped): _UsageVisitor (usage collection); _collect_exports,
  _build_parents, _inside_try, _containing_body, _is_sole_statement, _import_display,
  _alias_bound, _line_texts, _has_noqa (ast helpers); _absorb_backward_semicolon,
  _absorb_forward_semicolon, _line_of_offset, _is_continuation_gap, _cut_spans,
  _merge_spans, _collapse_whole_lines (span engine); _is_excluded, _walk_error
  (discovery); _finding_from_json, _finding_to_json (serialization); _worker_init,
  _worker_cfg, _analyze_one, _finish_analysis, _run_pool, _resolve_targets,
  _report_result, _print_summary, _apply_results, _scan, _run_undo (orchestration).

ARCHITECTURE & ALGORITHMS
- Analysis (analyze_source): ast.parse, then a parent map (id(child) -> parent) and a
  _UsageVisitor pass. Used names = visitor.used + __all__ exports. Per import node:
  from __future__ import -> skipped entirely; star import -> one unfixable finding
  (bound "*", reason "star import (never removed)"); "noqa" (case-insensitive substring
  on any line from lineno to end_lineno) -> unfixable "marked with # noqa"; any
  try/try-star ancestor -> unfixable "inside try/except (possible optional import)";
  is_init and relative from-import (level > 0) -> unfixable "relative re-export in
  __init__.py"; otherwise each alias whose bound name is unused yields a fixable
  finding, and one StmtEdit is appended (skipped when the node or an alias lacks end
  positions). Findings sorted by lineno. Bound name = alias.asname, else for plain
  Import the first dotted segment, else the alias name.
- Usage collection (_UsageVisitor): names in Load/Del contexts; global/nonlocal
  declarations; string annotations (arg annotations, function/async-function returns,
  AnnAssign annotations) parsed with ast.parse(mode="eval"), falling back to regex
  [A-Za-z_][A-Za-z0-9_]* over the text on SyntaxError/ValueError/RecursionError; calls
  whose func is Name or Attribute named "cast" treat arg[0] as an annotation; calls
  named in STR_TYPING_CALLS treat every arg and keyword value as annotations; with
  scan_strings, every string constant contributes regex identifiers.
- Exports (_collect_exports): string constants inside values assigned/aug-assigned/
  ann-assigned to __all__, plus string constants in args of .append/.extend/.insert
  attribute calls.
- Edit engine (no CST library): LineIndex builds per-line start offsets from
  io.StringIO(source, newline="").readlines(); ast columns are UTF-8 byte offsets, so
  offset(line, byte_col) encodes the line and decodes the prefix to get a codepoint
  offset (out-of-range line -> len(text); byte_col <= 0 -> line start).
- _cut_spans rules per StmtEdit: drop_all and sole -> replace the statement span with
  "pass" (indent, trailing comment and newline kept); drop_all -> cut the statement
  span, first absorbing a preceding ";" separator (rstrip of the preceding text ends
  with ";") and then a following "; " separator only when non-comment code follows on
  the same line; partial prunes -> for each dropped alias: if the next alias follows
  with only backslash-escaped newlines between (continuation gap: removing each
  backslash + optional CR + LF sequence leaves no bare LF), cut from alias start to
  next alias start; else if a kept alias precedes (search back to the nearest KEPT
  alias) with a continuation gap, cut from that kept alias's end to this alias's end
  (strips the dangling comma); else the alias sits alone on its physical line
  (parenthesized import) -> cut the entire line including comment and terminator.
- Spans are merged (sorted union of overlapping or touching intervals), then grown:
  when only whitespace precedes the cut on its line, extend to line start; when only
  whitespace, a comment, or solely ";" characters follows to line end, extend past the
  line terminator. _line_of_offset binary-searches the start table. Final application
  in reverse document order; invalid spans (start < 0, end > len, start > end) are
  skipped with a debug log.
- transform_source returns (None, "no edits to apply") for empty edits, (None,
  "nothing to remove") when no spans survive, (None, "transformation produced no
  changes") when output equals input, else (new_source, None).
- validate_result: compile(new_source, "<unused-imports-transformed>", "exec") then
  re-run analyze_source; must report zero fixable findings; error strings "validation
  failed (compile): {exc}", "validation failed (re-analysis): {exc!r}", "validation
  failed: {n} unused import(s) remain after transform".
- Discovery (iter_python_files): explicit files must have suffix ".py" (warning "not a
  Python file, skipping: {p}" otherwise) and bypass exclude filtering; directories use
  Path.walk(on_error=_walk_error) with excluded dirs pruned in flight; dirnames and
  filenames iterated sorted; dedupe key os.path.normpath(os.path.abspath(str(path)));
  walk errors logged "walk error: {exc}"; a missing target logs "target not found: {p}".
- Exclude matching (_is_excluded): name equals a pattern; pattern equals any path
  component; fnmatch.fnmatchcase of the pattern (trailing "/" stripped) against the
  relative posix path, the file name, or any component.
- Cache: JSON at {state_dir}/.cache.json shaped {"version": 2, "entries": {abspath:
  {"sha", "mtime_ns", "size", "findings": [...]}}}; lookup hits when mtime_ns and size
  match, else re-hashes the file and refreshes the stored stat fields when the sha
  matches; save() drops entries for nonexistent files, writes json.dumps(..., indent=1)
  via atomic_write, only when dirty. Unreadable cache is ignored with a warning.
- Scan driver (_scan): no files found -> log error "no Python files found under the
  given targets", exit 2. Cached entries are reused unless they have findings and the
  mode is apply or show_diff (those force a fresh parse). Pending files analyzed with
  multiprocessing.Pool(processes=cfg.workers, initializer=_worker_init,
  initargs=(cfg,)).imap_unordered(worker_analyze, pending, chunk) where chunk =
  max(1, len(pending) // (cfg.workers * 4)); workers <= 1 runs serially in-process.
  Successful results (sha set, no error, not skipped_init) are cached. Log "analyzing
  {n} file(s), {m} served from cache, with {w} worker(s)" or "all {n} file(s) served
  from cache". Then cache.save(), apply writes when mode is apply, summary, exit code.
- Worker (_analyze_one): stat -> error "cannot stat file: {exc}"; size > max ->
  "file exceeds --max-file-size ({n} bytes)"; read + decode -> "cannot read/decode
  file: {exc}"; sha256 of raw bytes; is_init = filename == "__init__.py" ->
  skipped_init unless include_init; SyntaxError -> "syntax error (line {n}): {msg}";
  ValueError/RecursionError/MemoryError -> "cannot parse file: {exc!r}". On success
  _finish_analysis runs transform_source + validate_result and attaches new_source and
  (when show_diff) the diff. worker_analyze wraps everything: any exception becomes
  FileResult(error="internal error: {exc!r}") logged via log.error.
- Apply (_apply_results): candidates = results with new_source; empty -> log "nothing
  to write". Per candidate: re-read original bytes ("cannot read {p} before writing:
  {exc}" on failure), encode new_source with the file's detected encoding ("cannot
  re-encode {p}: {exc}"), optional backup (failure -> "backup failed for {p}: {exc}",
  skip), atomic_write ("write failed for {p}: {exc}"); success increments modified,
  logs "cleaned {p}", appends AppliedFile(path, base64 original, sha256 original,
  sha256 new) and refreshes the cache entry with empty findings. Backup root = DIR
  when given else {state_dir}/backup, plus a strftime("%Y%m%d-%H%M%S") subdirectory;
  after writes log "{n} file(s) written; undo journal updated (--undo reverts)" and
  "originals backed up under {dir}".
- Journal: {"sessions": [{"time": strftime("%Y-%m-%dT%H:%M:%S"), "files":
  [asdict(AppliedFile)...]}...]} at {state_dir}/.undo.json, indent=1, atomic; keep at
  most JOURNAL_KEEP_SESSIONS sessions (oldest dropped); empty journal -> file removed.
- Undo (_run_undo): empty journal -> warning "nothing to undo: the journal is empty",
  exit 1. Last session, per record: file missing -> skip (counted changed, warning
  "undo: {p} no longer exists, skipping"); current sha256 == recorded new_sha ->
  atomic_write(base64-decoded original), cache.drop, log "restored {p}"; ==
  original_sha -> unchanged; else warning "undo: {p} changed since --apply, skipping".
  Failed restores keep their records in the session (session rewritten with only the
  failures); otherwise the session is dropped via drop_last.

EDGE CASES & ERROR HANDLING
- Never touch: __future__ imports, star imports, noqa-marked imports, imports inside
  try/except, relative re-exports in __init__.py; __init__.py files skipped entirely
  unless --include-init (counted as init_skipped).
- Import statements or aliases with missing end positions are left untouched.
- Sole statement of an indented block is replaced by "pass" instead of being deleted.
- Semicolon-chained imports: separators are absorbed so no dangling ";" remains, but a
  decorative trailing ";" or trailing comment is left for whole-line collapse.
- Per-file failures (missing, oversized, undecodable, unparsable, worker crash) never
  abort the run; they are counted as errors and force exit code 2.
- All persistent writes (rewritten files, cache, journal) use atomic_write; undo
  restores only files whose current sha256 equals the recorded post-apply sha256.
- KeyboardInterrupt: pool run logs "interrupted - shutting down workers" and re-raises;
  main catches it, logs "interrupted", returns 130.
- Encoding: decode honors BOM/PEP 263; re-encode uses the same detected encoding;
  encode failures are per-file errors. Line splitting for noqa/noqa-like checks uses
  io.StringIO(source, newline="") so CR-only files behave.
- display_path falls back to the original string outside the CWD.

NON-FUNCTIONAL
- Determinism: sorted directory iteration, findings sorted by lineno, spans merged and
  applied in a fixed order; repeated runs produce identical output.
- Performance: parallel analysis via imap_unordered with adaptive chunksize; sha256
  streamed at 64 KiB; O(1) amortized ast-position conversion via LineIndex; cache
  short-circuits on mtime_ns + size before hashing.
- Portability: pure stdlib, no subprocesses, no CST dependency; runs on Termux and
  Linux; colored output auto-disabled on non-TTY, under NO_COLOR, or TERM=dumb."""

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
import stat as stat_module
import sys
import time
import tokenize
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence


VERSION: str = "2.0.0"
STATE_DIR_NAME: str = ".cache"
CACHE_NAME: str = ".cache.json"
UNDO_NAME: str = ".undo.json"
JOURNAL_KEEP_SESSIONS: int = 10
DEFAULT_WORKERS: int = 4
DEFAULT_MAX_FILE_BYTES: int = 8 * 1024 * 1024

#: Directory names skipped during walks unless --no-default-excludes.
DEFAULT_EXCLUDES: tuple[str, ...] = (
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".afk_cache",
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

#: Calls whose string arguments may name types.
STR_TYPING_CALLS: frozenset[str] = frozenset({
    "cast",
    "TypeVar",
    "ParamSpec",
    "TypeVarTuple",
    "NewType",
    "NamedTuple",
    "TypedDict",
    "TypeAliasType",
})

TRY_NODES: tuple[type[ast.stmt], ...] = (ast.Try, ast.TryStar)

_EPILOG: str = """
examples:
  %(prog)s                        dry-run on the current directory (preview + diff)
  %(prog)s src/ app.py            report unused imports in a tree and in one file
  %(prog)s src/ -q --check        CI gate: exit 1 if removable imports are found
  %(prog)s src/ --apply --backup  clean files, keep originals in the backup dir
  %(prog)s --undo                 revert the most recent --apply session
  %(prog)s src/ -x 'tests/*' -j 8 scan, skipping tests/, with 8 workers

exit status:
  0    no findings (or successfully applied / undone)
  1    --check found removable unused imports (or --undo had nothing to do)
  2    errors: unreadable/invalid files, write failures, or no valid targets
  130  aborted with Ctrl-C
"""

# --------------------------------------------------------------------------- #
# Logging (built in - no third-party dependency)
# --------------------------------------------------------------------------- #


class Log:
    """Minimal leveled logger: colored stderr plus an optional file sink.

    Messages use ``{}`` slots filled from the call arguments, mirroring the
    brace style the earlier loguru-based versions used. Workers configure
    their own instance after pool start-up, so no state is shared across
    processes.
    """

    LEVELS: dict[str, int] = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40}
    _COLORS: dict[str, str] = {"DEBUG": "2", "INFO": "36", "WARNING": "33", "ERROR": "31"}

    def __init__(self) -> None:
        self.level: int = 20
        self.color: bool = True
        self.file_path: str | None = None
        self._file: io.TextIOWrapper | None = None

    def configure(self, level: str, file_path: str | None, color: bool) -> None:
        self.level = self.LEVELS.get(level.upper(), 20)
        self.color = color
        if self._file is not None:
            self._file.close()
            self._file = None
        self.file_path = file_path
        if file_path:
            self._file = open(file_path, "a", encoding="utf-8")

    def _write(self, name: str, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        line = f"{stamp} | {name:<8} | {message}"
        if self._file is not None:
            try:
                self._file.write(line + "\n")
                self._file.flush()
            except OSError:
                pass
        if self.level <= self.LEVELS[name]:
            if self.color:
                code = self._COLORS[name]
                print(f"\x1b[2m{stamp}\x1b[0m \x1b[{code}m{name:<8}\x1b[0m {message}", file=sys.stderr)
            else:
                print(line, file=sys.stderr)

    @staticmethod
    def _fmt(message: str, args: tuple[object, ...]) -> str:
        if not args:
            return message
        parts = message.split("{}")
        try:
            if len(parts) > 1:
                filled = parts[0]
                for part, arg in zip(parts[1:], args):
                    filled += f"{arg}" + part
                return filled
        except (IndexError, ValueError):
            pass
        return message

    def debug(self, message: str, *args: object) -> None:
        self._write("DEBUG", self._fmt(message, args))

    def info(self, message: str, *args: object) -> None:
        self._write("INFO", self._fmt(message, args))

    def warning(self, message: str, *args: object) -> None:
        self._write("WARNING", self._fmt(message, args))

    def error(self, message: str, *args: object) -> None:
        self._write("ERROR", self._fmt(message, args))


log = Log()

# --------------------------------------------------------------------------- #
# Output helpers
# --------------------------------------------------------------------------- #


class Style:
    """ANSI styling that degrades to plain text when disabled."""

    __slots__ = ("enabled",)

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\x1b[{code}m{text}\x1b[0m"

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def red(self, text: str) -> str:
        return self._wrap("31", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def yellow(self, text: str) -> str:
        return self._wrap("33", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)


def color_enabled(mode: str) -> bool:
    """Resolve the --color setting against the environment and stdout."""
    if mode == "always":
        return True
    if mode == "never":
        return False
    if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb":
        return False
    return sys.stdout.isatty()


def setup_logging(level: str, log_file: str | None) -> None:
    log.configure(level, log_file, color=sys.stderr.isatty())


def display_path(path: str | Path) -> str:
    """Show paths relative to the CWD when possible for compact output."""
    try:
        return str(Path(path).relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def print_diff(diff: str, style: Style) -> None:
    """Print a unified diff with colored +/-/@ lines."""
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


def make_diff(display: str, old: str, new: str) -> str:
    """Unified diff of the proposed rewrite, keyed by the display path."""
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True), fromfile=f"a/{display}", tofile=f"b/{display}"
        )
    )


# --------------------------------------------------------------------------- #
# Small utilities
# --------------------------------------------------------------------------- #


def atomic_write(path: Path, data: bytes) -> None:
    """Write *data* to *path* atomically, preserving the original mode."""
    import tempfile

    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        try:
            mode = stat_module.S_IMODE(path.stat().st_mode)
        except OSError:
            mode = 0o644
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def sha256_file(path: Path) -> str:
    """SHA-256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def decode_source(data: bytes) -> tuple[str, str]:
    """Decode source bytes honoring BOM/PEP 263 encoding declarations."""
    encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    return data.decode(encoding), encoding


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class Finding:
    """One unused (or deliberately skipped) import binding."""

    lineno: int
    display: str
    bound: str
    fixable: bool
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class StmtEdit:
    """Rewrite instruction for one import statement.

    ``drop_all`` removes the statement; otherwise ``drop_names`` prunes the
    aliases bound to those names. ``sole`` marks statements whose removal
    would empty an indented block (a ``pass`` goes in instead). Positions
    are the ast node's (line, byte-column) corners; ``alias_bounds`` lists
    every alias's bound name in source order.
    """

    start: tuple[int, int]
    end: tuple[int, int]
    aliases: tuple[tuple[tuple[int, int], tuple[int, int]], ...]
    alias_bounds: tuple[str, ...]
    drop_all: bool
    drop_names: frozenset[str]
    sole: bool


@dataclass(slots=True)
class Analysis:
    findings: list[Finding] = field(default_factory=list)
    edits: list[StmtEdit] = field(default_factory=list)

    @property
    def removable(self) -> int:
        return sum(1 for item in self.findings if item.fixable)


@dataclass(slots=True)
class FileResult:
    """Per-file outcome produced by a worker (picklable)."""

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
    """Immutable run configuration shared with worker processes."""

    mode: str = "dry"  # dry | apply | check | undo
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


# --------------------------------------------------------------------------- #
# Analysis (stdlib ast)
# --------------------------------------------------------------------------- #


class _UsageVisitor(ast.NodeVisitor):
    """Collect every identifier that a human (or mypy) could consider used.

    Covers plain ``Load``/``Del`` name loads, ``global``/``nonlocal``
    declarations, string annotations in annotation slots (``x: "T"``,
    ``-> "R"``, ``Annotated[...]``), typing helpers accepting string type
    names (``cast``, ``TypeVar``, ``TypedDict``, ...), and - with
    ``scan_strings`` - identifiers inside any string literal.
    """

    __slots__ = ("scan_strings", "used")

    def __init__(self, scan_strings: bool) -> None:
        self.scan_strings = scan_strings
        self.used: set[str] = set()

    def add_string_annotation(self, node: ast.AST | None) -> None:
        """Extract identifiers from every string constant inside *node*."""
        if node is None:
            return
        for child in ast.walk(node):
            if isinstance(child, ast.Constant) and isinstance(child.value, str):
                self.add_expression_text(child.value)

    def add_expression_text(self, text: str) -> None:
        """Parse *text* as an expression to collect names; regex fallback."""
        try:
            parsed = ast.parse(text.strip(), mode="eval")
        except (SyntaxError, ValueError, RecursionError):
            self.used.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text))
            return
        for child in ast.walk(parsed):
            if isinstance(child, ast.Name):
                self.used.add(child.id)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Load, ast.Del)):
            self.used.add(node.id)

    def visit_Global(self, node: ast.Global) -> None:
        self.used.update(node.names)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self.used.update(node.names)

    def visit_arg(self, node: ast.arg) -> None:
        self.add_string_annotation(node.annotation)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.add_string_annotation(node.returns)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.add_string_annotation(node.returns)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.add_string_annotation(node.annotation)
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
                self.add_string_annotation(node.args[0])
        elif target in STR_TYPING_CALLS:
            for arg in node.args:
                self.add_string_annotation(arg)
            for keyword in node.keywords:
                self.add_string_annotation(keyword.value)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if self.scan_strings and isinstance(node.value, str):
            self.used.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", node.value))
        self.generic_visit(node)


def _collect_exports(tree: ast.AST) -> set[str]:
    """Names re-exported via ``__all__`` (assignment, augmented, or methods)."""
    exports: set[str] = set()
    for node in ast.walk(tree):
        targets: tuple[ast.expr, ...] | None = None
        value: ast.expr | None = None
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
        if any(isinstance(target, ast.Name) and target.id == "__all__" for target in targets):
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
        if isinstance(current, TRY_NODES):
            return True
        current = parents.get(id(current))
    return False


def _containing_body(node: ast.AST, parents: dict[int, ast.AST]) -> list[ast.stmt] | None:
    """The statement list (body/orelse/finalbody/handlers...) holding *node*."""
    parent = parents.get(id(node))
    if parent is None:
        return None
    for _, value in ast.iter_fields(parent):
        if isinstance(value, list) and any(item is node for item in value):
            return value
    return None


def _is_sole_statement(node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    """True when removing *node* would leave its (non-module) block empty."""
    parent = parents.get(id(node))
    if parent is None or isinstance(parent, ast.Module):
        return False
    body = _containing_body(node, parents)
    return body is not None and len(body) == 1


def _import_display(node: ast.Import | ast.ImportFrom) -> str:
    """Canonical single-line rendering used in reports."""
    parts: list[str] = []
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
    """The name an import alias binds in the current namespace."""
    if alias.asname:
        return alias.asname
    if isinstance(node, ast.Import):
        return alias.name.split(".")[0]
    return alias.name


def _line_texts(source: str) -> list[str]:
    """Line table matching the tokenizer's notion of a line (\\r aware)."""
    return io.StringIO(source, newline="").readlines()


def _has_noqa(line_texts: list[str], node: ast.Import | ast.ImportFrom) -> bool:
    end = node.end_lineno or node.lineno
    return any("noqa" in line.lower() for line in line_texts[node.lineno - 1 : end])


def analyze_source(source: str, *, is_init: bool, scan_strings: bool) -> Analysis:
    """Analyze *source*; returns findings plus span-based rewrite edits.

    Raises SyntaxError/ValueError/RecursionError on unparsable input.
    """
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
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue  # never report or remove __future__ imports
        display = _import_display(node)
        if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
            analysis.findings.append(Finding(node.lineno, display, "*", False, "star import (never removed)"))
            continue
        if _has_noqa(line_texts, node):
            analysis.findings.append(Finding(node.lineno, display, "", False, "marked with # noqa"))
            continue
        if _inside_try(node, parents):
            analysis.findings.append(
                Finding(node.lineno, display, "", False, "inside try/except (possible optional import)")
            )
            continue
        if is_init and isinstance(node, ast.ImportFrom) and node.level > 0:
            analysis.findings.append(Finding(node.lineno, display, "", False, "relative re-export in __init__.py"))
            continue
        unused = [alias for alias in node.names if _alias_bound(node, alias) not in used]
        if not unused:
            continue
        drop_names = frozenset(_alias_bound(node, alias) for alias in unused)
        drop_all = len(unused) == len(node.names)
        sole = _is_sole_statement(node, parents)
        if node.end_lineno is None or node.end_col_offset is None:
            continue  # parser quirk: positions incomplete; leave untouched
        aliases: list[tuple[tuple[int, int], tuple[int, int]]] = []
        for alias in node.names:
            if alias.end_lineno is None or alias.end_col_offset is None:
                continue
            aliases.append(((alias.lineno, alias.col_offset), (alias.end_lineno, alias.end_col_offset)))
        analysis.edits.append(
            StmtEdit(
                start=(node.lineno, node.col_offset),
                end=(node.end_lineno, node.end_col_offset),
                aliases=tuple(aliases),
                alias_bounds=tuple(_alias_bound(node, alias) for alias in node.names),
                drop_all=drop_all,
                drop_names=drop_names,
                sole=sole,
            )
        )
        for alias in unused:
            analysis.findings.append(Finding(node.lineno, display, _alias_bound(node, alias), True, None))
    analysis.findings.sort(key=lambda item: item.lineno)
    return analysis


# --------------------------------------------------------------------------- #
# Edit engine (hand-built span surgery - no libcst)
# --------------------------------------------------------------------------- #


class LineIndex:
    """Maps ``(line, byte-col)`` positions to absolute character offsets.

    ast reports columns as UTF-8 byte offsets; the source string indexes by
    codepoints. One cumulative byte-offset table per line converts in O(1)
    per lookup instead of re-encoding at every cut.
    """

    __slots__ = ("line_count", "starts", "text")

    def __init__(self, source: str) -> None:
        self.text = source
        lines = io.StringIO(source, newline="").readlines()
        starts: list[int] = []
        offset = 0
        for line in lines:
            starts.append(offset)
            offset += len(line)
        self.starts = starts
        self.line_count = len(lines)

    def offset(self, line: int, byte_col: int) -> int:
        """Character offset of an ast (line, byte-column) position."""
        index = line - 1
        if index < 0 or index >= self.line_count:
            return len(self.text)
        base = self.starts[index]
        if byte_col <= 0:
            return base
        line_end = self.line_end(line)
        line_bytes = self.text[base:line_end].encode("utf-8")
        return base + len(line_bytes[:byte_col].decode("utf-8", errors="ignore"))

    def line_start(self, line: int) -> int:
        """Offset of the first character of *line* (or end of text)."""
        index = line - 1
        if index < 0 or index >= self.line_count:
            return len(self.text)
        return self.starts[index]

    def line_end(self, line: int) -> int:
        """Offset just past a line's terminator (or end of text)."""
        index = line - 1
        if index < 0 or index >= self.line_count:
            return len(self.text)
        if index + 1 < self.line_count:
            return self.starts[index + 1]
        return len(self.text)


def _absorb_backward_semicolon(source: str, cut_start: int) -> int:
    """Pull a preceding ``;`` separator into the cut.

    ``import sys; import os`` - dropping the tail statement must also remove
    the ``;`` before it, leaving ``import sys`` rather than ``import sys;``.
    """
    stripped = source[:cut_start].rstrip()
    if stripped.endswith(";"):
        return len(stripped) - 1  # include the semicolon itself
    return cut_start


def _absorb_forward_semicolon(source: str, cut_end: int, line_end: int) -> int:
    """Push a following ``; sibling`` separator into the cut.

    ``import os; import sys`` - dropping the head statement must also remove
    the ``; `` after it, but only when real code follows on the same line.
    """
    rest = source[cut_end:line_end]
    stripped = rest.lstrip()
    if not stripped.startswith(";"):
        return cut_end
    after = stripped[1:].lstrip()
    if not after or after.startswith("#"):
        return cut_end  # decorative trailing semicolon; line collapse handles it
    lead = len(rest) - len(stripped)
    inner = len(stripped) - 1 - len(after)
    return cut_end + lead + 1 + inner


def _line_of_offset(li: LineIndex, offset: int) -> int:
    """1-based line number containing *offset* (binary search)."""
    lo, hi = 0, li.line_count - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if li.starts[mid] <= offset:
            lo = mid + 1
        else:
            hi = mid - 1
    return hi + 1 if hi >= 0 else 1


def _is_continuation_gap(gap: str) -> bool:
    """True when every newline in *gap* is backslash-escaped.

    ``import os, \\\\\n    sys`` - the gap between the aliases crosses a
    line continuation, so a cut may span it and the kept alias simply moves
    up. A real newline (parenthesized import) must block the cut instead.
    """
    return "\n" not in re.sub(r"\\\r?\n", "", gap)


def _cut_spans(source: str, edit: StmtEdit, li: LineIndex) -> list[tuple[int, int, str | None]]:
    """Cut spans for one statement edit as ``(start, end, replacement)``.

    * sole statements (last member of an indented block): the statement
      text is replaced by ``pass``; indent, trailing comment and newline
      stay untouched.
    * whole-statement drops: cut exactly the statement's own span, pulling
      in a preceding ``;`` separator when one exists.
    * partial prunes on one physical line: cut ``alias + separator`` up to
      the next alias when one follows, else ``separator + alias`` back to
      the previous one (which also strips the dangling trailing comma).
    * aliases alone on a physical line (parenthesized imports): remove the
      whole line, comment and terminator included.
    """
    stmt_start = li.offset(*edit.start)
    stmt_end = li.offset(*edit.end)

    if edit.drop_all:
        if edit.sole:
            return [(stmt_start, stmt_end, "pass")]
        cut_start = _absorb_backward_semicolon(source, stmt_start)
        cut_end = _absorb_forward_semicolon(source, stmt_end, li.line_end(edit.end[0]))
        return [(cut_start, cut_end, None)]

    spans: list[tuple[int, int, str | None]] = []
    positions = [(li.offset(*start), li.offset(*end)) for start, end in edit.aliases]
    drop_flags = [bound in edit.drop_names for bound in edit.alias_bounds]
    for index, ((a_start, a_end), drop) in enumerate(zip(positions, drop_flags)):
        if not drop:
            continue
        next_start = positions[index + 1][0] if index + 1 < len(positions) else None
        # Anchor on the nearest KEPT alias (not merely the previous one,
        # which may itself be dropped and already covered by its own cut).
        prev_end: int | None = None
        for back in range(index - 1, -1, -1):
            if not drop_flags[back]:
                prev_end = positions[back][1]
                break
        if next_start is not None and _is_continuation_gap(source[a_end:next_start]):
            # A sibling alias follows on the same line: eat the separator
            # after the alias (", b" disappears with the dropped alias).
            spans.append((a_start, next_start, None))
        elif prev_end is not None and _is_continuation_gap(source[prev_end:a_start]):
            # Last alias on its line with a kept sibling before it: eat the
            # separator before the alias (strips the dangling comma too).
            spans.append((prev_end, a_end, None))
        else:
            # Alone on a physical line (multiline parenthesized import):
            # remove the entire line, comment and terminator included.
            line = edit.aliases[index][0][0]
            spans.append((li.line_start(line), li.line_end(line), None))
    return spans


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Union of overlapping or touching cut spans, sorted ascending.

    Adjacent dropped aliases yield overlapping cuts (``b`` + separator and
    separator + ``c``); applying them one by one against shifting offsets
    would corrupt the text, so they are merged first.
    """
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _collapse_whole_lines(source: str, spans: list[tuple[int, int]], li: LineIndex) -> list[tuple[int, int]]:
    """Grow spans that empty a physical line to swallow that line entirely.

    When nothing but whitespace remains before the cut on its line, the cut
    moves back to the line start; when nothing but whitespace, a comment or
    a decorative ``;`` remains after it, the cut moves forward past the
    terminator. Together this removes the full physical line (indent,
    trailing comment, newline) exactly when the line holds no other code -
    the same result a CST line-removal would produce.
    """
    result: list[tuple[int, int]] = []
    for start, end in spans:
        first_line = _line_of_offset(li, start)
        line_start = li.line_start(first_line)
        if source[line_start:start].strip() == "":
            start = line_start
            last_line = _line_of_offset(li, max(start, end - 1))
            rest = source[end : li.line_end(last_line)].strip()
            if rest == "" or rest.startswith("#") or set(rest) <= {";"}:
                end = li.line_end(last_line)
        result.append((start, end))
    return _merge_spans(result)


def transform_source(source: str, edits: list[StmtEdit]) -> tuple[str | None, str | None]:
    """Apply *edits* via span surgery; returns (new_source, error)."""
    if not edits:
        return None, "no edits to apply"
    li = LineIndex(source)
    plain: list[tuple[int, int]] = []
    replacements: list[tuple[int, int, str]] = []
    for edit in sorted(edits, key=lambda item: (item.start[0], item.start[1])):
        for start, end, replacement in _cut_spans(source, edit, li):
            if replacement is None:
                if start < end:
                    plain.append((start, end))
            else:
                replacements.append((start, end, replacement))
    if not plain and not replacements:
        return None, "nothing to remove"
    spans = [(start, end, "") for start, end in _collapse_whole_lines(source, _merge_spans(plain), li)] + replacements
    spans.sort(key=lambda item: (item[0], item[1]), reverse=True)
    result = source
    for start, end, replacement in spans:
        if start < 0 or end > len(result) or start > end:
            log.debug("skipping bad span {}:{}", start, end)
            continue
        result = result[:start] + replacement + result[end:]
    if result == source:
        return None, "transformation produced no changes"
    return result, None


def validate_result(new_source: str, *, is_init: bool, scan_strings: bool) -> str | None:
    """Validate transformed code before it may touch the disk.

    The new source must compile, and re-running the analyzer must report
    zero removable imports (idempotency).
    """
    try:
        compile(new_source, "<unused-imports-transformed>", "exec")
    except (SyntaxError, ValueError) as exc:
        return f"validation failed (compile): {exc}"
    try:
        recheck = analyze_source(new_source, is_init=is_init, scan_strings=scan_strings)
    except (SyntaxError, ValueError, RecursionError) as exc:
        return f"validation failed (re-analysis): {exc!r}"
    remaining = [item for item in recheck.findings if item.fixable]
    if remaining:
        return f"validation failed: {len(remaining)} unused import(s) remain after transform"
    return None


# --------------------------------------------------------------------------- #
# Filesystem discovery (pathlib, generator style)
# --------------------------------------------------------------------------- #


def _is_excluded(rel_posix: str, name: str, excludes: tuple[str, ...]) -> bool:
    """Match a path against excludes by component, name, and glob pattern."""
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
    log.warning("walk error: {}", exc)


def iter_python_files(targets: Sequence[Path], cfg: Config) -> Iterator[Path]:
    """Yield candidate ``*.py`` files for the given targets.

    Directories are walked with ``Path.walk`` (generator, symlink-safe,
    pruning excluded directories in flight). Explicitly passed files bypass
    exclude filtering (a warning is logged for non-``.py`` files). Files
    are deduplicated across overlapping targets.
    """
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
                    log.warning("not a Python file, skipping: {}", display_path(target))
                    continue
                unique = dedupe(target)
                if unique is not None:
                    yield unique
                continue
            if not target.is_dir():
                log.error("target not found: {}", target)
                continue
            for dirpath, dirnames, filenames in target.walk(on_error=_walk_error):
                rel_dir = dirpath.relative_to(target)
                dirnames[:] = [
                    name
                    for name in sorted(dirnames)
                    if not _is_excluded((rel_dir / name).as_posix(), name, cfg.excludes)
                ]
                for filename in sorted(filenames):
                    if not filename.endswith(".py"):
                        continue
                    rel = (rel_dir / filename).as_posix()
                    if _is_excluded(rel, filename, cfg.excludes):
                        continue
                    unique = dedupe(dirpath / filename)
                    if unique is not None:
                        yield unique
        except OSError as exc:
            log.error("cannot access {}: {}", target, exc)


# --------------------------------------------------------------------------- #
# Analysis cache
# --------------------------------------------------------------------------- #


def _finding_from_json(raw: dict[str, Any]) -> Finding:
    return Finding(
        lineno=raw["lineno"],
        display=raw["display"],
        bound=raw["bound"],
        fixable=raw["fixable"],
        reason=raw.get("reason"),
    )


def _finding_to_json(item: Finding) -> dict[str, Any]:
    return {
        "lineno": item.lineno,
        "display": item.display,
        "bound": item.bound,
        "fixable": item.fixable,
        "reason": item.reason,
    }


@dataclass(slots=True)
class CacheEntry:
    sha: str
    mtime_ns: int
    size: int
    findings: list[Finding]


class AnalysisCache:
    """JSON cache keyed by absolute path, validated by sha256/mtime/size.

    A matching ``mtime_ns``+``size`` short-circuits without reading the
    file; otherwise the file is hashed and the cached sha compared, so
    touched-but-unmodified files stay cached. Entries are persisted only
    for files that still exist.
    """

    VERSION = 2

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.entries: dict[str, dict[str, Any]] = {}
        self.dirty = False
        if path is not None and path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if payload.get("version") == self.VERSION:
                    self.entries = payload.get("entries", {})
            except (OSError, ValueError, AttributeError) as exc:
                log.warning("ignoring unreadable cache {}: {}", path, exc)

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
    def _to_entry(raw: dict[str, Any]) -> CacheEntry:
        return CacheEntry(
            sha=raw["sha"],
            mtime_ns=raw["mtime_ns"],
            size=raw["size"],
            findings=[_finding_from_json(item) for item in raw.get("findings", [])],
        )

    def store(self, path_str: str, sha: str, mtime_ns: int, size: int, findings: Sequence[Finding]) -> None:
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
        self.entries = {key: value for key, value in self.entries.items() if os.path.exists(key)}
        payload = {"version": self.VERSION, "entries": self.entries}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.path, json.dumps(payload, indent=1).encode("utf-8"))
            self.dirty = False
        except OSError as exc:
            log.warning("could not save cache {}: {}", self.path, exc)


# --------------------------------------------------------------------------- #
# Undo journal and backups
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class AppliedFile:
    path: str
    original_b64: str
    original_sha: str
    new_sha: str


class UndoJournal:
    """Session history letting ``--undo`` restore pre-apply contents."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.sessions: list[dict[str, Any]] = []

    @classmethod
    def load(cls, path: Path) -> UndoJournal:
        journal = cls(path)
        if path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    journal.sessions = payload.get("sessions", [])
            except (OSError, ValueError, AttributeError) as exc:
                log.warning("ignoring unreadable undo journal {}: {}", path, exc)
        return journal

    def record(self, applied: Sequence[AppliedFile]) -> None:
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
            log.warning("could not save undo journal {}: {}", self.path, exc)


def backup_file(path: Path, backup_root: Path) -> None:
    """Copy *path* under *backup_root* mirroring its absolute location."""
    relative = path.resolve().as_posix().lstrip("/")
    destination = backup_root / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, destination)


# --------------------------------------------------------------------------- #
# Worker (runs inside pool processes)
# --------------------------------------------------------------------------- #

_CFG: Config | None = None


def _worker_init(cfg: Config) -> None:
    global _CFG
    _CFG = cfg
    setup_logging(cfg.log_level, cfg.log_file)


def _worker_cfg() -> Config:
    assert _CFG is not None, "worker was not initialised"
    return _CFG


def worker_analyze(path_str: str) -> FileResult:
    """Pool entry point: analyze one file; never raises."""
    try:
        return _analyze_one(path_str)
    except Exception as exc:  # a worker crash must not kill the run
        log.error("internal error while analyzing {}: {!r}", path_str, exc)
        return FileResult(path=path_str, error=f"internal error: {exc!r}")


def _analyze_one(path_str: str) -> FileResult:
    cfg = _worker_cfg()
    result = FileResult(path=path_str)
    try:
        stats = os.stat(path_str)
    except OSError as exc:
        result.error = f"cannot stat file: {exc}"
        log.error("{}: {}", display_path(path_str), result.error)
        return result
    result.size = stats.st_size
    result.mtime_ns = stats.st_mtime_ns
    if stats.st_size > cfg.max_file_size:
        result.error = f"file exceeds --max-file-size ({cfg.max_file_size} bytes)"
        log.error("{}: {}", display_path(path_str), result.error)
        return result
    try:
        data = Path(path_str).read_bytes()
        source, encoding = decode_source(data)
    except (OSError, SyntaxError, ValueError, LookupError) as exc:
        result.error = f"cannot read/decode file: {exc}"
        log.error("{}: {}", display_path(path_str), result.error)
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
    log.error("{}: {}", display_path(path_str), result.error)
    return result


def _finish_analysis(cfg: Config, result: FileResult, source: str, analysis: Analysis) -> FileResult:
    result.findings = analysis.findings
    if not analysis.edits:
        return result
    new_source, error = transform_source(source, analysis.edits)
    if error is not None or new_source is None:
        result.error = error or "transformation failed"
        log.error("{}: {}", display_path(result.path), result.error)
        return result
    error = validate_result(new_source, is_init=result.is_init, scan_strings=cfg.scan_strings)
    if error is not None:
        result.error = error
        log.error("{}: {}", display_path(result.path), result.error)
        return result
    result.new_source = new_source
    if cfg.show_diff:
        result.diff = make_diff(display_path(result.path), source, new_source)
    return result


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


def _run_pool(cfg: Config, pending: list[str], chunk: int) -> Iterator[FileResult]:
    """Stream results via Pool.imap_unordered (4 workers by default)."""
    from multiprocessing import Pool

    if cfg.workers <= 1:
        _worker_init(cfg)
        yield from map(worker_analyze, pending)
        return
    try:
        with Pool(processes=cfg.workers, initializer=_worker_init, initargs=(cfg,)) as pool:
            yield from pool.imap_unordered(worker_analyze, pending, chunk)
    except KeyboardInterrupt:
        log.error("interrupted - shutting down workers")
        raise


def _resolve_targets(raw_paths: Sequence[str]) -> tuple[list[Path], int]:
    targets: list[Path] = []
    missing = 0
    for raw in raw_paths:
        path = Path(raw)
        try:
            exists = path.exists()
        except OSError as exc:
            exists = False
            log.error("cannot access {}: {}", raw, exc)
        if not exists:
            log.error("path does not exist: {}", raw)
            missing += 1
            continue
        targets.append(path)
    return targets, missing


def _report_result(cfg: Config, result: FileResult, totals: Totals, style: Style) -> None:
    totals.scanned += 1
    display = display_path(result.path)
    if result.error is not None:
        totals.errors += 1
        print(style.bold(display) + "  " + style.red("error:") + " " + result.error)
        return
    if result.skipped_init:
        totals.init_skipped += 1
        if not cfg.quiet:
            print(style.dim(f"- {display} (skipped: __init__.py; use --include-init)"))
        return
    fixable = [item for item in result.findings if item.fixable]
    skipped = [item for item in result.findings if not item.fixable]
    totals.found += len(result.findings)
    totals.removable += len(fixable)
    totals.skipped += len(skipped)
    if not result.findings:
        totals.clean += 1
        if not cfg.quiet:
            print(style.dim(f"+ {display} (clean)"))
        return
    totals.with_issues += 1
    if result.new_source is not None or fixable:
        totals.to_modify += 1
    if cfg.quiet:
        return  # quiet mode: errors and the summary only
    header = style.bold(display) + style.dim(f"  ({len(fixable)} removable, {len(skipped)} skipped)")
    print(header)
    for item in result.findings:
        if item.fixable:
            detail = style.red(f"remove '{item.bound}'")
        else:
            detail = style.yellow(f"skipped: {item.reason}")
        print(f"  line {style.cyan(f'{item.lineno:>5}')}  {style.yellow(item.display)}  {detail}")
    if cfg.show_diff and result.diff:
        print()
        print_diff(result.diff, style)
        print()


def _print_summary(cfg: Config, totals: Totals, style: Style) -> None:
    rows: list[tuple[str, int, bool]] = [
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


def _apply_results(cfg: Config, results: Sequence[FileResult], totals: Totals, cache: AnalysisCache | None) -> None:
    """Write validated rewrites; journal originals for --undo; optional backup."""
    candidates = [item for item in results if item.new_source is not None]
    if not candidates:
        log.info("nothing to write")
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
            log.error("cannot read {} before writing: {}", display_path(item.path), exc)
            continue
        try:
            new_bytes = item.new_source.encode(item.encoding)
        except (UnicodeEncodeError, LookupError) as exc:
            totals.errors += 1
            log.error("cannot re-encode {}: {}", display_path(item.path), exc)
            continue
        if backup_root is not None:
            try:
                backup_file(path, backup_root)
            except OSError as exc:
                totals.errors += 1
                log.error("backup failed for {}: {}", display_path(item.path), exc)
                continue
        try:
            atomic_write(path, new_bytes)
        except OSError as exc:
            totals.errors += 1
            log.error("write failed for {}: {}", display_path(item.path), exc)
            continue
        totals.modified += 1
        log.info("cleaned {}", display_path(item.path))
        new_sha = hashlib.sha256(new_bytes).hexdigest()
        applied.append(
            AppliedFile(
                path=str(path),
                original_b64=base64.b64encode(original).decode("ascii"),
                original_sha=hashlib.sha256(original).hexdigest(),
                new_sha=new_sha,
            )
        )
        try:
            stats = path.stat()
            if cache is not None:
                cache.store(item.path, new_sha, stats.st_mtime_ns, stats.st_size, [])
        except OSError:
            pass
    if applied:
        journal.record(applied)
        log.info("{} file(s) written; undo journal updated (--undo reverts)", len(applied))
    if backup_root is not None:
        log.info("originals backed up under {}", backup_root)


def _scan(cfg: Config, targets: Sequence[Path], missing: int) -> int:
    files = list(iter_python_files(targets, cfg))
    if not files:
        log.error("no Python files found under the given targets")
        return 2
    cache = AnalysisCache(Path(cfg.state_dir) / CACHE_NAME if cfg.cache_enabled else None)
    style = Style(color_enabled(cfg.color))
    totals = Totals()
    results: list[FileResult] = []
    pending: list[str] = []
    for path in files:
        key = str(path)
        entry = cache.lookup(key) if cache is not None else None
        if entry is None:
            pending.append(key)
            continue
        if entry.findings and (cfg.mode == "apply" or cfg.show_diff):
            pending.append(key)  # a diff/apply needs a fresh parse, findings alone are not enough
        else:
            results.append(
                FileResult(
                    path=key, findings=list(entry.findings), sha=entry.sha, mtime_ns=entry.mtime_ns, size=entry.size
                )
            )
    for result in results:
        _report_result(cfg, result, totals, style)
    if pending:
        log.info(
            "analyzing {} file(s), {} served from cache, with {} worker(s)", len(pending), len(results), cfg.workers
        )
        chunk = max(1, len(pending) // (cfg.workers * 4))
        for result in _run_pool(cfg, pending, chunk):
            _report_result(cfg, result, totals, style)
            results.append(result)
            if cache is not None and result.sha and result.error is None and not result.skipped_init:
                cache.store(result.path, result.sha, result.mtime_ns, result.size, result.findings)
    elif totals.scanned:
        log.info("all {} file(s) served from cache", totals.scanned)
    cache.save()
    if cfg.mode == "apply":
        _apply_results(cfg, results, totals, cache)
    _print_summary(cfg, totals, style)
    if totals.errors + missing:
        return 2
    if cfg.mode == "check" and totals.removable:
        return 1
    return 0


# --------------------------------------------------------------------------- #
# Undo
# --------------------------------------------------------------------------- #


def _run_undo(cfg: Config) -> int:
    journal = UndoJournal.load(Path(cfg.state_dir) / UNDO_NAME)
    if not journal.sessions:
        log.warning("nothing to undo: the journal is empty")
        return 1
    session = journal.sessions[-1]
    records: list[dict[str, Any]] = list(session.get("files", []))
    cache = AnalysisCache(Path(cfg.state_dir) / CACHE_NAME if cfg.cache_enabled else None)
    restored = unchanged = changed = failed = 0
    remaining: list[dict[str, Any]] = []
    for record in records:
        path = Path(record["path"])
        if not path.exists():
            changed += 1
            log.warning("undo: {} no longer exists, skipping", record["path"])
            continue
        current = sha256_file(path)
        if current == record["new_sha"]:
            try:
                atomic_write(path, base64.b64decode(record["original_b64"]))
            except (OSError, ValueError) as exc:
                failed += 1
                log.error("undo: failed to restore {}: {}", display_path(str(path)), exc)
                remaining.append(record)
                continue
            restored += 1
            log.info("restored {}", display_path(str(path)))
            cache.drop(record["path"])
        elif current == record["original_sha"]:
            unchanged += 1
        else:
            changed += 1
            log.warning("undo: {} changed since --apply, skipping", display_path(str(path)))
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


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="unused-imports",
        description=(
            "Find unused imports in Python files and (optionally) remove them: "
            "dependency-free (stdlib only), fast ast analysis, hand-built "
            "lossless span rewrites, parallel workers, result caching, "
            "colored diffs, undo journal."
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
        help="preview removals with a colored diff; writes nothing (default mode)",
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
        help="show a colored unified diff (default: automatic - on for dry-run, "
        "off for --check/--apply unless requested; --no-diff disables)",
    )
    parser.add_argument(
        "-b",
        "--backup",
        nargs="?",
        const="",
        default=None,
        metavar="DIR",
        help="with --apply: copy originals to DIR before modifying (default DIR: <state-dir>/backup/<timestamp>)",
    )
    parser.add_argument(
        "-e",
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
        help="conservative mode: identifiers inside ANY string literal count as "
        "usage (protects getattr/exec-style dynamic imports)",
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
        help="directory for cache, undo journal and default backups (default: %(default)s)",
    )
    parser.add_argument(
        "-C",
        "--cache",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="cache analysis results between runs (default: on; --no-cache disables)",
    )
    parser.add_argument(
        "-o", "--color", choices=("auto", "always", "never"), default="auto", help="colorize output (default: auto)"
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="only errors and the final summary")
    parser.add_argument("-E", "--debug", action="store_true", help="verbose (DEBUG) logging")
    parser.add_argument("-l", "--log-file", default=None, metavar="FILE", help="also write logs to FILE")
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {VERSION}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers must be >= 1")
    if args.max_file_size < 1:
        parser.error("--max-file-size must be positive")
    if args.diff is None:
        show_diff = args.mode == "dry" and not args.quiet
    else:
        show_diff = args.diff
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
    )
    setup_logging(cfg.log_level, cfg.log_file)
    if cfg.backup is not None and cfg.mode != "apply":
        log.warning("--backup is only meaningful with --apply; ignoring it")
        cfg = replace(cfg, backup=None)
    if cfg.mode == "undo":
        return _run_undo(cfg)
    targets, missing = _resolve_targets(args.paths or ["."])
    if not targets:
        return 2
    try:
        return _scan(cfg, targets, missing)
    except KeyboardInterrupt:
        log.error("interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
