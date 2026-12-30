#!/data/data/com.termux/files/usr/bin/env python
"""
I recommend replacing the custom pylineblocks.py parsing and reindentation logic entirely with LibCST.

LibCST already understands Python's syntax, including:

- Single- and multiline strings.
- Comments and inline comments.
- Nested blocks and expressions.
- Parentheses, brackets, and braces.
- Explicit line continuations.
- Formatting and whitespace preservation.

Most importantly, you no longer need to manually track quotes, braces, or multiline strings.

Below is a standalone implementation that combines your __init__.py, cli.py, and pylineblocks.py into one file.

Single-file implementation: pyreindent.py

Writing

python

"""

from __future__ import annotations


"""
pyreindent - Convert Python indentation styles using LibCST.

Supported indentation styles:
    hard  : Tabs
    soft4 : Four spaces
    soft2 : Two spaces

Features:
    - Syntax-aware indentation conversion.
    - Preserves multiline string literals.
    - Preserves comments and formatting.
    - Optional trailing whitespace cleanup.
    - Recursive directory processing.
    - Optional backups and output override.
"""

import argparse
from fnmatch import translate
import os
from pathlib import Path
import re
import shutil
import sys
from typing import TYPE_CHECKING

import libcst as cst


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


INDENT_STYLES = {"hard": "\t", "soft4": "    ", "soft2": "  "}


class TrailingWhitespaceCleaner(cst.CSTTransformer):
    """Remove trailing whitespace without modifying string literals."""

    def leave_TrailingWhitespace(self, original_node, updated_node):
        return updated_node.with_changes(whitespace=cst.SimpleWhitespace(""))


def reindentCode(source: str, inTabSymbol: str, outTabSymbol: str, cleanTrailingTabsAndSpaces: bool = False) -> str:
    """
    Convert indentation in Python source code.

    LibCST handles Python syntax and preserves multiline string contents.
    """

    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        msg = f"Invalid Python source: {exc}"
        raise ValueError(msg) from exc

    if cleanTrailingTabsAndSpaces:
        module = module.visit(TrailingWhitespaceCleaner())

    module = module.with_changes(default_indent=outTabSymbol)

    return module.code


def reindentFile(
    filePath, inTabSymbol, outTabSymbol, cleanTrailingTabsAndSpaces=False, backupPostfix=None, outputOverride=None
):
    """Convert indentation in a Python file."""

    filePath = Path(filePath)

    try:
        source = filePath.read_text(encoding="utf-8")

        result = reindentCode(source, inTabSymbol, outTabSymbol, cleanTrailingTabsAndSpaces)

    except (ValueError, UnicodeError) as exc:
        msg = f"While processing file {filePath}:\n{exc}"
        raise ValueError(msg) from exc

    outPath = Path(outputOverride) if outputOverride else filePath

    if not outputOverride and backupPostfix:
        shutil.copy2(filePath, str(filePath) + backupPostfix)

    outPath.write_text(result, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Freely switch between Python indentation styles")

    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="Files or directories to process (default: *.py under the current directory, recursive)",
    )

    req_grp = parser.add_argument_group(title="required flags")

    req_grp.add_argument(
        "-f", "--from-tabs", choices=INDENT_STYLES, required=True, help="Style of indentation to convert from"
    )

    req_grp.add_argument(
        "-t", "--to-tabs", choices=INDENT_STYLES, required=True, help="Style of indentation to convert to"
    )

    parser.add_argument("-r", "--recursive", action="store_true", help="Recursively find all .py files")

    parser.add_argument(
        "-b",
        "--backup-postfix",
        type=str,
        default="~",
        metavar="postfix",
        help="Backup postfix. Empty string disables backups.",
    )

    parser.add_argument(
        "-rt", "--remove-trailing", action="store_true", help="Remove trailing whitespace outside string literals"
    )

    parser.add_argument("-q", "--quiet", action="store_true", help="Suppress messages and prompts except errors")

    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        metavar="output_file",
        help="Output file (cannot be used with --recursive)",
    )

    args = parser.parse_args()

    def printMessage(message):
        if not args.quiet:
            print(message)

    def prompt(message):
        if args.quiet:
            return True

        try:
            return input(f"{message} (y/n) ").strip().lower() == "y"
        except EOFError:
            return False

    # Collect input files. Explicit files are used as-is; directories are
    # searched recursively for .py files.

    files: list[Path] = []
    seenFiles: set[Path] = set()
    for inPath in args.paths or [Path()]:
        if inPath.is_dir():
            candidates: list[Path] = sorted(_scandir_glob(inPath, "*.py", recursive=True))
        elif inPath.is_file():
            candidates = [inPath]
        else:
            print(f"warning: path not found: {inPath}", file=sys.stderr)
            continue

        for file in candidates:
            try:
                key = file.resolve()
            except OSError:
                key = file
            if key not in seenFiles:
                seenFiles.add(key)
                files.append(file)

    # Validate input.

    if args.output and len(files) > 1:
        parser.error("--output requires exactly one input file")

    if not files:
        parser.error("No .py files found in the given paths")

    # Display operation summary.

    if args.output:
        printMessage(
            f"A version of\n\n{files[0]}\n\n"
            f"indented with {args.to_tabs} instead of "
            f"{args.from_tabs} will be written to\n\n"
            f"{args.output}\n"
        )

    else:
        printMessage(f"Indentation will be changed from {args.from_tabs} to {args.to_tabs} in:\n")

        for file in files:
            printMessage(str(file))

        printMessage("")

        if args.backup_postfix:
            printMessage(f"Original files will be backed up with {args.backup_postfix} appended.")
        else:
            printMessage("Original files will not be preserved.")

    if args.remove_trailing:
        printMessage("Trailing whitespace will be removed where possible.")

    if not prompt("Proceed?"):
        printMessage("Exiting")
        return 0

    # Perform conversion.

    inSymbol = INDENT_STYLES[args.from_tabs]
    outSymbol = INDENT_STYLES[args.to_tabs]

    try:
        for file in files:
            printMessage(f"Processing {file}...")

            reindentFile(
                filePath=file,
                inTabSymbol=inSymbol,
                outTabSymbol=outSymbol,
                cleanTrailingTabsAndSpaces=args.remove_trailing,
                backupPostfix=(None if args.output else args.backup_postfix),
                outputOverride=args.output,
            )

    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    printMessage("Done!")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
