#!/data/data/com.termux/files/usr/bin/env python

"""
Distribute the files below a directory into folders grouped by file
size.
Collects the files (skipping the usual noise directories), sorts them
by size and moves them into numbered folders that each hold a similar
number of files and a similar size range, so batches of comparable
size can be processed together.

Usage:
    foldesiz

Examples:
    $ foldesiz Runs as a script (python foldesiz.py) in the
    directory it should act on; the module can also be imported.

"""

from __future__ import annotations
import argparse
import operator
from pathlib import Path
import shutil
import sys

from dh import fsz, should_skip, unique_path


def get_all_files(cwd: Path):
    files = []
    for path in cwd.rglob("*"):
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
