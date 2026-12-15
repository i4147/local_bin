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

from __future__ import annotations

import argparse
import shutil
import sys

from pathlib import Path

import libcst as cst


INDENT_STYLES = {
    "hard": "\t",
    "soft4": "    ",
    "soft2": "  ",
}


class TrailingWhitespaceCleaner(cst.CSTTransformer):
    """Remove trailing whitespace without modifying string literals."""

    def leave_TrailingWhitespace(self, original_node, updated_node):
        return updated_node.with_changes(whitespace=cst.SimpleWhitespace(""))


def reindentCode(
    source: str,
    inTabSymbol: str,
    outTabSymbol: str,
    cleanTrailingTabsAndSpaces: bool = False,
) -> str:
    """
    Convert indentation in Python source code.

    LibCST handles Python syntax and preserves multiline string contents.
    """

    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        raise ValueError(f"Invalid Python source: {exc}") from exc

    if cleanTrailingTabsAndSpaces:
        module = module.visit(TrailingWhitespaceCleaner())

    module = module.with_changes(
        default_indent=outTabSymbol,
    )

    return module.code


def reindentFile(
    filePath,
    inTabSymbol,
    outTabSymbol,
    cleanTrailingTabsAndSpaces=False,
    backupPostfix=None,
    outputOverride=None,
):
    """Convert indentation in a Python file."""

    filePath = Path(filePath)

    try:
        source = filePath.read_text(encoding="utf-8")

        result = reindentCode(
            source,
            inTabSymbol,
            outTabSymbol,
            cleanTrailingTabsAndSpaces,
        )

    except (ValueError, UnicodeError) as exc:
        raise ValueError(f"While processing file {filePath}:\n{exc}") from exc

    outPath = Path(outputOverride) if outputOverride else filePath

    if not outputOverride and backupPostfix:
        shutil.copy2(
            filePath,
            str(filePath) + backupPostfix,
        )

    outPath.write_text(result, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Freely switch between Python indentation styles")

    parser.add_argument(
        "input_path",
        type=Path,
        help="Location of the input",
    )

    req_grp = parser.add_argument_group(title="required flags")

    req_grp.add_argument(
        "-f",
        "--from-tabs",
        choices=INDENT_STYLES,
        required=True,
        help="Style of indentation to convert from",
    )

    req_grp.add_argument(
        "-t",
        "--to-tabs",
        choices=INDENT_STYLES,
        required=True,
        help="Style of indentation to convert to",
    )

    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="Recursively find all .py files",
    )

    parser.add_argument(
        "-b",
        "--backup-postfix",
        type=str,
        default="~",
        metavar="postfix",
        help="Backup postfix. Empty string disables backups.",
    )

    parser.add_argument(
        "-rt",
        "--remove-trailing",
        action="store_true",
        help="Remove trailing whitespace outside string literals",
    )

    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress messages and prompts except errors",
    )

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

    inPath = args.input_path

    # Validate input.

    if args.recursive:
        if args.output:
            parser.error("--output cannot be used with --recursive")

        if not inPath.is_dir():
            parser.error(f"Input path {inPath} is not a directory")

        files = sorted(inPath.rglob("*.py"))

        if not files:
            parser.error(f"Input directory {inPath} contains no .py files")

    else:
        if not inPath.is_file():
            parser.error("Input path is not a file")

        files = [inPath]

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
