#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: json2md.py, a CLI that converts JSON from files or stdin
into a GitHub-flavored Markdown table or bullet list, flattening nested objects into
columns with several array-handling modes.

PURPOSE & SCOPE
- Read JSON documents (from files, directories scanned recursively for *.json, or "-" for
  stdin), flatten nested objects into dot-separated column paths, optionally expand or
  join arrays, rename/exclude/sort columns, and render a Markdown table or list to
  stdout or an atomically written file.
- Dependencies: loguru (module load: logger.remove() then logger.add(sys.stderr,
  level=os.environ.get("LOGURU_LEVEL", "INFO"), format="<green>{time:HH:mm:ss}</green>
  | <level>{level: <8}</level> | <level>{message}</level>"); no records emitted during
  normal operation) and the shared helper module "dh" providing atomic_write(path, text,
  encoding=...) which writes text files atomically. Stdlib: argparse, fnmatch,
  fnmatch.translate, itertools.product, json, os, re, sys, pathlib.Path, typing
  (TYPE_CHECKING, Any, TextIO). Start with `from __future__ import annotations`;
  collections.abc Iterator/Sequence under `if TYPE_CHECKING:`.
- Shebang (first line above the docstring): the Termux env path
  /data/data/com.termux/files/usr/bin/env followed by "python".

PUBLIC INTERFACE (exact)
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  fast os.scandir-based drop-in for Path.glob()/rglob() with identical pattern semantics
  (*, ?, [...]; dotfiles matched; whole-component **; ** never enters symlinked
  directories). Absolute patterns raise NotImplementedError("Non-relative patterns are
  unsupported"); split on "/" dropping empty/"." parts; trailing "/" appends an empty
  part; recursive prepends "**"; non-recursive empty pattern raises
  ValueError(f"Unacceptable pattern: {pattern!r}"); "**" only as a whole component (else
  ValueError "Invalid pattern: '**' can only be an entire path component"); other parts
  matched with re.compile(fnmatch.translate(part)).match; depth-first walk; nothing
  yields when root is not a directory.
- def parse_header(value: str) -> tuple[str, str]: argparse type for --header; split on
  the first "="; both the path and the label must be non-empty or raise
  argparse.ArgumentTypeError("headers must use PATH=LABEL, for example user.name=User").
- def read_json(source: str) -> Any: json.load(sys.stdin) for "-", otherwise open the
  path in text mode UTF-8 and json.load it.
- def expand_arrays(value: Any, array_mode: str) -> list[Any]: with mode "expand", a
  list becomes the flat concatenation of expanding each item (an empty list yields one
  empty list); a dict becomes the cartesian product (itertools.product) of expanding
  each key's value, re-zipped into dicts (strict); any other value yields [value]. With
  modes "json"/"join" every value, lists included, yields [value] unchanged.
- def flatten_object(value: Any, *, separator: str, array_mode: str, prefix: str = '')
  -> dict[str, Any]: a dict recurses per key with path prefix + separator + key (or the
  bare key at the root); an EMPTY dict under a prefix maps that prefix to the empty
  dict itself; a non-dict under a prefix maps prefix -> value; a bare scalar at the top
  maps the literal key "value" to it.
- def make_rows(data: Any, *, separator: str, array_mode: str) -> list[dict[str, Any]]:
  a top-level list becomes one source item per element, anything else a single item;
  each item goes through expand_arrays then flatten_object (so -a expand multiplies
  rows).
- def stringify(value: Any, *, array_mode: str, null_text: str) -> str: None ->
  null_text; bool -> "true"/"false"; a list under mode "join" -> its items stringified
  (recursively with mode "json") joined by ", "; any dict or list -> compact
  json.dumps(ensure_ascii=False, separators=(",", ":")); everything else -> str(value)
  (so bare strings are unquoted).
- def escape_markdown_cell(value: str) -> str: backslash doubled, "|" escaped as
  backslash-pipe, then "\r\n", "\n" and "\r" each become the literal "<br>".
- def get_columns(rows: Sequence[dict[str, Any]], *, headers: dict[str, str], excludes:
  Sequence[str], sort_columns: bool) -> list[str]: union of row keys in first-seen
  order, dropping any column matching an exclude pattern via
  fnmatch.fnmatchcase(column, pattern); with sort_columns, sort by the displayed header
  (headers.get(column, column)) casefolded.
- def render_table(rows, columns, *, headers, array_mode, null_text, no_header) -> str:
  empty column list -> "". Cells are escape_markdown_cell(stringify(row.get(column),
  ...)) - a missing column stringifies as null_text. Unless no_header, emit the header
  row "| " + " | ".join(escaped header labels) + " |" (headers.get(column, column))
  and the alignment row "| " + " | ".join("---" per column) + " |". Then one row per
  record in the same pipe format. Join all lines with "\n".
- def render_list(rows, columns, *, headers, array_mode, null_text) -> str: per row,
  "- **Item {index}**" (1-based) followed by one two-space-indented bullet per column:
  "  - **{label}:** {value}" with label and value escaped like table cells.
- def resolve_sources(paths: Sequence[str]) -> tuple[list[str], list[str]]: "-" passes
  through; a directory contributes sorted _scandir_glob(path, "*.json", recursive=True);
  a file itself; anything else records the warning f"json2md: path not found: {path}".
  Deduplicate by resolved path string; return (source strings, warnings).
- def build_parser() -> argparse.ArgumentParser; def run(args: argparse.Namespace, *,
  stdout: TextIO) -> None; def main(argv: Sequence[str] | None = None) -> int.

CLI SURFACE
- description "Convert JSON from a file or stdin into a Markdown table or list."
- Positional paths (nargs="*", default ["."], help "JSON input file(s) or directories
  ('-' reads stdin; default: current directory, recursive)"); -o/--output (default
  None, help "write Markdown to this file instead of stdout"); -f/--format (choices
  ["table", "list"], default "table", help "output format (default: table)"); -a/
  --array-mode (choices ["json", "join", "expand"], default "json", help "how to
  display or handle arrays: compact JSON, join scalar values, or expand array items
  into rows (default: json)"); -s/--separator (default ".", help "separator used in
  flattened column paths (default: .)"); --header (append, type=parse_header,
  metavar "PATH=LABEL", help "rename a flattened column; may be supplied more than
  once"); -e/--exclude (append, metavar "GLOB", help "exclude columns matching a glob
  pattern; may be supplied more than once"); -S/--sort-columns (store_true, help "sort
  columns alphabetically by their displayed header"); -n/--no-header (store_true, help
  "omit the header and separator rows (table format only)"); -N/--null-text (default is
  the em dash chr(8212), help "text to use for JSON null values (default: " + em dash
  + ")").
- main(): parser.error("--separator cannot be empty") for an empty separator;
  parser.error("--no-header is only valid with --format table") otherwise; resolve
  sources and print every warning to stderr; no sources -> stderr
  "json-to-markdown: no input files found" and return 1; -o with more than one source
  -> parser.error("--output cannot be combined with multiple inputs"). Then for each
  source, set args.input and call run; (OSError, json.JSONDecodeError) prints
  f"json-to-markdown: {error}" to stderr and returns 1 (aborting remaining sources);
  otherwise return 0.
- run(): read the JSON, build headers dict from the --header pairs, make_rows, then
  get_columns, then render_table (honoring --no-header) or render_list. With -o write
  markdown + "\n" via dh.atomic_write(Path(args.output), ..., encoding="utf-8");
  otherwise stdout.write(markdown + "\n").
- Guard: raise SystemExit(main()).

EDGE CASES & NON-FUNCTIONAL
- A top-level scalar renders under the column name "value"; a top-level empty object
  produces no columns and therefore empty output (table) or items with no bullets
  (list).
- Missing cells in heterogeneous rows display as null_text (default em dash chr(8212)).
- Pipes, backslashes and newlines inside values are escaped so tables stay well-formed;
  "<br>" substitutes line breaks.
- Multiple inputs are converted one after another to stdout; stdin ("-" ) may appear
  among them; each conversion is independent.
- Output is deterministic for a given input and flag set; -o writes atomically via the
  shared helper; stdout writes are plain UTF-8 text."""

from __future__ import annotations
import argparse
import fnmatch
from fnmatch import translate
from itertools import product
import json
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any, TextIO

from dh import atomic_write
from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence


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


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)


def parse_header(value: str) -> tuple[str, str]:
    """Parse a --header argument in PATH=LABEL form."""
    path, separator, label = value.partition("=")
    if not separator or not path or not label:
        msg = "headers must use PATH=LABEL, for example user.name=User"
        raise argparse.ArgumentTypeError(msg)
    return path, label


def read_json(source: str) -> Any:
    """Read and decode JSON from a file or standard input."""
    if source == "-":
        return json.load(sys.stdin)
    with Path(source).open("r", encoding="utf-8") as file:
        return json.load(file)


def expand_arrays(value: Any, array_mode: str) -> list[Any]:
    """Expand arrays into multiple values, including arrays nested in objects."""

    if isinstance(value, list):
        if array_mode != "expand":
            return [value]
        if not value:
            return [[]]
        return [expanded for item in value for expanded in expand_arrays(item, array_mode)]
    if isinstance(value, dict):
        keys = list(value)
        expanded_values = [expand_arrays(value[key], array_mode) for key in keys]
        combinations: list[Any] = []
        for combination in product(*expanded_values):
            combinations.append(dict(zip(keys, combination, strict=True)))
        return combinations
    return [value]


def flatten_object(value: Any, *, separator: str, array_mode: str, prefix: str = "") -> dict[str, Any]:
    """Flatten nested objects into path/value pairs."""
    if isinstance(value, dict):
        flattened: dict[str, Any] = {}
        for key, child in value.items():
            path = f"{prefix}{separator}{key}" if prefix else str(key)
            flattened.update(flatten_object(child, separator=separator, array_mode=array_mode, prefix=path))
        if not value and prefix:
            flattened[prefix] = value
        return flattened
    if prefix:
        return {prefix: value}
    return {"value": value}


def make_rows(data: Any, *, separator: str, array_mode: str) -> list[dict[str, Any]]:
    """Turn a JSON value into rows, flattening objects and optionally expanding arrays."""
    source_items = data if isinstance(data, list) else [data]
    rows: list[dict[str, Any]] = []
    for item in source_items:
        for expanded in expand_arrays(item, array_mode):
            rows.append(flatten_object(expanded, separator=separator, array_mode=array_mode))
    return rows


def stringify(value: Any, *, array_mode: str, null_text: str) -> str:
    """Convert a JSON value into display text."""
    if value is None:
        return null_text
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list) and array_mode == "join":
        return ", ".join(stringify(item, array_mode="json", null_text=null_text) for item in value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def escape_markdown_cell(value: str) -> str:
    """Escape characters that would break a Markdown table cell."""
    return (
        value
        .replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\r\n", "<br>")
        .replace("\n", "<br>")
        .replace("\r", "<br>")
    )


def get_columns(
    rows: Sequence[dict[str, Any]], *, headers: dict[str, str], excludes: Sequence[str], sort_columns: bool
) -> list[str]:
    """Collect columns in first-seen order, optionally sorting and excluding them."""
    columns: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for column in row:
            if column not in seen and not any(fnmatch.fnmatchcase(column, pattern) for pattern in excludes):
                columns.append(column)
                seen.add(column)
    if sort_columns:
        columns.sort(key=lambda column: headers.get(column, column).casefold())
    return columns


def render_table(
    rows: Sequence[dict[str, Any]],
    columns: Sequence[str],
    *,
    headers: dict[str, str],
    array_mode: str,
    null_text: str,
    no_header: bool,
) -> str:
    """Render rows as a GitHub-flavored Markdown table."""
    if not columns:
        return ""

    def cell(row: dict[str, Any], column: str) -> str:
        value = stringify(row.get(column), array_mode=array_mode, null_text=null_text)
        return escape_markdown_cell(value)

    output: list[str] = []
    if not no_header:
        labels = [escape_markdown_cell(headers.get(column, column)) for column in columns]
        output.append("| " + " | ".join(labels) + " |")
        output.append("| " + " | ".join("---" for _ in columns) + " |")
    for row in rows:
        output.append("| " + " | ".join(cell(row, column) for column in columns) + " |")
    return "\n".join(output)


def render_list(
    rows: Sequence[dict[str, Any]], columns: Sequence[str], *, headers: dict[str, str], array_mode: str, null_text: str
) -> str:
    """Render each row as a Markdown bullet list."""
    output: list[str] = []
    for index, row in enumerate(rows, start=1):
        output.append(f"- **Item {index}**")
        for column in columns:
            label = escape_markdown_cell(headers.get(column, column))
            value = escape_markdown_cell(stringify(row.get(column), array_mode=array_mode, null_text=null_text))
            output.append(f"  - **{label}:** {value}")
    return "\n".join(output)


def resolve_sources(paths: Sequence[str]) -> tuple[list[str], list[str]]:
    """Expand path arguments into JSON files, preserving '-' for stdin."""
    sources: list[str] = []
    warnings: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        if raw == "-":
            sources.append("-")
            continue
        path = Path(raw).expanduser()
        if path.is_dir():
            candidates = sorted(_scandir_glob(path, "*.json", recursive=True))
        elif path.is_file():
            candidates = [path]
        else:
            warnings.append(f"json2md: path not found: {path}")
            continue
        for candidate in candidates:
            key = str(candidate.resolve())
            if key not in seen:
                seen.add(key)
                sources.append(str(candidate))
    return sources, warnings


def build_parser() -> argparse.ArgumentParser:
    """Create the command-line argument parser."""
    parser = argparse.ArgumentParser(description="Convert JSON from a file or stdin into a Markdown table or list.")
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        help="JSON input file(s) or directories ('-' reads stdin; default: current directory, recursive)",
    )
    parser.add_argument("-o", "--output", default=None, help="write Markdown to this file instead of stdout")
    parser.add_argument(
        "-f", "--format", choices=["table", "list"], default="table", help="output format (default: table)"
    )
    parser.add_argument(
        "-a",
        "--array-mode",
        choices=["json", "join", "expand"],
        default="json",
        help="how to display or handle arrays: compact JSON, join scalar values, or expand array items into rows (default: json)",
    )
    parser.add_argument("-s", "--separator", default=".", help="separator used in flattened column paths (default: .)")
    parser.add_argument(
        "--header",
        action="append",
        type=parse_header,
        default=[],
        metavar="PATH=LABEL",
        help="rename a flattened column; may be supplied more than once",
    )
    parser.add_argument(
        "-e",
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="exclude columns matching a glob pattern; may be supplied more than once",
    )
    parser.add_argument(
        "-S",
        "--sort-columns",
        action="store_true",
        default=False,
        help="sort columns alphabetically by their displayed header",
    )
    parser.add_argument(
        "-n",
        "--no-header",
        action="store_true",
        default=False,
        help="omit the header and separator rows (table format only)",
    )
    parser.add_argument("-N", "--null-text", default="—", help="text to use for JSON null values (default: —)")
    return parser


def run(args: argparse.Namespace, *, stdout: TextIO) -> None:
    """Convert the input and write the resulting Markdown."""
    data = read_json(args.input)
    headers = dict(args.header)
    rows = make_rows(data, separator=args.separator, array_mode=args.array_mode)
    columns = get_columns(rows, headers=headers, excludes=args.exclude, sort_columns=args.sort_columns)
    if args.format == "table":
        markdown = render_table(
            rows,
            columns,
            headers=headers,
            array_mode=args.array_mode,
            null_text=args.null_text,
            no_header=args.no_header,
        )
    else:
        markdown = render_list(rows, columns, headers=headers, array_mode=args.array_mode, null_text=args.null_text)
    if args.output:
        atomic_write(Path(args.output), markdown + "\n", encoding="utf-8")
    else:
        stdout.write(markdown + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return an exit status."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.separator:
        parser.error("--separator cannot be empty")
    if args.no_header and args.format != "table":
        parser.error("--no-header is only valid with --format table")
    sources, warnings = resolve_sources(args.paths)
    for warning in warnings:
        print(warning, file=sys.stderr)
    if not sources:
        print("json-to-markdown: no input files found", file=sys.stderr)
        return 1
    if args.output and len(sources) > 1:
        parser.error("--output cannot be combined with multiple inputs")
    for source in sources:
        args.input = source
        try:
            run(args, stdout=sys.stdout)
        except (OSError, json.JSONDecodeError) as error:
            print(f"json-to-markdown: {error}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
