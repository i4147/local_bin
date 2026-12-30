#!/data/data/com.termux/files/usr/bin/env python

"""
Render JSON-like rows as GitHub-Flavoured Markdown tables.

"""

from __future__ import annotations
import argparse
from collections.abc import Iterable, Iterator, Mapping, Sequence
import datetime as dt
from decimal import Decimal, InvalidOperation
from fnmatch import translate
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, TextIO
import unicodedata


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


try:
    from wcwidth import wcswidth as _wcswidth
except ImportError:
    _wcswidth = None


def _width(text: str) -> int:
    """Return terminal-style display width, accounting for CJK and emoji."""

    if _wcswidth is not None:
        measured = _wcswidth(text)
        if measured >= 0:
            return measured

    # Fallback for environments without wcwidth. Install wcwidth for more
    # accurate handling of emoji and other extended grapheme sequences.
    return sum(
        0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        for char in text
    )


def _stringify(value: Any) -> str:

    if value is None:
        return ""
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def _escape_cell(text: str) -> str:
    # Normalize line endings before turning them into GFM-compatible breaks.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\\", "\\\\").replace("|", r"\|")
    return text.replace("\n", "<br>")


def _tokens(text: str) -> Iterable[str]:
    """Yield truncation-safe tokens, preserving Markdown escapes and breaks."""

    index = 0
    while index < len(text):
        if text.startswith("<br>", index):
            yield "<br>"
            index += 4
            continue

        if text[index] == "\\" and index + 1 < len(text):
            yield text[index : index + 2]
            index += 2
            continue

        start = index
        index += 1
        first = text[start]

        # Keep combining marks, variation selectors, and joined emoji together.
        while index < len(text):
            char = text[index]
            codepoint = ord(char)
            is_variation_selector = 0xFE00 <= codepoint <= 0xFE0F or 0xE0100 <= codepoint <= 0xE01EF
            if unicodedata.combining(char) or is_variation_selector:
                index += 1
                continue
            if char == "\u200d" and index + 1 < len(text):
                index += 2
                continue
            break

        # Keep regional-indicator flag pairs together.
        if 0x1F1E6 <= ord(first) <= 0x1F1FF and index < len(text) and 0x1F1E6 <= ord(text[index]) <= 0x1F1FF:
            index += 1

        yield text[start:index]


def _truncate(text: str, max_width: int | None, marker: str) -> str:
    if max_width is None or _width(text) <= max_width:
        return text
    if max_width <= 0:
        return ""

    marker_width = _width(marker)
    if marker_width > max_width:
        result = ""
        used = 0
        for token in _tokens(marker):
            token_width = _width(token)
            if used + token_width > max_width:
                break
            result += token
            used += token_width
        return result

    available = max_width - marker_width
    result = ""
    used = 0
    for token in _tokens(text):
        token_width = _width(token)
        if used + token_width > available:
            break
        result += token
        used += token_width
    return result + marker


def _cell(value: Any, *, escape: bool, max_width: int | None, marker: str) -> str:
    text = _stringify(value)
    if escape:
        text = _escape_cell(text)
    return _truncate(text, max_width, marker)


def _is_number(value: Any) -> bool:

    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, (int, float, Decimal)):
        return not (isinstance(value, float) and not math.isfinite(value))
    if isinstance(value, str):
        try:
            Decimal(value.strip())
            return bool(value.strip())
        except (InvalidOperation, ValueError):
            return False
    return False


def _is_date(value: Any) -> bool:

    if isinstance(value, (dt.date, dt.datetime)):
        return True
    if not isinstance(value, str) or not value.strip():
        return False
    text = value.strip()
    try:
        dt.datetime.fromisoformat(text)
        return True
    except ValueError:
        try:
            dt.date.fromisoformat(text)
            return True
        except ValueError:
            return False


def _infer_alignment(values: Iterable[Any]) -> str:
    nonempty = [value for value in values if value is not None and value != ""]
    if not nonempty:
        return "left"
    if all(_is_number(value) for value in nonempty):
        return "right"
    if all(_is_date(value) for value in nonempty):
        return "center"
    return "left"


def _normalize_alignment(value: str) -> str:
    aliases = {"l": "left", "r": "right", "c": "center"}
    value = aliases.get(value.lower(), value.lower())
    if value not in {"left", "right", "center"}:
        msg = f"invalid alignment {value!r}; use left, right, or center"
        raise ValueError(msg)
    return value


def _row_values(row: Any, columns: Sequence[Any]) -> list[Any]:
    if isinstance(row, Mapping):
        return [row.get(column) for column in columns]
    if isinstance(row, Sequence) and not isinstance(row, (str, bytes, bytearray)):
        return [row[index] if index < len(row) else None for index in range(len(columns))]
    msg = "each row must be a mapping or a non-string sequence"
    raise TypeError(msg)


def _pad(text: str, width: int, alignment: str) -> str:
    missing = max(0, width - _width(text))
    if alignment == "right":
        return " " * missing + text
    if alignment == "center":
        left = missing // 2
        return " " * left + text + " " * (missing - left)
    return text + " " * missing


def _table_line(cells: Sequence[str], widths: Sequence[int], alignments: Sequence[str]) -> str:
    return (
        "| "
        + " | ".join(_pad(cell, width, alignment) for cell, width, alignment in zip(cells, widths, alignments))
        + " |"
    )


def _separator(widths: Sequence[int], alignments: Sequence[str]) -> str:
    cells = []
    for width, alignment in zip(widths, alignments):
        dashes = "-" * max(3, width)
        if alignment == "left":
            cells.append(":" + dashes[1:])
        elif alignment == "right":
            cells.append(dashes[:-1] + ":")
        elif alignment == "center":
            cells.append(":" + dashes[1:-1] + ":")
    return "| " + " | ".join(cells) + " |"


def render(
    rows: Iterable[Mapping[str, Any] | Sequence[Any]],
    columns: Sequence[Any] | None = None,
    *,
    align: Mapping[Any, str] | None = None,
    escape: bool = True,
    max_width: int | None = None,
    truncate_marker: str = "…",
) -> str:
    """Render rows as a Markdown table.

    When columns are omitted, keys are taken from the first mapping row.
    For sequence rows, columns are positional headers such as ``["0", "1"]``.
    """
    if max_width is not None and max_width < 0:
        msg = "max_width must be non-negative or None"
        raise ValueError(msg)

    iterator = iter(rows)
    first = next(iterator, None)
    if first is None and columns is None:
        return ""

    if columns is None:
        if isinstance(first, Mapping):
            columns = list(first.keys())
        elif isinstance(first, Sequence) and not isinstance(first, (str, bytes, bytearray)):
            columns = [str(index) for index in range(len(first))]
        else:
            msg = "each row must be a mapping or a non-string sequence"
            raise TypeError(msg)

    columns = list(columns)
    if not columns:
        return ""

    materialized = []
    if first is not None:
        materialized.append(first)
    materialized.extend(iterator)

    explicit_align = {key: _normalize_alignment(value) for key, value in (align or {}).items()}

    raw_columns = [[_row_values(row, columns)[index] for row in materialized] for index in range(len(columns))]
    alignments = [explicit_align.get(column, _infer_alignment(values)) for column, values in zip(columns, raw_columns)]

    headers = [_cell(column, escape=escape, max_width=max_width, marker=truncate_marker) for column in columns]
    rendered_rows = [
        [
            _cell(value, escape=escape, max_width=max_width, marker=truncate_marker)
            for value in _row_values(row, columns)
        ]
        for row in materialized
    ]

    widths = [
        max(3, _width(headers[index]), *(_width(row[index]) for row in rendered_rows)) for index in range(len(columns))
    ]

    lines = [_table_line(headers, widths, ["left"] * len(columns)), _separator(widths, alignments)]
    lines.extend(_table_line(row, widths, alignments) for row in rendered_rows)
    return "\n".join(lines)


def _parse_alignments(items: list[str]) -> dict[str, str]:
    result = {}
    for item in items:
        if "=" not in item:
            msg = f"alignment must be COLUMN=ALIGNMENT, got {item!r}"
            raise ValueError(msg)
        column, alignment = item.split("=", 1)
        result[column] = _normalize_alignment(alignment)
    return result


def _jsonl_rows(stream: TextIO) -> Iterable[dict[str, Any]]:

    for line_number, line in enumerate(stream, start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as error:
            msg = f"invalid JSON on line {line_number}: {error}"
            raise ValueError(msg) from error
        if not isinstance(value, dict):
            msg = f"JSONL line {line_number} must contain an object"
            raise ValueError(msg)
        yield value


def _json_rows(stream: TextIO) -> Iterable[dict[str, Any]]:

    value = json.load(stream)
    if not isinstance(value, list):
        msg = "JSON input must be an array of objects"
        raise ValueError(msg)
    for index, row in enumerate(value):
        if not isinstance(row, dict):
            msg = f"JSON array item {index} must be an object"
            raise ValueError(msg)
        yield row


def _schema_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    return "string"


def _write_streaming_table(
    rows: Iterable[Mapping[str, Any]],
    output: TextIO,
    *,
    requested_columns: list[str] | None,
    align: Mapping[str, str],
    escape: bool,
    max_width: int | None,
    truncate_marker: str,
    sample: int | None,
    show_schema: bool,
) -> None:

    import tempfile

    schema: dict[str, set[str]] = {}
    columns = requested_columns
    width_values: list[int] = []
    alignment_values: list[list[Any]] = []
    row_count = 0
    saved_count = 0

    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8", newline="\n") as spool:
        for row in rows:
            row_count += 1

            for key, value in row.items():
                schema.setdefault(str(key), set()).add(_schema_type(value))

            if columns is None:
                columns = list(row.keys())
                width_values = [0] * len(columns)
                alignment_values = [[] for _ in columns]
                headers = [_cell(name, escape=escape, max_width=max_width, marker=truncate_marker) for name in columns]
                width_values = [max(3, _width(header)) for header in headers]

            if sample is not None and saved_count >= sample:
                continue

            assert columns is not None
            values = [row.get(column) for column in columns]
            cells = [_cell(value, escape=escape, max_width=max_width, marker=truncate_marker) for value in values]
            for index, (value, cell) in enumerate(zip(values, cells)):
                width_values[index] = max(width_values[index], _width(cell))
                alignment_values[index].append(value)

            spool.write(json.dumps(values, ensure_ascii=False, separators=(",", ":")) + "\n")
            saved_count += 1

        if columns is None:
            if show_schema:
                print("Schema: (no rows)", file=sys.stderr)
            return

        headers = [_cell(name, escape=escape, max_width=max_width, marker=truncate_marker) for name in columns]
        width_values = [
            max(width_values[index] if index < len(width_values) else 0, 3, _width(header))
            for index, header in enumerate(headers)
        ]
        alignments = [
            align.get(column, _infer_alignment(alignment_values[index])) for index, column in enumerate(columns)
        ]

        print(_table_line(headers, width_values, ["left"] * len(columns)), file=output)
        print(_separator(width_values, alignments), file=output)

        spool.seek(0)
        for line in spool:
            values = json.loads(line)
            cells = [_cell(value, escape=escape, max_width=max_width, marker=truncate_marker) for value in values]
            print(_table_line(cells, width_values, alignments), file=output)

    if show_schema:
        print(f"Schema ({row_count} row(s)):", file=sys.stderr)
        for key, types in schema.items():
            print(f"  {key}: {', '.join(sorted(types))}", file=sys.stderr)


def _collect_inputs(paths: Sequence[str]) -> list[str]:
    """Expand path arguments into JSON/JSONL files, preserving '-' for stdin."""
    collected: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        if raw == "-":
            collected.append("-")
            continue
        path = Path(raw).expanduser()
        if path.is_dir():
            candidates = sorted(
                child
                for ext in (".json", ".jsonl", ".ndjson")
                for child in _scandir_glob(path, f"*{ext}", recursive=True)
            )
        elif path.is_file():
            candidates = [path]
        else:
            print(f"mdtable: path not found: {path}", file=sys.stderr)
            continue
        for candidate in candidates:
            key = str(candidate.resolve())
            if key not in seen:
                seen.add(key)
                collected.append(str(candidate))
    return collected


def main(argv: list[str] | None = None) -> int:

    parser = argparse.ArgumentParser(
        prog="mdtable", description="Render a JSON array or JSONL stream as a Markdown table."
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=[],
        help="JSON/JSONL files or directories (default: current directory, recursive); '-' reads stdin",
    )
    parser.add_argument("--input", "-i", default=argparse.SUPPRESS, help="input path, or - for stdin")
    parser.add_argument("-f", "--format", choices=("json", "jsonl"), help="input format (default: infer from filename)")
    parser.add_argument("-c", "--columns", help="comma-separated column names; default: keys from the first row")
    parser.add_argument(
        "-a",
        "--align",
        action="append",
        default=[],
        metavar="COLUMN=ALIGNMENT",
        help="override alignment (left, right, or center); may be repeated",
    )
    parser.add_argument("-m", "--max-width", type=int, help="truncate cells to this display width")
    parser.add_argument("-t", "--truncate-marker", default="…", help="marker appended to truncated cells")
    parser.add_argument("-s", "--sample", type=int, help="include only the first N rows in the table")
    parser.add_argument("-S", "--schema", action="store_true", help="print observed field types to stderr")
    parser.add_argument("-n", "--no-escape", action="store_true", help="do not escape pipes or line breaks")
    args = parser.parse_args(argv)

    if args.max_width is not None and args.max_width < 0:
        parser.error("--max-width must be non-negative")
    if args.sample is not None and args.sample < 0:
        parser.error("--sample must be non-negative")

    try:
        align = _parse_alignments(args.align)
    except ValueError as error:
        print(f"mdtable: {error}", file=sys.stderr)
        return 2
    if args.paths:
        paths = list(args.paths)
    elif hasattr(args, "input"):
        paths = [args.input]
    else:
        paths = ["."]
    sources = _collect_inputs(paths)
    if not sources:
        print("mdtable: no JSON input files found", file=sys.stderr)
        return 2
    failed = False
    for path in sources:
        input_format = args.format or (
            "jsonl" if path != "-" and Path(path).suffix.lower() in {".jsonl", ".ndjson"} else "json"
        )

        try:
            if path == "-":
                stream = sys.stdin
                should_close = False
            else:
                stream = open(path, "r", encoding="utf-8", newline="")
                should_close = True

            try:
                rows = _jsonl_rows(stream) if input_format == "jsonl" else _json_rows(stream)
                _write_streaming_table(
                    rows,
                    sys.stdout,
                    requested_columns=args.columns.split(",") if args.columns else None,
                    align=align,
                    escape=not args.no_escape,
                    max_width=args.max_width,
                    truncate_marker=args.truncate_marker,
                    sample=args.sample,
                    show_schema=args.schema,
                )
            finally:
                if should_close:
                    stream.close()
        except (OSError, ValueError, json.JSONDecodeError) as error:
            print(f"mdtable: {error}", file=sys.stderr)
            failed = True

    return 2 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
