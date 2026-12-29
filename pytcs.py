#!/data/data/com.termux/files/usr/bin/env python

"""
Copy selected lines or line ranges from a file to the Termux
clipboard.

Usage:
    python pytcs.py filename N python pytcs.py filename x y python
    pytcs.py filename x y --strip python pytcs.py filename N --strip

"""

from __future__ import annotations

import argparse
import ast
from pathlib import Path
import subprocess
import sys

MAX_SIZE = 512 * 1024


def preprocess_python(code):
    """Remove shebang, module docstring, and __future__ annotations import."""
    lines = code.splitlines(keepends=True)

    # Remove shebang.
    if lines and lines[0].startswith("#!"):
        lines[0] = "\n" if lines[0].endswith("\n") else ""

    code = "".join(lines)

    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code

    remove_lines = set()

    # Remove module docstring.
    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(tree.body[0].value, (ast.Str, ast.Constant))
        and isinstance(tree.body[0].value, ast.Constant)
        and isinstance(tree.body[0].value.value, str)
    ):
        node = tree.body[0]
        remove_lines.update(range(node.lineno, node.end_lineno + 1))

    # Remove: from __future__ import annotations
    for node in tree.body:
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
        ):
            remove_lines.update(range(node.lineno, node.end_lineno + 1))

    return "".join(line for number, line in enumerate(code.splitlines(keepends=True), 1) if number not in remove_lines)


def strip_python(code):
    """Lazily load the custom LibCST stripper."""
    from code_utils import LIBCSTStripper

    stripper = LIBCSTStripper()
    return stripper.strip(code)


def copy_to_clipboard(text):
    try:
        subprocess.run(["termux-clipboard-set"], input=text, text=True, check=True)
        print("Copied to clipboard.")
    except FileNotFoundError:
        sys.exit("Error: termux-clipboard-set not found. Install Termux:API and the termux-api package.")
    except subprocess.CalledProcessError:
        sys.exit("Error: Failed to copy to clipboard.")


def collect_input_files(paths):
    """Expand directories (recursively, *.py) into a list of files; explicit files pass through."""
    out = []
    seen = set()
    for p in paths:
        if p.is_dir():
            candidates = sorted(p.rglob("*.py"))
        elif p.is_file():
            candidates = [p]
        else:
            print(f"warning: path not found: {p}", file=sys.stderr)
            continue
        for f in candidates:
            rp = f.resolve()
            if rp not in seen:
                seen.add(rp)
                out.append(f)
    return out


def main():
    parser = argparse.ArgumentParser(description="Copy selected file lines to the Termux clipboard.")

    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        metavar="FILE",
        help="Input files or directories (default: *.py under the current directory, recursive)",
    )
    parser.add_argument("lines", nargs="*", type=int, help="Optional line number or range")
    parser.add_argument(
        "-s", "--strip", action="store_true", help="Strip all comments and docstrings from Python files"
    )

    args = parser.parse_args()

    if len(args.lines) not in (0, 1, 2):
        parser.error("Provide either no line numbers, one line number, or two range endpoints.")

    if args.lines:
        start = args.lines[0]
        end = args.lines[-1]

        if start < 1 or end < 1:
            parser.error("Line numbers must start from 1.")

        if start > end:
            parser.error("Range start cannot exceed range end.")

    files = collect_input_files(args.paths or [Path(".")])
    if not files:
        sys.exit("Error: no input files found (looked for *.py under the given paths)")

    failures = 0
    for path in files:
        try:
            code = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"Error: Cannot read {path}: {exc}", file=sys.stderr)
            failures += 1
            continue

        if args.strip:
            code = strip_python(code)

        if not args.lines:
            result = code
        else:
            selected_lines = code.splitlines(keepends=True)

            if start > len(selected_lines) or end > len(selected_lines):
                sys.exit(f"Error: File contains only {len(selected_lines)} lines.")

            result = "".join(selected_lines[start - 1 : end])

        if not result:
            sys.exit("Nothing to copy.")

        copy_to_clipboard(result)

    if failures:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
