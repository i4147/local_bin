#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: pystrip.py - a parallel Python comment/docstring stripper CLI.

PURPOSE & SCOPE
- Implement a single-file CLI (shebang "#!/data/data/com.termux/files/usr/bin/env python";
  Linux + Termux) that strips comments, docstrings and blank lines from Python files
  in place, using one of three backends (tree-sitter, libcst, ast), with backups,
  diffs, dry-run/check modes, parallel pools and a JSON run report.
- __version__ = "2.0.0". The argparse parser is built with description=__doc__ and
  formatter_class=argparse.RawDescriptionHelpFormatter, so this docstring is the
  parser description shown by --help.

DEPENDENCIES
- Hard at module import: libcst (as cst) and tspack (an external helper exposing
  tree_sitter parsers via tspack.get_parser(language_key)).
- Hard inside main(): concurrent.futures, loguru logger, and rich (Console, Progress,
  BarColumn, TextColumn, TaskProgressColumn, TimeElapsedColumn, Text) - imported
  unconditionally at main() entry, so rich must be importable even without --rich.
- Lazy/optional: tree_sitter and tree_sitter_python (only for the tree-sitter
  backend), joblib (imported at run_tasks() entry for every pool method), fastwalk
  (an optional external Rust walker, only with --fastwalk), tempfile (lazy).
- main() pre-checks optional dependencies with importlib.util.find_spec and calls
  parser.error("install dependencies: python -m pip install " + " ".join(missing))
  for: tree_sitter + tspack (+ tree_sitter_python when tspack is absent) with the
  tree-sitter backend; libcst with the libcst backend; joblib with --pool-method
  joblib; rich with --rich.

CLI SURFACE (exact; parsed with parse_intermixed_args())
- inputs: nargs="*", type=Path, metavar="PATH", help "Files/directories to process
  (default: current directory recursively)".
- -V/--version: action="version", version "%(prog)s {__version__}".
- -c (store_true): strip comments, keep directives and headers.
- -d (store_true): strip function/class docstrings, keep module docstrings.
- -a/--all (store_true): strip ALL comments and docstrings, including module docs,
  headers and directives.
- -b/--backend: choices ("tree-sitter", "libcst", "ast"), default "tree-sitter".
- --remove-blank-lines (store_true): remove blank lines outside strings (usable
  alone).
- --pool-method: choices=METHODS (below), default "mp.map".
- -j/--jobs/--workers (dest="workers"): type=int, default 4.
- --chunksize: type=int, default None (adaptive, up to 64).
- --exclude-dir: append, default [], metavar="NAME" (directory basenames).
- --exclude: append, default [], metavar="GLOB".
- --exclude-ext: append, default [], metavar="EXT" (dot optional).
- --max-size: type=int, metavar="BYTES" (skip larger files; negative is an error).
- --report-json: type=Path, metavar="PATH" (atomic machine-readable run report).
- --error-log: type=Path, default Path("strip_python.errors.log"); created only on
  error; rotated at 5 MB with 3 kept.
- --diff (store_true); --backup (store_true, NAME.bak, refuses to overwrite);
  --dryrun/--dry-run (store_true); --check (store_true, dry-run + exit 1 when any
  file would change); --preserve-mtime; --no-fsync (Termux/FUSE friendly);
  --follow-symlinks (resolve top-level inputs only; nested symlinks still refused);
  -t/--time (per-file timings); --rich (progress bar); --color (auto|always|never,
  default auto); --log-file (type=Path, DEBUG level); --log-level (DEBUG|INFO|
  WARNING|ERROR, default WARNING).
- Post-parse normalization and validation (parser.error on failure): --check forces
  dryrun; when none of -c/-d/--all/--remove-blank-lines is given, both -c and -d
  default on; --workers must be at least 1; --chunksize at least 1; --max-size
  non-negative; --exclude-dir entries must be non-empty basenames without "/" or
  backslash (message "--exclude-dir accepts a directory basename, not a path; use
  --exclude for patterns"); "cf.interpreter requires Python 3.14+" when the
  InterpreterPoolExecutor is unavailable.
- Entry: main() -> int and entrypoint() -> int; "if __name__ == '__main__':
  mp.freeze_support(); raise SystemExit(entrypoint())". entrypoint catches
  KeyboardInterrupt (logs "Interrupted; already committed source updates are not
  rolled back.", returns 130) and any other Exception (logs "Fatal unhandled
  error", returns 1).

FUNCTIONAL REQUIREMENTS
- main() flow: parse; normalize; dependency check; color = "always" or (auto and
  stdout isatty and NO_COLOR unset). With --rich build a rich Progress on a
  stderr Console (force_terminal True for always, False for never, else None;
  no_color when never) with columns: task description, bar, percentage,
  completed/total, elapsed. Configure loguru: logger.remove(),
  logger.configure(extra={"traceback": "", "file_path": ""}), format
  "<level>{level: <7}</level> | {message}"; sink is the progress console (via
  Text.from_ansi, colorize=False) when rich is on, else sys.stderr (colorize only
  when always, or auto and stderr isatty and NO_COLOR unset), both at
  --log-level; plus an ERROR-level file sink on --error-log (delay=True,
  encoding utf-8, rotation 5 MB, retention 3, diagnose=False, format
  "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level} | {extra[file_path]} | {message}"
  followed by a newline and "{extra[traceback]}"); an optional DEBUG-level
  --log-file sink with the same format. Sink setup failure logs
  "Cannot configure log output: {}" and returns 1.
- Discovery: inputs default to the CWD; --follow-symlinks resolves top-level
  inputs (expanduser().resolve(), falling back to expanduser()). Each input must
  exist unless it has a symlink component (else FileNotFoundError "Input does not
  exist: {path}"). --fastwalk requires an importable "fastwalk" module with a
  callable walk_files (else AttributeError "fastwalk.walk_files is missing or is
  not callable"). Excludes = --exclude globs plus "*.{ext}" built from
  --exclude-ext (leading dots stripped). paths = sorted(iter_input_files(inputs,
  use_fastwalk=..., exclude_dirs=frozenset(args.exclude_dir), excludes=...,
  issues=discovery_issues)), then the absolute --error-log/--log-file/--report-json
  paths are removed, then --max-size filtering (stat each file; oversize files are
  skipped with a debug log; stat errors keep the file). Discovery failures: log
  "Cannot load your fastwalk.walk_files API: {}. Install your custom fastwalk
  package." for ImportError/AttributeError, else "File discovery failed: {}";
  both return 1.
- A FileOptions(comments, docstrings, backend, blank_lines, strip_all, dryrun,
  backup, diff, preserve_mtime, no_fsync) and one Task(path, options) per file are
  built; log "Found {} Python files; backend={}, pool={}, workers={}, dryrun={}";
  with --all also log the warning "--all removes executable shebangs, encoding
  comments and tool directives too."
- Results loop over run_tasks(...): count processed; append report rows
  {path, modified, bytes_reduced, elapsed_seconds, error, backup}; on error count
  it and log "{name}: {error}" bound with the result's traceback and path; on
  success accumulate saved bytes and modified count, debug-log details, print the
  colorized diff when present (progress console or stdout), and without --rich
  print "{name:<{width}}  {green(saved)}{timing}" (width = longest name; timing =
  two spaces + "{elapsed:.4f}s" with -t; green renders "{n:,}" in SGR 32 when
  color). With --rich advance the progress task and set its description to the
  file name (plus a timing line with -t). A pool failure counts as an error and
  logs "Execution backend failed: {}".
- --report-json writes (atomically, indent=2, ensure_ascii=False, trailing
  newline) a dict with keys version, dryrun, check, backend, pool_method, walker
  ("fastwalk" or "pathlib"), discovered, processed, complete (processed ==
  discovered), unreported_files, changed, errors, source_bytes_reduced,
  elapsed_seconds, discovery_errors ([{path, error}...]), files (the rows).
  Failure logs "Cannot write JSON report {}: {}" and counts as an error.
- Final stdout: blank line + "{label}: {green(total)} bytes" where label is
  "Would reduce source bytes" (dry-run), "Total source bytes reduced" (backup) or
  "Total space freed"; --check prints "Would modify {n} file(s)." or "No files
  would be modified."; plain dry-run prints "Dry run: {n} file(s) would change;
  no source files or backups written."; backup without dry-run prints "Backup
  copies consume additional space; byte totals count source files only."; errors
  print "Errors: {n}; details logged to {error_log name}" to stderr; -t prints
  "Total elapsed: {seconds:.4f}s". Logs "Finished: {} changed, {} errors, {}
  source bytes reduced, {:.4f}s". Exit: 1 when any errors; 1 when --check and
  changed; else 0.

PUBLIC INTERFACE (module top level; exact)
- __version__: str = "2.0.0"; _Edit = tuple[int, int, bytes]; METHODS: tuple of 21
  pool-method names: mp.map, mp.imap, mp.imap_unordered, mp.map_async, mp.starmap,
  mp.starmap_async, mp.apply, mp.apply_async, threadpool.(same 8), cf.process,
  cf.thread, cf.interpreter, joblib.
- SKIP_DIRS: frozenset[str] = {".git", ".hg", ".svn", ".bzr", ".venv", "venv",
  "env", ".env", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache",
  ".ruff_cache", ".cache", ".tox", ".nox", ".ipynb_checkpoints", "build", "dist",
  "out", "target", ".eggs", "site-packages", ".idea", ".vscode", "htmlcov",
  "coverage"}.
- @dataclass(slots=True) StripFileResult: path: Path; saved: int = 0; modified:
  bool = False; error: str | None = None; elapsed: float = 0.0; diff: str = "";
  backup: Path | None = None; traceback: str = "".
- @dataclass(frozen=True, slots=True) FileOptions: comments=False, docstrings=
  False, backend="tree-sitter", blank_lines=False, strip_all=False, dryrun=False,
  backup=False, diff=False, preserve_mtime=False, no_fsync=False.
- @dataclass(frozen=True, slots=True) Task: path: Path; options: FileOptions.
- class WalkFiles(Protocol): __call__(self, root: str | Path, /) -> list[Path].
- @dataclass(frozen=True, slots=True) DiscoveryIssue: path: Path; error: str.
- class ASTStripper - base stripper (see algorithms); subclasses TSStripper
  (tree-sitter comment collection; parser from tspack.get_parser("python") with a
  fallback to tree_sitter.Parser(tree_sitter.Language(tree_sitter_python.
  language()))) and CSTStripper (libcst-based strip()).
- Functions: _scandir_glob(root, pattern, *, recursive=False) -> Iterator[Path];
  make_diff(before: str, after: str, name: str) -> str; create_backup(path: Path,
  original: bytes, *, no_fsync: bool = False) -> Path; remove_blank_lines(source:
  str) -> str; _cst_transformer_types(strip_all: bool) -> tuple of two
  CSTTransformer classes; _libcst_strip(source: str, comments: bool, docstrings:
  bool, strip_all: bool = False) -> str; get_worker_stripper(options: FileOptions)
  -> ASTStripper; process_file(task: Task) -> StripFileResult;
  check_interpreter_backend(backend: str) -> str; process_file_wire(payload:
  bytes) -> bytes; result_from_wire(payload: bytes) -> StripFileResult;
  should_skip(path: Path, root_dir: Path) -> bool; is_python_file(path: Path,
  issues: list[DiscoveryIssue] | None = None) -> bool; is_skip_dir(path: Path) ->
  bool; has_symlink_component(path: Path) -> bool; record_discovery_error(path:
  Path, exc: Exception, issues) -> None; is_excluded(path: Path, root: Path,
  patterns: tuple[str, ...]) -> bool; pathlib_walk_files(root_dir: Path, *,
  exclude_dirs=frozenset(), excludes=(), issues=None) -> Iterator[Path];
  iter_python_files(root_dir: Path, *, use_fastwalk=False, exclude_dirs=(),
  excludes=(), issues=None) -> Iterator[Path]; iter_input_files(inputs, *,
  use_fastwalk=False, exclude_dirs=(), excludes=(), issues=None) ->
  Iterator[Path]; _run_pool_operation(pool, operation, tasks, chunk) ->
  Iterator[StripFileResult]; run_tasks(tasks: list[Task], method: str, workers:
  int, chunksize: int | None = None) -> Iterator[StripFileResult];
  write_json_report(path: Path, report: dict[str, object]) -> None;
  colorize_diff(diff: str, color: bool) -> str; main() -> int; entrypoint() ->
  int.
- class _WorkerState: strippers cache dict keyed by (backend, comments, docstrings,
  blank_lines, strip_all).

ARCHITECTURE & ALGORITHMS
- ASTStripper(strip_comments, strip_docstrings, remove_blank_lines=False,
  strip_all=False): each strip flag becomes "or strip_all". Keeps: shebangs
  (first line starting "#!"), encoding cookies (first two lines matching the bytes
  pattern "coding" + ":" or "=" + optional whitespace + letters/digits/underscore/
  dot/hyphen), and directive comments matching, case-insensitively, a hash,
  optional spaces, then type|fmt|ruff|editor at a word boundary. strip() parses
  with ast, encodes to UTF-8, applies docstring edits then comment edits (only
  when a "#" byte remains), decodes back, optionally removes blank lines, and
  (when changed and blank lines were not removed) re-parses with ast as a guard.
- Comment collection (default tokenizer-based): tokenize the source; for each
  COMMENT token not kept, compute byte offsets; when only spaces/tabs precede it
  on the line, cut from line start through the line end; otherwise cut the comment
  plus immediately preceding spaces/tabs. TSStripper overrides this by walking
  tree-sitter nodes of type "comment" with the same line/keep logic.
- Docstring collection (ast-based, shared): for Module/FunctionDef/
  AsyncFunctionDef/ClassDef whose first body statement is a string constant
  expression - module docstrings only under strip_all - when the docstring is
  alone on its lines, the next statement is not another string, and (it is a
  module or the block has more statements), remove the whole lines; a module
  docstring followed by a non-string statement is cut with an optional trailing
  semicolon; every other case is replaced by the bytes "pass" so blocks never
  become empty. Edits are applied sorted; overlapping edits raise ValueError
  "Overlapping source edits".
- CST backend (_libcst_strip): validate with ast.parse, parse with
  cst.parse_module, visit a docstring remover then a comment remover
  (classes built per strip_all, cached on the current thread under the attribute
  "_strip_python_cst_types_v1"), and ast.parse the result. The comment remover
  keeps header shebang/cookie comments and directive comments (unless strip_all),
  dropping comment EmptyLines and clearing trailing comments. The docstring
  remover replaces or drops the first statement of suites (SimpleStatementSuite
  first statement becomes Pass with the same semicolon; a sole docstring line in
  an IndentedBlock with more body and no trailing comment is dropped, its
  leading lines merged onto the next statement, when that next statement is not
  itself a docstring; otherwise the first statement becomes Pass); under
  strip_all the module docstring is removed with the same next-string care.
- remove_blank_lines(source): protect lines spanned by multi-line tokens, lines
  whose predecessor ends with a backslash (line continuation), and the first two
  lines when they contain an encoding cookie; drop lines that are blank after
  stripping spaces/tabs/formfeed/CR/LF; then require identical ast.dump (without
  attributes) before and after, else raise ValueError "Blank-line removal would
  change the AST; not written".
- strip_file(path, *, dryrun=False, backup=False, show_diff=False,
  preserve_mtime=False, no_fsync=False) -> StripFileResult: refuse symlinks
  (ValueError "Refusing to replace a symbolic link"); capture atime/mtime when
  preserving; read bytes and decode via tokenize.detect_encoding; strip; when the
  text changed: serialize with "utf-8" under strip_all else the detected
  encoding, verify the serialized bytes' own encoding declaration decodes back
  to the same text (else ValueError "Output encoding declaration does not match
  serialized source"); record saved bytes and modified; build the diff when
  requested (make_diff with fromfile "a/{name}", tofile "b/{name}", appending a
  backslash + "No newline at end of file" marker line for unterminated lines);
  unless dry-run:
  optionally create_backup (which re-checks the file has not changed), then
  atomically write (mkstemp ".{name}." prefix in the parent dir, ".tmp" suffix,
  write + flush + optional fsync, chmod to the original mode, refuse replacement
  when the path became a symlink or its bytes changed mid-run - RuntimeError
  "File changed while processing; not replaced" - then os.replace and unlink of
  the temp in a finally), and restore times via os.utime. Any exception becomes
  result.error "{ExcType}: {exc}" plus a full traceback, zeroing saved/modified.
- create_backup: exclusive-create ("xb") "{name}.bak" holding the original bytes
  (optional fsync, chmod to the source mode); on any error unlink and re-raise.
- Discovery: iter_python_files expanduser().absolute()s the root; refuses roots
  with any symlink component; a regular file input is yielded when it passes
  should_skip vs its parent, the parent is not excluded, it is not excluded by
  glob and is_python_file; a non-directory non-file input raises ValueError
  "Input is not a regular file or directory: {root}"; skipped-directory roots
  yield nothing. Default walker (pathlib_walk_files): iterative stack walk using
  _scandir_glob(directory, "*", recursive=True), skipping symlinked directories,
  SKIP_DIRS and *.egg-info directories and excluded paths, classifying entries
  via cached scandir info or lstat, recording OSError per entry as DiscoveryIssue
  (also logged via loguru bound with traceback/file_path). fastwalk branch
  imports fastwalk.walk_files, resolves relative results against the root, and
  applies the same skip rules with a safe-parents cache. is_python_file accepts
  ".py" (case-insensitive) or, for extensionless files, a "#!" first line whose
  interpreter (after shlex splitting, resolving "env" with the first non-flag
  non-assignment argument) matches python/pypy with optional 2/3 or dotted
  version suffixes. iter_input_files deduplicates across inputs and records
  per-input errors.
- _scandir_glob: a pure-os.scandir reimplementation of Path.glob/rglob ("*" is
  non-recursive, recursive=True prepends "**"); supports *, ?, [...] and
  whole-component ** (never descending symlinked directories), rejects
  non-relative patterns (NotImplementedError "Non-relative patterns are
  unsupported"), empty non-recursive patterns (ValueError "Unacceptable pattern:
  {pattern!r}") and "**" inside a component (ValueError "Invalid pattern: '**'
  can only be an entire path component"); ".." components are allowed; duplicate
  results from double-"**" patterns are deduplicated.
- Pools (run_tasks): workers = min(workers, len(tasks)); chunk = chunksize or
  max(1, min(64, ceil(len(tasks) / (4 * workers)))); chunk < 1 raises ValueError
  "chunksize must be at least 1". "mp." and "threadpool." prefixes select
  multiprocessing.pool Pool/ThreadPool with the suffix operation (map, imap,
  imap_unordered, map_async, starmap, starmap_async, apply, apply_async; unknown
  raises ValueError "Unknown pool operation: {operation}"). "cf.process",
  "cf.thread", "cf.interpreter" select the corresponding concurrent.futures
  executor (missing InterpreterPoolExecutor raises RuntimeError "{name} requires
  Python 3.14+"); cf.interpreter first probes every needed backend inside the
  pool via check_interpreter_backend (stripping "x = 1 # probe") and raises
  RuntimeError "{backend} cannot run in InterpreterPoolExecutor: {problem}. Use
  -b ast or --pool-method cf.process instead." on failure, then ships tasks as
  JSON bytes (process_file_wire) and decodes results (result_from_wire). Any
  other method uses joblib Parallel(n_jobs=workers, backend="loky",
  return_as="generator") with delayed(process_file). run_tasks imports joblib at
  entry, so joblib must be importable for every pool method.
- Worker strippers are cached per thread (attribute
  "_strip_python_worker_state_v1") keyed by (backend, comments, docstrings,
  blank_lines, strip_all); process_file wraps strip_file and converts any
  exception into an error result with traceback.

EDGE CASES & ERROR HANDLING
- Symlinks: top-level inputs may be resolved with --follow-symlinks; every nested
  symlink (file or directory component) is refused/skipped; strip_file refuses to
  replace symlinks.
- Backups never overwrite (exclusive create); failures unlink the partial file.
- Writes are refused when the file changed mid-run (symlink or content re-check
  against the bytes originally read).
- Output encoding: strip_all re-encodes as UTF-8; otherwise the declared encoding
  is kept and its cookie must still match the serialized bytes.
- Blank-line removal is AST-verified; token-level protections keep multiline
  strings, continuations and encoding cookies intact.
- Every per-file exception is captured into StripFileResult (error + traceback)
  and counted; discovery errors become DiscoveryIssue records; the run still
  finishes and exits 1 when any error occurred.
- Empty task lists are a no-op; oversize files are skipped with a debug log.
- NO_COLOR, non-TTY stdout and --color never disable color everywhere.

NON-FUNCTIONAL
- Determinism: files processed from a sorted list; diffs and reports are stable.
- Performance: adaptive chunking (up to 64), per-thread stripper caches, scandir-
  based globbing, optional external fastwalk; fsync can be skipped on Termux/FUSE.
- Atomicity: source writes, backups and the JSON report all use mkstemp +
  os.replace with cleanup on failure; the temp file is always unlinked.
- Exit codes: 0 success; 1 errors, fatal errors, or --check with pending changes;
  130 on Ctrl-C."""

from __future__ import annotations
import argparse
import ast
from contextlib import nullcontext, suppress
from dataclasses import asdict, dataclass
import difflib
import fnmatch
from fnmatch import translate
import importlib
import importlib.util
import io
import json
import multiprocessing as mp
from multiprocessing.pool import (
    Pool as MpPool,
    ThreadPool,
)
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import threading
from time import perf_counter
import tokenize
import traceback
from typing import TYPE_CHECKING, Protocol, cast

import libcst as cst
import tspack


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from libcst import CSTTransformer


def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
    """Yield existing paths below *root* matching the glob *pattern*.

    Drop-in replacement for ``Path.glob()``/``Path.rglob()`` with the same
    pattern semantics (``*``, ``?``, ``[...]`` and whole-component ``**``
    wildcards; dotfiles are matched; ``**`` does not descend into symlinked
    directories), but the tree is walked with ``os.scandir()`` so entries
    are classified from directory data without extra stat() calls.
    ``_scandir_glob(root, pat)`` mirrors ``root.glob(pat)`` and
    ``_scandir_glob(root, pat, recursive=True)`` mirrors ``root.rglob(pat)``.
    """
    if pattern.startswith("/"):
        msg = "Non-relative patterns are unsupported"
        raise NotImplementedError(msg)
    parts = [part for part in pattern.split("/") if part and part != "."]
    if pattern and pattern.endswith("/"):
        parts.append("")
    if recursive:
        parts.insert(0, "**")
    elif not pattern:
        msg = f"Unacceptable pattern: {pattern!r}"
        raise ValueError(msg)
    for part in parts:
        if part not in ("", "**") and "**" in part:
            msg = "Invalid pattern: '**' can only be an entire path component"
            raise ValueError(msg)
    matchers = {part: re.compile(translate(part)).match for part in set(parts) if part not in ("", "**", "..")}

    def iter_dirs(directory: Path) -> Iterator[Path]:
        # Directories at and below *directory*, in the order Path.glob()
        # visits them for a '**' component: *directory* itself, then each
        # directory's children as the tree is walked depth-first.
        yield directory
        pending = [directory]
        while pending:
            current = pending.pop()
            try:
                with os.scandir(current) as entries:
                    children = []
                    for entry in entries:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                children.append(entry.name)
                        except OSError:
                            pass
            except OSError:
                continue
            for name in children:
                yield current / name
            pending.extend(current / name for name in reversed(children))

    def select(directory: Path, remaining: list[str]) -> Iterator[Path]:
        if not remaining or not remaining[0]:
            yield directory
            return
        part, rest = remaining[0], remaining[1:]
        if part == "**":
            if "**" in rest:
                seen: set[Path] = set()
                for start in iter_dirs(directory):
                    for path in select(start, rest):
                        if path not in seen:
                            seen.add(path)
                            yield path
            else:
                for start in iter_dirs(directory):
                    yield from select(start, rest)
        elif part == "..":
            yield from select(directory / "..", rest)
        else:
            match = matchers[part]
            try:
                # Snapshot so the scandir handle is closed before recursing.
                with os.scandir(directory) as entries:
                    collected = list(entries)
            except OSError:
                return
            for entry in collected:
                if rest:
                    try:
                        if not entry.is_dir():
                            continue
                    except OSError:
                        continue
                if match(entry.name):
                    yield from select(directory / entry.name, rest)

    if not root.is_dir():
        return
    yield from select(root, parts)


__version__: str = "2.0.0"

_Edit = tuple[int, int, bytes]


@dataclass(slots=True)
class StripFileResult:
    path: Path
    saved: int = 0
    modified: bool = False
    error: str | None = None
    elapsed: float = 0.0
    diff: str = ""
    backup: Path | None = None
    traceback: str = ""


class ASTStripper:
    _DIRECTIVE_RE = re.compile(r"^#\s*(?:type|fmt|ruff|editor)\b", re.IGNORECASE)
    _COOKIE_RE = re.compile(rb"coding[:=]\s*[-\w.]+")

    def __init__(
        self, strip_comments: bool, strip_docstrings: bool, remove_blank_lines: bool = False, strip_all: bool = False
    ) -> None:
        self.strip_comments = strip_comments or strip_all
        self.strip_docstrings = strip_docstrings or strip_all
        self.strip_all = strip_all
        self.remove_blank_lines = remove_blank_lines

    @staticmethod
    def _line_start(src: bytes, pos: int) -> int:
        return src.rfind(b"\n", 0, pos) + 1

    @staticmethod
    def _line_end(src: bytes, pos: int) -> int:
        end = src.find(b"\n", pos)
        return len(src) if end < 0 else end + 1

    def _keep_comment(self, text: str, row: int) -> bool:
        if self.strip_all:
            return False
        return bool(
            (row == 0 and text.startswith("#!"))
            or (row < 2 and self._COOKIE_RE.search(text.encode("utf-8")))
            or self._DIRECTIVE_RE.match(text)
        )

    def _collect_comments(self, src: bytes) -> list[_Edit]:
        source = src.decode("utf-8")
        lines = io.StringIO(source).readlines()
        offsets: list[int] = [0]
        for line in lines:
            offsets.append(offsets[-1] + len(line.encode("utf-8")))
        edits: list[_Edit] = []
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type != tokenize.COMMENT:
                continue
            row, column = token.start
            if self._keep_comment(token.string, row - 1):
                continue
            line = lines[row - 1]
            line_start = offsets[row - 1]
            start = line_start + len(line[:column].encode("utf-8"))
            end = line_start + len(line[: token.end[1]].encode("utf-8"))
            if not src[line_start:start].strip(b" \t"):
                edits.append((line_start, self._line_end(src, end), b""))
            else:
                while start > line_start and src[start - 1 : start] in (b" ", b"\t"):
                    start -= 1
                edits.append((start, end, b""))
        return edits

    def _collect_docstrings(self, src: bytes, tree: ast.AST) -> list[_Edit]:
        lines = io.BytesIO(src).readlines()
        offsets = [0]
        for line in lines:
            offsets.append(offsets[-1] + len(line))
        edits: list[_Edit] = []
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(node, ast.Module) and not self.strip_all:
                continue
            if not node.body:
                continue
            first = node.body[0]
            if not (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                continue
            start = offsets[first.lineno - 1] + first.col_offset
            assert first.end_lineno is not None
            assert first.end_col_offset is not None
            end = offsets[first.end_lineno - 1] + first.end_col_offset
            line_start = self._line_start(src, start)
            line_end = self._line_end(src, end)
            alone_on_lines = not src[line_start:start].strip() and not src[end:line_end].strip()
            next_is_string = (
                len(node.body) > 1
                and isinstance(node.body[1], ast.Expr)
                and isinstance(node.body[1].value, ast.Constant)
                and isinstance(node.body[1].value.value, str)
            )
            if alone_on_lines and not next_is_string and (isinstance(node, ast.Module) or len(node.body) > 1):
                edits.append((line_start, line_end, b""))
            elif isinstance(node, ast.Module) and not next_is_string:
                tail = end
                while tail < len(src) and src[tail : tail + 1] in (b" ", b"\t"):
                    tail += 1
                if src[tail : tail + 1] == b";":
                    tail += 1
                    while tail < len(src) and src[tail : tail + 1] in (b" ", b"\t"):
                        tail += 1
                    end = tail
                edits.append((start, end, b""))
            else:
                edits.append((start, end, b"pass"))
        return edits

    def strip(self, source: str) -> str:
        tree = ast.parse(source)
        src = source.encode("utf-8")
        if self.strip_docstrings:
            src = self._apply(src, self._collect_docstrings(src, tree))
        if self.strip_comments and b"#" in src:
            src = self._apply(src, self._collect_comments(src))
        result = src.decode("utf-8")
        if self.remove_blank_lines:
            result = remove_blank_lines(result)
        if result != source and not self.remove_blank_lines:
            ast.parse(result)
        return result

    @staticmethod
    def _apply(src: bytes, edits: list[_Edit]) -> bytes:
        out = bytearray()
        cursor = 0
        for start, end, replacement in sorted(edits):
            if start < cursor:
                msg = "Overlapping source edits"
                raise ValueError(msg)
            out.extend(src[cursor:start])
            out.extend(replacement)
            cursor = end
        out.extend(src[cursor:])
        return bytes(out)

    @staticmethod
    def _atomic_write(path: Path, data: bytes, original: bytes, *, no_fsync: bool = False) -> None:
        import tempfile

        mode = stat.S_IMODE(path.stat().st_mode)
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        temp = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                if not no_fsync:
                    with suppress(OSError):
                        os.fsync(stream.fileno())
            with suppress(OSError):
                temp.chmod(mode)
            if path.is_symlink() or path.read_bytes() != original:
                msg = "File changed while processing; not replaced"
                raise RuntimeError(msg)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)

    def strip_file(
        self,
        path: Path,
        *,
        dryrun: bool = False,
        backup: bool = False,
        show_diff: bool = False,
        preserve_mtime: bool = False,
        no_fsync: bool = False,
    ) -> StripFileResult:
        started = perf_counter()
        result = StripFileResult(path)
        try:
            if path.is_symlink():
                msg = "Refusing to replace a symbolic link"
                raise ValueError(msg)
            original_mtime = 0.0
            original_atime = 0.0
            if preserve_mtime:
                st = path.stat()
                original_mtime = st.st_mtime
                original_atime = st.st_atime
            original = path.read_bytes()
            encoding, _ = tokenize.detect_encoding(io.BytesIO(original).readline)
            source = original.decode(encoding)
            stripped = self.strip(source)
            if stripped != source:
                output_encoding = "utf-8" if self.strip_all else encoding
                data = stripped.encode(output_encoding)
                actual_encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
                if data.decode(actual_encoding) != stripped:
                    msg = "Output encoding declaration does not match serialized source"
                    raise ValueError(msg)
                result.saved = len(original) - len(data)
                result.modified = True
                if show_diff:
                    result.diff = make_diff(source, stripped, path.name)
                if not dryrun:
                    if backup:
                        if path.is_symlink() or path.read_bytes() != original:
                            msg = "File changed while processing; not replaced"
                            raise RuntimeError(msg)
                        result.backup = create_backup(path, original, no_fsync=no_fsync)
                    self._atomic_write(path, data, original, no_fsync=no_fsync)
                    if preserve_mtime:
                        with suppress(OSError):
                            os.utime(path, (original_atime, original_mtime))
        except Exception as exc:
            result.error = f"{type(exc).__name__}: {exc}"
            result.traceback = traceback.format_exc()
            result.saved = 0
            result.modified = False
        result.elapsed = perf_counter() - started
        return result


def make_diff(before: str, after: str, name: str) -> str:
    output: list[str] = []
    for line in difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True), fromfile=f"a/{name}", tofile=f"b/{name}"
    ):
        output.append(line)
        if not line.endswith("\n"):
            output.append("\n\\ No newline at end of file\n")
    return "".join(output)


def create_backup(path: Path, original: bytes, *, no_fsync: bool = False) -> Path:
    backup = path.with_name(path.name + ".bak")
    with backup.open("xb") as stream:
        try:
            stream.write(original)
            stream.flush()
            if not no_fsync:
                with suppress(OSError):
                    os.fsync(stream.fileno())
            with suppress(OSError):
                backup.chmod(stat.S_IMODE(path.stat().st_mode))
        except BaseException:
            backup.unlink(missing_ok=True)
            raise
    return backup


def remove_blank_lines(source: str) -> str:
    protected: set[int] = set()
    tokens = tokenize.generate_tokens(io.StringIO(source).readline)
    for token in tokens:
        if token.start[0] != token.end[0]:
            protected.update(range(token.start[0], token.end[0] + 1))
    lines = io.StringIO(source).readlines()
    for row, line in enumerate(lines, 1):
        if line.rstrip("\r\n").endswith("\\"):
            protected.add(row + 1)
        if row <= 2 and ASTStripper._COOKIE_RE.search(line.encode("utf-8")):
            protected.update(range(1, row + 1))
    result = "".join(line for row, line in enumerate(lines, 1) if row in protected or line.strip(" \t\f\r\n"))
    before = ast.dump(ast.parse(source), include_attributes=False)
    after = ast.dump(ast.parse(result), include_attributes=False)
    if before != after:
        msg = "Blank-line removal would change the AST; not written"
        raise ValueError(msg)
    return result


class TSStripper(ASTStripper):
    def __init__(
        self, strip_comments: bool, strip_docstrings: bool, remove_blank_lines: bool = False, strip_all: bool = False
    ) -> None:
        import tree_sitter
        import tree_sitter_python

        super().__init__(strip_comments, strip_docstrings, remove_blank_lines, strip_all)
        try:
            self._parser = tspack.get_parser("python")
        except (ImportError, LookupError):
            self._parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_python.language()))

    def _collect_comments(self, src: bytes) -> list[_Edit]:
        edits: list[_Edit] = []
        stack = [self._parser.parse(src).root_node]
        while stack:
            node = stack.pop()
            if node.type != "comment":
                stack.extend(reversed(node.children))
                continue
            text = src[node.start_byte : node.end_byte]
            row = node.start_point.row
            if self._keep_comment(text.decode("utf-8"), row):
                continue
            start = self._line_start(src, node.start_byte)
            if not src[start : node.start_byte].strip(b" \t"):
                edits.append((start, self._line_end(src, node.end_byte), b""))
            else:
                start = node.start_byte
                while start and src[start - 1 : start] in (b" ", b"\t"):
                    start -= 1
                edits.append((start, node.end_byte, b""))
        return edits


def _cst_transformer_types(strip_all: bool) -> tuple[type[CSTTransformer], type[CSTTransformer]]:

    thread = threading.current_thread()
    cache = getattr(thread, "_strip_python_cst_types_v1", None)
    if cache is None:
        cache = {}
        thread._strip_python_cst_types_v1 = cache
    if strip_all in cache:
        return cast("tuple[type[CSTTransformer], type[CSTTransformer]]", cache[strip_all])

    class _CommentRemover(cst.CSTTransformer):
        def __init__(self) -> None:
            self._header_comments: set[int] = set()

        def visit_Module(self, node: cst.Module) -> bool:
            if not strip_all:
                for row, line in enumerate(node.header[:2]):
                    comment = line.comment
                    if comment is not None and (
                        (row == 0 and comment.value.startswith("#!"))
                        or ASTStripper._COOKIE_RE.search(comment.value.encode("utf-8"))
                    ):
                        self._header_comments.add(id(comment))
            return True

        def _keep(self, comment: cst.Comment) -> bool:
            return not strip_all and bool(
                id(comment) in self._header_comments or ASTStripper._DIRECTIVE_RE.match(comment.value)
            )

        def leave_EmptyLine(
            self, original_node: cst.EmptyLine, updated_node: cst.EmptyLine
        ) -> cst.EmptyLine | cst.RemovalSentinel:
            if original_node.comment is not None and not self._keep(original_node.comment):
                return cst.RemoveFromParent()
            return updated_node

        def leave_TrailingWhitespace(
            self, original_node: cst.TrailingWhitespace, updated_node: cst.TrailingWhitespace
        ) -> cst.TrailingWhitespace:
            if original_node.comment is not None and not self._keep(original_node.comment):
                return updated_node.with_changes(comment=None, whitespace=cst.SimpleWhitespace(""))
            return updated_node

    class _DocstringRemover(cst.CSTTransformer):
        @staticmethod
        def _is_docstring(expr: cst.CSTNode) -> bool:
            if not isinstance(expr, cst.Expr):
                return False
            if not isinstance(expr.value, (cst.SimpleString, cst.ConcatenatedString)):
                return False
            try:
                value = ast.literal_eval(cst.Module([]).code_for_node(expr.value))
            except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
                return False
            return isinstance(value, str)

        def _strip_suite(self, suite: cst.BaseSuite) -> cst.BaseSuite:
            if isinstance(suite, cst.SimpleStatementSuite):
                if suite.body and self._is_docstring(suite.body[0]):
                    first = suite.body[0]
                    return suite.with_changes(body=[cst.Pass(semicolon=first.semicolon), *suite.body[1:]])
                return suite
            if not isinstance(suite, cst.IndentedBlock) or not suite.body:
                return suite
            first = suite.body[0]
            if not isinstance(first, cst.SimpleStatementLine) or not first.body:
                return suite
            if not self._is_docstring(first.body[0]):
                return suite
            if (
                len(first.body) == 1
                and len(suite.body) > 1
                and first.trailing_whitespace.comment is None
                and not (
                    isinstance(suite.body[1], cst.SimpleStatementLine) and self._is_docstring(suite.body[1].body[0])
                )
            ):
                rest = list(suite.body[1:])
                next_stmt = rest[0]
                assert isinstance(next_stmt, (cst.SimpleStatementLine, cst.BaseCompoundStatement))
                rest[0] = next_stmt.with_changes(leading_lines=(*first.leading_lines, *next_stmt.leading_lines))
                return suite.with_changes(body=rest)
            replacement = first.with_changes(body=[cst.Pass(semicolon=first.body[0].semicolon), *first.body[1:]])
            return suite.with_changes(body=[replacement, *suite.body[1:]])

        def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
            if not strip_all or not updated_node.body:
                return updated_node
            first = updated_node.body[0]
            if not isinstance(first, cst.SimpleStatementLine) or not first.body:
                return updated_node
            if not self._is_docstring(first.body[0]):
                return updated_node
            if len(first.body) > 1:
                remaining = (
                    [cst.Pass(semicolon=first.body[0].semicolon), *first.body[1:]]
                    if self._is_docstring(first.body[1])
                    else list(first.body[1:])
                )
                replacement = first.with_changes(body=remaining)
                return updated_node.with_changes(body=[replacement, *updated_node.body[1:]])
            next_is_string = (
                len(updated_node.body) > 1
                and isinstance(updated_node.body[1], cst.SimpleStatementLine)
                and self._is_docstring(updated_node.body[1].body[0])
            )
            if next_is_string:
                replacement = first.with_changes(body=[cst.Pass()])
                return updated_node.with_changes(body=[replacement, *updated_node.body[1:]])
            return updated_node.with_changes(body=updated_node.body[1:])

        def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.FunctionDef:
            return updated_node.with_changes(body=self._strip_suite(updated_node.body))

        def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef) -> cst.ClassDef:
            return updated_node.with_changes(body=self._strip_suite(updated_node.body))

    result = (_CommentRemover, _DocstringRemover)
    cache[strip_all] = result
    return result


def _libcst_strip(source: str, comments: bool, docstrings: bool, strip_all: bool = False) -> str:

    comment_remover, docstring_remover = _cst_transformer_types(strip_all)
    ast.parse(source)
    module = cst.parse_module(source)
    if docstrings:
        module = cast("cst.Module", module.visit(docstring_remover()))
    if comments:
        module = cast("cst.Module", module.visit(comment_remover()))
    result = module.code
    ast.parse(result)
    return result


class CSTStripper(ASTStripper):
    def strip(self, source: str) -> str:
        result = _libcst_strip(source, self.strip_comments, self.strip_docstrings, self.strip_all)
        return remove_blank_lines(result) if self.remove_blank_lines else result


@dataclass(frozen=True, slots=True)
class FileOptions:
    comments: bool = False
    docstrings: bool = False
    backend: str = "tree-sitter"
    blank_lines: bool = False
    strip_all: bool = False
    dryrun: bool = False
    backup: bool = False
    diff: bool = False
    preserve_mtime: bool = False
    no_fsync: bool = False


@dataclass(frozen=True, slots=True)
class Task:
    path: Path
    options: FileOptions


class _WorkerState:
    def __init__(self) -> None:
        self.strippers: dict[tuple[str, bool, bool, bool, bool], ASTStripper] = {}


def get_worker_stripper(options: FileOptions) -> ASTStripper:
    thread = threading.current_thread()
    state = getattr(thread, "_strip_python_worker_state_v1", None)
    if state is None:
        state = _WorkerState()
        thread._strip_python_worker_state_v1 = state
    key = (options.backend, options.comments, options.docstrings, options.blank_lines, options.strip_all)
    cached = state.strippers.get(key)
    if cached is None:
        stripper_type = {"tree-sitter": TSStripper, "libcst": CSTStripper, "ast": ASTStripper}[options.backend]
        cached = stripper_type(options.comments, options.docstrings, options.blank_lines, options.strip_all)
        state.strippers[key] = cached
    return cast("ASTStripper", cached)


def process_file(task: Task) -> StripFileResult:
    started = perf_counter()
    path, options = task.path, task.options
    try:
        stripper = get_worker_stripper(options)
        result = stripper.strip_file(
            path,
            dryrun=options.dryrun,
            backup=options.backup,
            show_diff=options.diff,
            preserve_mtime=options.preserve_mtime,
            no_fsync=options.no_fsync,
        )
    except Exception as exc:
        result = StripFileResult(path, error=f"{type(exc).__name__}: {exc}", traceback=traceback.format_exc())
    result.elapsed = perf_counter() - started
    return result


def check_interpreter_backend(backend: str) -> str:
    try:
        get_worker_stripper(FileOptions(backend=backend, comments=True)).strip("x = 1 # probe\n")
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    return ""


def process_file_wire(payload: bytes) -> bytes:
    data = json.loads(payload)
    result = process_file(Task(Path(data["path"]), FileOptions(**data["options"])))
    output = asdict(result)
    output["path"] = str(result.path)
    output["backup"] = str(result.backup) if result.backup else None
    return json.dumps(output, ensure_ascii=False).encode("utf-8")


def result_from_wire(payload: bytes) -> StripFileResult:
    data = json.loads(payload)
    data["path"] = Path(data["path"])
    data["backup"] = Path(data["backup"]) if data["backup"] else None
    return StripFileResult(**data)


SKIP_DIRS: frozenset[str] = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".bzr",
    ".venv",
    "venv",
    "env",
    ".env",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".cache",
    ".tox",
    ".nox",
    ".ipynb_checkpoints",
    "build",
    "dist",
    "out",
    "target",
    ".eggs",
    "site-packages",
    ".idea",
    ".vscode",
    "htmlcov",
    "coverage",
})


class WalkFiles(Protocol):
    def __call__(self, root: str | Path, /) -> list[Path]: ...


def should_skip(path: Path, root_dir: Path) -> bool:
    root = root_dir.absolute()
    candidate = path if path.is_absolute() else path.absolute()
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        return True
    if ".." in relative.parts or is_skip_dir(root):
        return True
    if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in relative.parts[:-1]):
        return True
    current = candidate
    while current != root:
        if current.is_symlink():
            return True
        current = current.parent
    return has_symlink_component(root) or not candidate.is_file()


def is_python_file(path: Path, issues: list[DiscoveryIssue] | None = None) -> bool:
    if path.suffix.lower() == ".py":
        return True
    if path.suffix:
        return False
    try:
        with path.open("rb") as stream:
            first_line = stream.readline(4096).decode("utf-8", errors="replace")
    except OSError as exc:
        record_discovery_error(path, exc, issues)
        return False
    if not first_line.startswith("#!"):
        return False
    try:
        words = shlex.split(first_line[2:].strip())
    except ValueError:
        return False
    if not words:
        return False
    interpreter = Path(words[0]).name
    if interpreter == "env":
        candidates: list[str] = []
        try:
            for word in words[1:]:
                candidates.extend(shlex.split(word))
        except ValueError:
            return False
        interpreter = next((word for word in candidates if not word.startswith("-") and "=" not in word), "")
        interpreter = Path(interpreter).name
    return re.fullmatch(r"(?:python|pypy)(?:[23](?:\.\d+)*)?", interpreter) is not None


def is_skip_dir(path: Path) -> bool:
    return path.name in SKIP_DIRS or path.name.endswith(".egg-info")


def has_symlink_component(path: Path) -> bool:
    return path.is_symlink() or any(parent.is_symlink() for parent in path.parents)


@dataclass(frozen=True, slots=True)
class DiscoveryIssue:
    path: Path
    error: str


def record_discovery_error(path: Path, exc: Exception, issues: list[DiscoveryIssue] | None) -> None:
    from loguru import logger

    error = f"{type(exc).__name__}: {exc}"
    if issues is not None:
        issues.append(DiscoveryIssue(path, error))
    logger.bind(traceback=traceback.format_exc(), file_path=str(path)).error("Discovery {}: {}", path.name, error)


def is_excluded(path: Path, root: Path, patterns: tuple[str, ...]) -> bool:
    if not patterns:
        return False
    try:
        relative = path.relative_to(root).as_posix()
    except ValueError:
        return True
    return any(
        fnmatch.fnmatchcase(path.name, pattern) or fnmatch.fnmatchcase(relative, pattern) for pattern in patterns
    )


def pathlib_walk_files(
    root_dir: Path,
    *,
    exclude_dirs: frozenset[str] = frozenset(),
    excludes: tuple[str, ...] = (),
    issues: list[DiscoveryIssue] | None = None,
) -> Iterator[Path]:
    if has_symlink_component(root_dir) or is_skip_dir(root_dir) or root_dir.name in exclude_dirs:
        return
    pending = [root_dir]
    while pending:
        directory = pending.pop()
        try:
            if stat.S_ISLNK(directory.lstat().st_mode):
                continue
            for path in _scandir_glob(directory, "*", recursive=True):
                if is_excluded(path, root_dir, excludes):
                    continue
                try:
                    info = getattr(path, "info", None)
                    if info is not None:
                        if info.is_symlink():
                            continue
                        is_directory = info.is_dir(follow_symlinks=False)
                        is_regular = not is_directory and info.is_file(follow_symlinks=False)
                    else:
                        mode = path.lstat().st_mode
                        is_directory = stat.S_ISDIR(mode)
                        is_regular = stat.S_ISREG(mode)
                    if is_directory:
                        if not is_skip_dir(path) and path.name not in exclude_dirs:
                            pending.append(path)
                    elif is_regular:
                        yield path
                except OSError as exc:
                    record_discovery_error(path, exc, issues)
        except OSError as exc:
            record_discovery_error(directory, exc, issues)


def iter_python_files(
    root_dir: Path,
    *,
    use_fastwalk: bool = False,
    exclude_dirs: frozenset[str] = frozenset(),
    excludes: tuple[str, ...] = (),
    issues: list[DiscoveryIssue] | None = None,
) -> Iterator[Path]:
    root_dir = root_dir.expanduser().absolute()
    if has_symlink_component(root_dir):
        return
    mode = root_dir.stat().st_mode
    if stat.S_ISREG(mode):
        if (
            not should_skip(root_dir, root_dir.parent)
            and root_dir.parent.name not in exclude_dirs
            and not is_excluded(root_dir, root_dir.parent, excludes)
            and is_python_file(root_dir, issues)
        ):
            yield root_dir
        return
    if not stat.S_ISDIR(mode):
        msg = f"Input is not a regular file or directory: {root_dir}"
        raise ValueError(msg)
    if is_skip_dir(root_dir) or root_dir.name in exclude_dirs:
        return
    if use_fastwalk:
        walk_files = cast("WalkFiles", importlib.import_module("fastwalk").walk_files)
        safe_parents: dict[Path, bool] = {root_dir: True}
        for path in walk_files(root_dir):
            path = path if path.is_absolute() else root_dir / path
            try:
                relative = path.relative_to(root_dir)
                if ".." in relative.parts or is_excluded(path, root_dir, excludes):
                    continue
                parent_ok = safe_parents.get(path.parent)
                if parent_ok is None:
                    parent_ok = (
                        not any(
                            part in SKIP_DIRS or part in exclude_dirs or part.endswith(".egg-info")
                            for part in relative.parts[:-1]
                        )
                        and not any(
                            is_excluded(parent, root_dir, excludes)
                            for parent in path.parents
                            if parent != root_dir and root_dir in parent.parents
                        )
                        and not has_symlink_component(path.parent)
                    )
                    safe_parents[path.parent] = parent_ok
                if parent_ok and stat.S_ISREG(path.lstat().st_mode) and is_python_file(path, issues):
                    yield path
            except (OSError, ValueError) as exc:
                record_discovery_error(path, exc, issues)
    else:
        for path in pathlib_walk_files(root_dir, exclude_dirs=exclude_dirs, excludes=excludes, issues=issues):
            if is_python_file(path, issues):
                yield path


def iter_input_files(
    inputs: Iterable[Path],
    *,
    use_fastwalk: bool = False,
    exclude_dirs: frozenset[str] = frozenset(),
    excludes: tuple[str, ...] = (),
    issues: list[DiscoveryIssue] | None = None,
) -> Iterator[Path]:
    seen: set[Path] = set()
    for input_path in inputs:
        try:
            for path in iter_python_files(
                input_path, use_fastwalk=use_fastwalk, exclude_dirs=exclude_dirs, excludes=excludes, issues=issues
            ):
                if path not in seen:
                    seen.add(path)
                    yield path
        except (OSError, ValueError) as exc:
            record_discovery_error(input_path, exc, issues)


METHODS: tuple[str, ...] = (
    "mp.map",
    "mp.imap",
    "mp.imap_unordered",
    "mp.map_async",
    "mp.starmap",
    "mp.starmap_async",
    "mp.apply",
    "mp.apply_async",
    "threadpool.map",
    "threadpool.imap",
    "threadpool.imap_unordered",
    "threadpool.map_async",
    "threadpool.starmap",
    "threadpool.starmap_async",
    "threadpool.apply",
    "threadpool.apply_async",
    "cf.process",
    "cf.thread",
    "cf.interpreter",
    "joblib",
)


def _run_pool_operation(pool: MpPool, operation: str, tasks: list[Task], chunk: int) -> Iterator[StripFileResult]:
    if operation == "apply":
        for task in tasks:
            yield cast("StripFileResult", pool.apply(process_file, (task,)))
    elif operation == "apply_async":
        pending = [pool.apply_async(process_file, (task,)) for task in tasks]
        for result in pending:
            yield result.get()
    elif operation == "starmap":
        yield from pool.starmap(process_file, [(task,) for task in tasks], chunksize=chunk)
    elif operation == "starmap_async":
        yield from pool.starmap_async(process_file, [(task,) for task in tasks], chunksize=chunk).get()
    elif operation == "map":
        yield from pool.map(process_file, tasks, chunksize=chunk)
    elif operation == "map_async":
        yield from pool.map_async(process_file, tasks, chunksize=chunk).get()
    elif operation == "imap":
        yield from pool.imap(process_file, tasks, chunksize=chunk)
    elif operation == "imap_unordered":
        yield from pool.imap_unordered(process_file, tasks, chunksize=chunk)
    else:
        msg = f"Unknown pool operation: {operation}"
        raise ValueError(msg)


def run_tasks(tasks: list[Task], method: str, workers: int, chunksize: int | None = None) -> Iterator[StripFileResult]:
    import concurrent.futures as cf

    from joblib import Parallel, delayed

    if not tasks:
        return
    workers = min(workers, len(tasks))
    chunk = chunksize or max(1, min(64, (len(tasks) + 4 * workers - 1) // (4 * workers)))
    if chunk < 1:
        msg = "chunksize must be at least 1"
        raise ValueError(msg)
    if method.startswith(("mp.", "threadpool.")):
        pool_type: type[MpPool]
        if method.startswith("mp."):
            pool_type = MpPool
        else:
            pool_type = ThreadPool
        operation = method.split(".", 1)[1]
        with pool_type(workers) as pool:
            yield from _run_pool_operation(pool, operation, tasks, chunk)
    elif method.startswith("cf."):
        name = {
            "cf.process": "ProcessPoolExecutor",
            "cf.thread": "ThreadPoolExecutor",
            "cf.interpreter": "InterpreterPoolExecutor",
        }[method]
        executor_type = getattr(cf, name, None)
        if executor_type is None:
            msg = f"{name} requires Python 3.14+"
            raise RuntimeError(msg)
        with executor_type(max_workers=workers) as executor:
            if method == "cf.interpreter":
                for backend in {task.options.backend for task in tasks}:
                    problem = executor.submit(check_interpreter_backend, backend).result()
                    if problem:
                        msg = (
                            f"{backend} cannot run in InterpreterPoolExecutor: {problem}. "
                            "Use -b ast or --pool-method cf.process instead."
                        )
                        raise RuntimeError(msg)
                payloads = (
                    json.dumps({"path": str(task.path), "options": asdict(task.options)}).encode("utf-8")
                    for task in tasks
                )
                for payload in executor.map(process_file_wire, payloads):
                    yield result_from_wire(payload)
            else:
                yield from executor.map(process_file, tasks, chunksize=chunk)
    else:
        try:
            pass
        except ImportError as exc:
            msg = "Install joblib: python -m pip install joblib"
            raise RuntimeError(msg) from exc
        yield from Parallel(n_jobs=workers, backend="loky", return_as="generator")(
            delayed(process_file)(task) for task in tasks
        )


def write_json_report(path: Path, report: dict[str, object]) -> None:
    import tempfile

    data = (json.dumps(report, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            with suppress(OSError):
                os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def colorize_diff(diff: str, color: bool) -> str:
    if not color:
        return diff
    output: list[str] = []
    for line in diff.splitlines(keepends=True):
        code = (
            "1"
            if line.startswith(("---", "+++"))
            else (
                "32"
                if line.startswith("+")
                else "31"
                if line.startswith("-")
                else "36"
                if line.startswith("@@")
                else ""
            )
        )
        output.append(f"\033[{code}m{line}\033[0m" if code else line)
    return "".join(output)


def main() -> int:
    import concurrent.futures as cf

    from loguru import logger
    from rich.console import Console
    from rich.progress import BarColumn, Progress, TaskProgressColumn, TextColumn, TimeElapsedColumn
    from rich.text import Text

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "inputs",
        nargs="*",
        type=Path,
        metavar="PATH",
        help="Files/directories to process (default: current directory recursively)",
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--fastwalk", action="store_true", help="Use your optional Rust fastwalk walker instead of pathlib"
    )
    parser.add_argument("-c", action="store_true", help="Strip comments; keep directives and headers")
    parser.add_argument("-d", action="store_true", help="Strip function/class docstrings; keep module docstrings")
    parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="Strip ALL comments and docstrings, including module docs, headers and directives",
    )
    parser.add_argument(
        "-b",
        "--backend",
        choices=("tree-sitter", "libcst", "ast"),
        default="tree-sitter",
        help="Stripping backend (default: tree-sitter)",
    )
    parser.add_argument(
        "--remove-blank-lines", action="store_true", help="Remove blank lines outside strings (usable alone)"
    )
    parser.add_argument("--pool-method", choices=METHODS, default="mp.map", help="Execution backend (default: mp.map)")
    parser.add_argument(
        "-j", "--jobs", "--workers", dest="workers", type=int, default=4, help="Worker count (default: 4)"
    )
    parser.add_argument("--chunksize", type=int, help="Pool batch size (default: adaptive, up to 64)")
    parser.add_argument(
        "--exclude-dir",
        action="append",
        default=[],
        metavar="NAME",
        help="Additional directory basename to prune (repeatable)",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Exclude a basename or path relative to each input directory (repeatable)",
    )
    parser.add_argument(
        "--exclude-ext",
        action="append",
        default=[],
        metavar="EXT",
        help="Exclude files with the given extension (repeatable, dot optional)",
    )
    parser.add_argument("--max-size", type=int, metavar="BYTES", help="Skip files larger than BYTES bytes")
    parser.add_argument("--report-json", type=Path, metavar="PATH", help="Write an atomic machine-readable run report")
    parser.add_argument(
        "--error-log",
        type=Path,
        default=Path("strip_python.errors.log"),
        help="Error log with tracebacks (default: strip_python.errors.log; created only on error)",
    )
    parser.add_argument("--diff", action="store_true", help="Show unified diffs; combine with --dryrun to preview only")
    parser.add_argument(
        "--backup", action="store_true", help="Save originals as NAME.bak; refuse to overwrite existing backups"
    )
    parser.add_argument(
        "--dryrun", "--dry-run", action="store_true", help="Preview changes without writing files or backups"
    )
    parser.add_argument(
        "--check", action="store_true", help="Like --dryrun, but exit status is 1 if any file would change"
    )
    parser.add_argument(
        "--preserve-mtime", action="store_true", help="Restore original modification time after writing"
    )
    parser.add_argument(
        "--no-fsync", action="store_true", help="Skip fsync (useful on Termux / FUSE / network filesystems)"
    )
    parser.add_argument(
        "--follow-symlinks",
        action="store_true",
        help="Resolve top-level input symlinks (nested symlinks are still refused)",
    )
    parser.add_argument("-t", "--time", action="store_true", help="Show processing time for every file")
    parser.add_argument("--rich", action="store_true", help="Rich progress instead of per-file byte reports")
    parser.add_argument(
        "--color", choices=("auto", "always", "never"), default="auto", help="Color output (default: auto)"
    )
    parser.add_argument("--log-file", type=Path, help="Also append DEBUG-level Loguru logs to this file")
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="WARNING",
        help="Console log level (default: WARNING)",
    )
    args = parser.parse_intermixed_args()

    if args.check:
        args.dryrun = True
    if not (args.c or args.d or args.all or args.remove_blank_lines):
        args.c = args.d = True
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    if args.chunksize is not None and args.chunksize < 1:
        parser.error("--chunksize must be at least 1")
    if args.max_size is not None and args.max_size < 0:
        parser.error("--max-size must be non-negative")
    if any(not name or "/" in name or "\\" in name for name in args.exclude_dir):
        parser.error("--exclude-dir accepts a directory basename, not a path; use --exclude for patterns")
    if args.pool_method == "cf.interpreter" and not hasattr(cf, "InterpreterPoolExecutor"):
        parser.error("cf.interpreter requires Python 3.14+")

    dependencies: dict[str, str] = {}
    if args.backend == "tree-sitter":
        dependencies.update(tree_sitter="tree-sitter", tspack="tspack")
        if importlib.util.find_spec("tspack") is None:
            dependencies["tree_sitter_python"] = "tree-sitter-python"
    elif args.backend == "libcst":
        dependencies["libcst"] = "libcst"
    if args.pool_method == "joblib":
        dependencies["joblib"] = "joblib"
    if args.rich:
        dependencies["rich"] = "rich"
    missing = [package for module, package in dependencies.items() if importlib.util.find_spec(module) is None]
    if missing:
        parser.error("install dependencies: python -m pip install " + " ".join(missing))

    color = args.color == "always" or (args.color == "auto" and sys.stdout.isatty() and "NO_COLOR" not in os.environ)

    progress = None
    progress_id = None
    if args.rich:
        force_terminal = True if args.color == "always" else False if args.color == "never" else None
        console = Console(stderr=True, force_terminal=force_terminal, no_color=args.color == "never")
        progress = Progress(
            TextColumn("{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            TextColumn("{task.completed:.0f}/{task.total:.0f}"),
            TimeElapsedColumn(),
            console=console,
        )

    logger.remove()
    logger.configure(extra={"traceback": "", "file_path": ""})
    log_format = "<level>{level: <7}</level> | {message}"

    if progress is not None:

        def rich_log(message: str) -> None:
            progress.console.print(Text.from_ansi(message.rstrip()))

        logger.add(rich_log, level=args.log_level, format=log_format, colorize=False)
    else:
        logger.add(
            sys.stderr,
            level=args.log_level,
            format=log_format,
            colorize=args.color == "always"
            or (args.color == "auto" and sys.stderr.isatty() and "NO_COLOR" not in os.environ),
        )

    try:
        logger.add(
            args.error_log,
            level="ERROR",
            encoding="utf-8",
            delay=True,
            rotation="5 MB",
            retention=3,
            diagnose=False,
            format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level} | {extra[file_path]} | {message}\n{extra[traceback]}",
        )
        if args.log_file is not None:
            logger.add(
                args.log_file,
                level="DEBUG",
                encoding="utf-8",
                diagnose=False,
                format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level} | {extra[file_path]} | {message}\n{extra[traceback]}",
            )
    except (OSError, ValueError) as exc:
        logger.exception("Cannot configure log output: {}", exc)
        return 1

    started = perf_counter()
    discovery_issues: list[DiscoveryIssue] = []

    try:
        inputs: list[Path] = args.inputs or [Path.cwd()]
        if args.follow_symlinks:
            resolved: list[Path] = []
            for p in inputs:
                try:
                    resolved.append(p.expanduser().resolve())
                except (OSError, RuntimeError):
                    resolved.append(p.expanduser())
            inputs = resolved
        for input_path in inputs:
            expanded = input_path.expanduser()
            if not has_symlink_component(expanded.absolute()) and not expanded.exists():
                msg = f"Input does not exist: {input_path}"
                raise FileNotFoundError(msg)
        if args.fastwalk and not callable(getattr(importlib.import_module("fastwalk"), "walk_files", None)):
            msg_0 = "fastwalk.walk_files is missing or is not callable"
            raise AttributeError(msg_0)

        excludes_list = list(args.exclude)
        for ext in args.exclude_ext:
            ext = ext.strip().lstrip(".")
            if ext:
                excludes_list.append(f"*.{ext}")
        excludes = tuple(excludes_list)

        paths = sorted(
            iter_input_files(
                inputs,
                use_fastwalk=args.fastwalk,
                exclude_dirs=frozenset(args.exclude_dir),
                excludes=excludes,
                issues=discovery_issues,
            )
        )
        outputs = {
            Path(output).absolute()
            for output in (args.error_log, args.log_file, args.report_json)
            if output is not None
        }
        paths = [path for path in paths if path not in outputs]

        if args.max_size is not None:
            filtered: list[Path] = []
            for path in paths:
                try:
                    size = path.stat().st_size
                except OSError:
                    filtered.append(path)
                    continue
                if size > args.max_size:
                    logger.debug("Skipping {} (size {} > --max-size {})", path, size, args.max_size)
                    continue
                filtered.append(path)
            paths = filtered
    except (ImportError, AttributeError) as exc:
        logger.exception("Cannot load your fastwalk.walk_files API: {}. Install your custom fastwalk package.", exc)
        return 1
    except Exception as exc:
        logger.exception("File discovery failed: {}", exc)
        return 1

    options = FileOptions(
        comments=args.c,
        docstrings=args.d,
        backend=args.backend,
        blank_lines=args.remove_blank_lines,
        strip_all=args.all,
        dryrun=args.dryrun,
        backup=args.backup,
        diff=args.diff,
        preserve_mtime=args.preserve_mtime,
        no_fsync=args.no_fsync,
    )
    tasks = [Task(path, options) for path in paths]

    logger.info(
        "Found {} Python files; backend={}, pool={}, workers={}, dryrun={}",
        len(paths),
        args.backend,
        args.pool_method,
        args.workers,
        args.dryrun,
    )
    if args.all:
        logger.warning("--all removes executable shebangs, encoding comments and tool directives too.")

    def green(number: int) -> str:
        text = f"{number:,}"
        return f"\033[32m{text}\033[0m" if color else text

    total = changed = processed = 0
    errors = len(discovery_issues)
    report_rows: list[dict[str, object]] = []
    width = max((len(path.name) for path in paths), default=0)

    with progress if progress is not None else nullcontext():
        if progress is not None:
            progress_id = progress.add_task("Processing", total=len(paths))
        try:
            for result in run_tasks(tasks, args.pool_method, args.workers, args.chunksize):
                processed += 1
                if args.report_json is not None:
                    report_rows.append({
                        "path": str(result.path),
                        "modified": result.modified,
                        "bytes_reduced": result.saved,
                        "elapsed_seconds": result.elapsed,
                        "error": result.error,
                        "backup": str(result.backup) if result.backup else None,
                    })
                if result.error:
                    errors += 1
                    logger.bind(traceback=result.traceback, file_path=str(result.path)).error(
                        "{}: {}", result.path.name, result.error
                    )
                else:
                    total += result.saved
                    changed += result.modified
                    logger.debug(
                        "{}: modified={}, bytes_reduced={}, seconds={:.6f}, backup={}",
                        result.path.name,
                        result.modified,
                        result.saved,
                        result.elapsed,
                        result.backup.name if result.backup else None,
                    )
                    if result.diff:
                        diff = colorize_diff(result.diff, color)
                        if progress is not None:
                            progress.console.print(Text.from_ansi(diff), end="")
                        else:
                            print(diff, end="", flush=True)
                    if progress is None:
                        timing = f"  {result.elapsed:.4f}s" if args.time else ""
                        print(f"{result.path.name:<{width}}  {green(result.saved)}{timing}", flush=True)
                if progress is not None and progress_id is not None:
                    progress.update(progress_id, advance=1, description=result.path.name)
                    if args.time:
                        progress.console.print(Text(f"{result.path.name}  {result.elapsed:.4f}s"))
                elif result.error and args.time:
                    print(f"{result.path.name:<{width}}  {result.elapsed:.4f}s", flush=True)
        except Exception as exc:
            errors += 1
            logger.exception("Execution backend failed: {}", exc)

    if args.report_json is not None:
        try:
            write_json_report(
                args.report_json,
                {
                    "version": __version__,
                    "dryrun": options.dryrun,
                    "check": args.check,
                    "backend": options.backend,
                    "pool_method": args.pool_method,
                    "walker": "fastwalk" if args.fastwalk else "pathlib",
                    "discovered": len(paths),
                    "processed": processed,
                    "complete": processed == len(paths),
                    "unreported_files": len(paths) - processed,
                    "changed": changed,
                    "errors": errors,
                    "source_bytes_reduced": total,
                    "elapsed_seconds": perf_counter() - started,
                    "discovery_errors": [{"path": str(issue.path), "error": issue.error} for issue in discovery_issues],
                    "files": report_rows,
                },
            )
        except Exception as exc:
            errors += 1
            logger.exception("Cannot write JSON report {}: {}", args.report_json, exc)

    label = (
        "Would reduce source bytes"
        if args.dryrun
        else "Total source bytes reduced"
        if args.backup
        else "Total space freed"
    )
    print(f"\n{label}: {green(total)} bytes")
    if args.check:
        if changed:
            print(f"Would modify {changed} file(s).")
        else:
            print("No files would be modified.")
    elif args.dryrun:
        print(f"Dry run: {changed} file(s) would change; no source files or backups written.")
    if args.backup and not args.dryrun:
        print("Backup copies consume additional space; byte totals count source files only.")
    if errors:
        print(f"Errors: {errors}; details logged to {args.error_log.name}", file=sys.stderr)
    if args.time:
        print(f"Total elapsed: {perf_counter() - started:.4f}s")

    logger.info(
        "Finished: {} changed, {} errors, {} source bytes reduced, {:.4f}s",
        changed,
        errors,
        total,
        perf_counter() - started,
    )

    if errors:
        return 1
    if args.check and changed:
        return 1
    return 0


def entrypoint() -> int:
    from loguru import logger

    try:
        return main()
    except KeyboardInterrupt:
        logger.error("Interrupted; already committed source updates are not rolled back.")
        return 130
    except Exception:
        logger.exception("Fatal unhandled error")
        return 1


if __name__ == "__main__":
    mp.freeze_support()
    raise SystemExit(entrypoint())
