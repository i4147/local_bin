#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: cclean.py, a code-quality and cleanup CLI
("cclean", version 1.0.0) that scans Python source trees (and optionally
zip/tar/gz/bz2/xz archives) for a fixed set of hygiene issues, can fix them
safely in place, and can act as a CI gate.

PURPOSE & SCOPE
- Pure-stdlib single file (argparse, ast, bz2, contextlib, dataclasses,
  difflib, fnmatch, gzip, io, lzma, os, pathlib.PurePosixPath, re, stat,
  sys, tokenize, typing; tarfile/zipfile/tempfile/concurrent.futures
  imported lazily). Shebang
  '#!/data/data/com.termux/files/usr/bin/env python'; Python 3.11+.
- Three modes: report (default), fix (rewrite files atomically), check
  (CI gate).
- Checks implemented (codes): E501 line too long; W291 trailing
  whitespace; F401 unused import; F403 wildcard import; E722 bare except;
  W0703 overly broad exception handler; W2901 redundant import alias;
  B006 mutable default argument; E711 comparison to None; S110 exception
  handler that only passes.
- Exit codes: EXIT_OK=0, EXIT_ISSUES=1 (check mode found issues),
  EXIT_ERROR=2 (processing errors or bad usage).

CLI SURFACE (argparse, prog="cclean", RawDescriptionHelpFormatter,
description "Report, fix and gate on Python code-quality issues.", epilog
EPILOG)
- Positional paths (nargs="*", default ["."], help "files or directories
  to process (default: '.')").
- -m/--mode (choices report|fix|check, default "report", help "operating
  mode (default: report)"); -j/--jobs (int, default 0, metavar N, help
  "worker threads (0 = auto)"); -M/--max-line-length (int, default 120,
  metavar N, help "maximum allowed line length (default: 120)"); -a/
  --max-file-size (int, default 2 MiB, metavar BYTES, help "skip files
  larger than this (default: 2 MiB)"); -e/--exclude (repeatable, metavar
  PATTERN, help "extra exclude glob (repeatable)"); -n/
  --no-default-excludes ("do not skip .git, __pycache__, venvs, etc.");
  -A/--archives ("also inspect zip/tar/gz/bz2/xz archives found in
  trees"); -d/--diff ("fix mode: print a unified diff instead of writing
  files"); -s/--select (repeatable CODE, "only run these check codes");
  -i/--ignore (repeatable CODE, "skip these check codes"); -v/--verbose
  ("extra detail, including skipped files"); -q/--quiet ("only print the
  summary (and errors)"); -N/--no-color ("disable ANSI colour output");
  -V/--version printing "<prog> 1.0.0".
- main(argv) validates via parser.error: --jobs must be >= 0,
  --max-line-length must be >= 1, --max-file-size must be >= 1.
- EPILOG constant (raw string shown in --help) contains: an "examples:"
  section with the seven lines
    %(prog)s .                                  report issues in the current tree
    %(prog)s -m fix --diff src/ pkg/mod.py      show the fixes that would be applied
    %(prog)s -m fix src/                        rewrite files in place (atomic)
    %(prog)s -m check --max-line-length 88 .    CI gate; exits 1 when issues exist
    %(prog)s -m report --archives dist.zip      inspect Python files inside an archive
    %(prog)s -m report --exclude '*/migrations/*' --exclude 'gen_*' .
    %(prog)s -m report --select F401 --select E722 src/
  a "checks:" section pairing each code with its short description
  (E501 line too long, W291 trailing whitespace, F401 unused import, F403
  wildcard import, E722 bare except, W0703 overly broad exception handler,
  W2901 redundant import alias, B006 mutable default argument, E711
  comparison to None, S110 exception handler that only passes), and an
  "exit codes:" section (0 success, 1 check mode found issues, 2 one or
  more files could not be processed, or bad usage).

PUBLIC INTERFACE
- Constants: __version__ = "1.0.0"; PROG = "cclean"; DEFAULT_EXCLUDES
  tuple of 30 fnmatch patterns: .git, .hg, .svn, .bzr, __pycache__,
  *.pyc, *.pyo, *.pyd, .mypy_cache, .pytest_cache, .ruff_cache, .cache,
  .hypothesis, .tox, .nox, .eggs, *.egg-info, .venv, venv, env, .env,
  virtualenv, node_modules, build, dist, site-packages, .idea, .vscode,
  .direnv, .pixi; TAR_EXTS = (".tar", ".tar.gz", ".tgz", ".tar.bz2",
  ".tbz2", ".tar.xz", ".txz"); ZIP_EXTS = (".zip",); SINGLE_EXTS =
  (".gz", ".bz2", ".xz"); ARCHIVE_EXTS = their concatenation; IDENT_RE =
  re.compile(r"[A-Za-z_][A-Za-z0-9_]*"); TRY_NODES = (ast.Try,) plus
  (ast.TryStar,) when the interpreter has it; EXIT_OK=0, EXIT_ISSUES=1,
  EXIT_ERROR=2.
- SkipError(Exception): a file cannot or should not be analysed.
- @dataclass Issue(code: str, lineno: int, message: str, fixable: bool =
  False).
- @dataclass Edit(start: int, end: int, new_lines: list[str], code: str =
  ""): replaces 1-based inclusive line range [start, end].
- @dataclass FileReport(path: str, status: str = "ok" with values ok |
  changed | skipped | error, issues: list[Issue] = [], changed: bool =
  False, diff: str = "", note: str = "").
- @dataclass Target(kind: str ('file' | 'archive'), path: str, display:
  str).
- @dataclass Config(mode="report", jobs=0, max_line_length=100,
  max_file_size=2*1024*1024, excludes=[], archives=False, show_diff=
  False, color=True, verbose=False, quiet=False, select=frozenset(),
  ignore=frozenset()); method enabled(code) -> bool: False when a select
  set exists and code is not in it; otherwise code not in ignore. Note
  the CLI overrides max_line_length with its default 120.
- decode_source(raw: bytes) -> (normalised_text, encoding, newline):
  NUL byte in the first 8192 bytes -> SkipError("binary file");
  encoding via tokenize.detect_encoding (fallback "utf-8" on SyntaxError/
  LookupError); undecodable -> SkipError("cannot decode (<exc>)");
  newline is "\r\n" / "\r" / "\n" by first match, text is normalised to
  "\n" line endings.
- encode_source(text, encoding, newline) -> bytes: re-inserts the newline
  style when it is not "\n", then encodes.
- write_source_file(path, text, encoding, newline): atomic write that
  resolves symlinks via os.path.realpath, writes encoded bytes to a
  tempfile.mkstemp(dir=real dir, prefix=".cclean-", suffix=".tmp") file
  with flush + os.fsync, chmods the temp file to the original's
  stat.S_IMODE, then os.replace; unlinks the temp file on any failure.
- analyze_source(text, display, cfg) -> (issues, edits): see algorithm
  section.
- apply_edits(text, edits) -> str: applies non-overlapping edits sorted by
  (start, end), skipping any edit whose start precedes the cursor; joins
  lines with "\n".
- make_diff(old, new, display) -> str: difflib.unified_diff with
  keepends, fromfile "a/<display>", tofile "b/<display>", n=3.
- process_path / process_archive / process_target: per-file and per-
  archive pipelines returning FileReport(s); discover(paths, cfg) ->
  (targets, errors).
- emit(reports, cfg) and emit_summary(reports, cfg): terminal output.
- build_parser() -> ArgumentParser; main(argv: Optional[Sequence[str]] =
  None) -> int; __main__ guard wraps SystemExit(main()) and turns
  KeyboardInterrupt into "interrupted" on stderr with exit 130.

ANALYSIS ALGORITHM (analyze_source)
- Line checks over text.split("\n"): E501 when len(line) >
  cfg.max_line_length, message "line too long (<n> > <max>)"; W291 when
  the line has trailing whitespace: if the line number is part of a
  multi-line string literal (found by tokenizing; tokenizer errors are
  ignored) the issue is NOT fixable, message "trailing whitespace inside
  a string literal (not auto-fixed)"; otherwise a fixable issue plus an
  Edit replacing the line with its rstripped form.
- ast.parse; SyntaxError -> SkipError("syntax error at line <n>: <msg>");
  ValueError/MemoryError -> SkipError("cannot parse: <exc>").
- Used names: all ast.Name with Load context, plus identifiers
  (IDENT_RE) found inside string annotation constants (attributes
  "annotation"/"returns"). Exported names: string constants inside any
  assignment whose target includes __all__.
- Imports are collected by a recursive walker that tracks protection:
  inside a Try whose handler catches ImportError-like errors (bare
  except, or a name among ImportError, ModuleNotFoundError, Exception,
  BaseException) the try body's imports are protected; handlers and
  orelse/finalbody inherit the surrounding protection. RecursionError ->
  SkipError("source is too deeply nested").
- Per import statement: skip from __future__ imports; any star alias
  reports F403 ("wildcard import 'from ... import *'") and stops;
  protected statements are skipped; a statement whose lines contain
  "noqa" (case-insensitive) is skipped; otherwise per alias: bound name =
  asname, or the name for from-imports, or the first dotted component
  for plain imports; bound names in used/exported are kept, others are
  unused (F401, message "'<name>' imported but unused" plus " at line
  <n>" when the statement spans multiple lines, fixable); aliases whose
  asname equals the name or its first component are redundant (W2901,
  message "redundant import alias '<name> as <asname>'", fixable).
- Import edits (_plan_import_edit): never touch statements sharing their
  last line with other code (trailing text that is not a comment); with
  nothing kept, delete the whole statement lines; multi-line statements
  with survivors are report-only; single-line statements are rebuilt as
  original indentation + "import " or "from <dots><module> import " +
  comma-joined formatted aliases (redundant aliases printed without "as")
  + trailing comment text, emitted only when the line actually changes.
- Other AST checks: bare except -> E722 (fixable) plus an edit rewriting
  the line's regex ^(\s*)except\s*: to "\1except Exception:" (the edit is
  planned even when the E722 issue itself is disabled by select/ignore),
  and S110 when the handler body is exactly [Pass] ("exception handler
  does nothing but 'pass'"); handlers typed Exception or BaseException ->
  W0703 "overly broad exception handler ('<name>')" (not for bare
  except); comparisons using == or != against the None constant -> E711
  "comparison to None with '<op>' (use 'is' / 'is not')"; function/
  async-function defaults (positional plus keyword defaults) that are
  list/dict/set literals or comprehensions, or calls to list/dict/set ->
  B006 with message "mutable default argument in '<function>()'",
  reported at the default's own line.
- Issues are sorted by (lineno, code) before returning.

FILE & ARCHIVE PROCESSING
- process_path: realpath; stat failure or read failure -> error report
  "unreadable: <strerror>"; non-regular files -> skipped "not a regular
  file"; files over max_file_size -> skipped "file too large (<size> >
  <max> bytes)" (the read is capped at max_file_size + 1 bytes, overflow
  -> skipped "file too large").
- _analyze_bytes(raw, display, cfg, write_path): decode/analyse errors
  become skipped/error reports; in fix mode with edits the new text is
  produced by apply_edits; when write_path is None (archive member) or
  show_diff is set the unified diff is attached (verbose adds the note
  "archive member: changes shown as a diff only"), otherwise the file is
  rewritten via write_source_file (OSError -> error "write failed:
  <strerror>").
- process_archive: kind by lowercase extension (zip via zipfile, tar via
  tarfile.open "r:*", single compressed file via gzip/bz2/lzma); members
  are limited to *.py; member paths must be _safe_member_name (non-empty,
  not absolute, no drive-letter prefix, no ".." component after
  normalising backslashes) else skipped "unsafe member path"; member size
  and decompressed size (streamed in 65536-byte chunks, cap
  max_file_size, exceeding -> SkipError "decompressed data too large")
  enforced; archive members are never rewritten (diff only); display
  names are "<archive>!<member>"; archive-level failures become a single
  error report "archive error: <exc>" (OSError, EOFError, ValueError,
  BadZipFile, TarError, LZMAError) or skipped report for SkipError.
- discover(paths, cfg): missing paths -> error "no such file or
  directory"; directories walked with os.walk(followlinks=False),
  pruning excluded dirnames and skipping excluded filenames (fnmatch
  case-sensitive), sorted entries; .py files become file targets,
  archives (only when cfg.archives) become archive targets; explicit file
  arguments are archives by extension, else file targets; dedupe by
  realpath; special files -> error "not a regular file or directory".

OUTPUT
- Colour helper _c wraps text in "\x1b[<code>m ... \x1b[0m" when enabled;
  colour is on only when stdout is a tty, --no-color is absent, NO_COLOR
  is unset and TERM is not "dumb".
- emit: skipped reports shown only with --verbose (and not --quiet) as
  "skipped <path>: <note>" (yellow 33); errors always to stderr as
  "error <path>: <note>" (red 31); issues as a cyan path header then one
  line per issue "  <lineno right-aligned width 5>  <code width 6>
  <message>" with a green " [fixable]" tag; diffs printed with per-line
  colours (+++/--- bold, + green, - red, @@ cyan); changed files without
  a diff print "fixed <path>" or, in fix mode with --diff, "would fix
  <path>" (green).
- emit_summary: blank line then "summary:" (bold) + counts joined with
  ", ": "<n> file(s) scanned" (ok|changed), "<n> issue(s) found", "<n>
  file(s) changed" (inserting "would be " when show_diff), "<n> file(s)
  skipped", plus "<n> file(s) failed" when any errored.

CONCURRENCY & MAIN FLOW
- main: build Config (excludes = DEFAULT_EXCLUDES + user patterns unless
  --no-default-excludes); run discovery, printing discovery errors to
  stderr; no targets -> "no Python files found" on stderr and exit 0
  (exit 2 when there were discovery errors); otherwise process targets on
  a ThreadPoolExecutor with workers = jobs or min(32, (os.cpu_count() or
  1) * 4), clamped to [1, len(targets)]; futures consumed in submission
  order, each mapping to its target slot, unexpected exceptions becoming
  error reports "internal error: <exc!r>"; reports flattened, sorted by
  path, emitted with emit + emit_summary; exit 2 when any error occurred
  (analysis or discovery), else 1 when mode is check and any issues were
  found, else 0.

EDGE CASES & ERROR HANDLING
- Binary files (NUL byte), undecodable files, syntax errors and deeply
  nested sources are skipped/error reported, never crash the run.
- Overlapping edits are silently dropped; multi-line imports and imports
  sharing a line with code are report-only.
- __future__ imports, wildcard imports (F403 only) and imports inside
  try/except ImportError are never rewritten.
- Trailing-whitespace fixes never touch multi-line string literals.
- Symlinked files are followed for writing (realpath), symlinked
  directories are not walked.

NON-FUNCTIONAL
- Atomic in-place rewrites preserving file mode and original encoding and
  newline style; archives are read-only (diff only).
- Deterministic output: sorted directory traversal, reports sorted by
  path, issues sorted by (lineno, code).
- Memory bounded by max_file_size per file and streamed decompression.
- No third-party dependencies."""

from __future__ import annotations
import argparse
import ast
import bz2
import contextlib
from dataclasses import dataclass, field
import difflib
import fnmatch
import gzip
import io
import lzma
import os
from pathlib import PurePosixPath
import re
import stat
import sys
import tokenize
from typing import Any, Iterable, Optional, Sequence


__version__: str = "1.0.0"

PROG: str = "cclean"

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

DEFAULT_EXCLUDES: tuple[str, ...] = (
    ".git",
    ".hg",
    ".svn",
    ".bzr",
    "__pycache__",
    "*.pyc",
    "*.pyo",
    "*.pyd",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".cache",
    ".hypothesis",
    ".tox",
    ".nox",
    ".eggs",
    "*.egg-info",
    ".venv",
    "venv",
    "env",
    ".env",
    "virtualenv",
    "node_modules",
    "build",
    "dist",
    "site-packages",
    ".idea",
    ".vscode",
    ".direnv",
    ".pixi",
)

TAR_EXTS: tuple[str, ...] = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
ZIP_EXTS: tuple[str,] = (".zip",)
SINGLE_EXTS: tuple[str, str, str] = (".gz", ".bz2", ".xz")
ARCHIVE_EXTS = ZIP_EXTS + TAR_EXTS + SINGLE_EXTS

IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

TRY_NODES = (ast.Try,) + ((ast.TryStar,) if hasattr(ast, "TryStar") else ())

EXIT_OK: int = 0
EXIT_ISSUES: int = 1
EXIT_ERROR: int = 2

# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


class SkipError(Exception):
    """Raised when a source file cannot (or should not) be analysed."""


@dataclass
class Issue:
    code: str
    lineno: int
    message: str
    fixable: bool = False


@dataclass
class Edit:
    """A replacement of source lines [start, end] (1-based, inclusive)."""

    start: int
    end: int
    new_lines: list[str]
    code: str = ""


@dataclass
class FileReport:
    path: str
    status: str = "ok"  # ok | changed | skipped | error
    issues: list[Issue] = field(default_factory=list)
    changed: bool = False
    diff: str = ""
    note: str = ""


@dataclass
class Target:
    kind: str  # 'file' | 'archive'
    path: str
    display: str


@dataclass
class Config:
    mode: str = "report"
    jobs: int = 0
    max_line_length: int = 100
    max_file_size: int = 2 * 1024 * 1024
    excludes: list[str] = field(default_factory=list)
    archives: bool = False
    show_diff: bool = False
    color: bool = True
    verbose: bool = False
    quiet: bool = False
    select: frozenset = frozenset()
    ignore: frozenset = frozenset()

    def enabled(self, code: str) -> bool:
        if self.select and code not in self.select:
            return False
        return code not in self.ignore


# --------------------------------------------------------------------------- #
# Encoding / decoding helpers
# --------------------------------------------------------------------------- #


def decode_source(raw: bytes) -> tuple[str, str, str]:
    """Return (normalised_text, encoding, newline)."""
    if b"\x00" in raw[:8192]:
        msg = "binary file"
        raise SkipError(msg)
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
    except (SyntaxError, LookupError):
        encoding = "utf-8"
    try:
        text = raw.decode(encoding)
    except (UnicodeDecodeError, LookupError) as exc:
        msg = f"cannot decode ({exc})"
        raise SkipError(msg) from None

    if "\r\n" in text:
        newline = "\r\n"
    elif "\r" in text:
        newline = "\r"
    else:
        newline = "\n"
    normalised = text.replace("\r\n", "\n").replace("\r", "\n")
    return normalised, encoding, newline


def encode_source(text: str, encoding: str, newline: str) -> bytes:
    if newline != "\n":
        text = text.replace("\n", newline)
    return text.encode(encoding)


# --------------------------------------------------------------------------- #
# Atomic write
# --------------------------------------------------------------------------- #


def write_source_file(path: str, text: str, encoding: str, newline: str) -> None:
    """Write `text` to `path` atomically, preserving mode and following symlinks."""
    import tempfile

    real = os.path.realpath(path)
    st = os.stat(real)
    data = encode_source(text, encoding, newline)
    directory = os.path.dirname(real) or "."
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".cclean-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, stat.S_IMODE(st.st_mode))
        os.replace(tmp, real)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# --------------------------------------------------------------------------- #
# Analysis
# --------------------------------------------------------------------------- #


def _is_redundant_alias(alias: ast.alias) -> bool:
    if not alias.asname:
        return False
    return alias.asname == alias.name or alias.asname == alias.name.split(".")[0]


def _fmt_alias(alias: ast.alias) -> str:
    if alias.asname is None:
        return alias.name
    if _is_redundant_alias(alias):
        return alias.name
    return f"{alias.name} as {alias.asname}"


def _bound_name(alias: ast.alias, is_from: bool) -> str:
    if alias.asname:
        return alias.asname
    if is_from:
        return alias.name
    return alias.name.split(".")[0]


def _has_noqa(lines: Sequence[str], node: ast.AST) -> bool:
    start = getattr(node, "lineno", 1)
    end = getattr(node, "end_lineno", start) or start
    return any("noqa" in lines[i - 1].lower() for i in range(start, min(end, len(lines)) + 1))


def _handler_catches_import_error(handler: ast.ExceptHandler) -> bool:
    node = handler.type
    if node is None:
        return True
    names: list[str] = []
    if isinstance(node, ast.Name):
        names.append(node.id)
    elif isinstance(node, ast.Tuple):
        for elt in node.elts:
            if isinstance(elt, ast.Name):
                names.append(elt.id)
    return any(n in ("ImportError", "ModuleNotFoundError", "Exception", "BaseException") for n in names)


def _iter_annotation_strings(tree: ast.AST):
    for node in ast.walk(tree):
        for attr in ("annotation", "returns"):
            value = getattr(node, attr, None)
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                yield value.value


def _plan_import_edit(node: ast.AST, keep: list[ast.alias], lines: Sequence[str]) -> Optional[Edit]:
    """Build an edit that rewrites or deletes an import statement."""
    # Do not touch statements that share a line with other code.
    tail_last = lines[node.end_lineno - 1][node.end_col_offset :]
    if tail_last.strip() and not tail_last.strip().startswith("#"):
        return None

    if not keep:
        return Edit(node.lineno, node.end_lineno, [], "F401")

    if node.lineno != node.end_lineno:
        return None  # partial removal from a multi-line import: report only

    line = lines[node.lineno - 1]
    tail = line[node.end_col_offset :]
    if tail.strip() and not tail.strip().startswith("#"):
        return None

    if isinstance(node, ast.Import):
        prefix = "import "
    else:
        prefix = "from " + "." * node.level + (node.module or "") + " import "

    body = ", ".join(_fmt_alias(a) for a in keep)
    new_line = line[: node.col_offset] + prefix + body + tail
    if new_line == line:
        return None
    return Edit(node.lineno, node.lineno, [new_line], "F401")


def analyze_source(text: str, display: str, cfg: Config) -> tuple[list[Issue], list[Edit]]:
    """Return (issues, edits) for a piece of Python source."""
    issues: list[Issue] = []
    edits: list[Edit] = []
    lines = text.split("\n")

    # ---- line based checks -------------------------------------------------
    string_lines = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.STRING and tok.end[0] > tok.start[0]:
                string_lines.update(range(tok.start[0], tok.end[0] + 1))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass

    for lineno, line in enumerate(lines, 1):
        length = len(line)
        if length > cfg.max_line_length and cfg.enabled("E501"):
            issues.append(Issue("E501", lineno, f"line too long ({length} > {cfg.max_line_length})"))
        stripped = line.rstrip()
        if stripped != line and cfg.enabled("W291"):
            if lineno in string_lines:
                issues.append(Issue("W291", lineno, "trailing whitespace inside a string literal (not auto-fixed)"))
            else:
                issues.append(Issue("W291", lineno, "trailing whitespace", fixable=True))
                edits.append(Edit(lineno, lineno, [stripped], "W291"))

    # ---- parse -------------------------------------------------------------
    try:
        tree = ast.parse(text, filename=display)
    except SyntaxError as exc:
        msg = f"syntax error at line {exc.lineno}: {exc.msg}"
        raise SkipError(msg) from None
    except (ValueError, MemoryError) as exc:
        msg = f"cannot parse: {exc}"
        raise SkipError(msg) from None

    # ---- collect used / exported names -------------------------------------
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            used.add(node.id)
    for annotation in _iter_annotation_strings(tree):
        used.update(IDENT_RE.findall(annotation))

    exported = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
            for sub in ast.walk(node.value):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    exported.add(sub.value)

    # ---- import inspection -------------------------------------------------
    import_nodes: list[tuple[ast.AST, bool]] = []

    def walk_imports(node: ast.AST, protected: bool) -> None:
        if isinstance(node, TRY_NODES):
            guarded = protected or any(_handler_catches_import_error(h) for h in node.handlers)
            for child in node.body:
                walk_imports(child, guarded)
            for handler in node.handlers:
                walk_imports(handler, protected)
            for child in list(node.orelse) + list(node.finalbody):
                walk_imports(child, protected)
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            import_nodes.append((node, protected))
            return
        for child in ast.iter_child_nodes(node):
            walk_imports(child, protected)

    try:
        walk_imports(tree, False)
    except RecursionError:
        msg = "source is too deeply nested"
        raise SkipError(msg) from None

    for node, protected in import_nodes:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue
        if any(alias.name == "*" for alias in node.names):
            if cfg.enabled("F403"):
                issues.append(Issue("F403", node.lineno, "wildcard import 'from ... import *'"))
            continue
        if protected:
            continue

        is_from = isinstance(node, ast.ImportFrom)
        unused_idx: list[int] = []
        redundant_idx: list[int] = []

        for idx, alias in enumerate(node.names):
            if _is_redundant_alias(alias):
                redundant_idx.append(idx)
            bound = _bound_name(alias, is_from)
            if bound in used or bound in exported:
                continue
            unused_idx.append(idx)

        if not unused_idx and not redundant_idx:
            continue
        if _has_noqa(lines, node):
            continue

        if cfg.enabled("F401"):
            for idx in unused_idx:
                alias = node.names[idx]
                where = f" at line {node.lineno}" if node.lineno != node.end_lineno else ""
                issues.append(Issue("F401", node.lineno, f"'{alias.name}' imported but unused{where}", fixable=True))
        if cfg.enabled("W2901"):
            for idx in redundant_idx:
                alias = node.names[idx]
                issues.append(
                    Issue(
                        "W2901", node.lineno, f"redundant import alias '{alias.name} as {alias.asname}'", fixable=True
                    )
                )

        drop = set(unused_idx)
        keep = [a for i, a in enumerate(node.names) if i not in drop]
        edit = _plan_import_edit(node, keep, lines)
        if edit is not None:
            edits.append(edit)

    # ---- other AST checks --------------------------------------------------
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            if node.type is None:
                if cfg.enabled("E722"):
                    issues.append(Issue("E722", node.lineno, "bare 'except:' clause", fixable=True))
                line = lines[node.lineno - 1] if node.lineno <= len(lines) else ""
                new_line, count = re.subn(r"^(\s*)except\s*:", r"\1except Exception:", line, count=1)
                if count and new_line != line:
                    edits.append(Edit(node.lineno, node.lineno, [new_line], "E722"))
                if len(node.body) == 1 and isinstance(node.body[0], ast.Pass) and cfg.enabled("S110"):
                    issues.append(Issue("S110", node.lineno, "exception handler does nothing but 'pass'"))
            elif isinstance(node.type, ast.Name) and node.type.id in ("Exception", "BaseException"):
                if cfg.enabled("W0703"):
                    issues.append(Issue("W0703", node.lineno, f"overly broad exception handler ('{node.type.id}')"))

        elif isinstance(node, ast.Compare):
            if cfg.enabled("E711"):
                for op, comp in zip(node.ops, node.comparators):
                    if isinstance(op, (ast.Eq, ast.NotEq)) and isinstance(comp, ast.Constant) and comp.value is None:
                        symbol = "==" if isinstance(op, ast.Eq) else "!="
                        issues.append(
                            Issue("E711", node.lineno, f"comparison to None with '{symbol}' (use 'is' / 'is not')")
                        )

        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and cfg.enabled("B006"):
            defaults = list(node.args.defaults)
            defaults += [d for d in node.args.kw_defaults if d is not None]
            for default in defaults:
                mutable = isinstance(default, (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp))
                if not mutable and isinstance(default, ast.Call):
                    func = default.func
                    name = getattr(func, "id", None) or getattr(func, "attr", None)
                    mutable = name in ("list", "dict", "set")
                if mutable:
                    issues.append(Issue("B006", default.lineno, f"mutable default argument in '{node.name}()'"))

    issues.sort(key=lambda i: (i.lineno, i.code))
    return issues, edits


# --------------------------------------------------------------------------- #
# Edit application / diffing
# --------------------------------------------------------------------------- #


def apply_edits(text: str, edits: Sequence[Edit]) -> str:
    lines = text.split("\n")
    out: list[str] = []
    cursor = 1
    for edit in sorted(edits, key=lambda e: (e.start, e.end)):
        if edit.start < cursor:
            continue  # overlapping edit; skip defensively
        out.extend(lines[cursor - 1 : edit.start - 1])
        out.extend(edit.new_lines)
        cursor = edit.end + 1
    out.extend(lines[cursor - 1 :])
    return "\n".join(out)


def make_diff(old: str, new: str, display: str) -> str:
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{display}",
            tofile=f"b/{display}",
            n=3,
        )
    )


# --------------------------------------------------------------------------- #
# File / archive processing
# --------------------------------------------------------------------------- #


def _analyze_bytes(raw: bytes, display: str, cfg: Config, write_path: Optional[str]) -> FileReport:
    try:
        text, encoding, newline = decode_source(raw)
    except SkipError as exc:
        return FileReport(display, status="skipped", note=str(exc))

    try:
        issues, edits = analyze_source(text, display, cfg)
    except SkipError as exc:
        return FileReport(display, status="error", note=str(exc))
    except RecursionError:
        return FileReport(display, status="error", note="source is too deeply nested")
    except Exception as exc:  # pragma: no cover - defensive
        return FileReport(display, status="error", note=f"analysis failed: {exc!r}")

    report = FileReport(display, issues=issues)
    if cfg.mode == "fix" and edits:
        new_text = apply_edits(text, edits)
        if new_text != text:
            report.changed = True
            if write_path is None or cfg.show_diff:
                report.diff = make_diff(text, new_text, display)
                if write_path is None and not cfg.quiet and cfg.verbose:
                    report.note = "archive member: changes shown as a diff only"
            else:
                try:
                    write_source_file(write_path, new_text, encoding, newline)
                except OSError as exc:
                    report.status = "error"
                    report.note = f"write failed: {exc.strerror or exc}"
    return report


def process_path(path: str, display: str, cfg: Config) -> FileReport:
    real = os.path.realpath(path)
    try:
        st = os.stat(real)
    except OSError as exc:
        return FileReport(display, status="error", note=f"unreadable: {exc.strerror or exc}")
    if not stat.S_ISREG(st.st_mode):
        return FileReport(display, status="skipped", note="not a regular file")
    if st.st_size > cfg.max_file_size:
        return FileReport(display, status="skipped", note=f"file too large ({st.st_size} > {cfg.max_file_size} bytes)")
    try:
        with open(real, "rb") as fh:
            raw = fh.read(cfg.max_file_size + 1)
    except OSError as exc:
        return FileReport(display, status="error", note=f"unreadable: {exc.strerror or exc}")
    if len(raw) > cfg.max_file_size:
        return FileReport(display, status="skipped", note="file too large")
    return _analyze_bytes(raw, display, cfg, write_path=path)


def _safe_member_name(name: str) -> bool:
    if not name or name.startswith(("/", "\\")):
        return False
    if re.match(r"^[A-Za-z]:", name):
        return False
    parts = PurePosixPath(name.replace("\\", "/")).parts
    return ".." not in parts


def _read_limited(stream: Iterable[Any], limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            msg = "decompressed data too large"
            raise SkipError(msg)
        chunks.append(chunk)
    return b"".join(chunks)


def _archive_kind(path: str) -> Optional[str]:
    low = path.lower()
    if low.endswith(ZIP_EXTS):
        return "zip"
    if low.endswith(TAR_EXTS):
        return "tar"
    if low.endswith(SINGLE_EXTS):
        return "single"
    return None


def _process_member(raw: bytes, name: str, display: str, cfg: Config, reports: list[FileReport]) -> None:
    if len(raw) > cfg.max_file_size:
        reports.append(FileReport(f"{display}!{name}", status="skipped", note="member too large"))
        return
    reports.append(_analyze_bytes(raw, f"{display}!{name}", cfg, write_path=None))


def process_archive(path: str, display: str, cfg: Config) -> list[FileReport]:
    import tarfile
    import zipfile

    reports: list[FileReport] = []
    kind = _archive_kind(path)
    try:
        if kind == "zip":
            with zipfile.ZipFile(path) as zf:
                for info in zf.infolist():
                    if info.is_dir() or not info.filename.lower().endswith(".py"):
                        continue
                    if not _safe_member_name(info.filename):
                        reports.append(
                            FileReport(f"{display}!{info.filename}", status="skipped", note="unsafe member path")
                        )
                        continue
                    if info.file_size > cfg.max_file_size:
                        reports.append(
                            FileReport(f"{display}!{info.filename}", status="skipped", note="member too large")
                        )
                        continue
                    with zf.open(info) as fh:
                        raw = _read_limited(fh, cfg.max_file_size)
                    _process_member(raw, info.filename, display, cfg, reports)

        elif kind == "tar":
            with tarfile.open(path, "r:*") as tf:
                for member in tf:
                    if not member.isfile() or not member.name.lower().endswith(".py"):
                        continue
                    if not _safe_member_name(member.name):
                        reports.append(
                            FileReport(f"{display}!{member.name}", status="skipped", note="unsafe member path")
                        )
                        continue
                    if member.size > cfg.max_file_size:
                        reports.append(
                            FileReport(f"{display}!{member.name}", status="skipped", note="member too large")
                        )
                        continue
                    fh = tf.extractfile(member)
                    if fh is None:
                        continue
                    with fh:
                        raw = _read_limited(fh, cfg.max_file_size)
                    _process_member(raw, member.name, display, cfg, reports)

        elif kind == "single":
            with open(path, "rb") as fh:
                compressed = fh.read()
            low = path.lower()
            if low.endswith(".gz"):
                stream = gzip.GzipFile(fileobj=io.BytesIO(compressed))
            elif low.endswith(".bz2"):
                stream = bz2.BZ2File(io.BytesIO(compressed))
            else:
                stream = lzma.LZMAFile(io.BytesIO(compressed))
            with stream:
                raw = _read_limited(stream, cfg.max_file_size)
            stem = os.path.basename(path).rsplit(".", 1)[0]
            _process_member(raw, stem, display, cfg, reports)

        else:
            reports.append(FileReport(display, status="skipped", note="unrecognised archive format"))
    except SkipError as exc:
        reports.append(FileReport(display, status="skipped", note=str(exc)))
    except (OSError, EOFError, ValueError, zipfile.BadZipFile, tarfile.TarError, lzma.LZMAError) as exc:
        reports.append(FileReport(display, status="error", note=f"archive error: {exc}"))
    return reports


def process_target(target: Target, cfg: Config) -> list[FileReport]:
    if target.kind == "archive":
        return process_archive(target.path, target.display, cfg)
    return [process_path(target.path, target.display, cfg)]


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #


def _is_excluded(name: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pat) for pat in patterns)


def _display(path: str) -> str:
    try:
        rel = os.path.relpath(path)
    except ValueError:
        return path
    return path if rel.startswith("..") else rel


def discover(paths: Sequence[str], cfg: Config) -> tuple[list[Target], list[tuple[str, str]]]:
    targets: list[Target] = []
    errors: list[tuple[str, str]] = []
    seen = set()

    def add(kind: str, full: str, display: str) -> None:
        real = os.path.realpath(full)
        if real in seen:
            return
        seen.add(real)
        targets.append(Target(kind, full, display))

    for raw in paths:
        full = os.path.abspath(raw)
        if not os.path.exists(full):
            errors.append((raw, "no such file or directory"))
            continue
        if os.path.isdir(full):
            for dirpath, dirnames, filenames in os.walk(full, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if not _is_excluded(d, cfg.excludes))
                for name in sorted(filenames):
                    if _is_excluded(name, cfg.excludes):
                        continue
                    member = os.path.join(dirpath, name)
                    if name.endswith(".py"):
                        add("file", member, _display(member))
                    elif cfg.archives and _archive_kind(name):
                        add("archive", member, _display(member))
        elif os.path.isfile(full):
            if _archive_kind(full):
                add("archive", full, raw)
            else:
                add("file", full, raw)
        else:
            errors.append((raw, "not a regular file or directory"))
    return targets, errors


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #


def _c(text: str, code: str, cfg: Config) -> str:
    if not cfg.color:
        return text
    return f"\x1b[{code}m{text}\x1b[0m"


def emit(reports: Sequence[FileReport], cfg: Config) -> None:
    for report in reports:
        if report.status == "skipped":
            if cfg.verbose and not cfg.quiet:
                print(f"{_c('skipped', '33', cfg)} {report.path}: {report.note}")
            continue
        if report.status == "error":
            print(f"{_c('error', '31', cfg)} {report.path}: {report.note}", file=sys.stderr)
            continue

        if report.issues and not cfg.quiet:
            print(_c(report.path, "36", cfg))
            for issue in report.issues:
                tag = _c(" [fixable]", "32", cfg) if issue.fixable else ""
                print(f"  {issue.lineno:>5}  {_c(issue.code, '1', cfg):<6} {issue.message}{tag}")

        if report.diff and not cfg.quiet:
            for line in report.diff.splitlines():
                if line.startswith(("+++", "---")):
                    print(_c(line, "1", cfg))
                elif line.startswith("+"):
                    print(_c(line, "32", cfg))
                elif line.startswith("-"):
                    print(_c(line, "31", cfg))
                elif line.startswith("@@"):
                    print(_c(line, "36", cfg))
                else:
                    print(line)
        elif report.changed and not cfg.quiet:
            verb = "would fix" if cfg.mode == "fix" and cfg.show_diff else "fixed"
            print(f"{_c(verb, '32', cfg)} {report.path}")


def emit_summary(reports: Sequence[FileReport], cfg: Config) -> None:
    scanned = sum(1 for r in reports if r.status in ("ok", "changed"))
    changed = sum(1 for r in reports if r.changed)
    skipped = sum(1 for r in reports if r.status == "skipped")
    errored = sum(1 for r in reports if r.status == "error")
    issues = sum(len(r.issues) for r in reports)

    parts = [
        f"{scanned} file(s) scanned",
        f"{issues} issue(s) found",
        f"{changed} file(s) {'would be ' if cfg.show_diff else ''}changed",
        f"{skipped} file(s) skipped",
    ]
    if errored:
        parts.append(f"{errored} file(s) failed")
    print()
    print(_c("summary:", "1", cfg), ", ".join(parts))


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

EPILOG: str = """\
examples:
  %(prog)s .                                  report issues in the current tree
  %(prog)s -m fix --diff src/ pkg/mod.py      show the fixes that would be applied
  %(prog)s -m fix src/                        rewrite files in place (atomic)
  %(prog)s -m check --max-line-length 88 .    CI gate; exits 1 when issues exist
  %(prog)s -m report --archives dist.zip      inspect Python files inside an archive
  %(prog)s -m report --exclude '*/migrations/*' --exclude 'gen_*' .
  %(prog)s -m report --select F401 --select E722 src/

checks:
  E501  line too long            W291  trailing whitespace
  F401  unused import            F403  wildcard import
  E722  bare except              W0703 overly broad exception handler
  W2901 redundant import alias   B006  mutable default argument
  E711  comparison to None       S110  exception handler that only passes

exit codes:
  0  success
  1  check mode found issues
  2  one or more files could not be processed, or bad usage
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Report, fix and gate on Python code-quality issues.",
        epilog=EPILOG,
    )
    parser.add_argument("paths", nargs="*", default=["."], help="files or directories to process (default: '.')")
    parser.add_argument(
        "-m", "--mode", choices=("report", "fix", "check"), default="report", help="operating mode (default: report)"
    )
    parser.add_argument("-j", "--jobs", type=int, default=0, metavar="N", help="worker threads (0 = auto)")
    parser.add_argument(
        "-M", "--max-line-length", type=int, default=120, metavar="N", help="maximum allowed line length (default: 120)"
    )
    parser.add_argument(
        "-a",
        "--max-file-size",
        type=int,
        default=2 * 1024 * 1024,
        metavar="BYTES",
        help="skip files larger than this (default: 2 MiB)",
    )
    parser.add_argument(
        "-e", "--exclude", action="append", default=[], metavar="PATTERN", help="extra exclude glob (repeatable)"
    )
    parser.add_argument(
        "-n", "--no-default-excludes", action="store_true", help="do not skip .git, __pycache__, venvs, etc."
    )
    parser.add_argument(
        "-A", "--archives", action="store_true", help="also inspect zip/tar/gz/bz2/xz archives found in trees"
    )
    parser.add_argument(
        "-d", "--diff", action="store_true", help="fix mode: print a unified diff instead of writing files"
    )
    parser.add_argument(
        "-s", "--select", action="append", default=[], metavar="CODE", help="only run these check codes (repeatable)"
    )
    parser.add_argument(
        "-i", "--ignore", action="append", default=[], metavar="CODE", help="skip these check codes (repeatable)"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="extra detail, including skipped files")
    parser.add_argument("-q", "--quiet", action="store_true", help="only print the summary (and errors)")
    parser.add_argument("-N", "--no-color", action="store_true", help="disable ANSI colour output")
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    from concurrent.futures import ThreadPoolExecutor

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.jobs < 0:
        parser.error("--jobs must be >= 0")
    if args.max_line_length < 1:
        parser.error("--max-line-length must be >= 1")
    if args.max_file_size < 1:
        parser.error("--max-file-size must be >= 1")

    excludes = list(args.exclude)
    if not args.no_default_excludes:
        excludes = list(DEFAULT_EXCLUDES) + excludes

    cfg = Config(
        mode=args.mode,
        jobs=args.jobs,
        max_line_length=args.max_line_length,
        max_file_size=args.max_file_size,
        excludes=excludes,
        archives=args.archives,
        show_diff=args.diff,
        color=(
            sys.stdout.isatty()
            and not args.no_color
            and os.environ.get("NO_COLOR") is None
            and os.environ.get("TERM") != "dumb"
        ),
        verbose=args.verbose,
        quiet=args.quiet,
        select=frozenset(args.select),
        ignore=frozenset(args.ignore),
    )

    targets, discovery_errors = discover(args.paths, cfg)
    for path, message in discovery_errors:
        print(f"{_c('error', '31', cfg)} {path}: {message}", file=sys.stderr)

    if not targets:
        if not discovery_errors:
            print("no Python files found", file=sys.stderr)
        return EXIT_ERROR if discovery_errors else EXIT_OK

    workers = cfg.jobs or min(32, (os.cpu_count() or 1) * 4)
    workers = max(1, min(workers, len(targets)))

    results: list[Optional[list[FileReport]]] = [None] * len(targets)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {pool.submit(process_target, target, cfg): idx for idx, target in enumerate(targets)}
        for future in future_map:
            idx = future_map[future]
            try:
                results[idx] = future.result()
            except Exception as exc:  # pragma: no cover - defensive
                results[idx] = [FileReport(targets[idx].display, status="error", note=f"internal error: {exc!r}")]

    reports: list[FileReport] = []
    for chunk in results:
        if chunk:
            reports.extend(chunk)

    reports.sort(key=lambda r: r.path)
    emit(reports, cfg)
    emit_summary(reports, cfg)

    errored = any(r.status == "error" for r in reports)
    total_issues = sum(len(r.issues) for r in reports)

    if errored or discovery_errors:
        return EXIT_ERROR
    if cfg.mode == "check" and total_issues:
        return EXIT_ISSUES
    return EXIT_OK


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        sys.exit(130)
