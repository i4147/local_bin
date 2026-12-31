#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: shebang-filter.py, a git clean/smudge
filter that rewrites the shebang line of a byte stream between absolute
interpreter paths and portable /usr/bin/env forms, piping stdin to stdout
in fixed-size chunks.

PURPOSE & SCOPE
- Filter driver for git attributes (clean and smudge modes); reads raw
  bytes on stdin, writes raw bytes on stdout; Termux-aware through the
  PREFIX environment variable; no argparse; loguru is imported and a
  stderr logger configured at module level, output uses plain writes.

FUNCTIONAL REQUIREMENTS
- Invocation: sys.argv[1] must be exactly "clean" or "smudge"; anything
  else writes "usage: shebang-filter clean|smudge\n" to stderr and exits
  with code 2.
- Read the first CHUNK (65536) bytes of stdin; if the stream does not
  start with b"#!" or no newline occurs within that chunk, copy the head
  and the rest through unchanged.
- Otherwise split the head at the first newline into first line and tail;
  decode the part after "#!" as UTF-8 with surrogateescape and split on
  whitespace into interpreter token and optional rest.
- clean mode: when the interpreter is an absolute path (starts with "/")
  whose basename is not "env", replace the line with "#!/usr/bin/env
  {basename}" when no rest remains, or "#!/usr/bin/env -S {basename}
  {rest}" when one does; every other first line passes through unchanged.
- smudge mode: only when the interpreter token equals "/usr/bin/env":
  strip the rest; drop a leading "-S " (then strip again); split into
  command and optional arguments; when PREFIX/bin/{command} exists as a
  file, emit "#!{PREFIX}/bin/{command}" plus " {args}" when arguments
  remain; otherwise leave the line unchanged.
- Output: the (possibly rewritten) first line encoded UTF-8 with
  surrogateescape, then a newline, the tail of the first chunk, and the
  rest of stdin copied in CHUNK-sized reads.

PUBLIC INTERFACE
- PREFIX = os.environ.get("PREFIX", "/data/data/com.termux/files/usr");
  BIN_DIR = Path(PREFIX) / "bin"; CHUNK: int = 65536.
- copy_rest(src: Path, dst: Path) -> None: loop read(CHUNK)/write until
  EOF; called with the binary stdin/stdout buffers.
- clean(interp: Path, rest: str) -> str: portability rewrite above.
- smudge(interp: str, rest: str) -> str | None: Termux rewrite above;
  None means leave the line as-is.
- main() -> None: the filter driver; guard raises SystemExit(main()).
- Module level: logger.remove(); logger.add(sys.stderr, level=
  os.environ.get("LOGURU_LEVEL", "INFO"), format "<green>{time:HH:mm:ss}
  </green> | <level>{level: <8}</level> | <level>{message}</level>").

ARCHITECTURE & ALGORITHMS
- Byte-stream design: only the shebang payload is ever decoded; the body
  is never interpreted; surrogateescape round-trips arbitrary bytes.
- Must use only os, sys, pathlib, and loguru.

EDGE CASES & ERROR HANDLING
- Empty input, no shebang, or a first line longer than 64 KiB (no newline
  in the first chunk): identity filter.
- Relative or bare-name interpreters, and basenames "env", are untouched
  by clean; smudge leaves lines alone when the target binary is missing
  or the rest is empty; an interpreter with no rest makes clean emit the
  plain env form.

NON-FUNCTIONAL
- Constant-memory streaming (64 KiB chunks); no temp files; safe for git
  filter driver use.
- Shebang '#!/data/data/com.termux/files/usr/bin/env python'."""

from __future__ import annotations
import os
from pathlib import Path
import sys

from loguru import logger


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

PREFIX = os.environ.get("PREFIX", "/data/data/com.termux/files/usr")
BIN_DIR = Path(PREFIX) / "bin"
CHUNK: int = 65536


def copy_rest(src: Path, dst: Path) -> None:
    while True:
        b = src.read(CHUNK)
        if not b:
            return
        dst.write(b)


def clean(interp: Path, rest: str) -> str:
    base = Path(interp).name
    if rest:
        return f"#!/usr/bin/env -S {base} {rest}"
    return f"#!/usr/bin/env {base}"


def smudge(interp: str, rest: str) -> str | None:
    if interp != "/usr/bin/env":
        return None
    rest = rest.strip()
    if not rest:
        return None
    if rest.startswith("-S "):
        rest = rest[3:].strip()
    parts = rest.split(None, 1)
    cmd = parts[0]
    args = parts[1] if len(parts) > 1 else ""
    target = BIN_DIR / cmd
    if not target.is_file():
        return None  # interpreter not installed — leave as-is
    return f"#!{target}" + (" " + args if args else "")


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("clean", "smudge"):
        sys.stderr.write("usage: shebang-filter clean|smudge\n")
        sys.exit(2)
    mode = sys.argv[1]
    inp, out = sys.stdin.buffer, sys.stdout.buffer

    head = inp.read(CHUNK)
    nl = head.find(b"\n")
    # Not a shebang, or first line longer than 64 KB (impossible for a real
    # shebang — kernel only reads ~127 bytes): pass through untouched.
    if not head.startswith(b"#!") or nl < 0:
        out.write(head)
        copy_rest(inp, out)
        return

    first = head[:nl]
    tail = head[nl + 1 :]

    body = first[2:].decode("utf-8", "surrogateescape")
    parts = body.split(None, 1)
    interp = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""

    new = None
    if interp:
        if mode == "clean" and interp.startswith("/") and Path(interp).name != "env":
            new = clean(interp, rest)
        elif mode == "smudge":
            new = smudge(interp, rest)

    out.write(first if new is None else new.encode("utf-8", "surrogateescape"))
    out.write(b"\n")
    out.write(tail)
    copy_rest(inp, out)


if __name__ == "__main__":
    raise SystemExit(main())
