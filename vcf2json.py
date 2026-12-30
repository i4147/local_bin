#!/data/data/com.termux/files/usr/bin/env python

"""
Convert a vCard (.vcf) file to JSON or CSV.

CLI entry point; unescapes vCard property values and splits unquoted
separators before writing the chosen format.

"""

from __future__ import annotations
import argparse
import csv
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any

from loguru import logger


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


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)


def split_unquoted(value: str, separator: str) -> list[str]:
    """Split unquoted."""
    parts: list[str] = []
    start = 0
    quoted = False
    escaped = False
    # (d) vCard quoting: split only outside double quotes; a backslash escapes the next char.
    for index, character in enumerate(value):
        if escaped:
            escaped = False
        elif character == "\\":
            escaped = True
        elif character == '"':
            quoted = not quoted
        elif character == separator and not quoted:
            parts.append(value[start:index])
            start = index + 1
    parts.append(value[start:])
    return parts


def decode_text(value: str) -> str:
    """Decode text."""

    replacements = {"n": "\n", "N": "\n", ",": ",", ";": ";", ":": ":", "\\": "\\"}
    # (d) Unescape vCard sequences: \n/\N newline, comma, semicolon, colon, backslash.
    return re.sub(r"\\([nN,;:\\])", lambda match: replacements[match.group(1)], value)


def parse_parameters(tokens: list[str]) -> dict[str, list[str]]:
    """Parse parameters."""
    parameters: dict[str, list[str]] = {}
    for token in tokens:
        if "=" not in token:
            continue
        name, raw_value = token.split("=", 1)
        values = split_unquoted(raw_value, ",")
        parameters[name.strip().upper()] = [decode_text(value.strip().strip('"')) for value in values]
    return parameters


def parse_property(line: str, line_number: int) -> tuple[str, dict[str, list[str]], str]:
    """Parse property."""
    if ":" not in line:
        msg = f"Malformed property on line {line_number}: missing ':'"
        raise ValueError(msg)
    header, value = line.split(":", 1)
    tokens = split_unquoted(header, ";")
    property_name = tokens[0].strip().upper()
    if not property_name:
        msg = f"Malformed property on line {line_number}: empty name"
        raise ValueError(msg)
    return property_name, parse_parameters(tokens[1:]), decode_text(value)


def parse_vcards(text: str) -> list[dict[str, list[dict[str, Any]]]]:
    """Parse vcards."""
    cards: list[dict[str, list[dict[str, Any]]]] = []
    current_card: dict[str, list[dict[str, Any]]] | None = None
    unfolded_lines: list[tuple[int, str]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if line.startswith((" ", "\t")) and unfolded_lines:
            previous_number, previous_line = unfolded_lines[-1]
            unfolded_lines[-1] = (previous_number, previous_line + line[1:])
        else:
            unfolded_lines.append((line_number, line))
    for line_number, line in unfolded_lines:
        marker = line.strip().upper()
        if marker == "BEGIN:VCARD":
            if current_card is not None:
                msg = f"Nested BEGIN:VCARD on line {line_number}"
                raise ValueError(msg)
            current_card = {}
            continue
        if marker == "END:VCARD":
            if current_card is None:
                msg = f"END:VCARD without BEGIN:VCARD on line {line_number}"
                raise ValueError(msg)
            cards.append(current_card)
            current_card = None
            continue
        if current_card is None or not line:
            continue
        property_name, parameters, value = parse_property(line, line_number)
        current_card.setdefault(property_name, []).append({"value": value, "parameters": parameters})
    if current_card is not None:
        msg = "Input ended before END:VCARD"
        raise ValueError(msg)
    if not cards:
        msg = "No vCard records found"
        raise ValueError(msg)
    return cards


def write_json(cards: list[dict[str, list[dict[str, Any]]]], output_path: Path, compact: bool) -> None:
    """Write json."""

    with output_path.open("w", encoding="utf-8", newline="") as output_file:
        json.dump(
            cards,
            output_file,
            ensure_ascii=False,
            indent=None if compact else 2,
            separators=(",", ":") if compact else None,
        )
        output_file.write("\n")


def write_csv(cards: list[dict[str, list[dict[str, Any]]]], output_path: Path) -> None:
    """Write csv."""

    with output_path.open("w", encoding="utf-8", newline="") as output_file:
        writer = csv.writer(output_file)
        writer.writerow(["card", "property", "parameters", "value"])
        for card_number, card in enumerate(cards, start=1):
            for property_name, entries in card.items():
                for entry in entries:
                    writer.writerow([
                        card_number,
                        property_name,
                        json.dumps(entry["parameters"], ensure_ascii=False),
                        entry["value"],
                    ])


def build_parser() -> argparse.ArgumentParser:
    """Build parser."""
    parser = argparse.ArgumentParser(description="Convert a vCard (.vcf) file to JSON or CSV.")
    parser.add_argument(
        "input",
        nargs="*",
        type=Path,
        help="Path(s) to the input .vcf file(s); directories are scanned recursively (default: current directory)",
    )
    format_group = parser.add_mutually_exclusive_group()
    format_group.add_argument(
        "--json",
        dest="format",
        action="store_const",
        const="json",
        default="json",
        help="Write JSON output (the default)",
    )
    format_group.add_argument("--csv", dest="format", action="store_const", const="csv", help="Write CSV output")
    parser.add_argument(
        "-r", "--remove", action="store_true", help="Remove the input file after a successful conversion"
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output path (default: beside the input file with the selected extension)",
    )
    parser.add_argument("--encoding", default="utf-8-sig", help="Input file encoding (default: utf-8-sig)")
    parser.add_argument("--compact", action="store_true", help="Write compact JSON instead of indented JSON")
    return parser


def collect_vcf_files(paths: list[Path]) -> list[Path]:
    """Collect .vcf files from the given paths (directories are walked recursively)."""
    out: list[Path] = []
    seen: set[Path] = set()
    for path in paths:
        if path.is_dir():
            candidates: list[Path] = sorted(_scandir_glob(path, "*.vcf", recursive=True))
        elif path.is_file():
            candidates = [path]
        else:
            print(f"warning: path not found: {path}", file=sys.stderr)
            continue
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved not in seen:
                seen.add(resolved)
                out.append(candidate)
    return out


def main(argv: list[str] | None = None) -> int:
    """Run the command-line interface."""
    parser = build_parser()
    args = parser.parse_args(argv)

    input_files = collect_vcf_files(list(args.input) if args.input else [Path()])
    if not input_files:
        parser.error("no .vcf input files found")
    if args.output is not None and len(input_files) > 1:
        parser.error("--output can only be used with a single input file")

    output_format: str = args.format
    extension = ".json" if output_format == "json" else ".csv"
    exit_code = 0
    for input_path in input_files:
        output_path: Path = args.output if args.output is not None else input_path.with_suffix(extension)

        if input_path.resolve() == output_path.resolve():
            parser.error("output path must not be the same as the input path")

        try:
            text = input_path.read_text(encoding=args.encoding)
            cards = parse_vcards(text)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            if output_format == "json":
                write_json(cards, output_path, args.compact)
            else:
                write_csv(cards, output_path)
            if args.remove:
                input_path.unlink()
        except (OSError, UnicodeError, ValueError) as error:
            print(f"Error: {error}", file=sys.stderr)
            exit_code = 1
            continue

        print(f"Converted {len(cards)} vCard(s) to {output_path}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
