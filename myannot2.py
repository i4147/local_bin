#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: myannot2.py -- minimal argparse CLI that annotates Python files
in place via a LibCST-based annotator, run in parallel, writing back only on change.

PURPOSE & SCOPE
- Implement a standalone Linux/Termux CLI named myannot2.py that walks given files or
  directories and rewrites each Python file with automatically inserted type annotations.
- The heavy lifting lives in two sibling bin modules that MUST be imported, never
  reimplemented: codeutils (Annotator) and dh (atomic_write, get_pyfiles, gsz, mpf, rrs).
- Layout: Termux env shebang on line 1, then this docstring, then
  "from __future__ import annotations", imports, three functions, a __main__ guard.

FUNCTIONAL REQUIREMENTS
- CLI surface: one positional argument "paths", nargs="*", default ["."], help text
  exactly "files or directories to process (default: current directory, recursive)";
  parser description exactly "Annotate Python files in place.".
- Per file: read as UTF-8, transform, and if the annotated source differs, rewrite the
  file in place and report the size change; unchanged files are never written.
- A path that is neither an existing directory nor a regular file prints
  "warning: path not found: <path>" to stderr and is skipped; never fatal.
- The program always exits 0.

PUBLIC INTERFACE
- def process_file(path: Path) -> bool
  Read path as UTF-8; snapshot byte size via gsz(path); transform with
  Annotator(silent=True).run(code); if changed, write the new source to the same path
  via atomic_write(path, new_code, encoding="utf-8"), then call rrs(path, before, after)
  with the freshly measured size; return True iff rewritten, else False.
- def collect_files(paths: list[str]) -> list[Path]
  Expand each argument in order: directory -> get_pyfiles(path) (recursive .py
  discovery); regular file -> [path]; anything else -> warn on stderr and skip.
  Deduplicate by str(Path.resolve()), keeping first-seen order.
- def main(argv: list[str] | None = None) -> int
  Build the parser, parse argv (None means sys.argv[1:]), run
  mpf(process_file, collect_files(args.paths)), return 0.
- Entry point: "if __name__ == "__main__": raise SystemExit(main())".

ARCHITECTURE & ALGORITHMS
- Annotator(silent=True).run(code) is a pure source-to-source transform returning the
  annotated source string; silent=True suppresses its own logging.
- dh helper contracts: mpf(func, files) applies func to every file (parallel map with
  progress display); gsz(path) returns file size in bytes; rrs(path, before, after)
  prints a before/after size report; atomic_write(path, text, encoding=...) writes via
  temp file plus atomic rename.
- No module-level constants, no classes, no logging of its own; exactly three functions.

EDGE CASES & ERROR HANDLING
- Nonexistent paths: warned to stderr and skipped, never fatal.
- The same file reachable through multiple arguments is processed exactly once.
- Files whose annotated output equals their input are never rewritten (mtime preserved).
- UTF-8 decode errors and transform exceptions propagate uncaught (no local try/except).

NON-FUNCTIONAL
- In-place rewrites are atomic; no backups are made.
- Deterministic: identical input yields identical output; no network, no caches, no
  state beyond the files themselves.
- Portable across Linux and Termux/Android (Python 3.11+, plain argparse only)."""

from __future__ import annotations
import argparse
from pathlib import Path
import sys

from codeutils import Annotator
from dh import atomic_write, get_pyfiles, gsz, mpf, rrs


def process_file(path: Path) -> bool:
    code = path.read_text(encoding="utf-8")
    before = gsz(path)
    new_code = Annotator(silent=True).run(code)
    if code != new_code:
        atomic_write(new_code, encoding="utf-8")
        after = gsz(path)
        rrs(path, before, after)
        return True
    return False


def collect_files(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    seen: set[str] = set()
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            candidates = get_pyfiles(path)
        elif path.is_file():
            candidates = [path]
        else:
            print(f"warning: path not found: {path}", file=sys.stderr)
            continue
        for file in candidates:
            key = str(file.resolve())
            if key not in seen:
                seen.add(key)
                out.append(file)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Annotate Python files in place.")
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        help="files or directories to process (default: current directory, recursive)",
    )
    args = parser.parse_args(argv)
    mpf(process_file, collect_files(args.paths))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
