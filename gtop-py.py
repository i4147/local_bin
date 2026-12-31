#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: gtop-py.py, a CLI that prints the largest file under paths.

PURPOSE & SCOPE
- Implement a standalone Python 3 utility (shebang "#!/data/data/com.termux/files/usr/bin/env
  python", then "from __future__ import annotations") that scans the given paths and prints at
  most one line of stdout: the path of the largest regular file. The size is never printed.
- Files named on the command line compete as single candidates; a directory contributes its
  immediate regular files plus, for each non-skipped subdirectory, the largest file anywhere
  beneath that subdirectory (recursive within subtrees).
- Runnable via the guard "if __name__ == '__main__':" followed by "raise SystemExit(main())";
  main() returns None, so the normal exit code is 0.

PUBLIC INTERFACE
- SKIP_DIRS: frozenset[str] containing exactly ".git", ".hg", ".svn", "node_modules",
  "__pycache__", ".venv", "venv", ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
  ".idea", ".vscode", ".cache".
- walk_files(root: Path) -> Iterator[tuple[Path, int]]: depth-first scan driven by an explicit
  list used as a LIFO stack initialized to [root]; per directory use os.scandir in a with-block;
  drop every entry where entry.is_symlink() is true; push subdirectories only when
  entry.is_dir(follow_symlinks=False) and entry.name not in SKIP_DIRS; for regular files
  (entry.is_file(follow_symlinks=False)) yield
  (Path(entry.path), entry.stat(follow_symlinks=False).st_size); OSError from scandir silently
  drops that directory, OSError from stat silently skips that file.
- largest_in(root: Path) -> tuple[Path, int] | None: exactly
  max(walk_files(root), key=lambda t: t[1], default=None).
- split_top_level(start: Path) -> tuple[list[Path], list[tuple[Path, int]]]: one non-recursive
  os.scandir pass returning (subdirectory Paths not named in SKIP_DIRS, (Path, st_size) pairs
  for regular top-level files); same symlink rules; OSError from scandir yields two empty lists.
- main() -> None: builds the argparse CLI below and prints the winner; "from multiprocessing
  import Pool" happens inside main, not at module import time.

CLI SURFACE
- argparse.ArgumentParser(description="Print the largest file below the given path(s).").
- Positional "paths": nargs="*", default ["."], help "files or directories to search (default:
  current directory, recursive)".
- Per raw path: if it is a directory, resolve() it and extend the subtree list and candidate
  list with split_top_level's result; elif it is a regular file, append
  (start.resolve(), start.stat(follow_symlinks=False).st_size), skipping on OSError; otherwise
  print "warning: path not found: {raw}" to stderr and continue.
- Subtrees are scanned via "with Pool(4) as pool:" and pool.imap_unordered(largest_in,
  subtrees); every non-None result is appended to the candidates.
- Winner: max(candidates, key=lambda t: t[1], default=None); when a winner exists print exactly
  best[0] and nothing else; when candidates are empty print nothing to stdout.

NON-FUNCTIONAL
- Never follow symlinks: the walk drops them outright and every is_dir/is_file/stat call uses
  follow_symlinks=False.
- Iterative (stack-based) traversal only, no recursion; no third-party dependencies.
- Ties in size resolve to the earliest candidate in list order (direct files and top-level
  files first, then pool results in completion order, so ties across subtrees are unordered).
- Missing or unreadable paths produce only a stderr warning; exit status remains 0."""

from __future__ import annotations
import argparse
import os
from pathlib import Path
import sys
from typing import Iterator


SKIP_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".idea",
    ".vscode",
    ".cache",
})


def walk_files(root: Path) -> Iterator[tuple[Path, int]]:
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in SKIP_DIRS:
                            stack.append(Path(entry.path))
                        continue
                    if entry.is_file(follow_symlinks=False):
                        try:
                            yield Path(entry.path), entry.stat(follow_symlinks=False).st_size
                        except OSError:
                            continue
        except OSError:
            continue


def largest_in(root: Path) -> tuple[Path, int] | None:
    return max(walk_files(root), key=lambda t: t[1], default=None)


def split_top_level(start: Path) -> tuple[list[Path], list[tuple[Path, int]]]:
    subtrees: list[Path] = []
    top_files: list[tuple[Path, int]] = []
    try:
        with os.scandir(start) as it:
            for entry in it:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in SKIP_DIRS:
                        subtrees.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    try:
                        top_files.append((Path(entry.path), entry.stat(follow_symlinks=False).st_size))
                    except OSError:
                        continue
    except OSError:
        pass
    return subtrees, top_files


def main() -> None:
    from multiprocessing import Pool

    parser = argparse.ArgumentParser(description="Print the largest file below the given path(s).")
    parser.add_argument(
        "paths", nargs="*", default=["."], help="files or directories to search (default: current directory, recursive)"
    )
    args = parser.parse_args()

    subtrees: list[Path] = []
    candidates: list[tuple[Path, int]] = []
    for raw in args.paths:
        start = Path(raw)
        if start.is_dir():
            subs, top = split_top_level(start.resolve())
            subtrees.extend(subs)
            candidates.extend(top)
        elif start.is_file():
            try:
                candidates.append((start.resolve(), start.stat(follow_symlinks=False).st_size))
            except OSError:
                continue
        else:
            print(f"warning: path not found: {raw}", file=sys.stderr)

    with Pool(4) as pool:
        for result in pool.imap_unordered(largest_in, subtrees):
            if result:
                candidates.append(result)

    best = max(candidates, key=lambda t: t[1], default=None)
    if best:
        print(best[0])


if __name__ == "__main__":
    raise SystemExit(main())
