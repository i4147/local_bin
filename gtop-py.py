#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import os
from multiprocessing import Pool
from pathlib import Path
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
    "build",
    "dist",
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
    start = Path(".").resolve()
    subtrees, candidates = split_top_level(start)

    with Pool(4) as pool:
        for result in pool.imap_unordered(largest_in, subtrees):
            if result:
                candidates.append(result)

    best = max(candidates, key=lambda t: t[1], default=None)
    if best:
        print(best[0])


if __name__ == "__main__":
    sys.exit(main())
