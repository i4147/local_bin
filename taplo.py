#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: taplo.py, a single-file TOML formatter CLI (Taplo clone).

PURPOSE & SCOPE
- Implement taplo_format.py v1.0.0: a self-contained TOML formatter that parses TOML with a
  hand-written recursive-descent parser into a lightweight AST, re-renders it with configurable
  indentation/alignment/array-layout options, validates that the data is unchanged (tomllib or
  tomli; falls back to parse-only checks), and rewrites files atomically. It supports file
  trees, explicit files, stdin, --check/--diff modes, parallel workers and a --self-test.

CLI SURFACE (exact; prog "taplo_format.py"; description "Format TOML files (a single-file
Taplo formatter clone)."; epilog "With no PATH given, every *.toml file below the current
directory is formatted in place.")
- paths: nargs="*", default [], help "files or directories (default: .; '-' reads stdin)".
- --check: do not write, exit 2 when a file would change. --diff: print a unified diff
  instead of writing. --stdin: read from stdin, write result to stdout.
- -j/--workers/--jobs (dest workers, int, default 0): parallel workers (default: cpu count).
- --exclude GLOB: action append, default [] - skip files matching GLOB or directory name.
- --indent/--indent-width (dest indent, int, default 2): "indent width (default: 2, use 0 for
  tabs)"; --indent-tabs: indent with tabs.
- --no-align-entries; --no-align-comments; --allowed-blank-lines N (default 2);
  --column-width N (default 80, max width for collapsing arrays); --inline-width N (default
  80, width above which single-line arrays expand).
- --no-array-trailing-comma; --no-array-auto-expand; --no-array-auto-collapse;
  --no-compact-arrays (empty arrays render as "[ ]"); --compact-inline-tables (inline tables
  render as "{a = 1}" instead of "{ a = 1 }").
- --indent-tables (indent nested tables and their entries); --indent-entries (indent entries
  inside tables); --reorder-keys (alphabetically sort the keys of every table).
- --crlf (default None = auto-detect from source); --lf (forces LF); --no-trailing-newline;
  --no-semantic-check (skip the parsed-data equality check); --no-validate (skip all tomllib
  safety checks); --self-test; -q/--quiet (only show errors).
- -V/--version: "taplo_format.py 1.0.0".
- Exit codes: 0 ok; 1 on any per-file/stdin error or bad root; 2 when --check found changes;
  130 on KeyboardInterrupt (caught in the '__main__' guard).
- Options mapping (build_options): indent string is chr(9) when --indent-tabs or indent <= 0
  else indent spaces; every --no-X flag negates its Options default.

OPTIONS DATATYPE
- @dataclass Options with fields (defaults): indent "  " (two spaces), align_entries True,
  align_comments True, allowed_blank_lines 2, column_width 80, inline_width 80,
  array_trailing_comma True, array_auto_expand True, array_auto_collapse True,
  compact_arrays True, compact_inline_tables False, indent_tables False, indent_entries
  False, reorder_keys False, trailing_newline True, crlf Optional[bool] = None (auto),
  no_semantic_check False, validate True; plus a read-only property indent_string returning
  indent (v1 spelling).

PARSER
- Recursion over a normalized source string (all CRLF/CR converted to LF before parsing).
  Parser(src) tracks an index; errors raise FormatError("line %d, column %d: %s") computed
  from LF counts. ParseError is a module-level alias of FormatError.
- Top-level parse() produces a flat item list: Blank(count) runs, Comment(text) (without the
  leading '#'), Table(keys, array, comment) for [table]/[[array-of-tables]] headers, and
  Entry(keys, value, comment) for key = value lines; each entry/table may carry a trailing
  comment; expect_eol enforces the line end.
- Keys: dotted paths of Key(raw, content, quoted); bare keys use [A-Za-z0-9_-]+; quoted keys
  (basic or literal, single-line only) are unquoted in the render when their content is bare.
- Values: Str(raw, text, multiline, delim, indent) - single-line basic/literal strings (with
  escape skipping only in basic strings) and triple-delimiter multi-line strings (a run of 5+
  quotes is not a terminator; the terminator is the first 3-quote run of length < 5); Array
  (open_comment, elems, newline, trailing_comma) where elems are ("v", value) plus ("c",
  comment) standalone lines and ("t", comment) same-line trailing comments; a comment before
  the first element on the '[' line becomes open_comment; commas must follow a value;
  InlineTable(pairs) with 'k = v' pairs, commas between, no trailing comma; Scalar(text,
  kind) via classify_scalar.
- classify_scalar(text): "bool" for true/false; "datetime" via regexes allowing
  YYYY-MM-DD, optional 'T'/'t'/' ' + HH:MM:SS(.frac)? and Z/z/+HH:MM offsets, and local
  times HH:MM:SS(.frac)?; "number" via INT (sign, hex/octal/binary/underscored decimals) and
  FLOAT (underscores, exponents, leading-dot forms, inf, nan); anything else raises
  FormatError("invalid value %r"). A leading '+' is stripped from numbers. A date followed
  by a space and a digit is re-scanned as one datetime token (space separator).

RENDERER
- format_toml(source, opts=None) -> str: normalize line endings, parse, layout with LF joins,
  append a trailing LF when opts.trailing_newline and the text is non-empty, then convert to
  CRLF when opts.crlf is True or (None and the original source contained CRLF).
- layout walks the item list keeping a current run of entries/comments and the depth (number
  of key parts) of the enclosing table header: blanks are capped at opts.allowed_blank_lines
  and suppressed immediately after a table header (any comment or entry ends suppression);
  table headers render as '['/'[[' + keys_repr + ']'/']]]' with an optional two-space
  fmt_comment; header indent and entry indent are indent*(depth-1) under indent_tables, one
  indent under indent_entries (entries only), else empty.
- flush_run renders one run: entries render "keys = value" (or multi-line arrays/strings);
  entry alignment pads keys to the longest key in the run (only when align_entries, more than
  one entry, and the max length <= 60); comment alignment computes a common column from the
  last-line lengths (+2) capped at 100 and pads with spaces, else two spaces before the
  comment; standalone comments indent to the alignment column (or the entry indent).
  reorder_keys sorts entries case-insensitively by their key contents, each entry keeping its
  preceding comments; comments that precede the first entry or follow the last are emitted
  after the sorted entries.
- fmt_comment(text): rstrip; blank -> '#'; a leading space/tab is kept after '#'; a leading
  alphanumeric or '_' gets one space after '#'; other leading characters are kept as-is.
- Arrays: choose_inline decides single-line vs expanded - an array with open_comment or any
  comment element cannot inline; a multi-line array collapses only when array_auto_collapse
  and the total line fits column_width; a single-line array expands only when
  array_auto_expand and it exceeds inline_width. Expanded arrays: '[' head (plus two-space
  open comment), elements each on their own line at one deeper indent with a trailing comma
  (dropped on the last value when array_trailing_comma is False), 't' comments appended to
  the previous element line after two spaces, 'c' comments on their own line, nested
  non-inline arrays recursed, and the closing ']' at the entry indent. Multi-line strings
  inside arrays keep content and closing delimiter verbatim; the comma goes after the closing
  delimiter.
- render_inline renders scalars/strings (never multi-line)/arrays/inline tables on one line
  ("[]" / "[ ]" and "{}" / "{ }" per the compact flags); render_inline_or_fail raises
  FormatError("value cannot be represented on a single line") when a value cannot.

VALIDATION
- tomllib import with fallback chain: tomllib, then tomli as tomllib, else None (parse-only).
- validate(text, opts, want_data=False): always re-parse with the built-in Parser; when
  tomllib is available also tomllib.loads and return the data when wanted.
- semantic_equal(a, b): strict equality - bool never equals int (True vs 1 differ), int/float
  may cross-compare, dicts compare by key set and recursively, lists by length and pairwise,
  floats compare by repr (so nan equals itself) or ==.
- format_and_validate(source, opts=None): format, then when opts.validate and tomllib exist
  compare tomllib.loads of input and output, raising ValueError("input is not valid TOML:
  %s"), ValueError("formatted output is not valid TOML (refusing to write): %s") or
  ValueError("formatted output changed the data (refusing to write)").

FILES & PROCESSING
- collect_files(roots, extra_excludes): explicit files are accepted regardless of suffix;
  directory roots walk via _scandir_glob(path, '*', recursive=True) keeping only *.toml
  files whose relative path avoids SKIP_DIRS (.git .hg .svn .bzr node_modules
  bower_components .venv venv env .env __pycache__ .mypy_cache .pytest_cache .ruff_cache
  .tox .nox dist build target .idea .vscode .eggs _build site-packages); excludes match the
  posix relative path, the file name, any single path component (plain directory names), or
  the path relative to the root; a missing root raises FormatError("no such file or
  directory: %s"); results dedupe by resolved path and sort by posix path. iter_toml_files
  is a v1-compatible wrapper.
- _scandir_glob(root, pattern, *, recursive=False): os.scandir-based drop-in for
  Path.glob/rglob (same wildcard semantics, dotfiles matched, '**' whole-component only,
  symlinked directories not followed; NotImplementedError for absolute patterns, ValueError
  for empty non-recursive patterns).
- Report(path, status, message="", changed=False, diff="") dataclass; process_file((path_str,
  opts, mode)) reads bytes and decodes utf-8-sig (BOM stripped; UnicodeDecodeError ->
  "not valid UTF-8: %s"); with opts.validate the input is validated first ("invalid TOML,
  not formatting: %s"), then formatted and re-validated including the semantic check
  ("formatted document is not data-identical to the original"; outer message "validation
  failed, file left untouched: %s"); check mode returns "needs-format"/"clean" (+ diff);
  unchanged files return "unchanged"; diff mode returns "diff" (+ diff); write mode writes
  atomically: temp file named "{name}.taplo-tmp" in the same directory, write UTF-8 bytes,
  chmod to the original mode (OSError suppressed), os.replace; failure cleans up the temp
  file and reports "could not write: %s"; success reports "formatted".
- make_diff(before, after, name): difflib.unified_diff with fromfile "a/{name}" and tofile
  "b/{name}". describe(report) prints a 10-character status label (formatted / unchanged /
  clean / would fix / diff / error, each padded) with colors 32/36/36/33/33/31 followed by
  the path and " -- {message}". supports_color(): stdout isatty and NO_COLOR unset; paint
  wraps with chr(27) ANSI codes.

MAIN FLOW
- main(argv=None): parse args, build Options; --self-test runs self_test(opts) and returns
  its code; when tomllib is None print "note: tomllib/tomli not available, falling back to
  the built-in parser for validation" to stderr. --stdin (or '-' among paths) reads stdin,
  validates and formats (errors print "error: %s" and exit 1), writes the result to stdout.
  Otherwise roots default to ["."]; collect_files errors print "error: %s" and exit 1; no
  files prints "no TOML files found in {roots}" (unless quiet) and exits 0. Mode is
  check/diff/write; tasks are (str(path), opts, mode) tuples; workers = args.workers or
  os.cpu_count() clamped to [1, len(tasks)]; a multiprocessing.Pool with imap_unordered when
  more than one worker, else serial. Per report: errors and changes counted; quiet hides
  everything except "error" and "needs-format"; the describe line and (for diff/check) the
  diff are printed. Summary (unless quiet): "{N} file(s): {C} changed, {K} clean, {E}
  error(s)" painted bold. Exit 1 when errors, 2 when --check and changes, else 0.
- '__main__' guard: SystemExit(main()) with KeyboardInterrupt mapped to exit code 130.

SELF-TEST
- self_test(opts) -> int: run a table of fixed (source, expected) format_toml cases covering:
  simple entries; array collapsing "[1, 2, 3]"; blank-line caps (4 blanks -> 2 kept with
  "[a.c]" headers intact); inline comments preserved; wrapped arrays joined; entry alignment
  ('bb = 1' / 'a  = 2' inside a table); inline tables; space-separated datetimes; quoted-key
  unquoting ('"left-pad"' -> left-pad); empty array compaction to '[]'; empty inline table
  expansion to '{ }'; same-line array comments ('1,  # one' alignment); empty input; CRLF
  preserved; 1 and 2 blank lines preserved; a leading comment line preserved; multi-line
  strings round-tripped both with and without a leading newline in the body. Then four
  option-specific checks: trailing_newline=False drops the final newline; reorder_keys sorts
  ('[t]' case with aligned 'a'/'bb'); indent_tables renders '  [a.b]' plus indented entries;
  indent_entries indents entries by one unit. Finally format the built-in SAMPLE document
  (a deliberately messy TOML exercising inline comments, misaligned strings under
  [owner.name], a quoted key, an empty array, a wrapped array, a long array, an inline
  table, a triple-quoted multi-line string and a [server] table with an underscored int and
  a bool), validate it, assert idempotence ("FAIL idempotence: formatting SAMPLE twice
  changed it" on failure), print the formatted sample and "--- {N} failure(s) ---"; return 1
  when any check failed else 0. Each failed case prints its label plus repr() of input,
  output and expected.

PUBLIC INTERFACE (pin exactly)
- __version__ = "1.0.0"; CR = chr(13); LF = chr(10); CRLF; ParseError = FormatError;
  BARE_KEY_CHARS; WS; DATETIME_RE; LOCAL_TIME_RE; INT_RE; FLOAT_RE; SKIP_DIRS; SAMPLE.
- Functions: classify_scalar(text) -> str; is_bare(text) -> bool; key_repr(key) -> str;
  keys_repr(keys) -> str; fmt_comment(text) -> str; render_inline(value, opts) ->
  Optional[str]; choose_inline(arr, prefix_len, opts) -> bool; _reindent(line, delta);
  multiline_string_parts(value, indent_str, opts) -> (first, middle, closing);
  render_inline_or_fail(value, opts) -> str; multiline_string_lines(value, indent_str, opts,
  suffix) -> list[str]; array_lines(arr, indent_str, opts) -> list[str];
  render_entry_parts(entry, indent_str, opts) -> (keys, first, middle, closing);
  attach_comment(line, comment, col) -> str; reorder_parts(parts) -> list[dict];
  flush_run(run, indent_str, opts, out); layout(items, opts) -> str; format_toml(source,
  opts=None) -> str; validate(text, opts, want_data=False) -> Any; semantic_equal(a, b) ->
  bool; format_and_validate(source, opts=None) -> str; collect_files(roots,
  extra_excludes) -> list[Path]; iter_toml_files(paths, excludes) -> list[Path]; make_diff(
  before, after, name) -> str; process_file(task) -> Report; supports_color() -> bool;
  paint(text, code) -> str; describe(report) -> str; self_test(opts) -> int;
  build_arg_parser() -> argparse.ArgumentParser; build_options(args) -> Options;
  main(argv: Optional[list[str]] = None) -> int.
- Dataclasses: Options (with indent_string property), Key(raw, content, quoted), Scalar(text,
  kind), Str(raw, text, multiline, delim, indent), Array(open_comment, elems, newline,
  trailing_comma), InlineTable(pairs), Blank(count), Comment(text), Table(keys, array,
  comment), Entry(keys, value, comment), Report(path, status, message, changed, diff).
- class Parser with __init__(src), error(msg, pos=None), eof, cur, at(s), skip_spaces,
  skip_blank_and_ws, read_comment, expect_eol, parse, parse_table, parse_entry,
  parse_key_path, parse_key_part, parse_value, parse_string(allow_key=False), parse_array,
  parse_inline_table, parse_scalar.

EDGE CASES & ERROR HANDLING
- BOM stripped on read (utf-8-sig); output written as UTF-8; a lone CR or CRLF input is
  normalized to LF for parsing and re-emitted as CRLF only when the source had CRLF (or
  --crlf); --lf forces LF.
- Validation failures never modify the file; atomic replace preserves the file mode; the
  temp file is removed on failure.
- Empty input formats to empty output; a file that formats to itself reports "unchanged";
  --check exits 2 when anything would change; --diff prints instead of writing.
- Explicitly named files are formatted whatever their suffix; only *.toml is discovered in
  directory walks; excludes accept globs and bare directory names.

NON-FUNCTIONAL
- Preserve the Termux shebang '#!/data/data/com.termux/files/usr/bin/env python' as line 1.
- Stdlib only besides the optional tomli backport; Python 3.11+ (from __future__ import
  annotations); workers via multiprocessing.Pool over (path, Options, mode) tuples (Options
  must stay picklable); deterministic output and ordering (sorted discovery, sorted parts)."""

from __future__ import annotations
import argparse
import contextlib
import dataclasses
import difflib
import fnmatch
from fnmatch import translate
import os
from pathlib import Path
import re
import sys
import textwrap
from typing import TYPE_CHECKING, Any, Optional


if TYPE_CHECKING:
    from collections.abc import Iterator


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


__version__: str = "1.0.0"

try:
    import tomllib
except ModuleNotFoundError:
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

# Line-ending constants (avoid literal CR characters in the source).
CR = chr(13)
LF = chr(10)
CRLF: str = CR + LF


class FormatError(Exception):
    pass


# v1 called the parse error ``ParseError``.
ParseError = FormatError


# --------------------------------------------------------------------------
# Options
# --------------------------------------------------------------------------


@dataclasses.dataclass
class Options:
    indent: str = "  "
    align_entries: bool = True
    align_comments: bool = True
    allowed_blank_lines: int = 2
    column_width: int = 80
    inline_width: int = 80
    array_trailing_comma: bool = True
    array_auto_expand: bool = True
    array_auto_collapse: bool = True
    compact_arrays: bool = True
    compact_inline_tables: bool = False
    indent_tables: bool = False
    indent_entries: bool = False
    reorder_keys: bool = False
    trailing_newline: bool = True  # v1 only; v2/v3 always added one
    crlf: Optional[bool] = None  # None = auto-detect from the source
    no_semantic_check: bool = False  # v2/v3: parse-check but skip data equality
    validate: bool = True  # v1: False skips all tomllib safety checks

    @property
    def indent_string(self) -> str:
        """v1 spelling of ``indent``."""
        return self.indent


# --------------------------------------------------------------------------
# AST nodes
# --------------------------------------------------------------------------


@dataclasses.dataclass
class Key:
    raw: str
    content: str
    quoted: bool


@dataclasses.dataclass
class Scalar:
    text: str
    kind: str


@dataclasses.dataclass
class Str:
    raw: str
    text: str
    multiline: bool
    delim: str
    indent: int


@dataclasses.dataclass
class Array:
    open_comment: Optional[str]
    elems: list[tuple[str, Any]]
    newline: bool
    trailing_comma: bool


@dataclasses.dataclass
class InlineTable:
    pairs: list[tuple[list[Key], Any]]


@dataclasses.dataclass
class Blank:
    count: int


@dataclasses.dataclass
class Comment:
    text: str


@dataclasses.dataclass
class Table:
    keys: list[Key]
    array: bool
    comment: Optional[str]


@dataclasses.dataclass
class Entry:
    keys: list[Key]
    value: Any
    comment: Optional[str]


BARE_KEY_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
WS: str = " \t"

DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([Tt ]\d{2}:\d{2}:\d{2}(\.\d+)?([Zz]|[+-]\d{2}:\d{2})?)?$")
LOCAL_TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2}(\.\d+)?$")
INT_RE = re.compile(r"^[+-]?(0[xX][0-9a-fA-F_]+|0[oO][0-7_]+|0[bB][01_]+|\d(_?\d)*)$")
FLOAT_RE = re.compile(
    r"^[+-]?(" r"\d(_?\d)*(\.\d(_?\d)*)?([eE][+-]?\d(_?\d)*)?" r"|\.\d(_?\d)*([eE][+-]?\d(_?\d)*)?" r"|inf|nan" r")$"
)


# --------------------------------------------------------------------------
# Parser (v2/v3)
# --------------------------------------------------------------------------


class Parser:
    def __init__(self, src: str) -> None:
        self.src = src
        self.n = len(src)
        self.i = 0

    def error(self, msg: str, pos: Optional[int] = None) -> "FormatError":
        p = self.i if pos is None else pos
        line = self.src.count(LF, 0, p) + 1
        col = p - (self.src.rfind(LF, 0, p) + 1) + 1
        return FormatError("line %d, column %d: %s" % (line, col, msg))

    def eof(self) -> bool:
        return self.i >= self.n

    def cur(self) -> str:
        return self.src[self.i] if self.i < self.n else ""

    def at(self, s: str) -> bool:
        return self.src.startswith(s, self.i)

    def skip_spaces(self) -> None:
        while not self.eof() and self.src[self.i] in WS:
            self.i += 1

    def skip_blank_and_ws(self) -> int:
        # Count blank lines.  Every line terminator encountered here is
        # a blank line, because the previous token (entry / table /
        # comment) has already consumed its own terminator.  The v2/v3
        # version only counted a terminator when the *next* character
        # was also a terminator, under-counting by one (1 blank line
        # became 0, 2 became 1, breaking idempotence).
        blanks = 0
        while not self.eof():
            c = self.src[self.i]
            if c in WS:
                self.i += 1
                continue
            if c == CR and self.i + 1 < self.n and self.src[self.i + 1] == LF:
                self.i += 2
                blanks += 1
                continue
            if c in LF:
                self.i += 1
                blanks += 1
                continue
            break
        return blanks

    def read_comment(self) -> str:
        self.i += 1
        start = self.i
        while not self.eof() and self.src[self.i] not in LF:
            self.i += 1
        return self.src[start : self.i]

    def expect_eol(self) -> None:
        self.skip_spaces()
        if self.eof():
            return
        c = self.cur()
        if c in LF:
            if c == CR and self.i + 1 < self.n and self.src[self.i + 1] == LF:
                self.i += 2
            else:
                self.i += 1
            return
        raise self.error("expected end of line, found %r" % c)

    def parse(self) -> list[Any]:
        items: list[Any] = []
        while True:
            blanks = self.skip_blank_and_ws()
            if blanks:
                items.append(Blank(blanks))
            if self.eof():
                break
            c = self.cur()
            if c == "#":
                items.append(Comment(self.read_comment()))
                # Consume the comment line's terminator, like
                # expect_eol() does for entries/tables, so blank-line
                # counting after a comment is consistent.
                if not self.eof() and self.cur() in LF:
                    if self.cur() == CR and self.i + 1 < self.n and self.src[self.i + 1] == LF:
                        self.i += 2
                    else:
                        self.i += 1
            elif c == "[":
                items.append(self.parse_table())
            else:
                items.append(self.parse_entry())
        return items

    def parse_table(self) -> Table:
        self.i += 1
        array = False
        if self.cur() == "[":
            array = True
            self.i += 1
        keys = self.parse_key_path()
        self.skip_spaces()
        if self.cur() != "]":
            msg = "expected ']' to close the table header"
            raise self.error(msg)
        self.i += 1
        if array:
            if self.cur() != "]":
                msg = "expected ']]' to close the array-of-tables header"
                raise self.error(msg)
            self.i += 1
        self.skip_spaces()
        comment = None
        if self.cur() == "#":
            comment = self.read_comment()
        self.expect_eol()
        return Table(keys=keys, array=array, comment=comment)

    def parse_entry(self) -> Entry:
        keys = self.parse_key_path()
        self.skip_spaces()
        if self.cur() != "=":
            raise self.error("expected '=' after key %r" % ".".join(k.raw for k in keys))
        self.i += 1
        self.skip_spaces()
        value = self.parse_value()
        self.skip_spaces()
        comment = None
        if self.cur() == "#":
            comment = self.read_comment()
        self.expect_eol()
        return Entry(keys=keys, value=value, comment=comment)

    def parse_key_path(self) -> list[Key]:
        keys = [self.parse_key_part()]
        while True:
            self.skip_spaces()
            if self.cur() == ".":
                self.i += 1
                self.skip_spaces()
                keys.append(self.parse_key_part())
                continue
            return keys

    def parse_key_part(self) -> Key:
        c = self.cur()
        if c in "\"'":
            value = self.parse_string(allow_key=True)
            if value.multiline:
                msg = "multi-line strings cannot be used as keys"
                raise self.error(msg)
            return Key(value.raw, value.text, True)
        start = self.i
        while not self.eof() and self.src[self.i] in BARE_KEY_CHARS:
            self.i += 1
        if self.i == start:
            raise self.error("expected a key, found %r" % (c or "end of file"))
        raw = self.src[start : self.i]
        return Key(raw, raw, False)

    def parse_value(self) -> Any:
        c = self.cur()
        if c == "":
            msg = "expected a value, found end of file"
            raise self.error(msg)
        if c in "\"'":
            return self.parse_string()
        if c == "[":
            return self.parse_array()
        if c == "{":
            return self.parse_inline_table()
        if c.isdigit() or c in "+-tfnTiInN":
            return self.parse_scalar()
        raise self.error("unexpected character %r, expected a value" % c)

    def parse_string(self, allow_key: bool = False) -> Str:
        quote = self.cur()
        start = self.i
        if self.at(quote * 3):
            delim = quote * 3
            self.i += 3
            j = self.i
            end = -1
            while j < self.n:
                if self.src[j : j + 3] == delim:
                    k = j
                    while k < self.n and self.src[k] == quote:
                        k += 1
                    run = k - j
                    if run >= 5:
                        j = j + (run - 3)
                        continue
                    end = j
                    break
                j += 1
            if end < 0:
                msg = "unterminated multi-line string"
                raise self.error(msg)
            content = self.src[self.i : end]
            self.i = end + 3
            raw = self.src[start : self.i]
            indent = start - (self.src.rfind(LF, 0, start) + 1)
            return Str(raw, content, True, delim, indent)
        self.i += 1
        j = self.i
        while True:
            if j >= self.n or self.src[j] in LF:
                msg = "unterminated string"
                raise self.error(msg)
            ch = self.src[j]
            if ch == "\\" and quote == '"':
                # Escape only exists in basic strings; a backslash in a
                # literal string is an ordinary character (v1 was right,
                # v2/v3 incorrectly rejected it).
                j += 2
                continue
            if ch == quote:
                break
            j += 1
        self.i = j + 1
        raw = self.src[start : self.i]
        return Str(raw, raw[1:-1], False, quote, start)

    def parse_array(self) -> Array:
        self.i += 1
        elems: list[tuple[str, Any]] = []
        saw_newline = False
        trailing_comma = False
        open_comment: Optional[str] = None
        while True:
            _start = self.i
            self.skip_blank_and_ws()
            # A newline was crossed if the skipped span contains one
            # (skip_blank_and_ws only counts *blank* lines, so check directly).
            if LF in self.src[_start : self.i] or CR in self.src[_start : self.i]:
                saw_newline = True
            if self.eof():
                msg = "unterminated array"
                raise self.error(msg)
            c = self.cur()
            if c == "#":
                text = self.read_comment()
                crossed_newline = LF in self.src[_start : self.i] or CR in self.src[_start : self.i]
                if open_comment is None and not saw_newline and not elems:
                    open_comment = text
                elif elems and elems[-1][0] == "v" and not crossed_newline:
                    # Comment on the same line as the previous value/comma:
                    # keep it trailing (v1 ArrayItem.comment behaviour).
                    elems.append(("t", text))
                else:
                    elems.append(("c", text))
                continue
            if c == "]":
                self.i += 1
                return Array(open_comment, elems, saw_newline, trailing_comma)
            if c == ",":
                if not elems or elems[-1][0] != "v":
                    msg = "unexpected ',' in array"
                    raise self.error(msg)
                self.i += 1
                trailing_comma = True
                continue
            value = self.parse_value()
            elems.append(("v", value))
            trailing_comma = False

    def parse_inline_table(self) -> InlineTable:
        self.i += 1
        pairs: list[tuple[list[Key], Any]] = []
        while True:
            self.skip_blank_and_ws()
            if self.eof():
                msg = "unterminated inline table"
                raise self.error(msg)
            c = self.cur()
            if c == "}":
                self.i += 1
                return InlineTable(pairs)
            if c == ",":
                msg = "unexpected ',' in inline table"
                raise self.error(msg)
            keys = self.parse_key_path()
            self.skip_spaces()
            if self.cur() != "=":
                msg = "expected '=' in inline table"
                raise self.error(msg)
            self.i += 1
            self.skip_spaces()
            pairs.append((keys, self.parse_value()))
            self.skip_spaces()
            if self.cur() == ",":
                self.i += 1
                continue

    def parse_scalar(self) -> Scalar:
        start = self.i
        while not self.eof():
            c = self.src[self.i]
            if c in ",]}#" or c in LF or c in WS:
                break
            self.i += 1
        text = self.src[start : self.i]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) and self.cur() == " ":
            nxt = self.src[self.i + 1 : self.i + 2]
            if nxt.isdigit():
                j = self.i + 1
                while j < self.n and self.src[j] not in ",]}#" + LF:
                    j += 1
                text = self.src[start:j]
                self.i = j
        kind = classify_scalar(text)
        if kind == "number" and text[:1] == "+":
            text = text[1:]
        return Scalar(text, kind)


def classify_scalar(text: str) -> str:
    t = text.strip()
    if t in ("true", "false"):
        return "bool"
    if DATETIME_RE.match(t) or LOCAL_TIME_RE.match(t):
        return "datetime"
    if INT_RE.match(t) or FLOAT_RE.match(t):
        return "number"
    raise FormatError("invalid value %r" % text)


# --------------------------------------------------------------------------
# Rendering (v2/v3)
# --------------------------------------------------------------------------


def is_bare(text: str) -> bool:
    return bool(text) and all(c in BARE_KEY_CHARS for c in text)


def key_repr(key: Key) -> str:
    if not key.quoted:
        return key.raw
    if is_bare(key.content):
        return key.content
    return key.raw


def keys_repr(keys: list[Key]) -> str:
    return ".".join(key_repr(k) for k in keys)


def fmt_comment(text: str) -> str:
    t = text.rstrip()
    if not t.strip():
        return "#"
    if t[0] in " \t":
        return "#" + t
    if t[0].isalnum() or t[0] == "_":
        return "# " + t
    return "#" + t


def render_inline(value: Any, opts: Options) -> Optional[str]:
    if isinstance(value, Scalar):
        return value.text
    if isinstance(value, Str):
        return None if value.multiline else value.raw
    if isinstance(value, Array):
        if value.open_comment:
            return None
        if not value.elems:
            return "[]" if opts.compact_arrays else "[ ]"
        parts: list[str] = []
        for kind, payload in value.elems:
            if kind in ("c", "t"):
                return None
            inner = render_inline(payload, opts)
            if inner is None:
                return None
            parts.append(inner)
        return "[" + ", ".join(parts) + "]"
    if isinstance(value, InlineTable):
        if not value.pairs:
            return "{}" if opts.compact_inline_tables else "{ }"
        parts = []
        for keys, payload in value.pairs:
            inner = render_inline(payload, opts)
            if inner is None:
                return None
            parts.append(keys_repr(keys) + " = " + inner)
        if opts.compact_inline_tables:
            return "{" + ", ".join(parts) + "}"
        return "{ " + ", ".join(parts) + " }"
    return None


def choose_inline(arr: Array, prefix_len: int, opts: Options) -> bool:
    if arr.open_comment or any(kind in ("c", "t") for kind, _ in arr.elems):
        return False
    inline = render_inline(arr, opts)
    if inline is None:
        return False
    total = prefix_len + len(inline)
    if arr.newline:
        return bool(opts.array_auto_collapse and total <= opts.column_width)
    return not (opts.array_auto_expand and total > opts.inline_width)


def _reindent(line: str, delta: int) -> str:
    if delta == 0 or not line:
        return line
    if delta > 0:
        return " " * delta + line
    spaces = len(line) - len(line.lstrip(" "))
    return line[min(-delta, spaces) :]


def multiline_string_parts(value: Str, indent_str: str, opts: Options) -> tuple[str, list[str], Optional[str]]:
    """Split a multi-line string into (first, middle, closing).

    Content lines after the first, and the closing line, are preserved
    *verbatim*.  Re-indenting them (v2/v3) changes the string's value:
    spaces before the closing delimiter and on content lines are part
    of the value, so adding ``indent_str`` to them corrupts data for
    indented entries and array elements (the semantic check would
    then refuse to write the file).  Only the first line gets the
    caller's indent, which is outside the string.

    ``closing`` is ``None`` only for a single-line body, where the
    delimiter is appended to ``first``.
    """
    text = value.text.replace(CRLF, LF).replace(CR, LF)
    body = text.split(LF)
    first = value.delim + body[0]
    if len(body) == 1:
        return first + value.delim, [], None
    middle = body[1:-1]
    closing = body[-1] + value.delim
    return first, middle, closing


def render_inline_or_fail(value: Any, opts: Options) -> str:
    rendered = render_inline(value, opts)
    if rendered is None:
        msg = "value cannot be represented on a single line"
        raise FormatError(msg)
    return rendered


def multiline_string_lines(value: Str, indent_str: str, opts: Options, suffix: str) -> list[str]:
    first, middle, closing = multiline_string_parts(value, indent_str, opts)
    # ``suffix`` (the array comma) belongs after the closing delimiter,
    # not after the opening line (v2/v3 put it on both, corrupting data).
    lines = [indent_str + first]
    lines.extend(middle)
    if closing is not None:
        lines.append(closing + suffix)
    else:
        lines[-1] = lines[-1] + suffix
    return lines


def array_lines(arr: Array, indent_str: str, opts: Options) -> list[str]:
    if not arr.elems:
        return ["[" + ("  " + fmt_comment(arr.open_comment) if arr.open_comment else ""), indent_str + "]"]
    unit = opts.indent
    inner = indent_str + unit
    head = "[" + ("  " + fmt_comment(arr.open_comment) if arr.open_comment else "")
    lines = [head]
    value_positions = [idx for idx, (kind, _) in enumerate(arr.elems) if kind == "v"]
    last_value = value_positions[-1] if value_positions else -1
    for idx, (kind, payload) in enumerate(arr.elems):
        if kind == "c":
            lines.append(inner + fmt_comment(payload))
            continue
        if kind == "t":
            # Trailing comment for the previous value: attach to its line.
            if lines:
                lines[-1] = lines[-1] + "  " + fmt_comment(payload)
            continue
        comma = ","
        if not opts.array_trailing_comma and idx == last_value:
            comma = ""
        if isinstance(payload, Str) and payload.multiline:
            lines.extend(multiline_string_lines(payload, inner, opts, comma))
            continue
        if isinstance(payload, Array) and not choose_inline(payload, len(inner), opts):
            sub = array_lines(payload, inner, opts)
            lines.append(inner + sub[0])
            lines.extend(sub[1:-1])
            lines.append(sub[-1] + comma)
            continue
        lines.append(inner + render_inline_or_fail(payload, opts) + comma)
    lines.append(indent_str + "]")
    return lines


def render_entry_parts(entry: Entry, indent_str: str, opts: Options) -> tuple[str, str, list[str], Optional[str]]:
    keys_str = keys_repr(entry.keys)
    value = entry.value
    if isinstance(value, Array):
        prefix = len(indent_str) + len(keys_str) + 3
        if choose_inline(value, prefix, opts):
            return keys_str, " = " + render_inline_or_fail(value, opts), [], None
        lines = array_lines(value, indent_str, opts)
        return keys_str, " = " + lines[0], lines[1:-1], lines[-1]
    if isinstance(value, Str) and value.multiline:
        first, middle, closing = multiline_string_parts(value, indent_str, opts)
        return keys_str, " = " + first, middle, closing
    return keys_str, " = " + render_inline_or_fail(value, opts), [], None


def attach_comment(line: str, comment: str, col: int) -> str:
    text = fmt_comment(comment)
    if col and len(line) < col:
        return line + " " * (col - len(line)) + text
    return line + "  " + text


def reorder_parts(parts: list[dict]) -> list[dict]:
    groups: list[tuple[list[dict], dict]] = []
    pending: list[dict] = []
    trailing: list[dict] = []
    for part in parts:
        if part["t"] == "c":
            if groups:
                pending.append(part)
            else:
                trailing.append(part)
        else:
            groups.append((pending, part))
            pending = []
    trailing.extend(pending)
    groups.sort(key=lambda g: [k.lower() for k in g[1]["sort"]])
    out: list[dict] = []
    for comments, part in groups:
        out.extend(comments)
        out.append(part)
    out.extend(trailing)
    return out


def flush_run(run: list[tuple[str, Any]], indent_str: str, opts: Options, out: list[str]) -> None:
    if not run:
        return
    parts: list[dict] = []
    for kind, obj in run:
        if kind == "c":
            parts.append({"t": "c", "text": fmt_comment(obj.text)})
            continue
        keys_str, first, middle, closing = render_entry_parts(obj, indent_str, opts)
        parts.append({
            "t": "e",
            "keys": keys_str,
            "first": first,
            "mid": middle,
            "tail": closing,
            "comment": obj.comment,
            "sort": [k.content for k in obj.keys],
        })
    if opts.reorder_keys:
        parts = reorder_parts(parts)
    entries = [p for p in parts if p["t"] == "e"]
    kmax = 0
    if opts.align_entries and len(entries) > 1:
        kmax = max(len(p["keys"]) for p in entries)
        if kmax > 60:
            kmax = 0
    col = 0
    if opts.align_comments:
        lengths = []
        for p in entries:
            if p["comment"]:
                pad = (kmax - len(p["keys"])) if kmax else 0
                if p["tail"] is not None:
                    lengths.append(len(p["tail"]) + pad)
                elif p["mid"]:
                    # Multi-line value whose closing delimiter is on the
                    # last content line: align to that line.
                    lengths.append(len(p["mid"][-1]))
                else:
                    lengths.append(len(indent_str) + len(p["keys"]) + pad + len(p["first"]))
        if lengths:
            # +2 so the longest line also gets two spaces before its
            # comment, matching attach_comment's unaligned fallback.
            candidate = max(lengths) + 2
            if candidate <= 100:
                col = candidate
    for p in parts:
        if p["t"] == "c":
            out.append((" " * col if col else indent_str) + p["text"])
            continue
        pad = (kmax - len(p["keys"])) if kmax else 0
        head = indent_str + p["keys"] + " " * pad + p["first"]
        lines = [head]
        lines.extend(p["mid"])
        if p["tail"] is not None:
            lines.append(p["tail"])
        if p["comment"]:
            lines[-1] = attach_comment(lines[-1], p["comment"], col)
        out.extend(lines)


def layout(items: list[Any], opts: Options) -> str:
    out: list[str] = []
    state = {"blank": 0, "suppress": False}
    run: list[tuple[str, Any]] = []
    current_depth = 0  # depth of the table the current run belongs to (v1)

    def entry_indent(depth: int) -> str:
        if opts.indent_tables:
            return opts.indent * max(0, depth - 1)
        if opts.indent_entries and depth > 0:
            return opts.indent
        return ""

    def header_indent(depth: int) -> str:
        if opts.indent_tables:
            return opts.indent * max(0, depth - 1)
        return ""

    def emit_blanks() -> None:
        if state["blank"] and out:
            allowed = max(0, opts.allowed_blank_lines)
            out.extend([""] * min(state["blank"], allowed))
        state["blank"] = 0

    def flush() -> None:
        nonlocal run
        flush_run(run, entry_indent(current_depth), opts, out)
        run = []

    for item in items:
        if isinstance(item, Blank):
            if state["suppress"]:
                state["suppress"] = False
                state["blank"] = 0
            else:
                state["blank"] = item.count
            continue
        if isinstance(item, Comment):
            if run and state["blank"]:
                flush()
                emit_blanks()
            run.append(("c", item))
            state["blank"] = 0
            # A comment is content: blanks after it are no longer
            # "immediately after the table header" (v2/v3 kept the
            # suppress flag set across entries, dropping later blanks).
            state["suppress"] = False
            continue
        if isinstance(item, Table):
            flush()
            emit_blanks()
            keys = keys_repr(item.keys)
            line = header_indent(len(item.keys)) + ("[[" if item.array else "[") + keys + ("]]" if item.array else "]")
            if item.comment:
                line += "  " + fmt_comment(item.comment)
            out.append(line)
            current_depth = len(item.keys)
            state["suppress"] = True
            continue
        if isinstance(item, Entry):
            if run and state["blank"]:
                flush()
                emit_blanks()
            run.append(("e", item))
            state["blank"] = 0
            state["suppress"] = False
            continue
    flush()
    return LF.join(out)


def format_toml(source: str, opts: Optional[Options] = None) -> str:
    opts = opts or Options()
    normalised = source.replace(CRLF, LF).replace(CR, LF)
    items = Parser(normalised).parse()
    text = layout(items, opts)
    if text and opts.trailing_newline:
        text += LF
    use_crlf = opts.crlf if opts.crlf is not None else (CRLF in source)
    if use_crlf:
        text = text.replace(LF, CRLF)
    return text


# --------------------------------------------------------------------------
# Validation (v2/v3 validate + v1 strict equality)
# --------------------------------------------------------------------------


def validate(text: str, opts: Options, want_data: bool = False) -> Any:
    Parser(text).parse()
    if tomllib is None:
        return None
    data = tomllib.loads(text)
    return data if want_data else None


def semantic_equal(a: Any, b: Any) -> bool:
    """Strict data equality (v1 ``_same_data``).

    ``bool`` must not compare equal to ``int`` (``True == 1`` in Python),
    ``int``/``float`` may cross-compare, and ``nan`` compares equal to
    itself via ``repr``.
    """
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if type(a) is not type(b):
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return a == b
        return False
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return False
        return all(semantic_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(semantic_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, float) and isinstance(b, float):
        return repr(a) == repr(b) or a == b
    return a == b


def format_and_validate(source: str, opts: Optional[Options] = None) -> str:
    """v1-compatible wrapper: format, then (optionally) prove data equality."""
    opts = opts or Options()
    result = format_toml(source, opts)
    if not opts.validate or tomllib is None:
        return result
    try:
        before = tomllib.loads(source)
    except Exception as exc:
        raise ValueError("input is not valid TOML: %s" % exc) from exc
    try:
        after = tomllib.loads(result)
    except Exception as exc:
        raise ValueError("formatted output is not valid TOML (refusing to write): %s" % exc) from exc
    if not semantic_equal(before, after):
        msg = "formatted output changed the data (refusing to write)"
        raise ValueError(msg)
    return result


# --------------------------------------------------------------------------
# File discovery (v2/v3 + v1 explicit-file behaviour)
# --------------------------------------------------------------------------

SKIP_DIRS: set[str] = {
    ".git",
    ".hg",
    ".svn",
    ".bzr",
    "node_modules",
    "bower_components",
    ".venv",
    "venv",
    "env",
    ".env",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    "dist",
    "build",
    "target",
    ".idea",
    ".vscode",
    ".eggs",
    "_build",
    "site-packages",
}


def collect_files(roots: list[str], extra_excludes: list[str]) -> list[Path]:
    found: list[Path] = []
    seen = set()
    for root in roots:
        path = Path(root)
        explicit_file = path.is_file()
        if explicit_file:
            candidates = [path]
        elif path.is_dir():
            candidates = [p for p in _scandir_glob(path, "*", recursive=True) if p.is_file()]
        else:
            raise FormatError("no such file or directory: %s" % path)
        for candidate in candidates:
            # Discovered files must be .toml; explicitly named files are
            # formatted regardless of suffix (v1 behaviour).
            if not explicit_file and candidate.suffix.lower() != ".toml":
                continue
            if not explicit_file:
                rel = candidate.relative_to(path)
                if any(part in SKIP_DIRS for part in rel.parts[:-1]):
                    continue
            rel_posix = candidate.as_posix()
            excluded = False
            for pattern in extra_excludes:
                if fnmatch.fnmatch(rel_posix, pattern) or fnmatch.fnmatch(candidate.name, pattern):
                    excluded = True
                    break
                # Plain directory names (v1 --exclude) match any path part.
                if any(fnmatch.fnmatch(part, pattern) for part in candidate.parts):
                    excluded = True
                    break
                if not explicit_file:
                    try:
                        rel_to_root = candidate.relative_to(path).as_posix()
                    except ValueError:
                        rel_to_root = ""
                    if rel_to_root and fnmatch.fnmatch(rel_to_root, pattern):
                        excluded = True
                        break
            if excluded:
                continue
            key = str(candidate.resolve()) if candidate.exists() else rel_posix
            if key in seen:
                continue
            seen.add(key)
            found.append(candidate)
    return sorted(found, key=lambda p: p.as_posix())


def iter_toml_files(paths: Any, excludes: Any) -> list[Path]:
    """v1-compatible wrapper around :func:`collect_files`."""
    return collect_files(list(paths), list(excludes))


# --------------------------------------------------------------------------
# Per-file processing (v2/v3 Report + v1 BOM / atomic write)
# --------------------------------------------------------------------------


@dataclasses.dataclass
class Report:
    path: str
    status: str
    message: str = ""
    changed: bool = False
    diff: str = ""


def make_diff(before: str, after: str, name: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True), after.splitlines(keepends=True), fromfile="a/" + name, tofile="b/" + name
        )
    )


def process_file(task: tuple[str, Options, str]) -> Report:
    path_str, opts, mode = task
    path = Path(path_str)
    try:
        # utf-8-sig strips a BOM if present (v1 read_text behaviour).
        original = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return Report(path_str, "error", "not valid UTF-8: %s" % exc)
    except OSError as exc:
        return Report(path_str, "error", str(exc))
    try:
        before_data = validate(original, opts, want_data=True) if opts.validate else None
    except Exception as exc:
        return Report(path_str, "error", "invalid TOML, not formatting: %s" % exc)
    try:
        formatted = format_toml(original, opts)
        if opts.validate:
            after_data = validate(formatted, opts, want_data=True)
            if not opts.no_semantic_check and tomllib is not None and before_data is not None:
                if not semantic_equal(before_data, after_data):
                    msg = "formatted document is not data-identical to the original"
                    raise FormatError(msg)
    except Exception as exc:
        return Report(path_str, "error", "validation failed, file left untouched: %s" % exc)
    changed = formatted != original
    diff = make_diff(original, formatted, path_str) if (changed and mode in ("check", "diff")) else ""
    if mode == "check":
        return Report(path_str, "needs-format" if changed else "clean", changed=changed, diff=diff)
    if not changed:
        return Report(path_str, "unchanged")
    if mode == "diff":
        return Report(path_str, "diff", changed=True, diff=diff)
    # Atomic write (v1): temp file in the same directory + os.replace,
    # preserving the original file mode where possible.
    tmp = path.with_name(path.name + ".taplo-tmp")
    try:
        tmp.write_bytes(formatted.encode("utf-8"))
        with contextlib.suppress(OSError):
            os.chmod(tmp, path.stat().st_mode)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)  # type: ignore[call-arg]
        except TypeError:  # very old Python without missing_ok
            with contextlib.suppress(OSError):
                tmp.unlink()
        except OSError:
            pass
        return Report(path_str, "error", "could not write: %s" % exc)
    return Report(path_str, "formatted", changed=True)


def supports_color() -> bool:
    return sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def paint(text: str, code: str) -> str:
    return "\x1b[%sm%s\x1b[0m" % (code, text) if supports_color() else text


def describe(report: Report) -> str:
    label, colour = {
        "formatted": ("formatted ", "32"),
        "unchanged": ("unchanged ", "36"),
        "clean": ("clean     ", "36"),
        "needs-format": ("would fix ", "33"),
        "diff": ("diff      ", "33"),
        "error": ("error     ", "31"),
    }.get(report.status, (report.status.ljust(10), "0"))
    line = "%s %s" % (paint(label, colour), report.path)
    if report.message:
        line += " -- " + report.message
    return line


# --------------------------------------------------------------------------
# Self-test (v2/v3 cases + v1/consolidation extras)
# --------------------------------------------------------------------------

SAMPLE: str = """#   a messy TOML document
title="taplo_format.py"   # inline comment



[owner.name]
first   =  "Ada"
second=    "Lovelace"

[dependencies]
"left-pad" = "1.3.0" # quoted key
tiny = [ ]
matrix = [ 1,2,
    3, ]
big = [ "aaaaaaaaaa", "bbbbbbbbbb", "cccccccccc", "dddddddddd", "eeeeeeeeee", "ffffffffff", "gggggggg" ]
inline = { a = 1, b = 2 }
multiline = '''
hello
'''
[server]
port = 8_000
enabled = true
"""


def self_test(opts: Options) -> int:

    # Consolidation extras:
    # Blank-line counting (1 and 2 blank lines must survive).
    # Multi-line string: no extra blank line before the delimiter.
    cases = [
        ("a = 1", "a = 1\n"),
        ("a = [1, 2, 3]\n", "a = [1, 2, 3]\n"),
        ("[a]\nb=1\n\n\n\n[a.c]\nd = 2", "[a]\nb = 1\n\n\n[a.c]\nd = 2\n"),
        ('x = "y"  # c\n', 'x = "y"  # c\n'),
        ("a = [\n  1,\n  2,\n]\n", "a = [1, 2]\n"),
        ("[t]\nbb = 1\na = 2\n", "[t]\nbb = 1\na  = 2\n"),
        ("k = { b = 1, a = 2 }\n", "k = { b = 1, a = 2 }\n"),
        ("d = 1979-05-27 07:32:00Z\n", "d = 1979-05-27 07:32:00Z\n"),
        ('"left-pad" = "1.3.0"\n', 'left-pad = "1.3.0"\n'),
        ("a = [ ]\n", "a = []\n"),
        ("a = {}\n", "a = { }\n"),
        ("a = [\n  1, # one\n  2,\n]\n", "a = [\n  1,  # one\n  2,\n]\n"),
        ("", ""),
        ("a = 1\r\n", "a = 1\r\n"),
        ("a = 1\n\n[b]\nc = 2\n", "a = 1\n\n[b]\nc = 2\n"),
        ("a = 1\n\n\n[b]\nc = 2\n", "a = 1\n\n\n[b]\nc = 2\n"),
        ("# hi\n\n[a]\nb = 1\n", "# hi\n\n[a]\nb = 1\n"),
        ("m = '''\nhello\n'''\n", "m = '''\nhello\n'''\n"),
        ("m = '''hello\nworld'''\n", "m = '''hello\nworld'''\n"),
    ]
    failures = 0

    def check(source: str, expected: str, o: Options, label: str = "") -> None:
        nonlocal failures
        got = format_toml(source, o)
        if got != expected:
            failures += 1
            print(
                textwrap.dedent(
                    """\
                    FAIL %s
                      in : %r
                      out: %r
                      exp: %r"""
                    % (label, source, got, expected)
                )
            )

    for source, expected in cases:
        check(source, expected, opts)

    # Option-specific behaviour (v1 trailing_newline, reorder, indent-tables).
    check("a = 1\n", "a = 1", dataclasses.replace(opts, trailing_newline=False), "no-trailing-newline")
    check("[t]\nbb = 1\na = 2\n", "[t]\na  = 2\nbb = 1\n", dataclasses.replace(opts, reorder_keys=True), "reorder-keys")
    check(
        "[a]\nx = 1\n[a.b]\ny = 2\n",
        "[a]\nx = 1\n  [a.b]\n  y = 2\n",
        dataclasses.replace(opts, indent_tables=True),
        "indent-tables",
    )
    check("[a]\nx = 1\n", "[a]\n  x = 1\n", dataclasses.replace(opts, indent_entries=True), "indent-entries")

    formatted = format_toml(SAMPLE, opts)
    validate(formatted, opts, want_data=True)
    if format_toml(formatted, opts) != formatted:
        failures += 1
        print("FAIL idempotence: formatting SAMPLE twice changed it")
    print(formatted)
    print("--- %d failure(s) ---" % failures)
    return 1 if failures else 0


# --------------------------------------------------------------------------
# CLI (v2/v3 + v1 aliases)
# --------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="taplo_format.py",
        description="Format TOML files (a single-file Taplo formatter clone).",
        epilog="With no PATH given, every *.toml file below the current directory is formatted in place.",
    )
    parser.add_argument("paths", nargs="*", default=[], help="files or directories (default: .; '-' reads stdin)")
    parser.add_argument("--check", action="store_true", help="do not write, exit 2 when a file would change")
    parser.add_argument("--diff", action="store_true", help="print a unified diff instead of writing")
    parser.add_argument("--stdin", action="store_true", help="read from stdin, write the result to stdout")
    parser.add_argument(
        "-j", "--workers", "--jobs", dest="workers", type=int, default=0, help="parallel workers (default: cpu count)"
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="skip files matching GLOB or directory name (repeatable)",
    )
    parser.add_argument(
        "--indent",
        "--indent-width",
        dest="indent",
        type=int,
        default=2,
        metavar="N",
        help="indent width (default: 2, use 0 for tabs)",
    )
    parser.add_argument("--indent-tabs", action="store_true", help="indent with tabs instead of spaces")
    parser.add_argument("--no-align-entries", action="store_true", help="do not align '=' inside a block")
    parser.add_argument("--no-align-comments", action="store_true", help="do not align trailing comments")
    parser.add_argument(
        "--allowed-blank-lines", type=int, default=2, metavar="N", help="maximum consecutive blank lines (default: 2)"
    )
    parser.add_argument(
        "--column-width", type=int, default=80, metavar="N", help="max line width for collapsing arrays (default: 80)"
    )
    parser.add_argument(
        "--inline-width",
        type=int,
        default=80,
        metavar="N",
        help="width above which single-line arrays expand (default: 80)",
    )
    parser.add_argument(
        "--no-array-trailing-comma", action="store_true", help="drop the trailing comma of multi-line arrays"
    )
    parser.add_argument("--no-array-auto-expand", action="store_true", help="never break a single-line array")
    parser.add_argument("--no-array-auto-collapse", action="store_true", help="never join a multi-line array")
    parser.add_argument("--no-compact-arrays", action="store_true", help="render empty arrays as [ ] instead of []")
    parser.add_argument(
        "--compact-inline-tables", action="store_true", help="render inline tables as {a = 1} instead of { a = 1 }"
    )
    parser.add_argument("--indent-tables", action="store_true", help="indent nested tables and their entries")
    parser.add_argument("--indent-entries", action="store_true", help="indent entries inside tables")
    parser.add_argument("--reorder-keys", action="store_true", help="alphabetically sort the keys of every table")
    parser.add_argument("--crlf", dest="crlf", action="store_true", default=None, help="always use CRLF line endings")
    parser.add_argument("--lf", dest="crlf", action="store_false", help="always use LF line endings")
    parser.add_argument("--no-trailing-newline", action="store_true", help="do not end the file with a newline")
    parser.add_argument("--no-semantic-check", action="store_true", help="skip the parsed-data equality check")
    parser.add_argument("--no-validate", action="store_true", help="skip all tomllib safety checks (v1 spelling)")
    parser.add_argument("--self-test", action="store_true", help="run the built-in test case and exit")
    parser.add_argument("-q", "--quiet", action="store_true", help="only show errors")
    parser.add_argument("-V", "--version", "--version", action="version", version="taplo_format.py %s" % __version__)
    return parser


def build_options(args: argparse.Namespace) -> Options:
    indent = "\t" if (args.indent_tabs or args.indent <= 0) else " " * args.indent
    return Options(
        indent=indent,
        align_entries=not args.no_align_entries,
        align_comments=not args.no_align_comments,
        allowed_blank_lines=args.allowed_blank_lines,
        column_width=args.column_width,
        inline_width=args.inline_width,
        array_trailing_comma=not args.no_array_trailing_comma,
        array_auto_expand=not args.no_array_auto_expand,
        array_auto_collapse=not args.no_array_auto_collapse,
        compact_arrays=not args.no_compact_arrays,
        compact_inline_tables=args.compact_inline_tables,
        indent_tables=args.indent_tables,
        indent_entries=args.indent_entries,
        reorder_keys=args.reorder_keys,
        trailing_newline=not args.no_trailing_newline,
        crlf=args.crlf,
        no_semantic_check=args.no_semantic_check,
        validate=not args.no_validate,
    )


def main(argv: Optional[list[str]] = None) -> int:
    import multiprocessing as mp

    args = build_arg_parser().parse_args(argv)
    opts = build_options(args)
    if args.self_test:
        return self_test(opts)
    if tomllib is None:
        print("note: tomllib/tomli not available, falling back to the built-in parser for validation", file=sys.stderr)
    if args.stdin or "-" in args.paths:
        source = sys.stdin.read()
        try:
            if opts.validate:
                validate(source, opts, want_data=True)
            formatted = format_toml(source, opts)
            if opts.validate:
                validate(formatted, opts, want_data=True)
        except Exception as exc:
            print("error: %s" % exc, file=sys.stderr)
            return 1
        sys.stdout.write(formatted)
        return 0
    roots = args.paths or ["."]
    try:
        files = collect_files(roots, args.exclude)
    except FormatError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    if not files:
        if not args.quiet:
            print("no TOML files found in %s" % ", ".join(roots))
        return 0
    mode = "check" if args.check else ("diff" if args.diff else "write")
    tasks = [(str(path), opts, mode) for path in files]
    workers = args.workers or (os.cpu_count() or 1)
    workers = max(1, min(workers, len(tasks)))
    reports: list[Report] = []
    errors = 0
    changes = 0

    def handle(report: Report) -> None:
        nonlocal errors, changes
        reports.append(report)
        if report.status == "error":
            errors += 1
        elif report.changed:
            changes += 1
        if args.quiet and report.status not in ("error", "needs-format"):
            return
        print(describe(report))
        if report.diff and (args.diff or args.check):
            sys.stdout.write(report.diff)

    if workers > 1:
        with mp.Pool(processes=workers) as pool:
            for report in pool.imap_unordered(process_file, tasks):
                handle(report)
    else:
        for task in tasks:
            handle(process_file(task))
    if not args.quiet:
        summary = "%d file(s): %d changed, %d clean, %d error(s)" % (
            len(reports),
            changes,
            len(reports) - changes - errors,
            errors,
        )
        print(paint(summary, "1"))
    if errors:
        return 1
    if args.check and changes:
        return 2
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
