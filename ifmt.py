#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
import argparse
import ast
from bisect import bisect_left, bisect_right
from difflib import get_close_matches, unified_diff
import errno
import fnmatch
import functools
import gc
import hashlib
import io
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
import token
import tokenize
import types
from typing import TYPE_CHECKING, NamedTuple
import warnings


if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence


__version__ = "2.3.0"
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
CACHE_NAME = ".ifmt-cache.json"
PHYSICAL_LINE = re.compile(rb"[^\r\n]*(?:\r\n?|\n|\Z)")
FMT_TOGGLE = re.compile(r"#\s*fmt:\s*(off|on)\b")
HUNK = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
ERROR_TOKEN = re.compile(r"\w+|\S")
FSTRING_STARTS = frozenset(getattr(token, name) for name in ("FSTRING_START", "TSTRING_START") if hasattr(token, name))
FSTRING_ENDS = frozenset(getattr(token, name) for name in ("FSTRING_END", "TSTRING_END") if hasattr(token, name))
OPEN = "([{"
CLOSE = ")]}"
_PAIRS = {")": "(", "]": "[", "}": "{"}
_TIGHT_BEFORE = frozenset(")]},;")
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
_LAYOUT = _SKIP_RENDER | {token.ENDMARKER}


class InvalidPython(ValueError):
    pass


class VerificationError(RuntimeError):
    pass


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


class Changes(NamedTuple):
    lines: frozenset[int]
    gaps: frozenset[int]

    def touches(self, first: int, last: int) -> bool:
        return any(first <= n <= last for n in self.lines) or any(first <= n < last for n in self.gaps)


class Entity(NamedTuple):
    is_def: bool
    name: str
    row: int
    end_row: int
    indent: str


class Result(NamedTuple):
    index: int
    changed: bool = False
    saved: int = 0
    diff: str = ""
    error: str = ""
    long_lines: tuple[int, ...] = ()
    data: bytes = b""
    before: os.stat_result | None = None
    reasons: tuple[tuple[int, str], ...] = ()
    entry: dict | None = None
    cached: bool = False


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
    return any(fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(name, pattern) for pattern in patterns)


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
            msg = f"Not a Python source file or directory: {display(path)}"
            raise ValueError(msg)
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


def _error_report(
    source: str, message: str, line: int | None, column: int | None, end_column: int | None = None
) -> str:
    lines = io.StringIO(source, newline="").readlines()
    if not line or line > len(lines):
        where = f" at line {line}" if line else ""
        return f"{where}: {message}"
    text = lines[line - 1].rstrip("\r\n")
    index = min(max((column or 1) - 1, 0), len(text))
    match = ERROR_TOKEN.search(text, index)
    if match is None:
        found, width = "<end of line>", 1
    else:
        index = match.start()
        found = match.group()
        if end_column and end_column - 1 > index:
            found = text[index : end_column - 1]
        width = len(found)
        found = repr(found)
    pad = re.sub(r"[^\t]", " ", text[:index])
    return f" at line {line}, column {index + 1}: {message}\n    {text}\n    {pad}{'^' * width}\n    token: {found}"


def _syntax_report(source: str, exc: SyntaxError) -> str:
    end_column = exc.end_offset if exc.end_lineno == exc.lineno else None
    return _error_report(source, exc.msg, exc.lineno, exc.offset, end_column)


def _tokenize(source: str) -> tuple[list[Token], list[int]]:
    buffer = io.StringIO(source, newline="")
    lines = buffer.readlines()
    buffer.seek(0)
    starts: list[int] = []
    position = 0
    for line in lines:
        starts.append(position)
        position += len(line)
    starts.append(len(source))
    tokens: list[Token] = []
    append = tokens.append
    try:
        for info in tokenize.generate_tokens(buffer.readline):
            row, col = info.start
            end_row, end_col = info.end
            append(Token(info.type, info.string, starts[row - 1] + col, starts[end_row - 1] + end_col, row, end_row))
    except SyntaxError as exc:
        msg = f"Cannot tokenize input{_syntax_report(source, exc)}"
        raise InvalidPython(msg) from exc
    except tokenize.TokenError as exc:
        message, (line, column) = exc.args
        msg = f"Cannot tokenize input{_error_report(source, message, line, column)}"
        raise InvalidPython(msg) from exc
    return tokens, starts


def _fstring_end(tokens: Sequence[Token], index: int) -> int:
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
    if prev is None:
        return True
    text = prev.string
    return text in OPEN or text in (",", "=", ":") or text in OPERATORS or text in KEYWORDS


def _annotation_defaults(tokens: Sequence[Token], lo: int, hi: int) -> set[int]:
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


def _separator(prev: Token | None, tok: Token, prev_unary: bool, annotations: set[int]) -> str:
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
    if before is None:
        return False
    if before.string in CLOSE:
        return True
    if before.type == token.NAME:
        return before.string not in KEYWORDS
    return before.type in (token.NUMBER, token.STRING) or before.type in FSTRING_ENDS


def _type_params(tokens: Sequence[Token], open_index: int) -> bool:
    if open_index < 2 or tokens[open_index - 1].type != token.NAME:
        return False
    keyword = tokens[open_index - 2]
    if keyword.string in ("def", "class"):
        return True
    return keyword.string == "async" and open_index >= 3 and tokens[open_index - 3].string == "def"


def _keep_trailing_comma(frame: list, tokens: Sequence[Token]) -> bool:
    open_char, open_index, commas = frame
    before_open = tokens[open_index - 1] if open_index > 0 else None
    call_like = _call_like(before_open)
    if open_char == "{":
        return False
    if open_char == "[":
        if _type_params(tokens, open_index):
            return False
        return call_like and commas == 1
    if before_open is not None and before_open.string in ("import", "with"):
        return False
    return commas == 1 and not call_like


def _render(tokens: Sequence[Token], lo: int, hi: int, source: str) -> str:
    parts: list[str] = []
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


def _statement_first(tokens: Sequence[Token], index: int) -> Token:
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
                pass
            else:
                if prev is not None and tok.row > prev.end_row:
                    edits.append((prev.end, tok.start, " ", 0))
                prev = tok
        i += 1
    for offset, text in inserts.items():
        edits.append((offset, offset, text, 1))
    return edits


def _statements(tokens: Sequence[Token]) -> Iterator[tuple[int, int]]:
    first: Token | None = None
    for tok in tokens:
        if tok.type == token.NEWLINE and first is not None:
            yield first.row, tok.row
            first = None
        elif first is None and tok.type not in _LAYOUT:
            first = tok


def _entities(source: str, tree: ast.AST, tokens: Sequence[Token], starts: Sequence[int]) -> list[Entity]:
    first_on_row: dict[int, Token] = {}
    for tok in tokens:
        if tok.type not in _LAYOUT:
            first_on_row.setdefault(tok.row, tok)
    ends = [tok.row for tok in tokens if tok.type == token.NEWLINE]
    found: list[Entity] = []
    stack: list[tuple[ast.AST, bool]] = [(tree, False)]
    while stack:
        parent, in_function = stack.pop()
        for node in ast.iter_child_nodes(parent):
            is_def = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            stack.append((node, in_function or is_def))
            is_constant = not in_function and isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign))
            if not (is_def or is_constant):
                continue
            first = first_on_row.get(node.lineno)
            if first is None:
                continue
            indent = source[starts[node.lineno - 1] : first.start]
            if len(indent.encode()) != node.col_offset:
                continue
            row = node.lineno
            if is_def:
                name = node.name
                row = min([row, *(decorator.lineno for decorator in node.decorator_list)])
            else:
                name = ast.unparse(node.targets[0] if isinstance(node, ast.Assign) else node.target)
            position = bisect_left(ends, node.lineno)
            if position < len(ends):
                found.append(Entity(is_def, name, row, ends[position], indent))
    return found


def _select(
    edits: Sequence[tuple[int, int, str, int]],
    starts: Sequence[int],
    tokens: Sequence[Token],
    entities: Sequence[Entity],
    changes: Changes,
) -> tuple[list[tuple[int, int, str, int]], list[Entity]]:
    ranges = [(e.row, e.end_row) for e in entities if e.is_def]
    ranges.extend(_statements(tokens))
    ranges = [(first, last) for first, last in ranges if changes.touches(first, last)]

    def inside(row: int) -> bool:
        return any(first <= row <= last for first, last in ranges)

    kept = [edit for edit in edits if inside(bisect_right(starts, edit[0]))]
    return kept, [e for e in entities if changes.touches(e.row, e.end_row)]


def _markers(
    source: str,
    tokens: Sequence[Token],
    starts: Sequence[int],
    edits: list[tuple[int, int, str, int]],
    entities: Sequence[Entity],
    reasons: list[tuple[int, str]] | None,
) -> list[tuple[int, int, str, int]]:
    newline = "\r\n" if "\r\n" in source else "\n"
    toggles: list[tuple[int, bool]] = []
    for tok in tokens:
        if tok.type == token.COMMENT:
            match = FMT_TOGGLE.match(tok.string)
            if match:
                toggles.append((tok.start, match.group(1) == "off"))
    offsets = [offset for offset, _ in toggles]
    changed = sorted(start for start, end, text, insert in edits if not insert and source[start:end] != text)
    openers: dict[int, str] = {}
    closers: dict[int, str] = {}
    for entity in sorted(entities, key=lambda e: e.row):
        begin = starts[entity.row - 1]
        end = starts[entity.end_row]
        previous = bisect_left(offsets, begin)
        if previous and toggles[previous - 1][1]:
            continue
        if not entity.is_def:
            position = bisect_left(changed, begin)
            if position == len(changed) or changed[position] >= end:
                continue
        openers[begin] = f"{entity.indent}{newline}"
        lead = newline if end == len(source) and not source.endswith(("\n", "\r")) else ""
        closers[end] = f"{lead}{entity.indent}# fmt: on{newline}"
        if reasons is not None:
            kind = "function definition" if entity.is_def else "flattened constant"
            reasons.append((entity.row, f"added /on around {kind} '{entity.name}'"))
    if not openers:
        return edits
    comments = {start: text for start, _, text, insert in edits if insert}
    merged = [edit for edit in edits if not edit[3]]
    for offset in sorted({*openers, *closers, *comments}):
        text = closers.get(offset, "") + comments.get(offset, "") + openers.get(offset, "")
        merged.append((offset, offset, text, 1))
    return merged


def _dropped_commas(tokens: Sequence[Token], lo: int, hi: int) -> int:
    stack: list[list] = []
    previous = ""
    dropped = 0
    i = lo
    while i <= hi:
        tok = tokens[i]
        if tok.type in FSTRING_STARTS:
            i = _fstring_end(tokens, i) + 1
            previous = ""
            continue
        if tok.type not in _SKIP_RENDER:
            if tok.string in OPEN:
                stack.append([tok.string, i, 0])
            elif tok.string in CLOSE and stack:
                frame = stack.pop()
                if previous == "," and not _keep_trailing_comma(frame, tokens):
                    dropped += 1
            elif tok.string == "," and stack:
                stack[-1][2] += 1
            previous = tok.string
        i += 1
    return dropped


def _describe(tokens: Sequence[Token], index: int) -> str:
    opener = tokens[index].string
    before = tokens[index - 1] if index else None
    if opener == "{":
        return "dict/set display"
    if opener == "[":
        return "subscript" if _call_like(before) else "list display"
    if index >= 2 and tokens[index - 2].string == "def":
        return "parameter list"
    return "call arguments" if _call_like(before) else "parenthesized expression or tuple"


def _explain(
    source: str, tokens: Sequence[Token], starts: Sequence[int], edits: Sequence[tuple[int, int, str, int]]
) -> list[tuple[int, str]]:
    openers = {tok.start: i for i, tok in enumerate(tokens) if tok.type == token.OP and tok.string in OPEN}
    closers: dict[int, int] = {}
    stack: list[int] = []
    for i, tok in enumerate(tokens):
        if tok.type == token.OP and tok.string in OPEN:
            stack.append(i)
        elif tok.type == token.OP and tok.string in CLOSE and stack:
            closers[stack.pop()] = i
    reasons: list[tuple[int, str]] = []
    for start, end, text, insert in edits:
        row = bisect_right(starts, start)
        if insert:
            reasons.append((row, "moved comment(s) above the statement so joining would not swallow code"))
            continue
        if source[start:end] == text:
            continue
        index = openers.get(start)
        if index is None:
            reasons.append((row, "joined a continued line (backslash or wrapped header)"))
            continue
        close = closers[index]
        message = f"joined multi-line {_describe(tokens, index)} (lines {row}-{tokens[close].row})"
        dropped = _dropped_commas(tokens, index, close)
        if dropped:
            message += f", removed {dropped} redundant trailing comma(s)"
        reasons.append((row, message))
    return reasons


def _apply(source: str, edits: Sequence[tuple[int, int, str, int]]) -> str:
    ordered = sorted(edits, key=lambda edit: (edit[0], 0 if edit[3] else 1))
    parts: list[str] = []
    position = 0
    for start, end, text, is_insert in ordered:
        if start < position:
            if not is_insert:
                msg = "internal error: overlapping edits"
                raise VerificationError(msg)
            start = position
        parts.append(source[position:start])
        parts.append(text)
        position = max(position, end)
    parts.append(source[position:])
    return "".join(parts)


def same_ast(a: object, b: object) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, ast.AST):
        return all(same_ast(getattr(a, field, None), getattr(b, field, None)) for field in a._fields)
    if isinstance(a, list):
        return len(a) == len(b) and all(map(same_ast, a, b))
    return a == b


def _code_equal(a: object, b: object) -> bool:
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
        msg = f"Invalid {stage}{_syntax_report(source, exc)}"
        raise InvalidPython(msg) from exc
    except (ValueError, LookupError, OverflowError, RecursionError, MemoryError) as exc:
        msg = f"Cannot validate {stage}: {type(exc).__name__}: {exc}"
        raise InvalidPython(msg) from exc


def _verify(source: str, original: types.CodeType, formatted: str, name: str) -> None:
    try:
        new_code = compile(formatted, name, "exec", dont_inherit=True)
    except SyntaxError as exc:
        msg = f"Formatted code is invalid{_syntax_report(formatted, exc)}"
        raise VerificationError(msg) from exc
    except (ValueError, LookupError, OverflowError, RecursionError, MemoryError) as exc:
        msg = f"Cannot validate formatted code: {type(exc).__name__}: {exc}"
        raise VerificationError(msg) from exc
    if _code_equal(original, new_code):
        return
    new_tree = ast.parse(formatted, filename=name)
    if not same_ast(ast.parse(source, filename=name), new_tree):
        msg = "Formatted code does not match the original AST"
        raise VerificationError(msg)


def format_source(
    source: str,
    *,
    verify: bool = True,
    name: str = "<source>",
    changes: Changes | None = None,
    reasons: list[tuple[int, str]] | None = None,
    fmt_comments: bool = False,
) -> str:
    original = _compile(source, name, "input") if verify else None
    tokens, starts = _tokenize(source)
    edits = _plan(source, tokens, starts)
    try:
        tree = ast.parse(source, filename=name)
    except SyntaxError as exc:
        msg = f"Invalid input{_syntax_report(source, exc)}"
        raise InvalidPython(msg) from exc
    entities = _entities(source, tree, tokens, starts)
    if changes is not None:
        edits, entities = _select(edits, starts, tokens, entities, changes)
    if reasons is not None:
        reasons.extend(_explain(source, tokens, starts, edits))
    if fmt_comments:
        edits = _markers(source, tokens, starts, edits, entities, reasons)
    if not edits:
        return source
    formatted = _apply(source, edits)
    if formatted == source:
        return source
    if verify:
        _verify(source, original, formatted, name)
    return formatted


def format_bytes(
    raw: bytes,
    *,
    verify: bool = True,
    name: str = "<file>",
    changes: Changes | None = None,
    reasons: list[tuple[int, str]] | None = None,
    fmt_comments: bool = False,
) -> bytes:
    if not raw:
        return raw
    encoding = detect_encoding(raw)
    source = raw.decode(encoding)
    formatted = format_source(
        source, verify=verify, name=name, changes=changes, reasons=reasons, fmt_comments=fmt_comments
    )
    if formatted == source:
        return raw
    data = formatted.encode(encoding)
    if data.decode(encoding) != formatted:
        msg = "Rewrite would change the encoding declaration"
        raise VerificationError(msg)
    return data


def _git(directory: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", directory, "--literal-pathspecs", *args], capture_output=True, check=False)


@functools.lru_cache(maxsize=None)
def check_ref(directory: str, ref: str) -> None:
    spec = f"{ref}^{{commit}}"
    if ref.startswith("-") or _git(directory, "rev-parse", "--verify", "--quiet", spec).returncode:
        msg = f"--ratchet: {ref!r} is not a commit here (or this is not a git repository)"
        raise ValueError(msg)


def changed_since(path: str, ref: str) -> Changes | None:
    directory, name = os.path.split(path)
    check_ref(directory, ref)
    if _git(directory, "cat-file", "-e", f"{ref}:./{name}").returncode:
        return None
    done = _git(directory, "diff", "--no-ext-diff", "--no-textconv", "--no-color", "-U0", ref, "--", name)
    if done.returncode:
        msg = f"git diff failed: {done.stderr.decode('utf-8', 'replace').strip()}"
        raise OSError(msg)
    lines: set[int] = set()
    gaps: set[int] = set()
    for match in HUNK.finditer(done.stdout):
        first = int(match.group(1))
        count = int(match.group(2) or 1)
        if count:
            lines.update(range(first, first + count))
        else:
            gaps.add(first)
    return Changes(frozenset(lines), frozenset(gaps))


def signature(stat_result: os.stat_result) -> tuple[int, ...]:
    return (
        stat_result.st_dev,
        stat_result.st_ino,
        stat_result.st_size,
        stat_result.st_mtime_ns,
        stat_result.st_ctime_ns,
    )


def replace_file(path: str, data: bytes, before: os.stat_result) -> None:
    import tempfile

    if before.st_nlink > 1:
        msg = "Refusing to break hard links; edit this file separately"
        raise OSError(msg)
    if not os.access(path, os.W_OK):
        msg = "File is not writable"
        raise PermissionError(msg)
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
            msg = "File changed during processing; refusing to overwrite it"
            raise OSError(msg)
        os.replace(tmp, path)
        tmp = ""
    finally:
        if tmp:
            os.unlink(tmp)


def paint(text: str, code: str, enabled: bool) -> str:
    return f"\x1b[{code}m{text}\x1b[0m" if enabled and code else text


TARGETS: list[Target] = []
OPTIONS = argparse.Namespace()
CACHE: dict[str, dict] = {}
COLOR_OUT = COLOR_ERR = False


def cache_dir() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "ifmt")


def cache_file_for(path: str) -> str:
    """Cache file for one processed path: every file or folder argument gets its own JSON cache."""
    digest = hashlib.sha256(path.encode("utf-8", "surrogateescape")).hexdigest()[:12]
    readable = re.sub(r"[^A-Za-z0-9._-]+", "-", path).strip("-.")
    return os.path.join(cache_dir(), f"{readable[-48:] or 'root'}~{digest}.json")


def cache_fingerprint() -> str:
    try:
        with open(__file__, "rb") as handle:
            own = hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        own = ""
    return f"{__version__}:{sys.version_info[0]}.{sys.version_info[1]}:{not OPTIONS.no_verify}:{OPTIONS.fmt_comments}:{own}"


def cache_entry(stat_result: os.stat_result, data: bytes) -> dict:
    return {"mtime_ns": stat_result.st_mtime_ns, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def load_cache(path: str) -> dict[str, dict]:
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        if payload["fingerprint"] == cache_fingerprint():
            return dict(payload["files"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def save_cache(path: str, files: dict[str, dict]) -> bool:
    import tempfile

    payload = {"fingerprint": cache_fingerprint(), "files": {k: v for k, v in files.items() if os.path.exists(k)}}
    tmp = ""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".ifmt-")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"))
        os.replace(tmp, path)
        tmp = ""
        return True
    except OSError as exc:
        say(f"[warn] cache not saved: {exc.strerror}", "33")
        return False
    finally:
        if tmp:
            os.unlink(tmp)


def _positive(value: object) -> bool:
    return type(value) is int and value > 0


def _boolean(value: object) -> bool:
    return type(value) is bool


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


CONFIG_KEYS = {
    "exclude": (_strings, "a list of strings"),
    "extensions": (_strings, "a list of strings"),
    "max-line-length": (_positive, "a positive integer"),
    "warn-line-length": (_boolean, "true or false"),
    "workers": (_positive, "a positive integer"),
    "color": (lambda value: value in ("auto", "always", "never"), '"auto", "always" or "never"'),
    "quiet": (_boolean, "true or false"),
    "verify": (_boolean, "true or false"),
    "cache": (_boolean, "true or false"),
    "fmt-comments": (_boolean, "true or false"),
}


def _load_toml(path: str) -> dict:
    import tomllib

    with open(path, "rb") as handle:
        return tomllib.load(handle)


def find_config(start: str) -> tuple[str, dict, str]:
    current = start if os.path.isdir(start) else os.path.dirname(start)
    origin = current
    while True:
        own = os.path.join(current, "ifmt.toml")
        if os.path.isfile(own):
            try:
                data = _load_toml(own)
            except ValueError as exc:
                msg = f"ifmt.toml: {exc}"
                raise ValueError(msg) from exc
            tool = data.get("tool")
            return own, tool.get("ifmt", {}) if isinstance(tool, dict) else data, current
        project = os.path.join(current, "pyproject.toml")
        if os.path.isfile(project):
            try:
                tool = _load_toml(project).get("tool", {})
            except ValueError as exc:
                print(f"[warn] ignoring unreadable pyproject.toml: {exc}", file=sys.stderr)
                tool = {}
            if "ifmt" in tool:
                return project, tool["ifmt"], current
        if os.path.exists(os.path.join(current, ".git")):
            return "", {}, current
        parent = os.path.dirname(current)
        if parent == current:
            return "", {}, origin
        current = parent


def validate_config(table: object, path: str) -> tuple[dict, list[str]]:
    name = os.path.basename(path)
    if not isinstance(table, dict):
        msg = f"{name}: [tool.ifmt] must be a table"
        raise ValueError(msg)
    defaults: dict = {}
    notes: list[str] = []
    for key, value in table.items():
        if key not in CONFIG_KEYS:
            close = get_close_matches(key.lower().replace("_", "-"), CONFIG_KEYS, n=1)
            hint = f"did you mean '{close[0]}'?" if close else f"valid keys: {', '.join(CONFIG_KEYS)}"
            notes.append(f"[warn] {name}: unknown key '{key}' ignored; {hint}")
            continue
        valid, expected = CONFIG_KEYS[key]
        if not valid(value):
            msg = f"{name}: '{key}' must be {expected}, got {value!r}"
            raise ValueError(msg)
        if key == "verify":
            defaults["no_verify"] = not value
        elif key == "extensions":
            defaults[key] = ",".join(value)
        else:
            defaults[key.replace("-", "_")] = value
    return defaults, notes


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
    try:
        with open(path, "rb") as handle:
            before = os.fstat(handle.fileno())
            raw = handle.read()
        if not raw:
            return Result(index)
        name = display(path)
        known = CACHE.get(path)
        if known:
            current = cache_entry(before, raw)
            if known.get("size") == current["size"] and known.get("sha256") == current["sha256"]:
                long_lines = _long_lines(raw, OPTIONS.max_line_length) if OPTIONS.warn_line_length else ()
                return Result(index, long_lines=long_lines, entry=current, cached=True)
        changes = None
        if OPTIONS.ratchet:
            changes = changed_since(path, OPTIONS.ratchet)
            if changes is not None and not (changes.lines or changes.gaps):
                return Result(index)
        reasons: list[tuple[int, str]] | None = [] if OPTIONS.explain else None
        formatted = format_bytes(
            raw,
            verify=not OPTIONS.no_verify,
            name=name,
            changes=changes,
            reasons=reasons,
            fmt_comments=OPTIONS.fmt_comments,
        )
        long_lines = _long_lines(formatted, OPTIONS.max_line_length) if OPTIONS.warn_line_length else ()
        if formatted == raw:
            return Result(index, long_lines=long_lines, entry=cache_entry(before, raw))
        diff = _diff_text(raw, formatted, name) if OPTIONS.diff or OPTIONS.interactive else ""
        entry = None
        if not (OPTIONS.check or OPTIONS.diff or OPTIONS.interactive):
            replace_file(path, formatted, before)
            entry = cache_entry(os.stat(path), formatted)
        return Result(
            index,
            changed=True,
            saved=len(raw) - len(formatted),
            diff=diff,
            long_lines=long_lines,
            data=formatted if OPTIONS.interactive else b"",
            before=before if OPTIONS.interactive else None,
            reasons=tuple(sorted(reasons or ())),
            entry=entry,
        )
    except InvalidPython as exc:
        return Result(index, error=str(exc))
    except Exception as exc:
        message = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        return Result(index, error=f"{type(exc).__name__}: {message}")


def say(text: str, code: str = "") -> None:
    sys.stderr.write(paint(text, code, COLOR_ERR) + "\n")
    sys.stderr.flush()


def row(done: int, total: int, result: Result, name_width: int) -> None:
    digits = len(str(total))
    counter = f"[{done:>{digits}}/{total}]"
    name = display(TARGETS[result.index].path)
    if len(name) > name_width:
        name = "…" + name[-(name_width - 1) :]
    delta = -result.saved
    if result.error:
        value, code = "error", "31"
    else:
        value = str(abs(delta)) if COLOR_ERR or not delta else f"{delta:+d}"
        code = "32" if delta > 0 else "33" if delta < 0 else "2"
    say(f"{paint(counter, '2', COLOR_ERR)}    {name:<{name_width}}    {paint(f'{value:>6}', code, COLOR_ERR)}")


def results(workers: int) -> Iterator[Result]:
    import multiprocessing as mp

    total = len(TARGETS)
    count = min(total, workers)
    if OPTIONS.interactive or total < 4 or count < 2 or "fork" not in mp.get_all_start_methods():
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


def ask(name: str) -> str:
    while True:
        sys.stderr.write(paint(f"Apply changes to {name}? [y]es/[n]o/[a]ll/[q]uit: ", "1", COLOR_ERR))
        sys.stderr.flush()
        line = sys.stdin.readline()
        if not line:
            return "q"
        answer = line.strip().lower()[:1] or "n"
        if answer in ("y", "n", "a", "q"):
            return answer


def run(roots: Sequence[str]) -> int:
    started = time.perf_counter()
    TARGETS[:] = discover(roots, exclude=tuple(OPTIONS.exclude), extensions=OPTIONS.extensions)
    total = len(TARGETS)
    if not total:
        say("No Python files found.", "33")
        return 0
    if OPTIONS.ratchet:
        for root in roots:
            check_ref(root if os.path.isdir(root) else os.path.dirname(root), OPTIONS.ratchet)
    use_cache = OPTIONS.cache and not OPTIONS.ratchet
    legacy = os.path.join(OPTIONS.project, CACHE_NAME)
    CACHE.clear()
    if use_cache:
        for root in roots:
            CACHE.update(load_cache(cache_file_for(root)))
    stored = dict(CACHE)
    size = sum(target.size for target in TARGETS)
    workers = min(OPTIONS.workers, total)
    if not OPTIONS.quiet:
        say(f"ifmt {__version__}: {total:,} file(s), {human(size)}, {workers} worker(s)", "1")
    changed = errors = saved = cached = skipped = 0
    apply_all = False
    failures: list[Result] = []
    fixed = 2 * len(str(total)) + 3 + 8 + 6
    longest = max(len(display(target.path)) for target in TARGETS)
    name_width = max(8, min(longest, _terminal_width() - fixed - 1))
    try:
        for done, result in enumerate(results(OPTIONS.workers), 1):
            path = TARGETS[result.index].path
            if result.data:
                sys.stdout.write(result.diff)
                sys.stdout.flush()
                answer = "y" if apply_all else ask(display(path))
                if answer == "q":
                    say("Stopped; remaining files left untouched.", "33")
                    break
                apply_all = apply_all or answer == "a"
                if answer == "n":
                    skipped += 1
                    result = Result(result.index)
                else:
                    try:
                        replace_file(path, result.data, result.before)
                        result = result._replace(entry=cache_entry(os.stat(path), result.data))
                    except OSError as exc:
                        result = Result(result.index, error=f"{type(exc).__name__}: {exc.strerror or exc}")
            if not OPTIONS.quiet:
                row(done, total, result, name_width)
            for line, reason in result.reasons:
                say(f"    line {line}: {reason}", "2")
            if result.error:
                errors += 1
                failures.append(result)
                stored.pop(path, None)
                continue
            if result.entry:
                stored[path] = result.entry
            cached += result.cached
            if result.changed:
                changed += 1
                saved += result.saved
            if result.diff and not OPTIONS.interactive:
                sys.stdout.write(result.diff)
                sys.stdout.flush()
            if result.long_lines and not OPTIONS.quiet:
                numbers = ", ".join(str(number) for number in result.long_lines)
                say(
                    f"  {paint('[warn]', '33', COLOR_ERR)} "
                    f"{display(path)}: lines exceeding "
                    f"{OPTIONS.max_line_length} chars: {numbers}",
                    "33",
                )
    finally:
        if use_cache:
            if stored != CACHE:
                groups: dict[str, dict[str, dict]] = {root: {} for root in roots}
                for path, entry in stored.items():
                    for root in roots:
                        prefix = root if root.endswith(os.sep) else root + os.sep
                        if path == root or path.startswith(prefix):
                            groups[root][path] = entry
                for root, entries in groups.items():
                    target = cache_file_for(root)
                    if not entries and not os.path.exists(target):
                        continue
                    save_cache(target, entries)
            if not (OPTIONS.check or OPTIONS.diff) and os.path.isfile(legacy):
                try:
                    os.unlink(legacy)
                    say(f"removed legacy cache {display(legacy)}; caches now live under {display(cache_dir())}", "33")
                except OSError as exc:
                    say(f"[warn] could not remove {display(legacy)}: {exc.strerror}", "33")
    if failures:
        say(f"\n{len(failures)} file(s) not written:", "1;31")
        for result in sorted(failures, key=lambda item: TARGETS[item.index].path):
            say(f"  {display(TARGETS[result.index].path)}: {result.error}", "31")
    elapsed = time.perf_counter() - started
    dry = OPTIONS.check or OPTIONS.diff
    if not OPTIONS.quiet:
        verb = "Would flatten" if dry else "Flattened"
        summary = f"{verb} {changed:,}/{total:,} file(s) in {elapsed:.2f}s"
        if elapsed > 0:
            summary += f" ({total / elapsed:.1f} file(s)/s)"
        if saved:
            direction = "freed" if saved > 0 else "added"
            summary += f", {human(abs(saved))} {'would be ' if dry else ''}{direction}"
        else:
            summary += ", no net size change"
        if cached:
            summary += f", {cached} cached"
        if skipped:
            summary += f", {skipped} skipped"
        if errors:
            summary += f", {errors} error(s)"
        say(summary + ".", "1")
    if errors:
        return 1
    if OPTIONS.check and changed:
        return 1
    return 0


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        msg = "must be >= 1"
        raise argparse.ArgumentTypeError(msg)
    return number


def prog_name() -> str:
    name = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    if name.endswith(".py"):
        name = name[:-3]
    return name or "ifmt"


COMPLETION_TEMPLATE = """#compdef {name} {name}.py

# zsh completion for {name}.
# Generated by `{name} --print-completion`; reinstall with `{name} --install-completion`.

_{name}() {
    local -a opts
    opts=(
        '(-c --check)'{-c,--check}'[report files that would change without writing any source]'
        '(-d --diff)'{-d,--diff}'[print a unified diff instead of writing files]'
        '(-i --interactive)'{-i,--interactive}'[show each diff and ask before writing the file]'
        '--ratchet=[only reformat statements changed since this git ref]:git ref'
        '(--fmt-comments --no-fmt-comments)'{--fmt-comments,--no-fmt-comments}'[add # fmt: on around functions and flattened constants]'
        '--explain[say why each line was changed]'
        '(--cache --no-cache)'{--cache,--no-cache}'[skip files already known to be clean]'
        '(-q --quiet)'{-q,--quiet}'[suppress progress and summary output]'
        '(-j --workers)'{-j+,--workers=}'[worker processes]:workers'
        '--color=-[when to colorize output]::when:(auto always never)'
        '--no-color[disable colored output]'
        '*--exclude=[skip files or directories matching this glob]:glob'
        '--extensions=[comma separated file extensions to consider]:extensions'
        '--max-line-length=[line length threshold used by --warn-line-length]:limit'
        '--warn-line-length[warn about lines longer than --max-line-length]'
        '--stdin[read source from stdin and write the formatted result to stdout]'
        '--no-verify[skip the AST verification of each rewrite]'
        '--print-completion[print the zsh completion script]'
        '--install-completion[install the zsh completion script]'
        '(- *)'{-h,--help}'[show help and exit]'
        '(- *)--version[show version and exit]'
        '*:Python file or directory:_files -g "*.py" -g "*.pyi" -g "*(/)"'
    )
    _arguments -S $opts
}

# Runs when this file is autoloaded by compinit; harmless when it is only sourced.
if [ "$funcstack[1]" = "_{name}" ]; then
    _{name} "$@"
fi
"""


def completion_safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", name) or "ifmt"


def completion_script(name: str) -> str:
    return COMPLETION_TEMPLATE.replace("{name}", completion_safe(name))


def completion_dir() -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "zsh", "site-functions")


def _pretty(path: str) -> str:
    home = os.path.expanduser("~")
    if path == home:
        return "~"
    if path.startswith(home + os.sep):
        return "~" + path[len(home):]
    return display(path)


def install_completion(name: str) -> int:
    safe = completion_safe(name)
    directory = completion_dir()
    target = os.path.join(directory, f"_{safe}")
    script = completion_script(name)
    try:
        os.makedirs(directory, exist_ok=True)
        if os.path.isfile(target):
            with open(target, encoding="utf-8", errors="replace") as handle:
                current = handle.read()
            if "--print-completion" not in current:
                say(
                    f"[error] {display(target)} already exists and was not generated by {display(name)}; leaving it untouched",
                    "1;31",
                )
                return 1
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(script)
    except OSError as exc:
        say(f"[error] cannot write {display(target)}: {exc.strerror or exc}", "1;31")
        return 1
    shown = _pretty(target)
    say(f"Installed zsh completion for {display(name)} to {shown}.", "1")
    say("To activate it, your ~/.zshrc must add that directory to fpath before compinit:", "2")
    say(f"fpath=({_pretty(directory)} $fpath)", "2")
    say("autoload -Uz compinit && compinit", "2")
    say("(zsh itself does not include ~/.local/share/zsh/site-functions in fpath by default)", "2")
    say("If existing completions look stale afterwards, remove the cache with: rm -f ~/.zcompdump", "2")
    say(f"Then start a new shell and try: {display(name)} --<TAB>", "2")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog_name(),
        description=(
            "Flatten multi-line Python constructs (calls, collections, "
            "subscripts, parameter lists, compound headers) onto single lines "
            "while preserving the original token text."
        ),
    )
    parser.add_argument("paths", nargs="*", metavar="PATH", help="Python files or directories; default: .")
    parser.add_argument(
        "-c", "--check", action="store_true", help="Report files that would change without writing any source."
    )
    parser.add_argument("-d", "--diff", action="store_true", help="Print a unified diff instead of writing files.")
    parser.add_argument(
        "-i", "--interactive", action="store_true", help="Show each file's diff and ask before writing it."
    )
    parser.add_argument("--ratchet", metavar="REF", help="Only reformat statements changed since this git ref.")
    parser.add_argument(
        "--fmt-comments",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Add /on around functions and flattened constants (default: off).",
    )
    parser.add_argument("--explain", action="store_true", help="Say why each line was changed.")
    parser.add_argument(
        "--cache",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Skip files already known to be clean, using caches under ~/.cache/ifmt (default: on).",
    )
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
    parser.add_argument(
        "--print-completion",
        action="store_true",
        help="Print the zsh completion script for this command to stdout.",
    )
    parser.add_argument(
        "--install-completion",
        action="store_true",
        help="Install the zsh completion script into ~/.local/share/zsh/site-functions.",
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
    reasons: list[tuple[int, str]] | None = [] if OPTIONS.explain else None
    try:
        formatted = format_bytes(
            raw, verify=not OPTIONS.no_verify, name="<stdin>", reasons=reasons, fmt_comments=OPTIONS.fmt_comments
        )
    except (InvalidPython, VerificationError) as exc:
        say(f"[error] stdin: {exc}", "1;31")
        return 1
    sys.stdout.buffer.write(formatted)
    sys.stdout.buffer.flush()
    for line, reason in sorted(reasons or ()):
        say(f"    line {line}: {reason}", "2")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    global OPTIONS, COLOR_OUT, COLOR_ERR
    parser = build_parser()
    OPTIONS = parser.parse_args(argv)
    plain = "NO_COLOR" in os.environ
    warnings.simplefilter("ignore", SyntaxWarning)
    COLOR_ERR = _color_enabled(OPTIONS.color, sys.stderr, plain)
    if OPTIONS.print_completion and OPTIONS.install_completion:
        say("[error] --print-completion and --install-completion cannot be combined", "1;31")
        return 2
    if OPTIONS.print_completion:
        sys.stdout.write(completion_script(prog_name()))
        sys.stdout.flush()
        return 0
    if OPTIONS.install_completion:
        return install_completion(prog_name())
    if OPTIONS.stdin and (OPTIONS.paths or OPTIONS.interactive or OPTIONS.ratchet):
        say("[error] --stdin cannot be combined with paths, --interactive or --ratchet", "1;31")
        return 2
    if OPTIONS.interactive and (OPTIONS.check or OPTIONS.diff):
        say("[error] --interactive cannot be combined with --check or --diff", "1;31")
        return 2
    try:
        paths = [] if OPTIONS.stdin else OPTIONS.paths or ["."]
        roots = sorted({os.path.realpath(path, strict=True) for path in paths})
        config_path, table, project = find_config(os.path.commonpath(roots) if roots else os.getcwd())
        defaults, notes = validate_config(table, config_path)
    except (OSError, ValueError) as exc:
        say(str(exc), "1;31")
        return 2
    parser.set_defaults(**defaults)
    OPTIONS = parser.parse_args(argv)
    OPTIONS.project = project
    COLOR_OUT = _color_enabled(OPTIONS.color, sys.stdout, plain)
    COLOR_ERR = _color_enabled(OPTIONS.color, sys.stderr, plain)
    for note in notes:
        say(note, "33")
    OPTIONS.extensions = tuple(ext.strip() for ext in OPTIONS.extensions.split(",") if ext.strip()) or SUFFIXES
    if OPTIONS.stdin:
        return _run_stdin()
    try:
        return run(roots)
    except KeyboardInterrupt:
        say("Interrupted.", "1;33")
        return 130
    except (OSError, ValueError) as exc:
        say(str(exc), "1;31")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
