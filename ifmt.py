#!/data/data/com.termux/files/usr/bin/env python

from __future__ import annotations

import argparse
import ast
import errno
import fnmatch
import gc
import io
import multiprocessing as mp
import os
import re
import shutil
import signal
import stat
import sys
import tempfile
import time
import token
import tokenize
import types
import warnings
from collections.abc import Iterator, Sequence
from difflib import unified_diff
from typing import NamedTuple

__version__ = "2.0.0"

SKIP_DIRS = frozenset({
    "__pycache__",
    ".git",
    ".hg",
    ".svn",
    ".tox",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".eggs",
    "build",
    "dist",
    "node_modules",
})
SUFFIXES: tuple[str, ...] = (".py", ".pyi")
PHYSICAL_LINE = re.compile(rb"[^\r\n]*(?:\r\n?|\n|\Z)")

FSTRING_STARTS = frozenset(getattr(token, name) for name in ("FSTRING_START", "TSTRING_START") if hasattr(token, name))
FSTRING_ENDS = frozenset(getattr(token, name) for name in ("FSTRING_END", "TSTRING_END") if hasattr(token, name))

OPEN = "([{"
CLOSE = ")]}"
_PAIRS = {")": "(", "]": "[", "}": "{"}
_TIGHT_BEFORE = frozenset(")]},;")

# Operators that make a following star or sign unary.
OPERATORS = frozenset({
    "+",
    "-",
    "*",
    "/",
    "//",
    "%",
    "**",
    "@",
    "<<",
    ">>",
    "&",
    "|",
    "^",
    "<",
    ">",
    "<=",
    ">=",
    "==",
    "!=",
    "~",
    "->",
    ":=",
})

# Hard keywords that may show up inside a bracket group.  ``None`` and friends
# are included only so that they are surrounded by spaces, which is always
# safe.
KEYWORDS = frozenset({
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
    "None",
    "True",
    "False",
})

_SKIP_RENDER = frozenset({token.COMMENT, token.NL, token.NEWLINE, token.INDENT, token.DEDENT})


class InvalidPython(ValueError):
    """The input is not valid Python."""


class VerificationError(RuntimeError):
    """The formatted result does not preserve the input."""


class Token(NamedTuple):
    type: int
    string: str
    start: int
    end: int
    row: int
    end_row: int


class Target(NamedTuple):
    path: str
    size: int


class Result(NamedTuple):
    index: int
    changed: bool = False
    saved: int = 0
    diff: str = ""
    error: str = ""
    long_lines: tuple[int, ...] = ()
    elapsed_ms: float = 0.0


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def display(path: str) -> str:
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in os.path.basename(path))


def default_workers() -> int:
    try:
        cpus = len(os.sched_getaffinity(0))
    except AttributeError:
        cpus = os.cpu_count() or 4
    return max(1, min(8, cpus))


def has_python_shebang(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            if f.read(2) != b"#!":
                return False
            return b"python" in f.readline(254).lower()
    except OSError:
        return False


def detect_encoding(data: bytes) -> str:
    lines = (m.group() for m in PHYSICAL_LINE.finditer(data))
    return tokenize.detect_encoding(lambda: next(lines, b""))[0]


def human(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} GB"


def _excluded(path: str, patterns: Sequence[str]) -> bool:
    if not patterns:
        return False
    name = os.path.basename(path)
    for pattern in patterns:
        if fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(name, pattern):
            return True
    return False


def discover(
    roots: Sequence[str], *, exclude: Sequence[str] = (), extensions: Sequence[str] = SUFFIXES
) -> list[Target]:
    exts = tuple(e if e.startswith(".") else f".{e}" for e in extensions)
    found: dict[str, int] = {}
    seen: set[str] = set()
    stack: list[str] = []
    for path in roots:
        if os.path.isdir(path):
            stack.append(path)
        elif os.path.isfile(path) and (path.lower().endswith(exts) or not os.path.splitext(path)[1]):
            if not _excluded(path, exclude):
                found[path] = os.path.getsize(path)
        else:
            raise ValueError(f"Not a Python source file or directory: {display(path)}")
    while stack:
        directory = stack.pop()
        if directory in seen:
            continue
        seen.add(directory)
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    name = entry.name
                    if entry.is_dir(follow_symlinks=False):
                        if name[0] != "." and name not in SKIP_DIRS and not _excluded(entry.path, exclude):
                            stack.append(entry.path)
                        continue
                    dot = name.rfind(".")
                    if dot > 0 and not name.lower().endswith(exts):
                        continue
                    if _excluded(entry.path, exclude):
                        continue
                    if entry.is_file(follow_symlinks=False) and (dot > 0 or has_python_shebang(entry.path)):
                        found[entry.path] = entry.stat(follow_symlinks=False).st_size
        except OSError as exc:
            print(f"skipped directory {display(directory)}: {exc.strerror}", file=sys.stderr)
    return [Target(path, found[path]) for path in sorted(found)]


# --------------------------------------------------------------------------
# tokenizing
# --------------------------------------------------------------------------


def _tokenize(source: str) -> tuple[list[Token], list[int]]:
    """Return tokens with absolute character offsets plus the line start table."""
    buffer = io.StringIO(source, newline="")
    lines = buffer.readlines()
    buffer.seek(0)
    starts: list[int] = []
    position = 0
    for line in lines:
        starts.append(position)
        position += len(line)
    # One sentinel entry keeps ``starts[row - 1]`` valid for ENDMARKER rows.
    starts.append(len(source))
    tokens: list[Token] = []
    append = tokens.append
    try:
        for info in tokenize.generate_tokens(buffer.readline):
            row, col = info.start
            end_row, end_col = info.end
            append(Token(info.type, info.string, starts[row - 1] + col, starts[end_row - 1] + end_col, row, end_row))
    except (tokenize.TokenError, IndentationError, SyntaxError) as exc:
        raise InvalidPython(f"Cannot tokenize input: {exc}") from exc
    # ``starts`` has one extra sentinel entry, so the last statement line is
    # still addressable.
    return tokens, starts


def _fstring_end(tokens: Sequence[Token], index: int) -> int:
    """Index of the FSTRING_END matching the FSTRING_START at ``index``."""
    depth = 0
    total = len(tokens)
    i = index
    while i < total:
        kind = tokens[i].type
        if kind in FSTRING_STARTS:
            depth += 1
        elif kind in FSTRING_ENDS:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return total - 1


def _fstring_indices(tokens: Sequence[Token], lo: int, hi: int) -> set[int]:
    indices: set[int] = set()
    i = lo
    while i <= hi:
        if tokens[i].type in FSTRING_STARTS:
            end = _fstring_end(tokens, i)
            indices.update(range(i, end + 1))
            i = end + 1
        else:
            i += 1
    return indices


def _unary_context(prev: Token | None) -> bool:
    """True when a star/sign after ``prev`` must be unary."""
    if prev is None:
        return True
    text = prev.string
    return text in OPEN or text in (",", "=", ":") or text in OPERATORS or text in KEYWORDS


def _annotation_defaults(tokens: Sequence[Token], lo: int, hi: int) -> set[int]:
    """Offsets of ``=`` tokens that assign a default to an annotated parameter.

    ``def f(x: int = 1)`` keeps spaces around ``=`` while ``f(x=1)`` does not.
    The scan walks back to the previous comma or opening bracket at the same
    nesting level looking for a parameter annotation colon.
    """
    result: set[int] = set()
    fstrings = _fstring_indices(tokens, lo, hi)
    for i in range(lo, hi + 1):
        tok = tokens[i]
        if tok.type != token.OP or tok.string != "=" or i in fstrings:
            continue
        depth = 0
        j = i - 1
        while j >= lo:
            if j in fstrings:
                j -= 1
                continue
            text = tokens[j].string
            if text in CLOSE:
                depth += 1
            elif text in OPEN:
                if depth == 0:
                    break
                depth -= 1
            elif depth == 0:
                if text == ",":
                    break
                if text == ":":
                    result.add(tok.start)
                    break
            j -= 1
    return result


# --------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------


def _separator(prev: Token | None, tok: Token, prev_unary: bool, annotations: set[int]) -> str:
    """Whitespace to place between ``prev`` and ``tok``.

    Extra spaces between tokens are always valid Python, so the default is a
    single space; the rules below only remove spaces where they would look
    wrong (after ``(``, around ``.``, in keyword arguments, ...).
    """
    text = tok.string
    if prev is None:
        return ""
    before = prev.string
    if before in OPEN:
        return ""
    if before == ",":
        return " "
    if before == ".":
        return ""
    if text == ".":
        # ``1 .real`` must keep its space, ``a.b`` must not have one.
        return " " if prev.type == token.NUMBER else ""
    if text == ":":
        return ""
    if text == "=":
        return " " if tok.start in annotations else ""
    if before == "=":
        return " " if prev.start in annotations else ""
    if text in ("*", "**"):
        return "" if _unary_context(prev) else " "
    if before in ("*", "**") and prev_unary:
        return ""
    if before == "~":
        return ""
    if text in ("(", "["):
        if before in CLOSE:
            return ""
        if prev.type == token.NAME:
            return " " if before in KEYWORDS else ""
        if prev.type in (token.NUMBER, token.STRING) or prev.type in FSTRING_ENDS:
            return ""
        return " "
    if text in KEYWORDS or before in KEYWORDS:
        return " "
    return " "


def _call_like(before: Token | None) -> bool:
    """True when the token before a ``(`` region makes it a call, not a tuple."""
    if before is None:
        return False
    if before.string in CLOSE:
        return True
    if before.type == token.NAME:
        return before.string not in KEYWORDS
    return before.type in (token.NUMBER, token.STRING) or before.type in FSTRING_ENDS


def _type_params(tokens: Sequence[Token], open_index: int) -> bool:
    """True when the bracket at ``open_index`` opens a PEP 695 type parameter list."""
    if open_index < 2 or tokens[open_index - 1].type != token.NAME:
        return False
    keyword = tokens[open_index - 2]
    if keyword.string in ("def", "class"):
        return True
    return keyword.string == "async" and open_index >= 3 and tokens[open_index - 3].string == "def"


def _keep_trailing_comma(frame: list, tokens: Sequence[Token]) -> bool:
    """Whether a trailing comma right before ``frame``'s bracket must stay.

    A trailing comma only changes meaning when it is the sole reason the
    value is a tuple: ``(1,)`` and ``x[1,]``.  Calls, lists, sets and dicts can
    always lose it, and so can tuples with more than one element.
    """
    open_char, open_index, commas = frame
    before_open = tokens[open_index - 1] if open_index > 0 else None
    call_like = _call_like(before_open)
    if open_char == "{":
        return False
    if open_char == "[":
        if _type_params(tokens, open_index):
            return False
        # Subscripts keep a one-element tuple key; list literals do not need it.
        return call_like and commas == 1
    if before_open is not None and before_open.string in ("import", "with"):
        # ``from x import (a,)`` and ``with (open(f) as g,)`` are grouping
        # parentheses, not tuples.
        return False
    return commas == 1 and not call_like


def _render(tokens: Sequence[Token], lo: int, hi: int, source: str) -> str:
    """Re-emit tokens ``lo..hi`` on one line, preserving every token's text."""
    parts: list[str] = []
    # Each frame is [open_char, open_index, comma_count].
    stack: list[list] = []
    lambdas: list[int] = []
    annotations = _annotation_defaults(tokens, lo, hi)
    comma_depth: dict[int, int] = {}
    prev: Token | None = None
    prev_unary = False
    pending: str | None = None
    last_emitted: int | None = None
    i = lo
    while i <= hi:
        tok = tokens[i]
        kind = tok.type
        if kind in FSTRING_STARTS:
            end = _fstring_end(tokens, i)
            if i == lo:
                separator = ""
            elif pending is not None:
                separator = pending
            else:
                separator = _separator(prev, tok, prev_unary, annotations)
            # F-strings are copied verbatim: their braces are not ours to space.
            parts.append(separator)
            parts.append(source[tok.start : tokens[end].end])
            prev = tokens[end]
            prev_unary = False
            pending = None
            last_emitted = end
            i = end + 1
            continue
        if kind in _SKIP_RENDER:
            i += 1
            continue
        text = tok.string
        closing = text in CLOSE and stack and stack[-1][0] == _PAIRS[text]
        if closing:
            frame = stack[-1]
            if (
                last_emitted is not None
                and tokens[last_emitted].string == ","
                and comma_depth.get(last_emitted) == len(stack)
                and not _keep_trailing_comma(frame, tokens)
            ):
                # Drop the comma and the (always empty) separator before it.
                del parts[-2:]
        if i == lo:
            separator = ""
        elif pending is not None:
            separator = pending
        else:
            separator = _separator(prev, tok, prev_unary, annotations)
        if text in _TIGHT_BEFORE:
            separator = ""
        parts.append(separator)
        parts.append(text)

        if text in OPEN:
            stack.append([text, i, 0])
        elif closing:
            stack.pop()
        elif text == "," and stack:
            stack[-1][2] += 1
            comma_depth[i] = len(stack)

        if text == "lambda":
            lambdas.append(len(stack))
            pending = None
        elif text == ",":
            pending = " "
        elif text in OPEN:
            pending = ""
        elif text == ".":
            pending = ""
        elif text == "=":
            pending = " " if tok.start in annotations else ""
        elif text == "~":
            pending = ""
        elif text in ("*", "**", "+", "-"):
            pending = "" if _unary_context(prev) else " "
        elif text == ":":
            if lambdas and lambdas[-1] == len(stack):
                lambdas.pop()
                pending = " "
            elif stack and stack[-1][0] == "[" and not _type_params(tokens, stack[-1][1]):
                pending = ""
            else:
                pending = " "
        else:
            pending = None

        if text in ("*", "**"):
            prev_unary = _unary_context(prev)
        elif text == "~":
            prev_unary = True
        else:
            prev_unary = False
        prev = tok
        last_emitted = i
        i += 1
    return "".join(parts)


# --------------------------------------------------------------------------
# edit planning
# --------------------------------------------------------------------------


def _statement_first(tokens: Sequence[Token], index: int) -> Token:
    """First token of the logical line that owns the token at ``index``."""
    j = index - 1
    while j >= 0 and tokens[j].type not in (token.NEWLINE, token.NL, token.INDENT, token.DEDENT, token.ENDMARKER):
        j -= 1
    return tokens[j + 1]


def _emit_region(
    source: str,
    tokens: Sequence[Token],
    starts: Sequence[int],
    open_index: int,
    close_index: int,
    newline: str,
    edits: list[tuple[int, int, str, int]],
    inserts: dict[int, str],
) -> None:
    comments = [tok.string for tok in tokens[open_index + 1 : close_index] if tok.type == token.COMMENT]
    if comments:
        first = _statement_first(tokens, open_index)
        line_start = starts[first.row - 1]
        indent = source[line_start : first.start]
        inserts[line_start] = inserts.get(line_start, "") + "".join(
            indent + comment.rstrip() + newline for comment in comments
        )
    rendered = _render(tokens, open_index, close_index, source)
    edits.append((tokens[open_index].start, tokens[close_index].end, rendered, 0))


def _plan(source: str, tokens: Sequence[Token], starts: Sequence[int]) -> list[tuple[int, int, str, int]]:
    """Collect the replacements (and comment insertions) for one source."""
    edits: list[tuple[int, int, str, int]] = []
    inserts: dict[int, str] = {}
    stack: list[tuple[str, int]] = []
    newline = "\r\n" if "\r\n" in source else "\n"
    prev: Token | None = None
    i = 0
    total = len(tokens)
    while i < total:
        tok = tokens[i]
        kind = tok.type
        if kind in FSTRING_STARTS:
            end = _fstring_end(tokens, i)
            if not stack:
                if prev is not None and tokens[end].row > prev.end_row:
                    edits.append((prev.end, tok.start, " ", 0))
                prev = tokens[end]
            i = end + 1
            continue
        text = tok.string
        if kind == token.OP:
            if text in OPEN:
                if not stack:
                    open_index = i
                stack.append((text, i))
                i += 1
                continue
            if text in CLOSE and stack and stack[-1][0] == _PAIRS[text]:
                _, open_index = stack.pop()
                if not stack:
                    if tok.row > tokens[open_index].row:
                        _emit_region(source, tokens, starts, open_index, i, newline, edits, inserts)
                    prev = tok
                i += 1
                continue
        if not stack:
            if kind in (token.NEWLINE, token.NL, token.INDENT, token.DEDENT, token.ENDMARKER):
                prev = None
            elif kind == token.COMMENT:
                # A comment ends its logical line; the following NL resets.
                pass
            else:
                if prev is not None and tok.row > prev.end_row:
                    # Backslash continuation: join the physical lines.
                    edits.append((prev.end, tok.start, " ", 0))
                prev = tok
        i += 1
    for offset, text in inserts.items():
        edits.append((offset, offset, text, 1))
    return edits


def _apply(source: str, edits: Sequence[tuple[int, int, str, int]]) -> str:
    ordered = sorted(edits, key=lambda edit: (edit[0], 0 if edit[3] else 1))
    parts: list[str] = []
    position = 0
    for start, end, text, is_insert in ordered:
        if start < position:
            if not is_insert:
                raise VerificationError("internal error: overlapping edits")
            start = position
        parts.append(source[position:start])
        parts.append(text)
        if end > position:
            position = end
    parts.append(source[position:])
    return "".join(parts)


# --------------------------------------------------------------------------
# verification
# --------------------------------------------------------------------------


def same_ast(a: object, b: object) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, ast.AST):
        return all(same_ast(getattr(a, field, None), getattr(b, field, None)) for field in a._fields)
    if isinstance(a, list):
        return len(a) == len(b) and all(map(same_ast, a, b))
    return a == b


def _code_equal(a: object, b: object) -> bool:
    """Structural code object comparison, ignoring line numbers.

    Two modules with the same bytecode behave identically, which is exactly
    the invariant a formatter must preserve.  ``co_code`` excludes line
    tables, so moving code between lines does not affect the comparison.
    """
    if type(a) is not type(b):
        return False
    if isinstance(a, types.CodeType):
        return (
            a.co_code == b.co_code
            and a.co_names == b.co_names
            and a.co_varnames == b.co_varnames
            and a.co_freevars == b.co_freevars
            and a.co_cellvars == b.co_cellvars
            and a.co_argcount == b.co_argcount
            and a.co_posonlyargcount == b.co_posonlyargcount
            and a.co_kwonlyargcount == b.co_kwonlyargcount
            and a.co_flags == b.co_flags
            and len(a.co_consts) == len(b.co_consts)
            and all(map(_code_equal, a.co_consts, b.co_consts))
        )
    if isinstance(a, tuple):
        return len(a) == len(b) and all(map(_code_equal, a, b))
    return a == b


def _compile(source: str, name: str, stage: str) -> types.CodeType:
    try:
        return compile(source, name, "exec", dont_inherit=True)
    except SyntaxError as exc:
        where = f" at line {exc.lineno}" if exc.lineno else ""
        raise InvalidPython(f"Invalid {stage}{where}: {exc.msg}") from exc
    except (ValueError, LookupError, OverflowError, RecursionError, MemoryError) as exc:
        raise InvalidPython(f"Cannot validate {stage}: {type(exc).__name__}: {exc}") from exc


def _verify(source: str, original: types.CodeType, formatted: str, name: str) -> None:
    try:
        new_code = compile(formatted, name, "exec", dont_inherit=True)
    except SyntaxError as exc:
        where = f" at line {exc.lineno}" if exc.lineno else ""
        raise VerificationError(f"Formatted code is invalid{where}: {exc.msg}") from exc
    except (ValueError, LookupError, OverflowError, RecursionError, MemoryError) as exc:
        raise VerificationError(f"Cannot validate formatted code: {type(exc).__name__}: {exc}") from exc
    if _code_equal(original, new_code):
        return
    # Identical ASTs can compile differently when code moves between lines:
    # the compiler pads multi-line definitions with NOPs and jump offsets
    # shift.  Fall back to an AST comparison before rejecting the rewrite.
    new_tree = ast.parse(formatted, filename=name)
    if not same_ast(ast.parse(source, filename=name), new_tree):
        raise VerificationError("Formatted code does not match the original AST")


# --------------------------------------------------------------------------
# public formatting API
# --------------------------------------------------------------------------


def format_source(source: str, *, verify: bool = True, name: str = "<source>") -> str:
    """Flatten ``source`` and return the result.

    When ``verify`` is true the input must compile, and the result must compile
    to the same bytecode (or, when the compiler pads line changes, to the same
    AST).  Otherwise ``VerificationError`` is raised and nothing is written.
    """
    original = _compile(source, name, "input") if verify else None
    tokens, starts = _tokenize(source)
    edits = _plan(source, tokens, starts)
    if not edits:
        return source
    formatted = _apply(source, edits)
    if formatted == source:
        return source
    if verify:
        _verify(source, original, formatted, name)
    return formatted


def format_bytes(raw: bytes, *, verify: bool = True, name: str = "<file>") -> bytes:
    """Byte level entry point: honours the PEP 263 encoding and any BOM."""
    if not raw:
        return raw
    encoding = detect_encoding(raw)
    source = raw.decode(encoding)
    formatted = format_source(source, verify=verify, name=name)
    if formatted == source:
        return raw
    data = formatted.encode(encoding)
    if data.decode(encoding) != formatted:
        raise VerificationError("Rewrite would change the encoding declaration")
    return data


# --------------------------------------------------------------------------
# file processing
# --------------------------------------------------------------------------


def signature(stat_result: os.stat_result) -> tuple[int, ...]:
    return (
        stat_result.st_dev,
        stat_result.st_ino,
        stat_result.st_size,
        stat_result.st_mtime_ns,
        stat_result.st_ctime_ns,
    )


def replace_file(path: str, data: bytes, before: os.stat_result) -> None:
    if before.st_nlink > 1:
        raise OSError("Refusing to break hard links; edit this file separately")
    if not os.access(path, os.W_OK):
        raise PermissionError("File is not writable")
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".ifmt-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        try:
            os.chmod(tmp, stat.S_IMODE(before.st_mode))
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.ENOTSUP):
                raise
        if signature(os.lstat(path)) != signature(before):
            raise OSError("File changed during processing; refusing to overwrite it")
        os.replace(tmp, path)
        tmp = ""
    finally:
        if tmp:
            os.unlink(tmp)


def paint(text: str, code: str, enabled: bool) -> str:
    return f"\x1b[{code}m{text}\x1b[0m" if enabled and code else text


TARGETS: list[Target] = []
OPTIONS = argparse.Namespace()
COLOR_OUT = COLOR_ERR = False


def _long_lines(data: bytes, limit: int) -> tuple[int, ...]:
    text = data.decode("utf-8", "replace")
    return tuple(number for number, line in enumerate(text.splitlines(), 1) if len(line) > limit)


def _diff_text(old: bytes, new: bytes, name: str) -> str:
    old_lines = io.StringIO(old.decode(detect_encoding(old), "replace"), newline="").readlines()
    new_lines = io.StringIO(new.decode(detect_encoding(new), "replace"), newline="").readlines()
    out: list[str] = []
    for index, line in enumerate(unified_diff(old_lines, new_lines, fromfile=name, tofile=name)):
        body = line.rstrip("\r\n")
        code = "1" if index < 2 else {"@": "1;36", "+": "32", "-": "31"}.get(body[:1], "")
        out.append(paint(body, code, COLOR_OUT) + "\n")
        if body == line:
            out.append("\\ No newline at end of file\n")
    return "".join(out)


def process(index: int) -> Result:
    target = TARGETS[index]
    path = target.path
    started = time.perf_counter()
    try:
        with open(path, "rb") as handle:
            before = os.fstat(handle.fileno())
            raw = handle.read()
        if not raw:
            return Result(index, elapsed_ms=(time.perf_counter() - started) * 1000.0)
        name = display(path)
        formatted = format_bytes(raw, verify=not OPTIONS.no_verify, name=name)
        elapsed = (time.perf_counter() - started) * 1000.0
        long_lines = _long_lines(formatted, OPTIONS.max_line_length) if OPTIONS.warn_line_length else ()
        if formatted == raw:
            return Result(index, elapsed_ms=elapsed, long_lines=long_lines)
        diff = _diff_text(raw, formatted, name) if OPTIONS.diff else ""
        if not OPTIONS.check and not OPTIONS.diff:
            replace_file(path, formatted, before)
        return Result(
            index, changed=True, saved=len(raw) - len(formatted), diff=diff, long_lines=long_lines, elapsed_ms=elapsed
        )
    except InvalidPython as exc:
        return Result(index, error=str(exc), elapsed_ms=(time.perf_counter() - started) * 1000.0)
    except Exception as exc:  # noqa: BLE001 - reported per file
        message = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        return Result(
            index, error=f"{type(exc).__name__}: {message}", elapsed_ms=(time.perf_counter() - started) * 1000.0
        )


def say(text: str, code: str = "") -> None:
    sys.stderr.write(paint(text, code, COLOR_ERR) + "\n")
    sys.stderr.flush()


def row(done: int, total: int, result: Result, width: int) -> None:
    digits = len(str(total))
    counter = f"[{done:>{digits}}/{total}]"
    name = display(TARGETS[result.index].path)
    if result.error:
        status, code = "error", "31"
    elif result.changed:
        status, code = ("would flatten", "33") if (OPTIONS.check or OPTIONS.diff) else ("flattened", "32")
    else:
        status, code = "unchanged", "2"
    room = max(8, width - len(counter) - 26)
    if len(name) > room:
        name = "…" + name[-(room - 1) :]
    elapsed = f"{result.elapsed_ms:.1f}ms"
    say(
        paint(counter, "2", COLOR_ERR)
        + " "
        + f"{name:<{room}}"
        + " "
        + paint(f"{elapsed:>8}", "2", COLOR_ERR)
        + " "
        + paint(status, code, COLOR_ERR)
    )


def results(workers: int) -> Iterator[Result]:
    total = len(TARGETS)
    count = min(total, workers)
    if total < 4 or count < 2 or "fork" not in mp.get_all_start_methods():
        yield from map(process, range(total))
        return
    order = sorted(range(total), key=lambda i: TARGETS[i].size, reverse=True)
    chunk = max(1, min(16, total // (count * 8)))
    sys.stdout.flush()
    sys.stderr.flush()
    gc.freeze()
    with mp.get_context("fork").Pool(count, signal.signal, (signal.SIGINT, signal.SIG_IGN)) as pool:
        yield from pool.imap_unordered(process, order, chunksize=chunk)
        pool.close()
        pool.join()


def _terminal_width() -> int:
    try:
        return shutil.get_terminal_size().columns
    except OSError:
        return 80


def run(roots: Sequence[str]) -> int:
    started = time.perf_counter()
    TARGETS[:] = discover(roots, exclude=tuple(OPTIONS.exclude), extensions=OPTIONS.extensions)
    total = len(TARGETS)
    if not total:
        say("No Python files found.", "33")
        return 0
    size = sum(target.size for target in TARGETS)
    workers = min(OPTIONS.workers, total)
    if not OPTIONS.quiet:
        say(f"ifmt {__version__}: {total:,} file(s), {human(size)}, {workers} worker(s)", "1")
    changed = errors = saved = 0
    failures: list[Result] = []
    width = _terminal_width()
    for done, result in enumerate(results(OPTIONS.workers), 1):
        if not OPTIONS.quiet:
            row(done, total, result, width)
        if result.error:
            errors += 1
            failures.append(result)
            continue
        if result.changed:
            changed += 1
            saved += result.saved
        if result.diff:
            sys.stdout.write(result.diff)
            sys.stdout.flush()
        if result.long_lines and not OPTIONS.quiet:
            numbers = ", ".join(str(number) for number in result.long_lines)
            say(
                f"  {paint('[warn]', '33', COLOR_ERR)} "
                f"{display(TARGETS[result.index].path)}: lines exceeding "
                f"{OPTIONS.max_line_length} chars: {numbers}",
                "33",
            )
    if failures:
        say(f"\n{len(failures)} file(s) not written:", "1;31")
        for result in sorted(failures, key=lambda item: TARGETS[item.index].path):
            say(f"  {os.path.relpath(TARGETS[result.index].path)!r}: {result.error}", "31")
    elapsed = time.perf_counter() - started
    if not OPTIONS.quiet:
        verb = "Would flatten" if (OPTIONS.check or OPTIONS.diff) else "Flattened"
        summary = f"{verb} {changed:,}/{total:,} file(s) in {elapsed:.2f}s"
        if elapsed > 0:
            summary += f" ({total / elapsed:.1f} file(s)/s)"
        if saved:
            summary += f", {human(saved)} saved" if not (OPTIONS.check or OPTIONS.diff) else f", {human(saved)} to save"
        if errors:
            summary += f", {errors} error(s)"
        say(summary + ".", "1")
    if errors:
        return 1
    if OPTIONS.check and changed:
        return 1
    return 0


# --------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ifmt",
        description=(
            "Flatten multi-line Python constructs (calls, collections, "
            "subscripts, parameter lists, compound headers) onto single lines "
            "while preserving the original token text."
        ),
    )
    parser.add_argument("paths", nargs="*", metavar="PATH", help="Python files or directories; default: .")
    parser.add_argument(
        "-c", "--check", action="store_true", help="Report files that would change without writing anything."
    )
    parser.add_argument("-d", "--diff", action="store_true", help="Print a unified diff instead of writing files.")
    parser.add_argument(
        "-q", "--quiet", action="store_true", help="Suppress progress and summary output; only report errors."
    )
    workers = default_workers()
    parser.add_argument(
        "-j", "--workers", type=positive_int, default=workers, help=f"Worker processes (default: {workers})."
    )
    parser.add_argument(
        "--color",
        nargs="?",
        choices=("auto", "always", "never"),
        const="always",
        default="always",
        help="Colorize output: auto, always or never (default: auto).",
    )
    parser.add_argument(
        "--no-color",
        dest="color",
        action="store_const",
        const="never",
        help="Disable colored output (same as --color=never).",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Skip files or directories matching this glob (repeatable).",
    )
    parser.add_argument(
        "--extensions",
        default=",".join(SUFFIXES),
        metavar="EXTS",
        help="Comma separated file extensions to consider (default: .py,.pyi).",
    )
    parser.add_argument(
        "--max-line-length",
        type=positive_int,
        default=120,
        metavar="N",
        help="Line length threshold used by --warn-line-length (default: 120).",
    )
    parser.add_argument(
        "--warn-line-length", action="store_true", help="Warn about lines longer than --max-line-length."
    )
    parser.add_argument(
        "--stdin", action="store_true", help="Read source from stdin and write the formatted result to stdout."
    )
    parser.add_argument(
        "--no-verify", action="store_true", help="Skip the AST verification of each rewrite (faster, less safe)."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _color_enabled(mode: str, stream: object, plain: bool) -> bool:
    if mode == "never" or plain:
        return False
    if mode == "always":
        return True
    isatty = getattr(stream, "isatty", None)
    return bool(callable(isatty) and isatty())


def _run_stdin() -> int:
    raw = sys.stdin.buffer.read()
    try:
        formatted = format_bytes(raw, verify=not OPTIONS.no_verify, name="<stdin>")
    except (InvalidPython, VerificationError) as exc:
        say(f"[error] stdin: {exc}", "1;31")
        return 1
    sys.stdout.buffer.write(formatted)
    sys.stdout.buffer.flush()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    global OPTIONS, COLOR_OUT, COLOR_ERR
    OPTIONS = build_parser().parse_args(argv)
    plain = "NO_COLOR" in os.environ
    COLOR_OUT = _color_enabled(OPTIONS.color, sys.stdout, plain)
    COLOR_ERR = _color_enabled(OPTIONS.color, sys.stderr, plain)
    warnings.simplefilter("ignore", SyntaxWarning)
    OPTIONS.extensions = tuple(ext.strip() for ext in OPTIONS.extensions.split(",") if ext.strip()) or SUFFIXES
    if OPTIONS.stdin:
        if OPTIONS.paths:
            say("[error] --stdin cannot be combined with positional paths", "1;31")
            return 2
        return _run_stdin()
    try:
        roots = sorted({os.path.realpath(path, strict=True) for path in OPTIONS.paths or ["."]})
        return run(roots)
    except KeyboardInterrupt:
        say("Interrupted.", "1;33")
        return 130
    except (OSError, ValueError) as exc:
        say(str(exc), "1;31")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
