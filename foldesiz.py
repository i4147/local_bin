#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: foldesiz.py, a CLI that sorts a directory
tree's files by size and moves them into size-range-named folders so each
folder holds a comparable count of similarly sized files.

PURPOSE & SCOPE
- Termux/Linux script with shebang '#!/data/data/com.termux/files/usr/bin/env
  python' for bucketing files by size so batches of comparable size can be
  processed together.
- Deps: external shared module dh providing fsz(size, rounded=True) ->
  human-readable size string, should_skip(path) -> bool (noise-path filter),
  and unique_path(path) -> collision-free Path.

FUNCTIONAL REQUIREMENTS
- CLI (argparse, description 'Distribute files into folders grouped by file
  size.'): positional 'paths' (nargs='*', help 'files or directories to
  process (default: current directory, recursive)'); '-n/--num-folders'
  (type=int, default None, help 'number of folders to create (default:
  auto)').
- Collection: no paths -> [Path.cwd()]; a file root contributes itself with
  its stat size; a directory root contributes all files below it (recursive
  walk) except paths where dh.should_skip is true, as (path, size) pairs
  sorted ascending by size; a nonexistent root prints 'warning: path not
  found: <root>' to stderr and is skipped. De-duplicate by resolved path
  across roots, preserving first-seen order.
- Folder count: '-n' when given; else auto: fewer than 2 files -> 1;
  otherwise range = max(size) - min(size), target range per folder =
  range / 100, num_folders = max(1, int(range / target)) (i.e. normally 100),
  capped at the file count; a zero size range yields 1 folder.
- Folder creation: split the sorted size list into num_folders contiguous
  chunks (first remainder chunks get one extra file); each non-empty chunk
  names its folder f'{fsz(min, rounded=True)}-{fsz(max, rounded=True)}'
  with spaces removed and lowercased, creates it under the base directory
  (mkdir exist_ok=True, parents=True), and records (min, max, name).
- Distribution: for each (path, size), find the first recorded range with
  min <= size <= max; destination is base/<folder>/<basename>, made unique
  with dh.unique_path, then shutil.move; a move Exception prints 'Failed to
  move <path>: <e>'; a size matching no range prints 'No folder match for
  <name> (<size with thousands separators> bytes)'.
- Console flow: '<n> dirs will be created', then after distribution
  'Folderization complete!'. No files found -> 'No files found.' and stop.
- Base directory: the single root when exactly one root was given and it is
  a directory; otherwise Path.cwd().

PUBLIC INTERFACE
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: shared glob helper, specified under ARCHITECTURE.
- get_all_files(cwd: Path): list of (Path, size-in-bytes) tuples for every
  non-skipped regular file below cwd, sorted by size
  (operator.itemgetter(1)).
- get_num_folders(files: list[Path]) -> int: auto count per the formula
  above (files is the (path, size) list; signature keeps list[Path]).
- create_range_folders(cwd: Path, files: list[Path], num_folders: int):
  creates the folders and returns list[(min_size, max_size, folder_name)].
- distribute_files(files: list[Path], folders: list[Path], cwd: Path) ->
  None: moves files into their range folder (folders entries are the
  (min, max, name) tuples).
- main() -> None; __main__ guard: raise SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Pipeline: collect -> dedupe -> compute count -> create folders from sorted
  size chunks -> move each file into the first containing range.
- _scandir_glob reproduces Path.glob()/Path.rglob() semantics exactly ('*',
  '?', '[...]', whole-component '**'; dotfiles matched; '**' never descends
  into symlinked directories) but walks with os.scandir so entries are
  classified without extra stat() calls; OSError per entry or directory is
  swallowed; a non-directory root yields nothing. Validation: leading '/' ->
  NotImplementedError('Non-relative patterns are unsupported'); empty
  pattern in non-recursive mode -> ValueError(f'Unacceptable pattern:
  {pattern!r}'); '**' inside a larger component -> ValueError("Invalid
  pattern: '**' can only be an entire path component"). Split on '/' dropping
  empty and '.' parts; trailing '/' appends an empty part; recursive=True
  prepends '**'; matchers are re.compile(translate(part)).match cached per
  distinct component (excluding '', '**', '..'; '..' recurses into
  directory/'..'); iter_dirs() yields a directory then its subdirectories
  depth-first (children from os.scandir with is_dir(follow_symlinks=False));
  select() descends one component at a time, matching directories only when
  components remain, deduping double-'**' results via a seen set.

EDGE CASES & ERROR HANDLING
- Fewer than 2 files, or all files the same size: exactly one folder.
- Two chunks may produce the same folder name (same rounded range); mkdir is
  exist_ok so both map to one folder.
- A failed move is reported and skipped, never aborting the run; a
  non-positive '--num-folders' is not guarded (division by zero).
- Folders are created before any move, so a distribution failure leaves the
  empty folders in place.

NON-FUNCTIONAL
- Moves (not copies) via shutil.move with unique_path collision avoidance;
  deterministic order (sizes sorted, first-seen dedupe); plain prints to
  stdout, warnings to stderr."""

from __future__ import annotations
import argparse
from fnmatch import translate
import operator
import os
from pathlib import Path
import re
import shutil
import sys
from typing import TYPE_CHECKING

from dh import fsz, should_skip, unique_path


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


def get_all_files(cwd: Path):
    files = []
    for path in _scandir_glob(cwd, "*", recursive=True):
        if should_skip(path):
            continue
        if path.is_file():
            size = path.stat().st_size
            files.append((path, size))
    return sorted(files, key=operator.itemgetter(1))


def get_num_folders(files: list[Path]) -> int:
    if len(files) < 2:
        return 1
    sizes = [size for _, size in files]
    max_size, min_size = (max(sizes), min(sizes))
    range_size = max_size - min_size
    target_range_per_folder = range_size / 100
    num_folders = max(1, int(range_size / target_range_per_folder))
    return min(num_folders, len(files))


def create_range_folders(cwd: Path, files: list[Path], num_folders: int):
    sizes = sorted([size for _, size in files])
    folder_ranges = []
    files_per_folder = len(files) // num_folders
    remainder = len(files) % num_folders
    start_idx = 0
    for i in range(num_folders):
        end_idx = start_idx + files_per_folder + (1 if i < remainder else 0)
        folder_files = sizes[start_idx:end_idx]
        if folder_files:
            min_size, max_size = (min(folder_files), max(folder_files))
            folder_name = f"{fsz(min_size, rounded=True)}-{fsz(max_size, rounded=True)}".replace(" ", "").lower()
            folder_ranges.append((min_size, max_size, folder_name))
            folder_path = Path(cwd).joinpath(folder_name)
            Path(folder_path).mkdir(exist_ok=True, parents=True)
        start_idx = end_idx
    return folder_ranges


def distribute_files(files: list[Path], folders: list[Path], cwd: Path) -> None:
    size_to_folder = {}
    for min_size, max_size, folder_name in folders:
        size_to_folder[min_size, max_size] = folder_name
    moved_count = 0
    for path, size in files:
        for (min_size, max_size), folder_name in size_to_folder.items():
            if min_size <= size <= max_size:
                dest_folder = Path(cwd).joinpath(folder_name)
                dest_path = Path(dest_folder).joinpath(Path(path).name)
                try:
                    dest_path = unique_path(dest_path)
                    shutil.move(path, dest_path)
                    moved_count += 1
                    break
                except Exception as e:
                    print(f"Failed to move {path}: {e}")
                break
        else:
            print(f"No folder match for {Path(path).name} ({size:,} bytes)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Distribute files into folders grouped by file size.")
    parser.add_argument(
        "paths", nargs="*", help="files or directories to process (default: current directory, recursive)"
    )
    parser.add_argument(
        "-n", "--num-folders", type=int, default=None, help="number of folders to create (default: auto)"
    )
    args = parser.parse_args()

    roots = [Path(p) for p in args.paths] or [Path.cwd()]
    files = []
    seen = set()
    for root in roots:
        if root.is_file():
            items = [(root, root.stat().st_size)]
        elif root.is_dir():
            items = get_all_files(root)
        else:
            print(f"warning: path not found: {root}", file=sys.stderr)
            continue
        for path, size in items:
            key = path.resolve()
            if key not in seen:
                seen.add(key)
                files.append((path, size))
    if not files:
        print("No files found.")
        return
    base = roots[0] if len(roots) == 1 and roots[0].is_dir() else Path.cwd()
    num_folders = args.num_folders if args.num_folders is not None else get_num_folders(files)
    print(f"{num_folders} dirs will be created")
    folders = create_range_folders(base, files, num_folders)
    distribute_files(files, folders, base)
    print("Folderization complete!")


if __name__ == "__main__":
    raise SystemExit(main())
