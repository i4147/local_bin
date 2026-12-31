#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: drmc.py, a parallel LibCST-based CLI that strips
comments, docstrings and blank lines from Python sources in place.

PURPOSE & SCOPE
- Implement drmc.py (__version__ = "3.0.0"), a single-file Python 3.11+ CLI that rewrites
  Python files in place removing comments, function/class (and optionally module)
  docstrings and blank lines, while guaranteeing the result still parses. Features:
  multiprocessing pool, atomic writes, optional .bak backups, dry-run/check modes,
  unified diffs, mtime preservation, exclusion filters, loguru logging, rich console
  output and an atomic JSON run report.
- Third-party dependencies: libcst (top-level "import libcst as cst"), rich (top-level
  Console and Text). loguru is imported lazily inside each function that logs; tempfile
  is imported lazily inside the two atomic-write helpers.
- Shebang: "#!/data/data/com.termux/files/usr/bin/env python" (Termux).
- The argparse parser is built with description=__doc__ and
  formatter_class=argparse.RawDescriptionHelpFormatter, so the module docstring (this
  specification) doubles as the parser description shown in --help.
- Entry wiring: "if __name__ == '__main__': mp.freeze_support(); raise
  SystemExit(entrypoint())".

FUNCTIONAL REQUIREMENTS
- CLI surface (argparse; args parsed with parse_intermixed_args):
  - positional inputs: nargs="*", type=Path, metavar="PATH", help "Files/directories to
    process (default: current directory recursively)".
  - -V/--version: action="version", version "%(prog)s {__version__}".
  - -c: store_true, help "Strip comments; keep directives and headers".
  - -d: store_true, help "Strip function/class docstrings; keep module docstrings".
  - -a/--all: store_true, help "Strip ALL comments and docstrings, including module
    docs, headers and directives".
  - --remove-blank-lines: store_true, help "Remove blank lines outside strings (usable
    alone)".
  - -j/--jobs/--workers: dest="workers", type=int, default=4, help "Worker count
    (default: 4)".
  - --chunksize: type=int, help "Pool batch size (default: adaptive, up to 64)".
  - --exclude-dir: append, default=[], metavar="NAME", help "Additional directory
    basename to prune (repeatable)".
  - --exclude: append, default=[], metavar="GLOB", help "Exclude a basename or path
    relative to each input directory (repeatable)".
  - --exclude-ext: append, default=[], metavar="EXT", help "Exclude files with the given
    extension (repeatable, dot optional)".
  - --max-size: type=int, metavar="BYTES", help "Skip files larger than BYTES bytes".
  - --report-json: type=Path, metavar="PATH", help "Write an atomic machine-readable run
    report".
  - --error-log: type=Path, default=Path("strip_python.errors.log"), help "Error log
    with tracebacks (default: strip_python.errors.log; created only on error)".
  - --diff: store_true, help "Show unified diffs; combine with --dryrun to preview only".
  - --backup: store_true, help "Save originals as NAME.bak; refuse to overwrite existing
    backups".
  - --dryrun/--dry-run: store_true, help "Preview changes without writing files or
    backups".
  - --check: store_true, help "Like --dryrun, but exit status is 1 if any file would
    change".
  - --preserve-mtime: store_true, help "Restore original modification time after
    writing".
  - --no-fsync: store_true, help "Skip fsync (useful on Termux / FUSE / network
    filesystems)".
  - --follow-symlinks: store_true, help "Resolve top-level input symlinks (nested
    symlinks are still refused)".
  - --log-file: type=Path, help "Also append DEBUG-level Loguru logs to this file".
  - --log-level: choices ("DEBUG", "INFO", "WARNING", "ERROR"), default "WARNING", help
    "Console log level (default: WARNING)".
- Argument post-processing: --check implies dryrun; if none of -c/-d/--all/
  --remove-blank-lines is given, default to -c and -d; parser.error (exit 2) when
  workers < 1 ("--workers must be at least 1"), chunksize < 1 ("--chunksize must be at
  least 1"), max_size < 0 ("--max-size must be non-negative"), or any --exclude-dir
  value is empty or contains "/" or "\\" ("--exclude-dir accepts a directory basename,
  not a path; use --exclude for patterns").
- Logging: logger.remove(); logger.configure(extra={"traceback": "", "file_path": ""});
  stderr sink at args.log_level with format "<level>{level: <7}</level> | {message}";
  error-log sink: level ERROR, encoding utf-8, delay=True, rotation "5 MB", retention 3,
  diagnose=False, format "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level} | {extra[file_path]}
  | {message}\n{extra[traceback]}"; optional --log-file sink at DEBUG with the same
  format. Configuration failure logs "Cannot configure log output: {exc}" and returns 1.
- Discovery: inputs default to [Path.cwd()]; with --follow-symlinks each input is
  expanduser().resolve() (falling back to expanduser() on OSError/RuntimeError). An
  input that has no symlink component and does not exist raises FileNotFoundError
  ("Input does not exist: {input_path}") which aborts discovery with
  logger.exception("File discovery failed: {exc}") and exit 1. --exclude-ext values are
  normalized (strip, drop leading dot) into "*.{ext}" glob patterns appended to
  --exclude. Candidate paths are sorted, deduplicated, and filtered to exclude the
  absolute paths of the error log, log file and JSON report outputs. --max-size skips
  larger files (logged at DEBUG; stat errors keep the file).
- Processing loop: one console line per file via format_result_line; on error the line
  shows ERR and the error is logged with its traceback; diffs are printed when --diff
  produced one. After the loop: summary line "\nTotal space freed: {n} bytes" (yellow)
  when total_saved > 0, "\nTotal space occupied more: {n} bytes" (green) when negative,
  else "\nNo changes" (dim); then "Errors: {n}" (red) if any.
- Exit codes: 0 success (including "No Python files found." printed dim); 1 on any
  error, on --check with would-change files, on discovery failure or log setup failure;
  130 on KeyboardInterrupt (message "Interrupted; already committed source updates are
  not rolled back."); 2 from argparse; unhandled exceptions in entrypoint log "Fatal
  unhandled error" and return 1.
- With --all, log the warning "--all removes executable shebangs, encoding comments and
  tool directives too.".

PUBLIC INTERFACE
- Constants: __version__ = "3.0.0"; _COOKIE_RE = re.compile(rb"coding[:=]\s*[-\w.]+")
  (bytes pattern); _DIRECTIVE_RE = re.compile(r"^#\s*(?:type|fmt|ruff|editor)\b",
  re.IGNORECASE); SKIP_DIRS: frozenset[str] of 27 directory names (.git, .hg, .svn,
  .bzr, .venv, venv, env, .env, node_modules, __pycache__, .mypy_cache, .pytest_cache,
  .ruff_cache, .cache, .tox, .nox, .ipynb_checkpoints, build, dist, out, target, .eggs,
  site-packages, .idea, .vscode, htmlcov, coverage); _worker_state = threading.local().
- @dataclass(slots=True) StripFileResult: path: Path; saved: int = 0; modified: bool =
  False; error: str | None = None; elapsed: float = 0.0; diff: str = ""; backup: Path |
  None = None; traceback: str = "".
- @dataclass(frozen=True, slots=True) DiscoveryIssue: path: Path; error: str.
- @dataclass(frozen=True, slots=True) FileOptions: comments=False, docstrings=False,
  blank_lines=False, strip_all=False, dryrun=False, backup=False, diff=False,
  preserve_mtime=False, no_fsync=False (all bool).
- @dataclass(frozen=True, slots=True) Task: path: Path; options: FileOptions.
- def _strip_source(source: str, strip_comments: bool, strip_docstrings: bool,
  remove_blank_lines: bool, strip_all: bool) -> str: ast.parse the input (validate),
  cst.parse_module, visit _DocstringRemover when strip_docstrings, _CommentRemover when
  strip_comments, _BlankLineRemover when remove_blank_lines, ast.parse the result
  (validate), return module.code.
- class Stripper: __init__(self, strip_comments: bool, strip_docstrings: bool,
  remove_blank_lines: bool = False, strip_all: bool = False) (strip_all implies both
  strip flags); strip(self, source: str) -> str delegates to _strip_source; strip_file(
  self, path: Path, *, dryrun: bool = False, backup: bool = False, show_diff: bool =
  False, preserve_mtime: bool = False, no_fsync: bool = False) -> StripFileResult;
  staticmethod _atomic_write(path: Path, data: bytes, original: bytes, *, no_fsync:
  bool = False) -> None.
- def make_diff(before: str, after: str, name: str) -> str: difflib.unified_diff over
  keepends line lists with fromfile=f"a/{name}", tofile=f"b/{name}"; any diff line not
  ending in "\n" is followed by "\n\\ No newline at end of file\n".
- def create_backup(path: Path, original: bytes, *, no_fsync: bool = False) -> Path:
  writes path.name + ".bak" with open mode "xb" (fails if the backup exists), writes the
  original bytes, flushes, fsyncs unless no_fsync, chmods to the source mode (OSError
  suppressed); any BaseException unlinks the partial backup and re-raises.
- def is_skip_dir(path: Path) -> bool: name in SKIP_DIRS or name.endswith(".egg-info").
- def has_symlink_component(path: Path) -> bool: the path itself or any parent is a
  symlink.
- def record_discovery_error(path: Path, exc: Exception, issues: list[DiscoveryIssue] |
  None) -> None: builds "{type}: {exc}", appends a DiscoveryIssue when issues is not
  None, and logs via loguru logger.bind(traceback=..., file_path=str(path)).error(
  "Discovery {}: {}", path.name, error).
- def is_excluded(path: Path, root: Path, patterns: tuple[str, ...]) -> bool: False when
  no patterns; True when path is not under root (relative_to ValueError); otherwise
  fnmatch.fnmatchcase against the basename or the root-relative posix path.
- def is_python_file(path: Path, issues: list[DiscoveryIssue] | None = None) -> bool:
  True for suffix ".py" (case-insensitive); False for any other suffix; for extensionless
  files read the first line (up to 4096 bytes, utf-8 with errors="replace"), require a
  "#!" prefix, shlex-split the rest, take the interpreter basename (for "env" pick the
  first following word that does not start with "-" and contains no "="), and require
  re.fullmatch(r"(?:python|pypy)(?:[23](?:\.\d+)*)?", interpreter).
- def pathlib_walk_files(root_dir: Path, *, exclude_dirs: frozenset[str] = frozenset(),
  excludes: tuple[str, ...] = (), issues: list[DiscoveryIssue] | None = None) ->
  Iterator[Path]: iterative stack walk; refuses symlinked roots/dirs; prunes skip dirs,
  --exclude-dir names and excluded paths; yields regular files; OSError recorded per
  path or directory.
- def iter_python_files(root_dir: Path, *, exclude_dirs: frozenset[str] = frozenset(),
  excludes: tuple[str, ...] = (), issues: list[DiscoveryIssue] | None = None) ->
  Iterator[Path]: expanduser().absolute() first; a regular-file input is yielded when
  its parent passes the dir filters, it is not excluded (relative to the parent) and
  is_python_file; non-file/non-dir inputs raise ValueError("Input is not a regular file
  or directory: {root_dir}"); directories are walked through pathlib_walk_files filtered
  by is_python_file.
- def iter_input_files(inputs: Iterable[Path], *, exclude_dirs: frozenset[str] =
  frozenset(), excludes: tuple[str, ...] = (), issues: list[DiscoveryIssue] | None =
  None) -> Iterator[Path]: deduplicated concatenation; per-input OSError/ValueError is
  recorded instead of aborting.
- def get_worker_stripper(options: FileOptions) -> Stripper: per-thread (threading.local)
  cache keyed by (comments, docstrings, blank_lines, strip_all).
- def process_file(task: Task) -> StripFileResult: Stripper.strip_file with the task
  options; outer exception capture; elapsed via time.perf_counter.
- def run_tasks(tasks: list[Task], workers: int, chunksize: int | None = None) ->
  Iterator[StripFileResult]: no-op for empty tasks; workers clamped to len(tasks);
  sequential loop for 1 worker; ValueError("chunksize must be at least 1") for
  chunksize < 1; default chunk = max(1, min(64, ceil(len(tasks) / (4 * workers))));
  otherwise multiprocessing.Pool(workers).imap_unordered(process_file, tasks,
  chunksize=chunk).
- def format_result_line(console: Console, idx: int, total: int, fname: str, saved: int,
  *, is_error: bool = False) -> Text: "[{idx}/{total}]" prefix left-justified to the
  width of "[{total}/{total}]" (dim), 4-space gaps, filename column width
  max(8, console.width - prefix_w - 4 - 12 - 4 - 1) truncated with chr(8230), and a
  12-wide right-aligned bytes column: "ERR" (red) on error, else str(saved) styled
  yellow when positive, green when negative, dim when zero.
- def write_json_report(path: Path, report: dict[str, object]) -> None: json.dumps(
  indent=2, ensure_ascii=False) + "\n" encoded utf-8, written via mkstemp temp file in
  path.parent (prefix ".{name}.", suffix ".tmp"), flush, fsync, replace.
- def main() -> int and def entrypoint() -> int as described above.

ARCHITECTURE & ALGORITHMS
- Three libcst CSTTransformer classes implement the stripping:
  - _CommentRemover(strip_all): when not strip_all, visit_Module records the ids of
    header comments to keep - the first two header lines' comments that either sit on
    row 0 and start with "#!" (shebang) or match _COOKIE_RE (encoding cookie); _keep
    also keeps comments matching _DIRECTIVE_RE; leave_EmptyLine returns
    cst.RemoveFromParent() for unkept standalone comments; leave_TrailingWhitespace
    strips unkept trailing comments (comment=None, whitespace=SimpleWhitespace("")).
  - _DocstringRemover(strip_all): staticmethod _is_docstring(expr) recognizes cst.Expr
    nodes whose value is a SimpleString or ConcatenatedString that literal_evals
    (via cst.Module([]).code_for_node) to a str; _strip_suite replaces a leading
    docstring statement with cst.Pass preserving the semicolon in SimpleStatementSuite
    bodies and IndentedBlocks, but when the docstring is a lone statement on its line,
    the suite has more statements, there is no trailing comment and the next statement
    is not another docstring, the whole line is dropped and its leading_lines are
    merged into the next statement; leave_Module (only when strip_all) removes the
    module docstring the same way; leave_FunctionDef/leave_ClassDef apply _strip_suite.
  - _BlankLineRemover: on_leave filters EmptyLine lists (Module header/footer,
    IndentedBlock footer, any node with leading_lines) to keep only lines carrying a
    comment; backslash continuations live inside expression nodes and are untouched.
- Stripper.strip_file pipeline: refuse symlinks (ValueError "Refusing to replace a
  symbolic link"); optionally record st_mtime/st_atime; read bytes; detect encoding via
  tokenize.detect_encoding on a BytesIO readline; decode; strip; when changed, encode
  with "utf-8" under strip_all else the detected encoding, re-run detect_encoding on
  the output bytes and require data.decode(detected) == stripped (else ValueError
  "Output encoding declaration does not match serialized source"); saved =
  len(original) - len(data); optional diff; unless dryrun: optional backup (after
  re-verifying the file is unchanged, else RuntimeError "File changed while processing;
  not replaced"), _atomic_write, optional os.utime restore (OSError suppressed). All
  exceptions are captured into the result (error "Type: message", full traceback, saved
  reset to 0, modified False); elapsed always recorded.
- _atomic_write: mkstemp in the target directory, write, flush, fsync unless no_fsync
  (OSError suppressed), chmod to the original mode (OSError suppressed), re-verify the
  target still equals the original bytes (same RuntimeError), then temp.replace(path);
  the temp file is unlinked (missing_ok) in a finally block.
- Invariants: input and output are both ast.parse-validated, so a file is only ever
  replaced by parseable source; unchanged files are never written.

EDGE CASES & ERROR HANDLING
- Symlinks: never processed or followed (ValueError), except top-level inputs under
  --follow-symlinks; nested symlinks remain refused during discovery.
- Existing .bak: "xb" open fails, the error is captured per file (no overwrite).
- Mid-run file mutation detected before backup and before replace (RuntimeError).
- Non-Python/undecodable inputs: extensionless shebang detection; discovery OSErrors are
  collected as DiscoveryIssue entries and counted as errors; per-file processing errors
  never abort the run.
- KeyboardInterrupt: exit 130, committed writes are not rolled back.
- No files found: "No Python files found." (dim) and exit 0.
- JSON report schema (write via write_json_report): version, dryrun, check, discovered,
  processed, complete (processed == total), changed, errors, source_bytes_reduced,
  elapsed_seconds, discovery_errors list of {"path", "error"}.

NON-FUNCTIONAL
- Atomicity: all writes (sources, backups, JSON report) go through exclusive temp files
  in the destination directory plus os.replace; fsync by default, skippable with
  --no-fsync for Termux/FUSE/network filesystems.
- Concurrency: multiprocessing.Pool with imap_unordered and adaptive chunksize; per
  process/thread stripper caching; mp.freeze_support() for frozen executables.
- Determinism: sorted file list; per-file results are independent and idempotent.
- Performance model: cost is dominated by two full CST parses per changed file; workers
  default 4."""

from __future__ import annotations
import argparse
import ast
import contextlib
from dataclasses import dataclass
import difflib
import fnmatch
import io
import json
import multiprocessing as mp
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
from typing import TYPE_CHECKING

import libcst as cst
from rich.console import Console
from rich.text import Text


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator


__version__ = "3.0.0"

_COOKIE_RE = re.compile(rb"coding[:=]\s*[-\w.]+")
_DIRECTIVE_RE = re.compile(r"^#\s*(?:type|fmt|ruff|editor)\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# libcst transformers
# ---------------------------------------------------------------------------


class _CommentRemover(cst.CSTTransformer):
    def __init__(self, strip_all: bool) -> None:
        self.strip_all = strip_all
        self._header_comments: set[int] = set()

    def visit_Module(self, node: cst.Module) -> bool:
        if not self.strip_all:
            for row, line in enumerate(node.header[:2]):
                comment = line.comment
                if comment is not None and (
                    (row == 0 and comment.value.startswith("#!")) or _COOKIE_RE.search(comment.value.encode("utf-8"))
                ):
                    self._header_comments.add(id(comment))
        return True

    def _keep(self, comment: cst.Comment) -> bool:
        return not self.strip_all and bool(id(comment) in self._header_comments or _DIRECTIVE_RE.match(comment.value))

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
    def __init__(self, strip_all: bool) -> None:
        self.strip_all = strip_all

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
            and not (isinstance(suite.body[1], cst.SimpleStatementLine) and self._is_docstring(suite.body[1].body[0]))
        ):
            rest = list(suite.body[1:])
            next_stmt = rest[0]
            assert isinstance(next_stmt, (cst.SimpleStatementLine, cst.BaseCompoundStatement))
            rest[0] = next_stmt.with_changes(leading_lines=(*first.leading_lines, *next_stmt.leading_lines))
            return suite.with_changes(body=rest)
        replacement = first.with_changes(body=[cst.Pass(semicolon=first.body[0].semicolon), *first.body[1:]])
        return suite.with_changes(body=[replacement, *suite.body[1:]])

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        if not self.strip_all or not updated_node.body:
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


class _BlankLineRemover(cst.CSTTransformer):
    """Remove blank lines outside of expressions, while preserving comments
    (shebangs, encoding cookies, directives) and backslash continuations
    (which libcst keeps inside expression nodes, so they are never touched).
    """

    def on_leave(self, original_node: cst.CSTNode, updated_node: cst.CSTNode) -> cst.CSTNode:
        if isinstance(updated_node, cst.Module):
            return updated_node.with_changes(
                header=[line for line in updated_node.header if line.comment is not None],
                footer=[line for line in updated_node.footer if line.comment is not None],
            )
        if isinstance(updated_node, cst.IndentedBlock):
            return updated_node.with_changes(footer=[line for line in updated_node.footer if line.comment is not None])
        if hasattr(updated_node, "leading_lines"):
            new_lines = [line for line in updated_node.leading_lines if line.comment is not None]
            if len(new_lines) != len(updated_node.leading_lines):
                return updated_node.with_changes(leading_lines=new_lines)
        return updated_node


# ---------------------------------------------------------------------------
# Stripping pipeline
# ---------------------------------------------------------------------------


def _strip_source(
    source: str, strip_comments: bool, strip_docstrings: bool, remove_blank_lines: bool, strip_all: bool
) -> str:
    ast.parse(source)  # validate input
    module = cst.parse_module(source)
    if strip_docstrings:
        module = module.visit(_DocstringRemover(strip_all))
    if strip_comments:
        module = module.visit(_CommentRemover(strip_all))
    if remove_blank_lines:
        module = module.visit(_BlankLineRemover())
    result = module.code
    ast.parse(result)  # validate output
    return result


class Stripper:
    def __init__(
        self, strip_comments: bool, strip_docstrings: bool, remove_blank_lines: bool = False, strip_all: bool = False
    ) -> None:
        self.strip_comments = strip_comments or strip_all
        self.strip_docstrings = strip_docstrings or strip_all
        self.strip_all = strip_all
        self.remove_blank_lines = remove_blank_lines

    def strip(self, source: str) -> str:
        return _strip_source(
            source, self.strip_comments, self.strip_docstrings, self.remove_blank_lines, self.strip_all
        )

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
                        with contextlib.suppress(OSError):
                            os.utime(path, (original_atime, original_mtime))
        except Exception as exc:
            result.error = f"{type(exc).__name__}: {exc}"
            result.traceback = traceback.format_exc()
            result.saved = 0
            result.modified = False
        result.elapsed = perf_counter() - started
        return result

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
                    with contextlib.suppress(OSError):
                        os.fsync(stream.fileno())
            with contextlib.suppress(OSError):
                temp.chmod(mode)
            if path.is_symlink() or path.read_bytes() != original:
                msg = "File changed while processing; not replaced"
                raise RuntimeError(msg)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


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
                with contextlib.suppress(OSError):
                    os.fsync(stream.fileno())
            with contextlib.suppress(OSError):
                backup.chmod(stat.S_IMODE(path.stat().st_mode))
        except BaseException:
            backup.unlink(missing_ok=True)
            raise
    return backup


# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------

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
            for path in directory.iterdir():
                if is_excluded(path, root_dir, excludes):
                    continue
                try:
                    mode = path.lstat().st_mode
                    if stat.S_ISDIR(mode):
                        if not is_skip_dir(path) and path.name not in exclude_dirs:
                            pending.append(path)
                    elif stat.S_ISREG(mode):
                        yield path
                except OSError as exc:
                    record_discovery_error(path, exc, issues)
        except OSError as exc:
            record_discovery_error(directory, exc, issues)


def iter_python_files(
    root_dir: Path,
    *,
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
            not is_skip_dir(root_dir.parent)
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
    for path in pathlib_walk_files(root_dir, exclude_dirs=exclude_dirs, excludes=excludes, issues=issues):
        if is_python_file(path, issues):
            yield path


def iter_input_files(
    inputs: Iterable[Path],
    *,
    exclude_dirs: frozenset[str] = frozenset(),
    excludes: tuple[str, ...] = (),
    issues: list[DiscoveryIssue] | None = None,
) -> Iterator[Path]:
    seen: set[Path] = set()
    for input_path in inputs:
        try:
            for path in iter_python_files(input_path, exclude_dirs=exclude_dirs, excludes=excludes, issues=issues):
                if path not in seen:
                    seen.add(path)
                    yield path
        except (OSError, ValueError) as exc:
            record_discovery_error(input_path, exc, issues)


# ---------------------------------------------------------------------------
# Task execution
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FileOptions:
    comments: bool = False
    docstrings: bool = False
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


_worker_state = threading.local()


def get_worker_stripper(options: FileOptions) -> Stripper:
    cache = getattr(_worker_state, "cache", None)
    if cache is None:
        cache = {}
        _worker_state.cache = cache
    key = (options.comments, options.docstrings, options.blank_lines, options.strip_all)
    stripper = cache.get(key)
    if stripper is None:
        stripper = Stripper(options.comments, options.docstrings, options.blank_lines, options.strip_all)
        cache[key] = stripper
    return stripper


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


def run_tasks(tasks: list[Task], workers: int, chunksize: int | None = None) -> Iterator[StripFileResult]:
    if not tasks:
        return
    workers = min(workers, len(tasks))
    if workers == 1:
        for task in tasks:
            yield process_file(task)
        return
    if chunksize is not None and chunksize < 1:
        msg = "chunksize must be at least 1"
        raise ValueError(msg)
    chunk = chunksize or max(1, min(64, (len(tasks) + 4 * workers - 1) // (4 * workers)))
    with mp.Pool(workers) as pool:
        yield from pool.imap_unordered(process_file, tasks, chunksize=chunk)


# ---------------------------------------------------------------------------
# Output formatting
# ---------------------------------------------------------------------------


def format_result_line(
    console: Console, idx: int, total: int, fname: str, saved: int, *, is_error: bool = False
) -> Text:
    prefix = f"[{idx}/{total}]"
    prefix_w = len(f"[{total}/{total}]")
    gap = 4
    bytes_w = 12
    # Reserve 1 column to avoid rich wrapping the line by one char.
    name_w = max(8, console.width - prefix_w - gap - bytes_w - gap - 1)

    if len(fname) > name_w:
        fname = fname[: name_w - 1] + "…"

    if is_error:
        bytes_str = "ERR"
        style = "red"
    else:
        bytes_str = str(saved)
        if saved > 0:
            style = "yellow"
        elif saved < 0:
            style = "green"
        else:
            style = "dim"

    text = Text()
    text.append(prefix.ljust(prefix_w), style="dim")
    text.append(" " * gap)
    text.append(fname.ljust(name_w))
    text.append(" " * gap)
    text.append(bytes_str.rjust(bytes_w), style=style)
    return text


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> int:
    from loguru import logger

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "inputs",
        nargs="*",
        type=Path,
        metavar="PATH",
        help="Files/directories to process (default: current directory recursively)",
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-c", action="store_true", help="Strip comments; keep directives and headers")
    parser.add_argument("-d", action="store_true", help="Strip function/class docstrings; keep module docstrings")
    parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="Strip ALL comments and docstrings, including module docs, headers and directives",
    )
    parser.add_argument(
        "--remove-blank-lines", action="store_true", help="Remove blank lines outside strings (usable alone)"
    )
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

    # Configure loguru
    logger.remove()
    logger.configure(extra={"traceback": "", "file_path": ""})
    log_format = "<level>{level: <7}</level> | {message}"
    logger.add(sys.stderr, level=args.log_level, format=log_format)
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

    console = Console()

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

        excludes_list = list(args.exclude)
        for ext in args.exclude_ext:
            ext = ext.strip().lstrip(".")
            if ext:
                excludes_list.append(f"*.{ext}")
        excludes = tuple(excludes_list)

        paths = sorted(
            iter_input_files(
                inputs, exclude_dirs=frozenset(args.exclude_dir), excludes=excludes, issues=discovery_issues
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
    except Exception as exc:
        logger.exception("File discovery failed: {}", exc)
        return 1

    options = FileOptions(
        comments=args.c,
        docstrings=args.d,
        blank_lines=args.remove_blank_lines,
        strip_all=args.all,
        dryrun=args.dryrun,
        backup=args.backup,
        diff=args.diff,
        preserve_mtime=args.preserve_mtime,
        no_fsync=args.no_fsync,
    )
    tasks = [Task(path, options) for path in paths]

    if args.all:
        logger.warning("--all removes executable shebangs, encoding comments and tool directives too.")

    if not tasks:
        console.print("No Python files found.", style="dim")
        return 0

    total = len(tasks)
    total_saved = 0
    changed = 0
    errors = len(discovery_issues)
    idx = 0

    try:
        for result in run_tasks(tasks, args.workers, args.chunksize):
            idx += 1
            if result.error:
                errors += 1
                console.print(format_result_line(console, idx, total, result.path.name, 0, is_error=True))
                logger.bind(traceback=result.traceback, file_path=str(result.path)).error(
                    "{}: {}", result.path.name, result.error
                )
            else:
                total_saved += result.saved
                changed += int(result.modified)
                console.print(format_result_line(console, idx, total, result.path.name, result.saved))
                if args.diff and result.diff:
                    console.print(result.diff)
    except Exception as exc:
        errors += 1
        logger.exception("Execution failed: {}", exc)

    if args.report_json is not None:
        try:
            write_json_report(
                args.report_json,
                {
                    "version": __version__,
                    "dryrun": options.dryrun,
                    "check": args.check,
                    "discovered": len(paths),
                    "processed": idx,
                    "complete": idx == total,
                    "changed": changed,
                    "errors": errors,
                    "source_bytes_reduced": total_saved,
                    "elapsed_seconds": perf_counter() - started,
                    "discovery_errors": [{"path": str(issue.path), "error": issue.error} for issue in discovery_issues],
                },
            )
        except Exception as exc:
            errors += 1
            logger.exception("Cannot write JSON report {}: {}", args.report_json, exc)

    # Final summary
    if total_saved > 0:
        console.print(f"\nTotal space freed: {total_saved} bytes", style="yellow")
    elif total_saved < 0:
        console.print(f"\nTotal space occupied more: {-total_saved} bytes", style="green")
    else:
        console.print("\nNo changes", style="dim")

    if errors:
        console.print(f"Errors: {errors}", style="red")
        return 1
    if args.check and changed:
        return 1
    return 0


def write_json_report(path: Path, report: dict[str, object]) -> None:
    import tempfile

    data = (json.dumps(report, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            with contextlib.suppress(OSError):
                os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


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
