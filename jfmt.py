#!/data/data/com.termux/files/usr/bin/env python
# File: ifmt.py
r"""PROMPT: jfmt.py -- "ifmt", a Python source formatter that
flattens multi-line constructs onto single lines using a tokenize/AST approach that
preserves comments, blank lines and block indentation, verifying results by AST
comparison before writing; single-file CLI for Linux/Termux (shebang
'#!/data/data/com.termux/files/usr/bin/env python'), Python 3.11+.

PURPOSE & SCOPE
- Read Python files (or stdin), re-join each logical line with normalized token spacing,
  hoist interior comments to standalone lines, re-indent blocks to a fixed width, and
  write the result back only when it differs and passes AST verification.
- Tool identity: prog "ifmt", __version__ "1.1.0" (--version prints "ifmt 1.1.0").

FUNCTIONAL REQUIREMENTS
- Exact argparse surface (build_arg_parser, prog="ifmt"):
  paths (nargs="*", default [], help "Files or directories to format (defaults to '.'
  recursively)."); --indent-width (int, default 4); --max-line-length (int, default 120);
  -w/--write (store_true, default True, in-place editing on by default); -c/--check
  (store_true, check without modifying); --diff (store_true, print unified diffs without
  modifying); --color (nargs="?", choices auto|always|never, const "always", default
  "auto"); --no-color (store_const "never" into dest "color"); --warn-line-length
  (store_true); -j/--jobs/--max-workers (dest "jobs", int, default 0, 0 = CPU count);
  -q/--quiet; --exclude (append, default [], metavar GLOB); --extensions (comma
  separated, default ".py"); --stdin; --backup; --atomic; --fail-fast; --json;
  --no-verify; --time (dest collect_timing); --list-files; --version.
- Exit codes: 0 success/no files/all formatted; 1 when any worker error or when --check
  finds unformatted files; 2 for bad options (--indent-width or --max-line-length < 1,
  message "[error] --indent-width must be >= 1" style), missing input path, or --stdin
  combined with positional paths ("[error] --stdin cannot be combined with positional
  paths").
- Stdin mode (--stdin): read sys.stdin.buffer fully, format, write bytes to stdout
  buffer; on error print "[error] stdin: {exc}" to stderr and return 1.
- Normal mode: discover files; --list-files prints them one per line and exits 0; empty
  set prints "No Python files found." (unless --quiet/--json) and exits 0.
- Output per file (non-json): errors as "[error] {path}: {exc}" on stderr; long lines as
  "[warn] {path}: lines exceeding {N} chars: {n1}, {n2}" on stderr; diffs on stdout.
  Default mode prints "{path} {ms}ms" for changed files and dim
  "{path} {ms}ms (unchanged)" otherwise; --check prints "[warn] {path}" only for changed
  files. Check summary: "[warn] Code style issues found in {n} file(s). Run ifmt with
  --write to fix." (singular "file" when n == 1) or "All matched files use ifmt code
  style.". --time adds "Total: {ms}ms across {n} file(s).".
- --json emits on stdout a json.dumps(summary, indent=2) with keys: version, files (list
  of {path, changed, error, elapsed_ms (round 3), long_lines, backup_path}),
  changed_count, error_count, total_ms (round 3); suppresses all other status output.

PUBLIC INTERFACE
- __version__ = "1.1.0"; DEFAULT_INDENT_WIDTH = 4; DEFAULT_MAX_LINE_LENGTH = 120;
  DEFAULT_EXTENSIONS = (".py",); ColorMode = Literal["auto", "always", "never"].
- Try "from dh import SKIP_DIRS"; on ImportError fall back to
  frozenset({"__pycache__", ".git"}).
- class VerificationError(RuntimeError).
- @dataclass(frozen=True, slots=True) FormatterConfig with fields and defaults:
  indent_width=4, max_line_length=120, write_inplace=True, check_only=False,
  show_diff=False, warn_line_length=False, color_mode="auto", use_color=False,
  quiet=False, verify=True, backup=False, atomic=False, exclude=(), extensions=(".py",),
  fail_fast=False, collect_timing=False.
- @dataclass(frozen=True, slots=True) FileResult: path: str, changed: bool,
  elapsed_ms: float = 0.0, error: str | None = None, diff_text: str = "",
  long_line_numbers: tuple[int, ...] = (), backup_path: str | None = None.
- ANSI constants _ANSI_RESET/_ANSI_BOLD/_ANSI_DIM/_ANSI_RED/_ANSI_GREEN/_ANSI_YELLOW/
  _ANSI_CYAN (codes 0m/1m/90m/31m/32m/33m/36m).
- _supports_color(stream, mode): "always" True, "never" False, auto False when
  NO_COLOR is set, else stream.isatty().
- _style(text, ansi, use_color) -> str: wrap with code+reset when color enabled.
- _colorize_diff_line(line, use_color): bold for ---/+++, cyan for @@, red for lines
  starting "-", green for lines starting "+", plain otherwise.
- _is_unary_context(prev_prev, prev) -> bool: True when prev is "~", or prev is "-"/"+"
  and prev_prev is None, one of ( [ { , : ; =, any OP token, or a NAME keyword other
  than True/False/None.
- _is_unpacking_context(prev_prev) -> bool: True when prev_prev is None or one of
  ( [ { , =.
- _token_gap(prev_tok, prev_prev, curr_tok) -> str: rules applied in order -- no gap
  around f-string/template-string token types (FSTRING_*/TSTRING_* when present in the
  token module); "" before ) ] } , . : ; ; "" after ( [ { . ; " " after , : ;; " "
  after a keyword NAME; "" before "(" after a non-keyword NAME; "" before "[" after
  NAME/NUMBER/STRING (non-keyword) or after ) ] }; "" after unary - + ~; "" after * / **
  in unpacking context else " "; " " when either side is in _SPACED_OPS; " " between
  adjacent NAME/NUMBER/STRING tokens; " " by default.
- _join_tokens(tokens) -> str: concatenate token strings inserting _token_gap between
  consecutive tokens (with two-token lookback).
- _flatten_source(source: str, indent_width: int) -> str: tokenize via
  tokenize.generate_tokens(io.StringIO(source).readline); group tokens into logical
  lines ending at NEWLINE; comments attached mid-line are hoisted as indented lines
  before the logical line; standalone comments are emitted at the current indent level;
  NL tokens accumulate pending blank lines (emitted before the next output line) except
  right after a standalone comment; INDENT/DEDENT adjust the indent level; output is
  "\n".join(lines) with a trailing "\n" added when the source ends with "\n" or "\r";
  empty result returns "".
- verify_formatted_code(original_bytes, formatted_bytes) -> None: ast.parse both bytes
  (SyntaxError -> VerificationError "Original code failed Python AST parsing: {exc}" /
  "Formatted code failed Python AST parsing: {exc}"); compare ast.dump of both
  (mismatch -> "AST mismatch detected between original and formatted code."); then
  compile(formatted_ast, "<formatted>", "exec", dont_inherit=True, optimize=0) with
  SyntaxError/ValueError wrapped as "Formatted code failed compilation: {exc}".
- format_source_bytes(raw_bytes: bytes, config: FormatterConfig) -> bytes: detect
  encoding with tokenize.detect_encoding, decode, flatten, re-encode in the same
  encoding; run verify_formatted_code when config.verify.
- _find_long_lines(formatted_bytes, encoding, max_line_length) -> tuple[int, ...]:
  1-based numbers of lines whose length exceeds the limit (decode with
  errors="replace").
- _atomic_write(path, data): tempfile.mkstemp in the file's directory (prefix
  ".{name}.", suffix ".tmp"), write/flush/fsync, os.replace over the target; unlink the
  temp file on failure.
- _write_output(path, data, config) -> str | None: when config.backup, copy2 to
  path.with_suffix(suffix + ".bak") and return that path string; then atomic write when
  config.atomic else path.write_bytes.
- _process_file_worker(args: tuple[str, FormatterConfig]) -> FileResult: read bytes,
  format, changed = bytes differ; when changed and show_diff build
  difflib.unified_diff(orig, new, fromfile="a/{path}", tofile="b/{path}") colorized per
  line; long lines collected when warn_line_length; write only when changed and
  write_inplace and not check_only and not show_diff; any exception returns a FileResult
  with error=str(exc) and changed=False.
- _is_excluded(path, patterns) -> bool: fnmatch against str(path) or path.name.
- discover_python_files(inputs, *, extensions=DEFAULT_EXTENSIONS, exclude=()) ->
  list[Path]: normalize extensions to leading-dot form; empty inputs means Path();
  missing path raises FileNotFoundError "Input path does not exist: {target}"; files
  added when not excluded, deduplicated by resolve(); directories walked with os.walk
  pruning SKIP_DIRS, names ending ".dist-info", and excluded dirs, filenames and
  dirnames processed sorted; final list sorted by str.
- _run_stdin_mode(config, stdout_color, stderr_color) -> int as described above.
- build_arg_parser() -> argparse.ArgumentParser as described above.
- main(argv: Sequence[str] | None = None) -> int: full orchestration -- validation,
  stdin mode, discovery, list-files, config assembly (write_inplace = write and not
  check and not diff; quiet = quiet or json; "Checking formatting..." printed when
  checking and not quiet), parallel execution via
  concurrent.futures.ProcessPoolExecutor when more than one file and jobs != 1 with
  max_workers = min(jobs when jobs > 0 else os.cpu_count() or 1, file count),
  --fail-fast cancels pending futures after the first error; results sorted by path;
  reporting and exit code as described above.
- Guard "if __name__ == '__main__': raise SystemExit(main())".

ARCHITECTURE & ALGORITHMS
- Keyword set _KEYWORDS: all Python soft/hard keywords (False, None, True, and, as,
  assert, async, await, break, class, continue, def, del, elif, else, except, finally,
  for, from, global, if, import, in, is, lambda, nonlocal, not, or, pass, raise,
  return, try, while, with, yield).
- _SPACED_OPS: + - * / // % ** == != < > <= >= = += -= *= /= //= %= **= & | ^ << >> ->
  := (space goes on both sides).
- _SPECIAL_STRING_TYPES: existing token-module names among FSTRING_START/MIDDLE/END,
  FSTRING_MIDDLE_RAW, TSTRING_START/MIDDLE/END (getattr-guarded for portability).
- Formatting is purely token-based; AST is used only for verification, never rewriting.
- Determinism: results sorted by path; discovery sorted; multiprocessing only changes
  completion order, not output.

EDGE CASES & ERROR HANDLING
- Worker exceptions never crash the run: they become FileResult.error entries counted
  for the exit code.
- NO_COLOR environment variable forces color off in auto mode.
- Encoding preserved: output re-encoded with the source's detected encoding (PEP 263
  cookies honored via tokenize.detect_encoding).
- Files are written only when the formatted bytes actually differ; --diff/--check never
  write. Backup (.bak) or atomic temp-file+rename writes are opt-in.
- Empty source flattens to "".

NON-FUNCTIONAL
- Single file, stdlib only (argparse, ast, contextlib, dataclasses, difflib, fnmatch,
  io, json, os, pathlib, shutil, sys, time, token, tokenize, typing; concurrent.futures
  and tempfile imported lazily); optional sibling module "dh" for SKIP_DIRS with inline
  fallback.
- Per-file wall time measured with time.perf_counter and reported in milliseconds
  (rounded for display, 3 decimals in JSON).
- Parallelism: process pool, one file per task; serial fallback for a single file or
  jobs == 1."""

from __future__ import annotations
import argparse
import ast
import contextlib
from dataclasses import dataclass
import difflib
import fnmatch
import io
import json
import os
from pathlib import Path
import shutil
import sys
import time
import token
import tokenize
from typing import Literal, Sequence


try:
    from dh import SKIP_DIRS
except ImportError:
    SKIP_DIRS = frozenset({"__pycache__", ".git"})

__version__ = "1.1.0"
DEFAULT_INDENT_WIDTH: int = 4
DEFAULT_MAX_LINE_LENGTH: int = 120
DEFAULT_EXTENSIONS: tuple[str, ...] = (".py",)


class VerificationError(RuntimeError):
    pass


ColorMode = Literal["auto", "always", "never"]


@dataclass(frozen=True, slots=True)
class FormatterConfig:
    indent_width: int = DEFAULT_INDENT_WIDTH
    max_line_length: int = DEFAULT_MAX_LINE_LENGTH
    write_inplace: bool = True
    check_only: bool = False
    show_diff: bool = False
    warn_line_length: bool = False
    color_mode: ColorMode = "auto"
    use_color: bool = False
    quiet: bool = False
    verify: bool = True
    backup: bool = False
    atomic: bool = False
    exclude: tuple[str, ...] = ()
    extensions: tuple[str, ...] = DEFAULT_EXTENSIONS
    fail_fast: bool = False
    collect_timing: bool = False


@dataclass(frozen=True, slots=True)
class FileResult:
    path: str
    changed: bool
    elapsed_ms: float = 0.0
    error: str | None = None
    diff_text: str = ""
    long_line_numbers: tuple[int, ...] = ()
    backup_path: str | None = None


# ---- ANSI color helpers ----

_ANSI_RESET: str = "\033[0m"
_ANSI_BOLD: str = "\033[1m"
_ANSI_DIM: str = "\033[90m"
_ANSI_RED: str = "\033[31m"
_ANSI_GREEN: str = "\033[32m"
_ANSI_YELLOW: str = "\033[33m"
_ANSI_CYAN: str = "\033[36m"


def _supports_color(stream: object, mode: ColorMode) -> bool:
    if mode == "always":
        return True
    if mode == "never":
        return False
    if os.environ.get("NO_COLOR"):
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(callable(isatty) and isatty())


def _style(text: str, ansi: str, use_color: bool) -> str:
    if not use_color:
        return text
    return f"{ansi}{text}{_ANSI_RESET}"


def _colorize_diff_line(line: str, use_color: bool) -> str:
    if not use_color:
        return line
    if line.startswith(("---", "+++")):
        return f"{_ANSI_BOLD}{line}{_ANSI_RESET}"
    if line.startswith("@@"):
        return f"{_ANSI_CYAN}{line}{_ANSI_RESET}"
    if line.startswith("-"):
        return f"{_ANSI_RED}{line}{_ANSI_RESET}"
    if line.startswith("+"):
        return f"{_ANSI_GREEN}{line}{_ANSI_RESET}"
    return line


# ---- Token-level spacing logic ----

_KEYWORDS = frozenset({
    "False",
    "None",
    "True",
    "and",
    "as",
    "assert",
    "async",
    "await",
    "break",
    "class",
    "continue",
    "def",
    "del",
    "elif",
    "else",
    "except",
    "finally",
    "for",
    "from",
    "global",
    "if",
    "import",
    "in",
    "is",
    "lambda",
    "nonlocal",
    "not",
    "or",
    "pass",
    "raise",
    "return",
    "try",
    "while",
    "with",
    "yield",
})

_SPACED_OPS = frozenset({
    "+",
    "-",
    "*",
    "/",
    "//",
    "%",
    "**",
    "==",
    "!=",
    "<",
    ">",
    "<=",
    ">=",
    "=",
    "+=",
    "-=",
    "*=",
    "/=",
    "//=",
    "%=",
    "**=",
    "&",
    "|",
    "^",
    "<<",
    ">>",
    "->",
    ":=",
})

_SPECIAL_STRING_TYPES = frozenset(
    t
    for t in (
        getattr(token, n, None)
        for n in (
            "FSTRING_START",
            "FSTRING_MIDDLE",
            "FSTRING_END",
            "FSTRING_MIDDLE_RAW",
            "TSTRING_START",
            "TSTRING_MIDDLE",
            "TSTRING_END",
        )
    )
    if t is not None
)


def _is_unary_context(prev_prev, prev) -> bool:
    if prev.string == "~":
        return True
    if prev.string not in ("-", "+"):
        return False
    if prev_prev is None:
        return True
    pp = prev_prev.string
    if pp in ("(", "[", "{", ",", ":", ";", "="):
        return True
    if prev_prev.type == tokenize.OP:
        return True
    return bool(prev_prev.type == tokenize.NAME and pp in _KEYWORDS - {"True", "False", "None"})


def _is_unpacking_context(prev_prev) -> bool:
    if prev_prev is None:
        return True
    return prev_prev.string in ("(", "[", "{", ",", "=")


def _token_gap(prev_tok, prev_prev, curr_tok) -> str:
    pt, ct = prev_tok.type, curr_tok.type
    ps, cs = prev_tok.string, curr_tok.string

    # F-string / template string literal tokens: never insert gap
    if pt in _SPECIAL_STRING_TYPES or ct in _SPECIAL_STRING_TYPES:
        return ""

    # No space before closing punctuation
    if cs in (")", "]", "}", ",", ".", ":", ";"):
        return ""

    # No space after opening punctuation
    if ps in ("(", "[", "{", "."):
        return ""

    # Space after comma / semicolon / colon
    if ps in (",", ";", ":"):
        return " "

    # Space after keyword
    if pt == tokenize.NAME and ps in _KEYWORDS:
        return " "

    # No space before '(' for function calls / definitions
    if cs == "(" and pt == tokenize.NAME and ps not in _KEYWORDS:
        return ""

    # No space before '[' for subscripts
    if cs == "[":
        if pt in (tokenize.NAME, tokenize.NUMBER, tokenize.STRING) and ps not in _KEYWORDS:
            return ""
        if ps in (")", "]", "}"):
            return ""

    # Unary operator: no space after
    if ps in ("-", "+", "~") and _is_unary_context(prev_prev, prev_tok):
        return ""

    # Star unpacking vs multiplication
    if ps in ("*", "**"):
        if _is_unpacking_context(prev_prev):
            return ""
        return " "

    # Spaced operators
    if ps in _SPACED_OPS or cs in _SPACED_OPS:
        return " "

    # Between two adjacent names/literals
    if pt in (tokenize.NAME, tokenize.NUMBER, tokenize.STRING) and ct in (
        tokenize.NAME,
        tokenize.NUMBER,
        tokenize.STRING,
    ):
        return " "

    return " "


def _join_tokens(tokens: list) -> str:
    if not tokens:
        return ""
    parts = [tokens[0].string]
    for i in range(1, len(tokens)):
        prev = tokens[i - 1]
        prev_prev = tokens[i - 2] if i >= 2 else None
        parts.append(_token_gap(prev, prev_prev, tokens[i]))
        parts.append(tokens[i].string)
    return "".join(parts)


def _flatten_source(source: str, indent_width: int) -> str:
    """Flatten multi-line logical lines to single lines while preserving
    comments and block structure.

    Works by tokenizing the source and grouping tokens into logical lines
    (delimited by NEWLINE). Tokens within a logical line are re-joined with
    normalized spacing; comments inside multi-line constructs are hoisted
    to leading lines (matching LibCST's prior behavior). INDENT/DEDENT
    tokens are tracked to re-indent block bodies to `indent_width` spaces
    per level.
    """
    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    result: list[str] = []
    indent_level = 0
    pending_blanks = 0
    line_tokens: list = []
    line_comments: list[str] = []
    after_standalone_comment = False

    def flush_line() -> None:
        nonlocal line_tokens, line_comments, pending_blanks
        if pending_blanks:
            result.extend([""] * pending_blanks)
            pending_blanks = 0
        if not line_tokens:
            line_comments = []
            return
        prefix = " " * (indent_level * indent_width)
        for c in line_comments:
            result.append(prefix + c)
        result.append(prefix + _join_tokens(line_tokens))
        line_tokens = []
        line_comments = []

    for tok in tokens:
        tt = tok.type
        if tt == tokenize.NEWLINE:
            flush_line()
            after_standalone_comment = False
        elif tt == tokenize.NL:
            if after_standalone_comment:
                after_standalone_comment = False
            elif not line_tokens:
                pending_blanks += 1
        elif tt == tokenize.INDENT:
            indent_level += 1
        elif tt == tokenize.DEDENT:
            indent_level -= 1
        elif tt == tokenize.COMMENT:
            if line_tokens:
                line_comments.append(tok.string)
            else:
                flush_line()
                result.append(" " * (indent_level * indent_width) + tok.string)
                after_standalone_comment = True
        elif tt == tokenize.ENDMARKER:
            flush_line()
            break
        else:
            line_tokens.append(tok)

    flush_line()

    if not result:
        return ""
    out = "\n".join(result)
    if source.endswith(("\n", "\r")):
        out += "\n"
    return out


def verify_formatted_code(original_bytes: bytes, formatted_bytes: bytes) -> None:
    """Verify that formatting preserved the AST using the tokenize/AST
    method (similar to rmc.py).
    """
    try:
        original_ast = ast.parse(original_bytes)
    except SyntaxError as exc:
        msg = f"Original code failed Python AST parsing: {exc}"
        raise VerificationError(msg) from exc
    try:
        formatted_ast = ast.parse(formatted_bytes)
    except SyntaxError as exc:
        msg = f"Formatted code failed Python AST parsing: {exc}"
        raise VerificationError(msg) from exc
    if ast.dump(original_ast) != ast.dump(formatted_ast):
        msg = "AST mismatch detected between original and formatted code."
        raise VerificationError(msg)
    try:
        compile(formatted_ast, "<formatted>", "exec", dont_inherit=True, optimize=0)
    except (SyntaxError, ValueError) as exc:
        msg = f"Formatted code failed compilation: {exc}"
        raise VerificationError(msg) from exc


def format_source_bytes(raw_bytes: bytes, config: FormatterConfig) -> bytes:
    encoding, _ = tokenize.detect_encoding(io.BytesIO(raw_bytes).readline)
    source = raw_bytes.decode(encoding)
    formatted_text = _flatten_source(source, config.indent_width)
    formatted_bytes = formatted_text.encode(encoding)
    if config.verify:
        verify_formatted_code(raw_bytes, formatted_bytes)
    return formatted_bytes


# ---- File discovery and processing ----


def _find_long_lines(formatted_bytes: bytes, encoding: str, max_line_length: int) -> tuple[int, ...]:
    text = formatted_bytes.decode(encoding, errors="replace")
    return tuple(idx for idx, line in enumerate(text.splitlines(), start=1) if len(line) > max_line_length)


def _atomic_write(path: Path, data: bytes) -> None:
    import tempfile

    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _write_output(path: Path, data: bytes, config: FormatterConfig) -> str | None:
    backup_path: str | None = None
    if config.backup:
        bak = path.with_suffix(path.suffix + ".bak")
        shutil.copy2(path, bak)
        backup_path = str(bak)
    if config.atomic:
        _atomic_write(path, data)
    else:
        path.write_bytes(data)
    return backup_path


def _process_file_worker(args: tuple[str, FormatterConfig]) -> FileResult:
    file_path_str, config = args
    file_path = Path(file_path_str)
    started = time.perf_counter()
    try:
        raw_bytes = file_path.read_bytes()
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw_bytes).readline)
        formatted_bytes = format_source_bytes(raw_bytes, config)
        changed = formatted_bytes != raw_bytes
        diff_text = ""
        if changed and config.show_diff:
            orig_lines = raw_bytes.decode(encoding, errors="replace").splitlines(keepends=True)
            new_lines = formatted_bytes.decode(encoding, errors="replace").splitlines(keepends=True)
            diff_lines = difflib.unified_diff(
                orig_lines, new_lines, fromfile=f"a/{file_path_str}", tofile=f"b/{file_path_str}"
            )
            diff_text = "".join(_colorize_diff_line(line, config.use_color) for line in diff_lines)
        long_lines = (
            _find_long_lines(formatted_bytes, encoding, config.max_line_length) if config.warn_line_length else ()
        )
        backup_path: str | None = None
        if changed and config.write_inplace and not config.check_only and not config.show_diff:
            backup_path = _write_output(file_path, formatted_bytes, config)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return FileResult(
            path=file_path_str,
            changed=changed,
            elapsed_ms=elapsed_ms,
            diff_text=diff_text,
            long_line_numbers=long_lines,
            backup_path=backup_path,
        )
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return FileResult(path=file_path_str, changed=False, elapsed_ms=elapsed_ms, error=str(exc))


def _is_excluded(path: Path, patterns: Sequence[str]) -> bool:
    if not patterns:
        return False
    text = str(path)
    name = path.name
    return any(fnmatch.fnmatch(text, pat) or fnmatch.fnmatch(name, pat) for pat in patterns)


def discover_python_files(
    inputs: Sequence[str], *, extensions: Sequence[str] = DEFAULT_EXTENSIONS, exclude: Sequence[str] = ()
) -> list[Path]:
    exts = tuple(e if e.startswith(".") else f".{e}" for e in extensions)
    targets = [Path(p) for p in inputs] if inputs else [Path()]
    seen: set[Path] = set()
    files: list[Path] = []
    for target in targets:
        if not target.exists():
            msg = f"Input path does not exist: {target}"
            raise FileNotFoundError(msg)
        if target.is_file():
            if _is_excluded(target, exclude):
                continue
            resolved = target.resolve()
            if resolved not in seen:
                seen.add(resolved)
                files.append(target)
        elif target.is_dir():
            for root, dirnames, filenames in os.walk(target):
                dirnames[:] = sorted(
                    d
                    for d in dirnames
                    if d not in SKIP_DIRS and not d.endswith(".dist-info") and not _is_excluded(Path(root) / d, exclude)
                )
                for filename in sorted(filenames):
                    if not filename.endswith(exts):
                        continue
                    candidate = Path(root) / filename
                    if _is_excluded(candidate, exclude):
                        continue
                    resolved = candidate.resolve()
                    if resolved not in seen:
                        seen.add(resolved)
                        files.append(candidate)
    return sorted(files, key=str)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ifmt",
        description=(
            "Format Python files by flattening multi-line constructs onto single lines, "
            "using a tokenize/AST based approach that preserves the original structure "
            "(comments, blank lines, indentation levels). "
            "Result is AST-verified before writing."
        ),
    )
    parser.add_argument(
        "paths", nargs="*", default=[], help="Files or directories to format (defaults to '.' recursively)."
    )
    parser.add_argument(
        "--indent-width",
        type=int,
        default=DEFAULT_INDENT_WIDTH,
        help=f"Indentation width in spaces (default: {DEFAULT_INDENT_WIDTH}).",
    )
    parser.add_argument(
        "--max-line-length",
        type=int,
        default=DEFAULT_MAX_LINE_LENGTH,
        help=f"Maximum line length threshold (default: {DEFAULT_MAX_LINE_LENGTH}).",
    )
    parser.add_argument(
        "-w", "--write", action="store_true", default=True, help="Edit files in-place (enabled by default)."
    )
    parser.add_argument(
        "-c", "--check", action="store_true", help="Check if files are formatted without modifying them."
    )
    parser.add_argument(
        "--diff", action="store_true", help="Print unified diffs for files that would change without modifying them."
    )
    parser.add_argument(
        "--color",
        nargs="?",
        choices=("auto", "always", "never"),
        const="always",
        default="auto",
        help="Colorize diff and status output: auto, always, or never (default: auto).",
    )
    parser.add_argument(
        "--no-color",
        action="store_const",
        const="never",
        dest="color",
        help="Disable colored output (equivalent to --color=never).",
    )
    parser.add_argument("--warn-line-length", action="store_true", help="Warn about lines exceeding --max-line-length.")
    parser.add_argument(
        "-j",
        "--jobs",
        "--max-workers",
        dest="jobs",
        type=int,
        default=0,
        help="Number of parallel worker processes (default: CPU count).",
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="Suppress non-error status output.")
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Skip files/dirs matching this glob (repeatable).",
    )
    parser.add_argument(
        "--extensions",
        default=",".join(DEFAULT_EXTENSIONS),
        help="Comma-separated file extensions to consider (default: .py).",
    )
    parser.add_argument(
        "--stdin", action="store_true", help="Read source from stdin and write formatted result to stdout."
    )
    parser.add_argument("--backup", action="store_true", help="Write <file>.bak before overwriting in place.")
    parser.add_argument("--atomic", action="store_true", help="Write in-place atomically (temp file + rename).")
    parser.add_argument("--fail-fast", action="store_true", help="Stop on the first verification error.")
    parser.add_argument("--json", action="store_true", help="Emit a machine-readable JSON summary on stdout.")
    parser.add_argument("--no-verify", action="store_true", help="Skip AST/CST verification (faster, less safe).")
    parser.add_argument(
        "--time", dest="collect_timing", action="store_true", help="Report per-file timings in the summary."
    )
    parser.add_argument("--list-files", action="store_true", help="Print the resolved file list and exit.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _run_stdin_mode(config: FormatterConfig, stdout_color: bool, stderr_color: bool) -> int:
    raw = sys.stdin.buffer.read()
    try:
        formatted = format_source_bytes(raw, config)
    except Exception as exc:
        tag = _style("[error]", _ANSI_RED, stderr_color)
        print(f"{tag} stdin: {exc}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(formatted)
    sys.stdout.buffer.flush()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    import concurrent.futures

    parser = build_arg_parser()
    args = parser.parse_args(argv)
    stdout_color = _supports_color(sys.stdout, args.color)
    stderr_color = _supports_color(sys.stderr, args.color)
    if args.indent_width < 1:
        tag = _style("[error]", _ANSI_RED, stderr_color)
        print(f"{tag} --indent-width must be >= 1", file=sys.stderr)
        return 2
    if args.max_line_length < 1:
        tag = _style("[error]", _ANSI_RED, stderr_color)
        print(f"{tag} --max-line-length must be >= 1", file=sys.stderr)
        return 2
    extensions = tuple(e.strip() for e in args.extensions.split(",") if e.strip()) or DEFAULT_EXTENSIONS
    if args.stdin:
        if args.paths:
            tag = _style("[error]", _ANSI_RED, stderr_color)
            print(f"{tag} --stdin cannot be combined with positional paths", file=sys.stderr)
            return 2
        stdin_config = FormatterConfig(
            indent_width=args.indent_width,
            max_line_length=args.max_line_length,
            write_inplace=False,
            check_only=False,
            show_diff=False,
            warn_line_length=False,
            color_mode=args.color,
            use_color=False,
            quiet=True,
            verify=not args.no_verify,
            backup=False,
            atomic=False,
            exclude=tuple(args.exclude),
            extensions=extensions,
        )
        return _run_stdin_mode(stdin_config, stdout_color, stderr_color)
    try:
        files = discover_python_files(args.paths, extensions=extensions, exclude=tuple(args.exclude))
    except FileNotFoundError as exc:
        tag = _style("[error]", _ANSI_RED, stderr_color)
        print(f"{tag} {exc}", file=sys.stderr)
        return 2
    if args.list_files:
        for p in files:
            print(p)
        return 0
    if not files:
        if not args.quiet and not args.json:
            print("No Python files found.")
        return 0
    write_inplace = args.write and not args.check and not args.diff
    config = FormatterConfig(
        indent_width=args.indent_width,
        max_line_length=args.max_line_length,
        write_inplace=write_inplace,
        check_only=args.check,
        show_diff=args.diff,
        warn_line_length=args.warn_line_length,
        color_mode=args.color,
        use_color=stdout_color,
        quiet=args.quiet or args.json,
        verify=not args.no_verify,
        backup=args.backup,
        atomic=args.atomic,
        exclude=tuple(args.exclude),
        extensions=extensions,
        fail_fast=args.fail_fast,
        collect_timing=args.collect_timing,
    )
    if config.check_only and not config.quiet:
        print("Checking formatting...")
    work_items = [(str(path), config) for path in files]
    use_parallel = len(work_items) > 1 and args.jobs != 1
    results: list[FileResult] = []
    if use_parallel:
        max_workers = min(args.jobs if args.jobs > 0 else (os.cpu_count() or 1), len(work_items))
        with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(_process_file_worker, item) for item in work_items]
            for fut in concurrent.futures.as_completed(futures):
                res = fut.result()
                results.append(res)
                if config.fail_fast and res.error is not None:
                    for pending in futures:
                        pending.cancel()
                    break
    else:
        for item in work_items:
            res = _process_file_worker(item)
            results.append(res)
            if config.fail_fast and res.error is not None:
                break
    results.sort(key=lambda r: r.path)
    changed_paths: list[str] = []
    error_count = 0
    total_ms = 0.0
    for res in results:
        total_ms += res.elapsed_ms
        if res.error is not None:
            error_count += 1
            if not args.json:
                tag = _style("[error]", _ANSI_RED, stderr_color)
                print(f"{tag} {res.path}: {res.error}", file=sys.stderr)
            continue
        if not args.json and res.long_line_numbers:
            lines_str = ", ".join(str(n) for n in res.long_line_numbers)
            tag = _style("[warn]", _ANSI_YELLOW, stderr_color)
            print(f"{tag} {res.path}: lines exceeding {config.max_line_length} chars: {lines_str}", file=sys.stderr)
        if not args.json and res.diff_text:
            sys.stdout.write(res.diff_text)
        if res.changed:
            changed_paths.append(res.path)
        if args.json or config.quiet or config.show_diff:
            continue
        if config.check_only:
            if res.changed:
                tag = _style("[warn]", _ANSI_YELLOW, stdout_color)
                print(f"{tag} {res.path}")
        else:
            ms_str = f"{round(res.elapsed_ms)}ms"
            if res.changed:
                print(f"{res.path} {ms_str}")
            else:
                unchanged_line = _style(f"{res.path} {ms_str} (unchanged)", _ANSI_DIM, stdout_color)
                print(unchanged_line)
    if config.check_only and not config.quiet and not args.json:
        if changed_paths:
            tag = _style("[warn]", _ANSI_YELLOW, stdout_color)
            noun = "file" if len(changed_paths) == 1 else "files"
            print(f"{tag} Code style issues found in {len(changed_paths)} {noun}. Run ifmt with --write to fix.")
        elif error_count == 0:
            print("All matched files use ifmt code style.")
    if args.json:
        summary = {
            "version": __version__,
            "files": [
                {
                    "path": r.path,
                    "changed": r.changed,
                    "error": r.error,
                    "elapsed_ms": round(r.elapsed_ms, 3),
                    "long_lines": list(r.long_line_numbers),
                    "backup_path": r.backup_path,
                }
                for r in results
            ],
            "changed_count": len(changed_paths),
            "error_count": error_count,
            "total_ms": round(total_ms, 3),
        }
        print(json.dumps(summary, indent=2))
    elif args.collect_timing and not config.quiet:
        print(f"Total: {round(total_ms)}ms across {len(results)} file(s).")
    if error_count > 0:
        return 1
    if config.check_only and changed_paths:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
