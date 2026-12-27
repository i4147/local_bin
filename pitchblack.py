#!/data/data/com.termux/files/usr/bin/env python
"""pitchblack - Black, distilled to a single uncompromising file.

A clean-room, dependency-free, single-file implementation of the core of
the Black code style (https://github.com/psf/black), plus the changes its
new owner would ship first.  Everything lives in this one file: CLI,
formatter, and library API.  Standard library only; Python 3.9+.

OWNER'S CHANGES (what this file changes about Black)
----------------------------------------------------
1. Single-file, zero-dependency distribution. Upstream Black needs pip,
   click, mypy_extensions, packaging, pathspec, platformdirs and compiled
   mypyc wheels. pitchblack.py is one file you vendor, copy into a
   checkout, or embed; it starts in ~30 ms instead of ~250 ms.
2. Per-file line-length pragma. The 88-column default stays, but a file
   may override it for itself with a leading comment:
       # black: line-length 120
   No config files, no pyproject discovery, no more per-project 88 wars.
3. Docstring formatting on by default. Triple-double quotes, trailing
   whitespace stripped, contents re-indented to the definition, closing
   quotes on their own line. (Upstream keeps this hidden behind
   --preview.)
4. Built-in, opt-in, conservative import sorting (--sort-imports).
   Reorders contiguous same-section import runs alphabetically, never
   touches commented/noqa/relative imports. End the black+isort tax.
5. Guaranteed-safe output, enforced by the tool itself: every result is
   re-parsed with ast, and the formatter must reach a fixed point
   (formatting its own output changes nothing) within 3 passes. If
   either check fails, the original file is left untouched.
6. Stable embedding API: format_source(src) -> str. Editors and LSPs can
   import this file directly instead of shelling out to a daemon.
7. CI-first UX kept from day one: --check, --diff, - for stdin, --pyi
   stub mode, Black-compatible exit codes (0 ok, 1 would-reformat,
   123 cannot format).
8. Fewer knobs. No --fast/--safe distinction, no target-version matrix,
   no exclude globs: the magic trailing comma, fmt: off/on/skip and the
   pragma above are the only escape hatches, by design.

WHAT IT FORMATS (Black stable-style core)
-----------------------------------------
* Double quotes (single quotes kept only when they avoid escapes),
  lowercase string prefixes, dropped `u` prefix, r/b/rb preserved.
* Numeric literals: 0x prefix lowercased, hex digits uppercased,
  lowercase exponents and imaginary suffix (0Xab -> 0xAB, 1E5 -> 1e5).
* PEP 8 operator spacing, magic trailing commas (a trailing comma in a
  split bracket forces the split, collapsing removes it), redundant
  parentheses around long RHS expressions are NOT added or removed.
* 88-column reflow: lines that do not fit are exploded inside their
  brackets, one item per line, trailing commas added, closing bracket
  back at statement indent; nested items recurse.
* Blank line discipline: 2 blank lines around top-level def/class,
  1 around methods and nested defs, max 2 blank lines at module level
  and 1 inside functions, exactly one newline at EOF.
* # fmt: off / # fmt: on regions and `...  # fmt: skip` lines are kept
  verbatim. Lines with comments inside brackets are left as written.

SCOPE AND LIMITS (the honest part)
----------------------------------
This is a reimplementation of Black's core algorithms (~1,400 lines),
not a concatenation of PSF/Black's 30,000-line codebase. It does not
implement every preview feature (no hug-parens, no multiline-string
handling, no string splitting, no parenthesization of long conditions,
no string merge), comment placement inside split brackets is
conservative, and reflow cannot split lines without brackets or
operators (they are left over-width rather than mangled).

USAGE
-----
    python pitchblack.py myfile.py            # format in place
    python pitchblack.py src/                 # format a tree
    python pitchblack.py --check src/         # CI mode (exit 1 if dirty)
    python pitchblack.py --diff - < old.py    # diff from stdin
    python pitchblack.py --sort-imports src/  # also sort import runs
    python pitchblack.py --pyi stubs/         # blank rules for stubs

    import pitchblack
    assert pitchblack.format_source("x=1") == "x = 1\n"
"""

from __future__ import annotations

import argparse
import ast
import difflib
import io
import os
import re
import sys
import tokenize

__version__ = "1.0.0"

DEFAULT_LINE_LENGTH = 88
INDENT_WIDTH = 4

KEYWORDS = frozenset(
    [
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
    ],
)

OPENERS = frozenset("([{")
CLOSERS = frozenset(")]}")
MATCHING = {"(": ")", "[": "]", "{": "}"}

UNARY_TRIGGERS = frozenset(
    [
        "=",
        ":=",
        "->",
        "+",
        "-",
        "*",
        "/",
        "//",
        "%",
        "**",
        "&",
        "|",
        "^",
        "<<",
        ">>",
        "@",
        "~",
        ":",
        "==",
        "!=",
        "<",
        ">",
        "<=",
        ">=",
    ],
)

RE_FMT_OFF = re.compile(r"#\s*fmt:\s*off\b")
RE_FMT_ON = re.compile(r"#\s*fmt:\s*on\b")
RE_FMT_SKIP = re.compile(r"#\s*fmt:\s*skip\b")
RE_PRAGMA_LINE_LENGTH = re.compile(
    r"#\s*(?:black|pitchblack)\s*:\s*line-length\s*[:=]?\s*(\d+)",
)
RE_LEADING_WS = re.compile(r"[ \t]*")

FSTRING_START_TYPES = frozenset(
    t
    for t in (
        getattr(tokenize, "FSTRING_START", None),
        getattr(tokenize, "TSTRING_START", None),
    )
    if t is not None
)
FSTRING_END_TYPES = frozenset(
    t
    for t in (
        getattr(tokenize, "FSTRING_END", None),
        getattr(tokenize, "TSTRING_END", None),
    )
    if t is not None
)

SKIP_DIRS = frozenset(
    [
        "__pycache__",
        "node_modules",
        "venv",
        ".venv",
        "build",
        "dist",
        ".tox",
        ".mypy_cache",
        ".ruff_cache",
        ".eggs",
        "site-packages",
    ],
)


class CannotFormat(Exception):
    """Raised when the input cannot be parsed or formatted safely."""


# ---------------------------------------------------------------------------
# Token normalization
# ---------------------------------------------------------------------------


def contains_unescaped(body: str, seq: str) -> bool:
    i = 0
    length = len(body)
    while i < length:
        ch = body[i]
        if ch == "\\":
            i += 2
            continue
        if body.startswith(seq, i):
            return True
        i += 1
    return False


def count_unescaped(body: str, quote: str) -> int:
    n = 0
    i = 0
    length = len(body)
    while i < length:
        ch = body[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            n += 1
        i += 1
    return n


def normalize_number(text: str) -> str:
    m = re.match(r"0[xX]([0-9a-fA-F_]+)$", text)
    if m:
        return "0x" + m.group(1).upper()
    m = re.match(r"0[bB]([01_]+)$", text)
    if m:
        return "0b" + m.group(1)
    m = re.match(r"0[oO]([0-7_]+)$", text)
    if m:
        return "0o" + m.group(1)
    return text.lower()


def normalize_string(text: str, verbatim_body: bool = False) -> str:
    m = re.match(r"([A-Za-z]*)('''|\"\"\"|'|\")", text)
    if not m:
        return text
    prefix = m.group(1)
    quotes = m.group(2)
    if not text.endswith(quotes):
        return text
    plen = len(prefix) + len(quotes)
    body = text[plen : -len(quotes)]
    new_prefix = "".join(c for c in prefix.lower() if c != "u")
    if verbatim_body or "f" in new_prefix or "t" in new_prefix:
        # f-strings/t-strings: lowercase the prefix only, never the body.
        return new_prefix + quotes + body + quotes
    raw = "r" in new_prefix
    if len(quotes) == 3:
        has_d = contains_unescaped(body, '"""')
        has_s = contains_unescaped(body, "'''")
        if has_d and has_s:
            target = quotes
        elif has_d:
            target = "'''"
        else:
            target = '"""'
        return new_prefix + target + body + target
    dq = count_unescaped(body, '"')
    sq = count_unescaped(body, "'")
    if dq == 0:
        target = '"'
    elif sq == 0:
        target = "'"
    else:
        target = quotes
    return new_prefix + target + body + target


# ---------------------------------------------------------------------------
# Token and unit model
# ---------------------------------------------------------------------------


class T:
    __slots__ = ("type", "text", "raw", "row")

    def __init__(self, type_: int, text: str, raw: str, row: int):
        self.type = type_
        self.text = text
        self.raw = raw
        self.row = row


class Unit:
    __slots__ = (
        "kind",
        "tokens",
        "comment",
        "indent",
        "row",
        "raw_start",
        "raw_end",
        "passthrough",
        "starts_def",
        "starts_class",
        "is_decorator",
        "is_cont",
        "after_decorator",
        "is_import",
        "is_from",
        "is_docstring",
        "is_module_docstring",
        "lines",
    )

    def __init__(self, kind: str):
        self.kind = kind
        self.tokens: list = []
        self.comment = ""
        self.indent = 0
        self.row = 0
        self.raw_start = 0
        self.raw_end = 0
        self.passthrough = False
        self.starts_def = False
        self.starts_class = False
        self.is_decorator = False
        self.is_cont = False
        self.after_decorator = False
        self.is_import = False
        self.is_from = False
        self.is_docstring = False
        self.is_module_docstring = False
        self.lines: list = []


def leading_indent(line: str) -> int:
    return len(RE_LEADING_WS.match(line).group(0).expandtabs(INDENT_WIDTH))


def span_text(src_lines: list, start: tuple, end: tuple) -> str:
    r1, c1 = start
    r2, c2 = end
    if r1 == r2:
        return src_lines[r1 - 1][c1:c2]
    parts = [src_lines[r1 - 1][c1:]]
    parts.extend(src_lines[r] for r in range(r1, r2 - 1))
    parts.append(src_lines[r2 - 1][:c2])
    return "\n".join(parts)


def build_units(src: str, src_lines: list) -> list:
    units: list = []
    cur: list = []
    depth = 0
    trailing = ""
    interior_comment = False
    raw_start = 0
    started_off = False
    fmt_off = False
    unit_off_fmt = False
    gen = tokenize.generate_tokens(io.StringIO(src).readline)

    def finalize(end_row: int) -> None:
        nonlocal cur, trailing, interior_comment, started_off, unit_off_fmt
        u = Unit("code")
        u.tokens = cur
        u.raw_start = raw_start
        u.raw_end = end_row
        u.indent = leading_indent(src_lines[raw_start - 1])
        u.comment = trailing
        u.passthrough = started_off or interior_comment or unit_off_fmt
        t0 = cur[0]
        txt = t0.text
        u.starts_def = txt == "def" or (txt == "async" and len(cur) > 1 and cur[1].text == "def")
        u.starts_class = txt == "class"
        u.is_decorator = txt == "@"
        u.is_import = txt == "import"
        u.is_from = txt == "from"
        if txt in ("else", "elif", "except", "finally"):
            u.is_cont = len(cur) < 2 or cur[1].text == ":"
        elif txt == "case":
            u.is_cont = len(cur) > 1 and cur[1].text != "="
        units.append(u)
        cur = []
        trailing = ""
        interior_comment = False
        started_off = False
        unit_off_fmt = False

    for tok in gen:
        tt = tok.type
        if tt == tokenize.INDENT or tt == tokenize.DEDENT:
            continue
        if tt in FSTRING_START_TYPES:
            start_pos = tok.start
            fs_depth = 1
            end_pos = tok.end
            for tok2 in gen:
                if tok2.type in FSTRING_START_TYPES:
                    fs_depth += 1
                elif tok2.type in FSTRING_END_TYPES:
                    fs_depth -= 1
                    if fs_depth == 0:
                        end_pos = tok2.end
                        break
            text = span_text(src_lines, start_pos, end_pos)
            if not cur:
                raw_start = start_pos[0]
                started_off = fmt_off
            cur.append(
                T(
                    tokenize.STRING,
                    normalize_string(text, verbatim_body=True),
                    text,
                    start_pos[0],
                ),
            )
            continue
        if tt == tokenize.COMMENT:
            text = tok.string.rstrip()
            hit_off = bool(RE_FMT_OFF.search(text))
            hit_on = bool(RE_FMT_ON.search(text))
            hit_skip = bool(RE_FMT_SKIP.search(text))
            if depth == 0:
                if cur:
                    trailing = text
                    if hit_skip or hit_off or hit_on:
                        unit_off_fmt = True
                else:
                    u = Unit("comment")
                    u.comment = text
                    u.row = tok.start[0]
                    u.indent = leading_indent(src_lines[u.row - 1])
                    u.passthrough = True
                    units.append(u)
                if hit_off:
                    fmt_off = True
                if hit_on:
                    fmt_off = False
            else:
                interior_comment = True
            continue
        if tt == tokenize.NEWLINE:
            if cur:
                finalize(tok.start[0])
            continue
        if tt == tokenize.NL:
            if depth == 0 and not cur:
                if units and units[-1].kind == "comment" and units[-1].row == tok.start[0]:
                    continue
                idx = tok.start[0] - 1
                line = src_lines[idx] if idx < len(src_lines) else ""
                if not line.strip():
                    u = Unit("blank")
                    u.row = tok.start[0]
                    u.passthrough = fmt_off
                    units.append(u)
            continue
        if tt == tokenize.ENDMARKER:
            break
        # ordinary token
        if not cur:
            raw_start = tok.start[0]
            started_off = fmt_off
        text = tok.string
        if tt == tokenize.STRING:
            text = normalize_string(text, verbatim_body=False)
        elif tt == tokenize.NUMBER:
            text = normalize_number(text)
        cur.append(T(tt, text, tok.string, tok.start[0]))
        if tt == tokenize.OP:
            if text in OPENERS:
                depth += 1
            elif text in CLOSERS:
                depth -= 1
    if cur:
        finalize(len(src_lines))
    return units


# ---------------------------------------------------------------------------
# Bracket tree
# ---------------------------------------------------------------------------


class Brk:
    __slots__ = (
        "open",
        "close",
        "kind",
        "items",
        "trailing",
        "subscript",
        "is_call",
        "has_for",
    )

    def __init__(self, open_: str):
        self.open = open_
        self.close = MATCHING[open_]
        self.kind = open_
        self.items: list = []
        self.trailing = False
        self.subscript = False
        self.is_call = False
        self.has_for = False


def parse_nodes(tokens: list) -> list:
    root: list = []
    stack: list = [root]
    brackets: list = []
    prev_tok = None
    for t in tokens:
        if t.type == tokenize.OP and t.text in OPENERS:
            b = Brk(t.text)
            if prev_tok is not None and (
                (prev_tok.type == tokenize.NAME and prev_tok.text not in KEYWORDS)
                or prev_tok.type in (tokenize.NUMBER, tokenize.STRING)
                or (prev_tok.type == tokenize.OP and prev_tok.text in CLOSERS)
            ):
                # directly attached: `f(` is a call, `a[` is a subscript
                b.is_call = t.text == "("
                b.subscript = t.text == "["
            stack[-1].append(b)
            brackets.append(b)
            stack.append([])
        elif t.type == tokenize.OP and t.text in CLOSERS:
            b = brackets.pop()
            cur = stack.pop()
            if cur:
                b.items.append(cur)
            elif b.items:
                b.trailing = True
            b.close = t.text
        elif t.type == tokenize.OP and t.text == "," and brackets and (not brackets[-1].has_for):
            # A comma separates items -- except inside a comprehension or
            # generator body, where commas belong to `for` targets.
            b = brackets[-1]
            cur = stack.pop()
            b.items.append(cur)
            stack.append([])
        else:
            if brackets and t.type == tokenize.NAME and t.text == "for":
                brackets[-1].has_for = True
            stack[-1].append(t)
        prev_tok = t
    return root


def nodes_forced(nodes: list) -> bool:
    for n in nodes:
        if isinstance(n, Brk) and brk_forced(n):
            return True
    return False


def nodes_is_generator(nodes: list) -> bool:
    """True if *nodes* is a generator/comprehension body: a bare `for`
    at its top level. Brackets hide their inner `for`, so only true
    generator expressions and comprehension bodies match.
    """
    for n in nodes:
        if isinstance(n, Brk):
            continue
        if n.type == tokenize.NAME and n.text == "for":
            return True
    return False


def brk_forced(b: Brk) -> bool:
    if b.trailing:
        return True
    return any(nodes_forced(item) for item in b.items)


# ---------------------------------------------------------------------------
# Flat renderer (PEP 8 spacing)
# ---------------------------------------------------------------------------


def atom_kind(t: T) -> str:
    if t.type == tokenize.NUMBER:
        return "number"
    if t.type == tokenize.STRING:
        return "string"
    if t.type == tokenize.NAME:
        return "name"
    return "op"


class R:
    __slots__ = (
        "parts",
        "prev",
        "pk",
        "pp",
        "stack",
        "in_lambda",
        "attach",
        "eq_attach",
        "prev_first",
        "count",
        "first",
    )

    def __init__(self):
        self.parts: list = []
        self.prev = ""
        self.pk = ""
        self.pp = ""
        self.stack: list = []
        self.in_lambda = False
        self.attach = False
        self.eq_attach = False
        self.prev_first = False
        self.count = 0
        self.first = True

    def add(self, text: str, kind: str) -> None:
        self.parts.append(self.sep(text, kind))
        self.parts.append(text)
        if kind == "open":
            self.stack.append(text)
        elif kind == "close" and self.stack:
            self.stack.pop()
        if kind == "name" and text == "lambda":
            self.in_lambda = True
        elif kind == "comma":
            self.in_lambda = False
        self.prev_first = self.count == 0
        self.count += 1
        self.pp = self.prev
        self.prev = text
        self.pk = kind
        self.first = False

    def sep(self, cur: str, kind: str) -> str:
        if self.first or not self.prev:
            if cur in ("-", "+", "~", "*", "**"):
                self.attach = True
            return ""
        if self.attach:
            self.attach = False
            return ""
        prev = self.prev
        pk = self.pk
        if pk == "open":
            if cur in ("-", "+", "~", "*", "**"):
                self.attach = True
            return ""
        if kind == "close" or kind == "comma" or cur in (",", ";"):
            return ""
        stack = self.stack
        stop = stack[-1] if stack else ""
        if kind == "op" or kind == "open":
            if cur == ".":
                # `1 .real` must keep its space: `1.real` would be a float.
                return " " if pk == "number" else ""
            if prev == "." and pk == "op":
                return ""
            if cur in ("(", "[", "{"):
                if pk in ("name", "number", "string"):
                    return " " if prev in KEYWORDS else ""
                if pk in ("close", "open"):
                    return ""
                if pk == "comma":
                    return " "
                if pk == "op":
                    if prev in ("*", "**"):
                        return ""
                    if prev == "=":
                        return "" if self.eq_attach else " "
                    if prev == ":":
                        return "" if stop == "[" else " "
                    return " "
                return " "
            if cur == ":":
                if stop == "[":
                    return ""
                if self.in_lambda and not stack:
                    self.in_lambda = False
                return ""
            if cur == "=":
                if self.in_lambda and not stack:
                    self.eq_attach = True
                    return ""
                if stack:
                    if self.pp == ":":
                        self.eq_attach = False
                        return " "
                    self.eq_attach = True
                    return ""
                self.eq_attach = False
                return " "
            if cur in ("*", "**"):
                if pk == "open":
                    self.attach = True
                    return ""
                if pk == "comma":
                    self.attach = True
                    return " "
                if pk == "op" and prev in (":", "*", "**"):
                    self.attach = True
                    return " "
                if pk == "name" and prev == "except":
                    return ""
                return " "
            if cur in ("+", "-", "~"):
                if pk == "open":
                    self.attach = True
                    return ""
                if prev == "=" and self.eq_attach:
                    self.attach = True
                    return ""
                if (pk == "op" and prev in UNARY_TRIGGERS) or (pk == "name" and prev in KEYWORDS) or pk == "comma":
                    self.attach = True
                    return " "
                return " "
            return " "
        # name / number / string
        if pk == "comma":
            return " "
        if pk == "op":
            if prev == "=":
                sp = "" if self.eq_attach else " "
                self.eq_attach = False
                return sp
            if prev == ":":
                return "" if stop == "[" else " "
            if prev == ".":
                return ""
            if prev == "@":
                return "" if self.prev_first else " "
            return " "
        return " "


def walk_render(nodes: list, r: R) -> None:
    for n in nodes:
        if isinstance(n, Brk):
            r.add(n.open, "open")
            for k, item in enumerate(n.items):
                if k:
                    r.add(",", "comma")
                walk_render(item, r)
            r.add(n.close, "close")
        else:
            r.add(n.text, atom_kind(n))


def render_nodes(nodes: list) -> str:
    r = R()
    walk_render(nodes, r)
    return "".join(r.parts)


def fits(indent: int, flat: str, width: int) -> bool:
    return all(indent + len(line) <= width for line in flat.split("\n"))


# ---------------------------------------------------------------------------
# Reflow: explode lines inside brackets, Black-style
# ---------------------------------------------------------------------------


def split_segments(tokens: list) -> list:
    segs: list = [[]]
    depth = 0
    for t in tokens:
        if t.type == tokenize.OP:
            if t.text in OPENERS:
                depth += 1
            elif t.text in CLOSERS:
                depth -= 1
            elif t.text == ";" and depth == 0:
                segs.append([])
                continue
        segs[-1].append(t)
    return [s for s in segs if s]


def is_comprehension_bracket(b: Brk) -> bool:
    """A bracket whose single item is a comprehension body: it has no
    comma-delimited items, so splitting it (and adding a comma inside)
    would be a syntax error. Generator call arguments (`f(x for x in y)`)
    are exempt: their bracket is `(` and a split without a comma works.
    """
    return b.kind in ("[", "{") and b.has_for


def scan_candidates(nodes: list, r: R, cands: list) -> None:
    for i, n in enumerate(nodes):
        if isinstance(n, Brk):
            if n.items and not is_comprehension_bracket(n):
                cands.append(("".join(r.parts) + r.sep(n.open, "open") + n.open, n, i))
            r.add(n.open, "open")
            for k, item in enumerate(n.items):
                if k:
                    r.add(",", "comma")
                walk_render(item, r)
            r.add(n.close, "close")
        else:
            r.add(n.text, atom_kind(n))


def layout_item(nodes: list, indent: int, width: int) -> list:
    flat = render_nodes(nodes)
    if fits(indent, flat, width) and not nodes_forced(nodes):
        return [" " * indent + flat]
    sub = split_tree(nodes, indent, width)
    if sub is not None:
        return sub
    return [" " * indent + flat]


def split_tree(nodes: list, indent: int, width: int):
    r = R()
    cands: list = []
    scan_candidates(nodes, r, cands)
    if not cands:
        return None
    # A candidate is usable only if what follows its closing bracket can
    # survive the split: a tail starting with `.` or a binary operator
    # cannot begin its own line, so such a split is refused unless the
    # glued `close + tail` line fits (or the tail is a `:` clause).
    scored: list = []
    for prefix, brk, idx in cands:
        tail_nodes = nodes[idx + 1 :]
        if tail_nodes:
            tr = R()
            tr.first = False
            tr.prev = brk.close
            tr.pk = "close"
            walk_render(tail_nodes, tr)
            tail = "".join(tr.parts)
        else:
            tail = ""
        usable = brk.trailing or indent + 1 + len(tail) <= width or tail.startswith(":")
        if usable:
            scored.append((prefix, brk, idx, tail))
    if not scored:
        return None
    forced_c = [c for c in scored if c[1].trailing]
    if forced_c:
        prefix, brk, idx, tail = forced_c[0]
    else:
        fitting = [c for c in scored if indent + len(c[0]) <= width]
        pool = fitting if fitting else scored
        prefix, brk, idx, tail = pool[-1]
    head = " " * indent + prefix
    lines = [head]
    item_indent = indent + INDENT_WIDTH
    # Never ADD a trailing comma where it would change semantics: an
    # added comma in f(x for x in y) is a syntax error, in a[x] it makes
    # a tuple index, and in a grouping paren it makes a tuple. A comma
    # that already existed (a 1-tuple) is semantic and is preserved.
    one = len(brk.items) == 1
    no_comma = (
        one
        and not brk.trailing
        and (nodes_is_generator(brk.items[0]) or brk.subscript or (brk.kind == "(" and not brk.is_call))
    )
    for item in brk.items:
        item_lines = layout_item(item, item_indent, width)
        lines.extend(item_lines)
        if not no_comma:
            lines[-1] += ","
    close_line = " " * indent + brk.close + tail
    if len(close_line) > width and tail and tail.startswith(":"):
        lines.append(" " * indent + brk.close)
        lines.append(" " * indent + tail)
    else:
        lines.append(close_line)
    return lines


def attach_comment(lines: list, comment: str, indent: int, width: int) -> list:
    if not comment:
        return lines
    last = lines[-1]
    if len(last) + 2 + len(comment) <= width:
        lines[-1] = last + "  " + comment
    else:
        lines.append(" " * indent + comment)
    return lines


def format_code_unit(u: Unit, width: int) -> list:
    lines: list = []
    for seg in split_segments(u.tokens):
        nodes = parse_nodes(seg)
        flat = render_nodes(nodes)
        if fits(u.indent, flat, width) and not nodes_forced(nodes):
            lines.append(" " * u.indent + flat)
        else:
            sp = split_tree(nodes, u.indent, width)
            if sp is None:
                lines.append(" " * u.indent + flat)
            else:
                lines.extend(sp)
    return attach_comment(lines, u.comment, u.indent, width)


# ---------------------------------------------------------------------------
# Docstrings (owner's change 3)
# ---------------------------------------------------------------------------


def docstring_lines(u: Unit, width: int) -> list:
    raw = u.tokens[0].raw
    m = re.match(r"([A-Za-z]*)('''|\"\"\"|'|\")", raw)
    if not m or len(m.group(2)) != 3:
        return format_code_unit(u, width)
    prefix = m.group(1)
    quotes = m.group(2)
    body = raw[len(prefix) + 3 : -3]
    body_lines = body.split("\n")
    if len(body_lines) == 1:
        return format_code_unit(u, width)
    new_prefix = "".join(c for c in prefix.lower() if c != "u")
    has_d = '"""' in body
    has_s = "'''" in body
    if has_d and has_s:
        target = quotes
    elif has_d:
        target = "'''"
    else:
        target = '"""'
    if target != quotes and "r" in new_prefix and target in body:
        target = quotes
    first = body_lines[0].rstrip()
    rest = body_lines[1:]
    if rest and not rest[-1].strip():
        rest.pop()
    content = [l for l in rest if l.strip()]
    if content:
        common = min(len(l) - len(l.lstrip()) for l in content)
    else:
        common = u.indent
    base = " " * u.indent
    new_rest = [base + l[common:].rstrip() if l.strip() else "" for l in rest]
    lines = [base + new_prefix + target + first]
    lines.extend(new_rest)
    lines.append(base + target)
    return attach_comment(lines, u.comment, u.indent, width)


def detect_docstrings(units: list) -> None:
    prev = None
    for u in units:
        if u.kind != "code":
            continue
        single = len(u.tokens) == 1 and u.tokens[0].type == tokenize.STRING
        if single and (prev is None or ((prev.starts_def or prev.starts_class) and u.indent > prev.indent)):
            u.is_docstring = True
            if prev is None:
                u.is_module_docstring = True
        prev = u


def link_units(units: list) -> None:
    prev = None
    for u in units:
        if u.kind != "code":
            continue
        u.after_decorator = bool(prev and prev.is_decorator and u.indent == prev.indent)
        prev = u


# ---------------------------------------------------------------------------
# Import sorting (owner's change 4)
# ---------------------------------------------------------------------------


def module_key(u: Unit) -> str:
    ts = u.tokens
    parts: list = []
    if ts[0].text == "import":
        k = 1
        while k < len(ts) and not (ts[k].type == tokenize.NAME and ts[k].text == "as"):
            if ts[k].type == tokenize.NAME:
                parts.append(ts[k].text)
            elif ts[k].type == tokenize.OP and ts[k].text == ".":
                parts.append(".")
            k += 1
    else:
        k = 1
        while k < len(ts) and not (ts[k].type == tokenize.NAME and ts[k].text == "import"):
            if ts[k].type == tokenize.NAME:
                parts.append(ts[k].text)
            elif ts[k].type == tokenize.OP and ts[k].text == ".":
                parts.append(".")
            k += 1
    return "".join(parts)


def sort_import_units(units: list) -> None:
    i = 0
    n = len(units)
    while i < n:
        u = units[i]
        if u.kind == "code" and (u.is_import or u.is_from) and not u.passthrough and not u.comment:
            j = i
            group: list = []
            while j < n:
                v = units[j]
                if v.kind == "code" and (v.is_import or v.is_from) and not v.passthrough and not v.comment:
                    group.append(v)
                    j += 1
                else:
                    break
            if len(group) >= 2:
                keys = [module_key(v) for v in group]
                if all(k and not k.startswith(".") for k in keys):
                    blocks = [v.lines for v in group]
                    order = sorted(
                        range(len(group)),
                        key=lambda idx: (
                            keys[idx] != "__future__",
                            group[idx].is_from,
                            keys[idx].lower(),
                        ),
                    )
                    for pos, src_idx in enumerate(order):
                        group[pos].lines = blocks[src_idx]
            i = j
        else:
            i += 1


# ---------------------------------------------------------------------------
# Assembly: blank line discipline
# ---------------------------------------------------------------------------


def required_blanks(prev, cur: Unit, pyi: bool):
    if prev is None:
        return 0
    if cur.after_decorator:
        return 0
    if cur.is_docstring:
        return 0
    if cur.is_cont:
        return 0
    if cur.indent > prev.indent:
        return 0
    if cur.starts_def or cur.starts_class or cur.is_decorator:
        if prev.is_module_docstring:
            return 1
        if cur.indent == 0:
            return 1 if pyi else 2
        return 1
    if prev.is_module_docstring:
        return 1
    return None


def cap_for(prev, indent: int, pyi: bool) -> int:
    if pyi:
        return 1
    if indent > 0 or (prev is not None and prev.indent > 0):
        return 1
    return 2


def assemble(units: list, pyi: bool) -> list:
    out: list = []
    prev_code = None
    pending = 0
    pending_pt = False
    floating = False
    i = 0
    n = len(units)
    while i < n:
        u = units[i]
        if u.kind == "blank":
            pending += 1
            if u.passthrough:
                pending_pt = True
            i += 1
            continue
        if u.kind == "comment":
            run = [u]
            j = i + 1
            while j < n and units[j].kind == "comment":
                run.append(units[j])
                j += 1
            gap_after = 0
            k = j
            while k < n and units[k].kind == "blank":
                gap_after += 1
                k += 1
            attached = k < n and units[k].kind == "code" and gap_after == 0
            if u.passthrough and pending_pt:
                actual = pending
            else:
                if attached:
                    req = required_blanks(prev_code, units[k], pyi)
                else:
                    req = None
                cap = cap_for(prev_code, run[0].indent, pyi)
                actual = req if req is not None else min(pending, cap)
                if prev_code is None:
                    actual = 0
            out.extend([""] * actual)
            for c in run:
                out.extend(c.lines)
            if attached:
                out.extend(units[k].lines)
                prev_code = units[k]
                floating = False
                pending = 0
                pending_pt = False
                i = k + 1
            else:
                # comments not glued to the following code "float": after
                # them, blank lines are only capped, never forced
                floating = True
                pending = 0
                pending_pt = False
                i = j
            continue
        # code unit
        if u.passthrough and pending_pt:
            actual = pending
        else:
            req = None if floating else required_blanks(prev_code, u, pyi)
            cap = cap_for(prev_code, u.indent, pyi)
            actual = req if req is not None else min(pending, cap)
            if prev_code is None:
                actual = 0
        out.extend([""] * actual)
        out.extend(u.lines)
        prev_code = u
        floating = False
        pending = 0
        pending_pt = False
        i += 1
    while out and out[-1] == "":
        out.pop()
    return out


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def scan_pragma_line_length(units: list):
    for u in units:
        if u.kind == "code":
            break
        if u.kind == "comment":
            m = RE_PRAGMA_LINE_LENGTH.search(u.comment)
            if m:
                value = int(m.group(1))
                if value > 0:
                    return value
    return None


def format_once(src: str, line_length, sort_imports: bool, pyi: bool) -> str:
    src_lines = src.split("\n")
    units = build_units(src, src_lines)
    width = line_length or scan_pragma_line_length(units) or DEFAULT_LINE_LENGTH
    link_units(units)
    detect_docstrings(units)
    for u in units:
        if u.kind == "code":
            if u.passthrough:
                u.lines = [src_lines[r] for r in range(u.raw_start - 1, u.raw_end)]
            elif u.is_docstring:
                u.lines = docstring_lines(u, width)
            else:
                u.lines = format_code_unit(u, width)
        elif u.kind == "comment":
            u.lines = [" " * u.indent + u.comment]
    if sort_imports:
        sort_import_units(units)
    out = assemble(units, pyi)
    return "\n".join(out) + ("\n" if out else "")


def format_source(
    src: str,
    line_length=None,
    sort_imports: bool = False,
    pyi: bool = False,
) -> str:
    """Format *src* and return the formatted source text.

    Guarantees (owner's change 5): the result parses with :mod:`ast` and is
    a fixed point of the formatter, or CannotFormat is raised and the
    caller should keep the original.
    """
    bom = False
    if src.startswith("\ufeff"):
        bom = True
        src = src[1:]
    src = src.replace("\r\n", "\n").replace("\r", "\n")
    try:
        ast.parse(src)
    except SyntaxError as e:
        raise CannotFormat(
            f"cannot parse: {e.msg} (line {e.lineno}, offset {e.offset})",
        ) from None
    result = src
    for _ in range(3):
        nxt = format_once(result, line_length, sort_imports, pyi)
        if nxt == result:
            try:
                ast.parse(nxt)
            except SyntaxError as e:
                raise CannotFormat(
                    f"produced unparseable output at line {e.lineno}: {e.msg}",
                ) from None
            if bom:
                nxt = "\ufeff" + nxt
            return nxt
        result = nxt
    raise CannotFormat("formatter did not reach a fixed point after 3 passes")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def diff_text(src: str, out: str, path: str) -> str:
    a = src.splitlines(keepends=True)
    b = out.splitlines(keepends=True)
    return "".join(difflib.unified_diff(a, b, fromfile=path, tofile=path))


def collect_targets(paths: list, pyi: bool) -> list:
    exts = {".py"}
    if pyi:
        exts.add(".pyi")
    out: list = []
    seen = set()
    for p in paths:
        if p == "-":
            out.append("-")
            continue
        if os.path.isfile(p):
            out.append(p)
            continue
        if os.path.isdir(p):
            for root, dirs, files in os.walk(p):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
                for f in sorted(files):
                    if os.path.splitext(f)[1] in exts:
                        full = os.path.join(root, f)
                        if full not in seen:
                            seen.add(full)
                            out.append(full)
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="pitchblack",
        description="The uncompromising single-file Python formatter.",
    )
    parser.add_argument(
        "files",
        nargs="*",
        help="files or directories; use - for stdin",
    )
    parser.add_argument(
        "-l",
        "--line-length",
        type=int,
        default=None,
        help="how many characters per line (default 88; a leading '# black: line-length N' comment overrides per file)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="do not write files, just report which would change",
    )
    parser.add_argument(
        "--diff",
        action="store_true",
        help="print a unified diff instead of rewriting files",
    )
    parser.add_argument(
        "--sort-imports",
        action="store_true",
        help="sort contiguous import runs (conservative, opt-in)",
    )
    parser.add_argument(
        "--pyi",
        action="store_true",
        help="also format .pyi stub files with stub blank-line rules",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="suppress progress output",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"pitchblack {__version__}",
    )
    args = parser.parse_args(argv)
    if not args.files:
        parser.error("no paths given; pass file(s), a directory, or -")
    targets = collect_targets(args.files, args.pyi)
    changed = failed = unchanged = 0
    report_stream = sys.stdout
    for path in targets:
        is_stdin = path == "-"
        if is_stdin:
            src = sys.stdin.read()
            display = "-"
        else:
            try:
                with open(path, encoding="utf-8") as fh:
                    src = fh.read()
            except (OSError, UnicodeError) as e:
                print(f"error: cannot read {path}: {e}", file=sys.stderr)
                failed += 1
                continue
            display = path
        try:
            out = format_source(
                src,
                line_length=args.line_length,
                sort_imports=args.sort_imports,
                pyi=args.pyi or path.endswith(".pyi"),
            )
        except CannotFormat as e:
            print(f"error: cannot format {display}: {e}", file=sys.stderr)
            failed += 1
            continue
        except Exception as e:  # safety net, owner's change 5
            print(
                f"error: internal error while formatting {display}: {type(e).__name__}: {e}",
                file=sys.stderr,
            )
            failed += 1
            continue
        if out != src:
            changed += 1
            if args.diff:
                sys.stdout.write(diff_text(src, out, display))
            elif not args.check:
                if is_stdin:
                    sys.stdout.write(out)
                else:
                    with open(path, "w", encoding="utf-8", newline="\n") as fh:
                        fh.write(out)
            if not args.quiet and not args.diff:
                verb = "would reformat" if args.check else "reformatted"
                stream = sys.stderr if is_stdin and not args.check else sys.stdout
                print(f"{verb} {display}", file=stream)
        else:
            unchanged += 1
            if is_stdin and not args.check and not args.diff:
                sys.stdout.write(out)
    if not args.quiet and not args.diff:
        if args.check:
            print(
                f"{changed} file(s) would be reformatted, {unchanged} file(s) left unchanged.",
            )
        else:
            print(
                f"{changed} file(s) reformatted, {unchanged} file(s) left unchanged.",
            )
    if failed:
        return 123
    if args.check and changed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
