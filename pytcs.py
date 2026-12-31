#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: pytcs.py -- "clip_file", a tiny Termux CLI that copies a
file's contents to the Android clipboard via termux-clipboard-set, optionally stripping the
shebang and module docstring of .py files and appending a fixed "rewrite this code" prompt.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI (Termux shebang) with no third-party dependencies; only
  argparse, ast, pathlib, shutil, subprocess (lazy), and sys.
- Default flow: read file -> validate UTF-8 -> for .py files drop the shebang line and the
  module docstring (unless kept) -> append the standard prompt text -> size guard -> pipe
  the payload to termux-clipboard-set stdin.

MODULE CONSTANTS (exact)
- CLIPBOARD_CMD = "termux-clipboard-set"; ENCODING = "utf-8"; DEFAULT_MAX_BYTES =
  2 * 1024 * 1024; TIMEOUT_SECONDS = 30.
- APPEND_TEXT (4 lines joined with \n): "Rewrite this code from scratch with your own
  logic, optimized for speed in termux env.\nAdd any functionality,feature & flag that you
  recommend,\nby preserving script's orig behaviour & functionality, and return the full
  refactored code".
- EPILOG: help epilog (rendered with argparse.RawDescriptionHelpFormatter) titled
  "examples:" with these 5 lines: "%(prog)s script.py" (copy with shebang/docstring removed
  plus appended text); "%(prog)s notes.txt --no-append" (copy exactly as-is);
  "%(prog)s app.py --keep-docstring" (remove only the shebang); "%(prog)s app.py
  --dry-run" (payload to stdout instead of the clipboard); "%(prog)s big.log --max-bytes
  500000" (raise the size guard lower for a safer limit).

PUBLIC INTERFACE (all functions)
- strip_python_header(source: bytes, drop_shebang: bool, drop_docstring: bool)
  -> tuple[bytes, list[str]]: split with keepends=True; drop line 0 when drop_shebang and
  it starts with b"#!"; when drop_docstring, ast.parse the source: on SyntaxError keep the
  docstring and add the note f"module docstring kept: syntax error at line {exc.lineno}";
  when the first statement is a str-constant Expr whose surrounding text on its first/last
  lines (outside col_offset..end_col_offset) is blank, drop those whole lines, else add the
  note "module docstring kept: it shares a line with other code"; when nothing is dropped
  return (source, notes); otherwise return the joined remaining lines lstripped of leading
  b"\r\n" plus the notes.
- build_payload(body: bytes, append: bool) -> bytes: without append, the body unchanged;
  with append: ensure the body ends with b"\n" (when non-empty), add one blank line (when
  the body is non-empty), then APPEND_TEXT encoded utf-8 plus a trailing b"\n".
- copy_to_clipboard(payload: bytes) -> None: resolves CLIPBOARD_CMD with shutil.which;
  when missing raises SystemExit("error: 'termux-clipboard-set' not found. In Termux run:
  pkg install termux-api, then install the Termux:API app."); runs it with
  subprocess.run([exe], input=payload, check=True, timeout=TIMEOUT_SECONDS); failures raise
  SystemExit(f"error: termux-clipboard-set failed with exit code {returncode}") or
  SystemExit(f"error: termux-clipboard-set timed out after 30s").
- parse_args(argv: list[str] | None) -> argparse.Namespace: parser with prog "clip_file",
  description "Copy a file's contents to the Termux clipboard.", epilog EPILOG, formatter
  RawDescriptionHelpFormatter; positional path (type=Path, help "file to copy");
  --no-append ("do not append the standard text"); --keep-shebang ("keep the shebang line
  of .py files"); --keep-docstring ("keep the module docstring of .py files"); --dry-run
  ("write the payload to stdout instead of the clipboard"); --max-bytes (int, default
  DEFAULT_MAX_BYTES, help "refuse payloads larger than this (default: %(default)s)");
  -q/--quiet ("suppress status messages").
- main(argv: list[str] | None = None) -> int; guard
  "if __name__ == '__main__': sys.exit(main())".

FUNCTIONAL REQUIREMENTS (main)
- Errors print "error: ..." to stderr and return 1: not a file (f"error: not a file:
  {path}"); --max-bytes <= 0 ("error: --max-bytes must be positive"); unreadable file
  (f"error: cannot read {path}: {exc.strerror}"); non-UTF-8 content (f"error: {path} is
  not valid UTF-8 text (byte {exc.start})"); payload above the limit (f"error: payload is
  {len(payload)} bytes, above --max-bytes {args.max_bytes}").
- Header stripping applies only when the path suffix (lowercased) is ".py" and not both
  keep flags are set, with drop_shebang = not --keep-shebang and drop_docstring = not
  --keep-docstring.
- --dry-run writes the payload bytes to sys.stdout.buffer (then flushes) instead of
  touching the clipboard.
- Unless --quiet: each strip note prints as f"note: {note}" to stderr, then
  f"{action} {len(payload)} bytes from {path}" to stderr with action "would copy" for
  dry-run else "copied". Success (including dry-run) returns 0.

EDGE CASES & ERROR HANDLING
- A docstring sharing its line with other code is kept (note emitted); an empty body with
  append still yields APPEND_TEXT + newline without leading blank lines.
- The size guard applies to the final payload (after append), before any clipboard call.
- subprocess is imported inside copy_to_clipboard; the clipboard tool is located via PATH
  (shutil.which) each run; timeouts and non-zero exits become clean SystemExit messages.

NON-FUNCTIONAL
- Pure byte-level processing (bytes in, bytes out); the UTF-8 decode check is validation
  only, the payload itself is never re-encoded.
- Deterministic, single-pass, no temp files; status/notes go to stderr so stdout carries
  only the payload in dry-run mode."""

from __future__ import annotations
import argparse
import ast
from pathlib import Path
import shutil
import sys


CLIPBOARD_CMD = "termux-clipboard-set"
ENCODING = "utf-8"
DEFAULT_MAX_BYTES = 2 * 1024 * 1024
TIMEOUT_SECONDS = 30
APPEND_TEXT = (
    "Rewrite this code from scratch with your own logic, optimized for speed in termux env.\n"
    "Add any functionality,feature & flag that you recommend,\n"
    "by preserving script's orig behaviour & functionality, "
    "and return the full refactored code"
)

EPILOG = """\
examples:
  %(prog)s script.py                  copy script.py (shebang and docstring removed) plus appended text
  %(prog)s notes.txt --no-append      copy notes.txt exactly as it is
  %(prog)s app.py --keep-docstring    remove only the shebang
  %(prog)s app.py --dry-run           write the payload to stdout instead of the clipboard
  %(prog)s big.log --max-bytes 500000 raise the size guard lower for a safer limit
"""


def strip_python_header(source: bytes, drop_shebang: bool, drop_docstring: bool) -> tuple[bytes, list[str]]:
    """Remove a leading shebang and/or the module docstring from Python source."""
    lines = source.splitlines(keepends=True)
    drop: set[int] = set()
    notes: list[str] = []

    if drop_shebang and lines and lines[0].startswith(b"#!"):
        drop.add(0)

    if drop_docstring:
        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            notes.append(f"module docstring kept: syntax error at line {exc.lineno}")
        else:
            first = tree.body[0] if tree.body else None
            is_docstring = (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            )
            if is_docstring:
                start, end = first.lineno - 1, first.end_lineno - 1
                head = lines[start][: first.col_offset]
                tail = lines[end][first.end_col_offset :]
                if head.strip() == b"" and tail.strip() == b"":
                    drop.update(range(start, end + 1))
                else:
                    notes.append("module docstring kept: it shares a line with other code")

    if not drop:
        return source, notes

    kept = [line for index, line in enumerate(lines) if index not in drop]
    return b"".join(kept).lstrip(b"\r\n"), notes


def build_payload(body: bytes, append: bool) -> bytes:
    """Return the bytes to copy, optionally followed by the standard appended text."""
    if not append:
        return body
    if body and not body.endswith(b"\n"):
        body += b"\n"
    if body:
        body += b"\n"
    return body + APPEND_TEXT.encode(ENCODING) + b"\n"


def copy_to_clipboard(payload: bytes) -> None:
    """Send the payload to termux-clipboard-set via stdin."""
    import subprocess

    exe = shutil.which(CLIPBOARD_CMD)
    if exe is None:
        msg = (
            f"error: '{CLIPBOARD_CMD}' not found. "
            "In Termux run: pkg install termux-api, then install the Termux:API app."
        )
        raise SystemExit(msg)
    try:
        subprocess.run([exe], input=payload, check=True, timeout=TIMEOUT_SECONDS)
    except subprocess.CalledProcessError as exc:
        msg = f"error: {CLIPBOARD_CMD} failed with exit code {exc.returncode}"
        raise SystemExit(msg) from None
    except subprocess.TimeoutExpired:
        msg = f"error: {CLIPBOARD_CMD} timed out after {TIMEOUT_SECONDS}s"
        raise SystemExit(msg) from None


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="clip_file",
        description="Copy a file's contents to the Termux clipboard.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("path", type=Path, help="file to copy")
    parser.add_argument("--no-append", action="store_true", help="do not append the standard text")
    parser.add_argument("--keep-shebang", action="store_true", help="keep the shebang line of .py files")
    parser.add_argument("--keep-docstring", action="store_true", help="keep the module docstring of .py files")
    parser.add_argument("--dry-run", action="store_true", help="write the payload to stdout instead of the clipboard")
    parser.add_argument(
        "--max-bytes",
        type=int,
        default=DEFAULT_MAX_BYTES,
        help="refuse payloads larger than this (default: %(default)s)",
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="suppress status messages")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    path: Path = args.path

    if not path.is_file():
        print(f"error: not a file: {path}", file=sys.stderr)
        return 1
    if args.max_bytes <= 0:
        print("error: --max-bytes must be positive", file=sys.stderr)
        return 1

    try:
        body = path.read_bytes()
    except OSError as exc:
        print(f"error: cannot read {path}: {exc.strerror}", file=sys.stderr)
        return 1

    try:
        body.decode(ENCODING)
    except UnicodeDecodeError as exc:
        print(f"error: {path} is not valid UTF-8 text (byte {exc.start})", file=sys.stderr)
        return 1

    notes: list[str] = []
    if path.suffix.lower() == ".py" and not (args.keep_shebang and args.keep_docstring):
        body, notes = strip_python_header(
            body,
            drop_shebang=not args.keep_shebang,
            drop_docstring=not args.keep_docstring,
        )

    payload = build_payload(body, append=not args.no_append)
    if len(payload) > args.max_bytes:
        print(
            f"error: payload is {len(payload)} bytes, above --max-bytes {args.max_bytes}",
            file=sys.stderr,
        )
        return 1

    if args.dry_run:
        sys.stdout.buffer.write(payload)
        sys.stdout.buffer.flush()
    else:
        copy_to_clipboard(payload)

    if not args.quiet:
        for note in notes:
            print(f"note: {note}", file=sys.stderr)
        action = "would copy" if args.dry_run else "copied"
        print(f"{action} {len(payload)} bytes from {path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
