#!/data/data/com.termux/files/usr/bin/env python

"""Remove leading '-' characters from every line of the given files, in place.

Usage:
    python strip_plus.py [FILE_OR_DIR ...] [-j N]

- With no arguments, the current directory ('.') is walked recursively.
- Directories are always searched recursively.
- Binary / non-UTF-8 files are skipped with a warning.
"""

from __future__ import annotations

import argparse
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Iterable, Iterator, Optional


def process_file(path: Path) -> tuple[Path, int, Optional[str]]:
    """Strip one leading '+' from each line of *path*, in place.

    Returns (path, number_of_lines_changed, error_message_or_None).
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError) as exc:
        return path, 0, f"{type(exc).__name__}: {exc}"

    changed = 0
    out: list[str] = []
    for line in text.splitlines(keepends=True):
        if line.startswith("-"):
            out.append(line[1:])
            changed += 1
        elif line.startswith("+"):
            print(line)
            continue
        else:
            out.append(line)

    if changed:
        try:
            path.write_text("".join(out), encoding="utf-8")
        except OSError as exc:
            return path, 0, f"{type(exc).__name__}: {exc}"

    return path, changed, None


def iter_files(paths: Iterable[str]) -> Iterator[Path]:
    """Yield unique regular files from *paths* (recursing into directories)."""
    seen: set[Path] = set()
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            candidates: Iterable[Path] = (f for f in p.rglob("*") if f.is_file())
        elif p.is_file():
            candidates = (p,)
        else:
            print(f"warning: {p} does not exist", file=sys.stderr)
            continue

        for f in candidates:
            rp = f.resolve()
            if rp in seen:
                continue
            seen.add(rp)
            yield f


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Remove leading '+' characters from lines of files (in place).")
    ap.add_argument(
        "paths",
        nargs="*",
        help="files or directories to process (default: '.')",
    )
    ap.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=None,
        help="number of worker processes (default: CPU count)",
    )
    args = ap.parse_args(argv)

    paths = args.paths or ["."]
    files = list(iter_files(paths))
    if not files:
        print("no files found", file=sys.stderr)
        return 1

    total_changed = 0
    failures = 0

    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(process_file, f) for f in files]
        for fut in as_completed(futures):
            path, changed, err = fut.result()
            if err:
                failures += 1
                print(f"skip {path}: {err}", file=sys.stderr)
            elif changed:
                total_changed += changed
                print(f"updated {path} ({changed} line(s))")

    print(
        f"processed {len(files)} file(s); stripped '+' from {total_changed} line(s); {failures} failure(s)",
        file=sys.stderr,
    )
    return 0 if failures == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
