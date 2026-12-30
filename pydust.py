#!/data/data/com.termux/files/usr/bin/env python
"""
dust.py — a dependency-free Python implementation of the useful core
of dust.

Python 3.14+, Linux/POSIX.
Install as ~/bin/dust and chmod +x.
Disk usage is measured in allocated blocks by default; -s selects
apparent size.

"""

from __future__ import annotations
import argparse
from collections import defaultdict
import contextlib
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
from typing import Any, Iterator


__version__ = "0.1.0"


@dataclass(slots=True)
class Entry:
    path: Path
    name: str
    is_dir: bool
    size: int = 0
    files: int = 0
    depth: int = 0
    parent: "Entry | None" = None
    children: list["Entry"] = field(default_factory=list)
    error: str | None = None

    @property
    def display_size(self) -> int:
        return self.size


def allocated_size(st: os.stat_result, apparent: bool) -> int:
    if apparent:
        return st.st_size
    # st_blocks is expressed in 512-byte units on POSIX.
    return getattr(st, "st_blocks", 0) * 512 or st.st_size


def parse_size(value: str) -> int:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kmgtpe]?i?b?)?\s*", value, re.IGNORECASE)
    if not match:
        msg = f"invalid size: {value!r}"
        raise argparse.ArgumentTypeError(msg)
    number = float(match.group(1))
    unit = (match.group(2) or "b").lower()
    powers = {
        "": 1,
        "b": 1,
        "k": 1000,
        "kb": 1000,
        "m": 1000**2,
        "mb": 1000**2,
        "g": 1000**3,
        "gb": 1000**3,
        "t": 1000**4,
        "tb": 1000**4,
        "ki": 1024,
        "kib": 1024,
        "mi": 1024**2,
        "mib": 1024**2,
        "gi": 1024**3,
        "gib": 1024**3,
        "ti": 1024**4,
        "tib": 1024**4,
    }
    if unit not in powers:
        msg = f"unknown size unit: {unit}"
        raise argparse.ArgumentTypeError(msg)
    return int(number * powers[unit])


def human(size: int, mode: str = "iec") -> str:
    if mode == "b":
        return f"{size}B"
    si = mode in {"si", "kb", "mb", "gb"}
    base = 1000 if si else 1024
    start = {"kb": 1, "kib": 1, "mb": 2, "mib": 2, "gb": 3, "gib": 3}.get(mode, 0)
    units = ("B", "kB", "MB", "GB", "TB", "PB") if si else ("B", "KiB", "MiB", "GiB", "TiB", "PiB")
    value = float(size)
    index = 0
    while value >= base and index < len(units) - 1:
        value /= base
        index += 1
    if start and index == 0:
        return f"{value / (base**start):.1f}{units[start]}"
    return f"{value:.1f}{units[index]}" if index else f"{size}B"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dust",
        description="A more intuitive du: show where disk space is being used.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("paths", nargs="*", type=Path, help="directories/files to scan (default: .)")
    p.add_argument("-p", "--full-path", action="store_true", help="show full paths")
    p.add_argument(
        "-s", "--apparent-size", action="store_true", help="use logical file sizes instead of allocated blocks"
    )
    p.add_argument("-n", "--number-of-lines", type=int, default=None, metavar="N", help="maximum displayed entries")
    p.add_argument("-d", "--depth", type=int, default=None, metavar="N", help="maximum directory depth")
    kind = p.add_mutually_exclusive_group()
    kind.add_argument("-D", "--only-dir", action="store_true", help="display directories only")
    kind.add_argument("-F", "--only-file", action="store_true", help="display files only")
    p.add_argument("-r", "--reverse", action="store_true", help="show smallest entries first")
    p.add_argument("-o", "--output-format", choices=("si", "b", "kb", "kib", "mb", "mib", "gb", "gib"), default="iec")
    p.add_argument(
        "-X",
        "--ignore-directory",
        action="append",
        default=[],
        metavar="NAME",
        help="ignore matching file/directory name (repeatable)",
    )
    p.add_argument("-x", "--limit-filesystem", action="store_true", help="do not cross filesystem boundaries")
    p.add_argument("-b", "--no-percent-bars", action="store_true", help="disable percentage bars")
    p.add_argument("-B", "--bars-on-right", action="store_true", help="put bars after the path")
    p.add_argument("-i", "--ignore-hidden", action="store_true", help="ignore hidden files and directories")
    p.add_argument("-c", "--no-colors", action="store_true", help="disable colors")
    p.add_argument("-C", "--force-colors", action="store_true", help="force ANSI colors")
    p.add_argument("-f", "--filecount", action="store_true", help="count files instead of bytes")
    p.add_argument(
        "-z", "--min-size", type=parse_size, default=0, metavar="SIZE", help="omit entries smaller than SIZE"
    )
    p.add_argument("-e", "--filter", action="append", default=[], metavar="REGEX", help="include paths matching regex")
    p.add_argument(
        "-v", "--invert-filter", action="append", default=[], metavar="REGEX", help="exclude paths matching regex"
    )
    p.add_argument("-L", "--dereference-links", action="store_true", help="follow symbolic links to directories")
    p.add_argument("-R", "--screen-reader", action="store_true", help="plain output with depth column")
    p.add_argument("--skip-total", action="store_true", help="omit total row")
    p.add_argument("-j", "--json", action="store_true", help="emit JSON")
    p.add_argument("--files-from", metavar="FILE", help="read newline-separated paths from FILE ('-' for stdin)")
    p.add_argument("--files0-from", metavar="FILE", help="read NUL-separated paths from FILE ('-' for stdin)")
    p.add_argument(
        "--collapse", action="append", default=[], metavar="NAME", help="do not descend into matching directory names"
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def read_paths(args: argparse.Namespace) -> list[Path]:
    paths = list(args.paths)
    source = args.files0_from or args.files_from
    if source:
        data = sys.stdin.buffer.read() if source == "-" else Path(source).read_bytes()
        chunks = data.split(b"\0") if args.files0_from else data.splitlines()
        paths.extend(Path(os.fsdecode(item)) for item in chunks if item)
    return paths or [Path()]


def compile_patterns(items: list[str], option: str) -> list[re.Pattern[str]]:
    try:
        return [re.compile(item) for item in items]
    except re.error as exc:
        msg = f"dust: invalid {option} regex: {exc}"
        raise SystemExit(msg) from exc


def scan_root(
    root_path: Path,
    args: argparse.Namespace,
    includes: list[re.Pattern[str]],
    excludes: list[re.Pattern[str]],
    seen_inodes: set[tuple[int, int]],
    root_dev: int | None,
) -> Entry:
    try:
        root_stat = root_path.stat() if args.dereference_links else root_path.lstat()
    except OSError as exc:
        print(f"dust: {root_path}: {exc}", file=sys.stderr)
        return Entry(root_path, str(root_path), False, error=str(exc))

    root_is_dir = stat.S_ISDIR(root_stat.st_mode)
    root = Entry(root_path, root_path.name or str(root_path), root_is_dir)
    root.size = allocated_size(root_stat, args.apparent_size)
    root.files = 0 if root_is_dir else 1
    root.depth = 0
    if not root_is_dir:
        return root

    if args.limit_filesystem:
        root_dev = root_stat.st_dev

    # Iterative post-order traversal avoids Python recursion limits on deep trees.
    stack: list[tuple[Entry, bool, set[tuple[int, int]] | None]] = [(root, False, None)]
    visited_dirs: set[tuple[int, int]] = {(root_stat.st_dev, root_stat.st_ino)}
    while stack:
        node, expanded, _ = stack.pop()
        if expanded:
            node.size += sum(child.size for child in node.children)
            node.files += sum(child.files for child in node.children)
            continue
        stack.append((node, True, None))
        try:
            with os.scandir(node.path) as iterator:
                entries = list(iterator)
        except OSError as exc:
            node.error = str(exc)
            continue

        children: list[Entry] = []
        for item in entries:
            name = item.name
            if name in args.ignore_directory or (args.ignore_hidden and name.startswith(".")):
                continue
            path = node.path / name
            try:
                lst = item.stat(follow_symlinks=args.dereference_links)
                is_link = item.is_symlink()
                is_dir = stat.S_ISDIR(lst.st_mode)
                if is_link and not args.dereference_links:
                    is_dir = False
                if args.limit_filesystem and root_dev is not None and lst.st_dev != root_dev:
                    continue
                if is_dir and args.dereference_links:
                    inode = (lst.st_dev, lst.st_ino)
                    if inode in visited_dirs:
                        continue
                    visited_dirs.add(inode)
                size = allocated_size(lst, args.apparent_size)
                rel = str(path)
                if includes and not any(pattern.search(rel) for pattern in includes):
                    # Keep directories so a matching descendant can still be found.
                    if not is_dir:
                        continue
                if any(pattern.search(rel) for pattern in excludes) and not is_dir:
                    continue
                if not is_dir and size < args.min_size:
                    continue
                if not args.apparent_size and not args.filecount and not args.dereference_links:
                    if stat.S_ISREG(lst.st_mode):
                        inode_key = (lst.st_dev, lst.st_ino)
                        if inode_key in seen_inodes:
                            size = 0
                        else:
                            seen_inodes.add(inode_key)
                child = Entry(path, name, is_dir, size, 0 if is_dir else 1, node.depth + 1, node)
                children.append(child)
            except OSError as exc:
                print(f"dust: {path}: {exc}", file=sys.stderr)
                continue

        node.children = children
        # Collapsed directories contribute their own metadata size but are not traversed.
        for child in reversed(children):
            if child.is_dir and child.name not in args.collapse:
                stack.append((child, False, None))
            elif child.is_dir:
                child.files = 0
    return root


def flatten(root: Entry, max_depth: int | None) -> Iterator[Entry]:
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        if node.is_dir and (max_depth is None or node.depth < max_depth):
            stack.extend(reversed(node.children))


def render_tree(roots: list[Entry], args: argparse.Namespace) -> None:
    color = (args.force_colors or (sys.stdout.isatty() and not args.no_colors)) and not args.screen_reader
    if args.no_colors:
        color = False
    reset = "\033[0m"
    palette = ("\033[36m", "\033[32m", "\033[33m", "\033[35m", "\033[34m")
    rows: list[tuple[Entry, Entry]] = []
    for root in roots:
        for node in flatten(root, args.depth):
            if node is root and node.is_dir:
                continue
            if args.only_dir and not node.is_dir:
                continue
            if args.only_file and node.is_dir:
                continue
            if node.size < args.min_size:
                continue
            rows.append((root, node))

    rows.sort(key=lambda pair: pair[1].files if args.filecount else pair[1].size, reverse=not args.reverse)
    if args.number_of_lines is None:
        limit = max(1, shutil.get_terminal_size((80, 24)).lines - 4)
    else:
        limit = max(0, args.number_of_lines)
    rows = rows[:limit]

    max_size = max((root.size for root in roots), default=0)
    width = max((len(str(node.path if args.full_path else node.name)) for _, node in rows), default=10)
    width = min(max(width, 10), max(10, shutil.get_terminal_size((80, 24)).columns - 34))
    total_count = sum(root.files for root in roots)
    for root, node in rows:
        amount = node.files if args.filecount else node.size
        total = root.files if args.filecount else root.size
        percent = (amount / total * 100) if total else 0.0
        path = str(node.path) if args.full_path else node.name
        path = path.replace("\n", "\\n")
        depth = f"{node.depth:>3} " if args.screen_reader else ""
        bar_len = max(0, min(30, round(percent / 100 * 30)))
        bar = "█" * bar_len
        if color and bar:
            bar = palette[min(node.depth, len(palette) - 1)] + bar + reset
        size_text = f"{amount:,}" if args.filecount else human(amount, args.output_format)
        pct = f"{percent:5.1f}%" if not args.no_percent_bars else ""
        graph = f"[{bar:<30}]" if not args.no_percent_bars else ""
        if args.bars_on_right:
            print(f"{depth}{size_text:>9} {path:<{width}} {pct:>6} {graph}")
        else:
            print(f"{depth}{size_text:>9} {pct:>6} {graph:<40} {path}")

    if not args.skip_total:
        for root in roots:
            amount = root.files if args.filecount else root.size
            size_text = f"{amount:,}" if args.filecount else human(amount, args.output_format)
            print(f"{'TOTAL':>9} {'':>6} {'':<40} {root.path}")


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.depth is not None and args.depth < 0:
        parser.error("--depth must be >= 0")
    if args.number_of_lines is not None and args.number_of_lines < 0:
        parser.error("--number-of-lines must be >= 0")
    includes = compile_patterns(args.filter, "--filter")
    excludes = compile_patterns(args.invert_filter, "--invert-filter")
    try:
        paths = read_paths(args)
    except OSError as exc:
        parser.error(str(exc))

    seen: set[tuple[int, int]] = set()
    roots: list[Entry] = []
    for path in paths:
        roots.append(scan_root(path.expanduser(), args, includes, excludes, seen, None))

    if args.json:

        def as_dict(node: Entry) -> dict[str, Any]:
            return {
                "path": str(node.path),
                "name": node.name,
                "type": "directory" if node.is_dir else "file",
                "size": node.size,
                "files": node.files,
                "depth": node.depth,
                "error": node.error,
                "children": [as_dict(child) for child in node.children],
            }

        json.dump([as_dict(root) for root in roots], sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
    else:
        render_tree(roots, args)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        with contextlib.suppress(OSError):
            sys.stdout.close()
        raise SystemExit(0)
