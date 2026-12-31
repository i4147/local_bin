#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: vcf2json.py, a CLI that converts vCard (.vcf) files to
JSON or CSV, unescaping vCard values and honoring quoted separators.

PURPOSE & SCOPE
- Single-file Termux/Linux CLI (first line is the env-python shebang pointing at
  /data/data/com.termux/files/usr/bin/env). It parses one or more .vcf files (or a
  directory walked recursively), converts each to a structured card list, and writes
  JSON (default) or CSV next to the input, optionally deleting the input afterwards.
- Third-party dep: loguru, used only for a module-level logger reconfiguration on
  import: logger.remove() then logger.add(sys.stderr, level=os.environ.get(
  "LOGURU_LEVEL", "INFO"), format="<green>{time:HH:mm:ss}</green> | <level>{level:
  <8}</level> | <level>{message}</level>"); all user-facing output uses print.

SHARED GLOB HELPER
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  drop-in replacement for Path.glob()/Path.rglob() that walks the tree with os.scandir
  (entries classified from directory data, no extra stat() calls); pathlib pattern
  semantics: *, ?, [...] and whole-component ** wildcards; dotfiles are matched; **
  never descends into symlinked directories; recursive=True prepends a ** component
  (rglob behavior); raises NotImplementedError if the pattern starts with "/", ValueError
  for an empty non-recursive pattern or for ** embedded in a larger component; ".." parts
  are traversed literally, never pattern-matched; yields nothing when root is not a
  directory; de-duplicates (keeping first occurrence) when two ** components occur.

PUBLIC INTERFACE
- split_unquoted(value: str, separator: str) -> list[str]: split *value* on *separator*
  only outside double quotes; a backslash escapes the following character (so an
  escaped quote or separator is inert); the final segment is always appended.
- decode_text(value: str) -> str: unescape vCard sequences via
  re.sub(r"\\([nN,;:\\])", ...) with the map {n: "\n", N: "\n", ",", ",", ";", ";",
  ":", ":", backslash: backslash}.
- parse_parameters(tokens: list[str]) -> dict[str, list[str]]: tokens containing "="
  are split on the first "="; parameter name is stripped and uppercased; the value is
  split_unquoted on "," and each piece becomes decode_text(piece.strip().strip('"')).
  Tokens without "=" are ignored.
- parse_property(line: str, line_number: int) -> tuple[str, dict[str, list[str]], str]:
  raise ValueError(f"Malformed property on line {line_number}: missing ':'") when no
  colon; split on the first colon; header tokens come from split_unquoted(header, ";");
  property name is tokens[0].strip().upper() and must be non-empty (else
  "...empty name" ValueError in the same format); value is decode_text of the raw value.
- parse_vcards(text: str) -> list[dict[str, list[dict[str, Any]]]]: first unfold
  continuation lines -- a line starting with a space or tab has its first character
  stripped and appended to the previous logical line, which keeps the earlier line
  number; then walk logical lines: the stripped uppercased marker "BEGIN:VCARD" opens a
  card (nested BEGIN raises ValueError(f"Nested BEGIN:VCARD on line {line_number}"));
  "END:VCARD" closes and stores it (without an open card raises
  ValueError(f"END:VCARD without BEGIN:VCARD on line {line_number}")); empty lines and
  lines outside any card are skipped; property lines append {"value": value,
  "parameters": parameters} to card.setdefault(name, []); input ending with an open
  card raises ValueError("Input ended before END:VCARD"); zero cards raises
  ValueError("No vCard records found").
- write_json(cards, output_path: Path, compact: bool) -> None: open "w", utf-8,
  newline=""; json.dump(cards, ...) with ensure_ascii=False, indent=None if compact
  else 2, separators=(",", ":") if compact else None; then write "\n".
- write_csv(cards, output_path: Path) -> None: open "w", utf-8, newline="";
  csv.writer with header ["card", "property", "parameters", "value"]; one row per entry:
  [1-based card number, property name, json.dumps(entry["parameters"],
  ensure_ascii=False), entry["value"]].
- build_parser() -> argparse.ArgumentParser: description "Convert a vCard (.vcf) file
  to JSON or CSV."; positional input (nargs="*", type=Path, help "Path(s) to the input
  .vcf file(s); directories are scanned recursively (default: current directory)");
  mutually exclusive group --json (dest="format", store_const const="json",
  default="json", help "Write JSON output (the default)") and --csv (dest="format",
  store_const const="csv", help "Write CSV output"); -r/--remove (store_true, help
  "Remove the input file after a successful conversion"); -o/--output (type=Path,
  default None, help "Output path (default: beside the input file with the selected
  extension)"); --encoding (default "utf-8-sig", help "Input file encoding (default:
  utf-8-sig)"); --compact (store_true, help "Write compact JSON instead of indented
  JSON").
- collect_vcf_files(paths: list[Path]) -> list[Path]: per path: directory -> sorted
  _scandir_glob(path, "*.vcf", recursive=True); file -> itself; missing path prints
  f"warning: path not found: {path}" to stderr and is skipped; de-duplicate by resolved
  path preserving first-seen order.
- main(argv: list[str] | None = None) -> int: parse; inputs default to [Path()];
  no inputs found -> parser.error("no .vcf input files found"); --output with more than
  one input -> parser.error("--output can only be used with a single input file");
  output extension is ".json" or ".csv" by format; per input file: output path is
  args.output or input_path.with_suffix(extension); identical resolved input/output ->
  parser.error("output path must not be the same as the input path"); then read with
  args.encoding, parse_vcards, mkdir the output parent, write JSON or CSV, and unlink
  the input under --remove; on OSError, UnicodeError or ValueError print
  f"Error: {error}" to stderr, set exit code 1, and continue with the next file; on
  success print f"Converted {len(cards)} vCard(s) to {output_path}". Return the exit
  code (0 when all files converted).

ENTRY POINT
- Standard guard: if __name__ == "__main__": raise SystemExit(main()).

DATA FLOW
- .vcf text (default encoding utf-8-sig, stripping any BOM) -> unfolded logical lines
  -> per-card property dicts {NAME: [{"value": str, "parameters": {KEY: [str, ...]}}]}
  -> json list dump or flat CSV rows.

EDGE CASES & ERROR HANDLING
- parser.error calls exit with status 2 (argparse behavior) for: no inputs found,
  --output with multiple inputs, output path equal to input path.
- Per-file failures (unreadable file, bad encoding, malformed vCard) do not abort the
  batch: the error goes to stderr and the exit code becomes 1.
- Quoted semicolons/commas in values are preserved; escaped separators are unescaped by
  decode_text; folded (RFC 6350 continuation) lines are joined before parsing.
- The input is removed only after a fully successful conversion of that file.

NON-FUNCTIONAL
- Deterministic file ordering (sorted glob results, dedup by resolved path); JSON
  written non-ASCII-preserving (ensure_ascii=False) with a trailing newline; CSV
  parameters column is a JSON-encoded dict string; stdlib + loguru only."""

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
