#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import argparse
import shutil
from pathlib import Path
import sys

L1 = "[egg_info]"
L2 = "tag_build = "
L3 = "tag_date = 0"
SETUPCFG = """[egg_info]
tag_build =
tag_date = 0
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Remove Python build artifacts: build/dist/target dirs, *.egg-info dirs, "
        "PKG-INFO files and generated setup.cfg files."
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        help="files or directories to clean, searched recursively (default: current directory)",
    )
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help=argparse.SUPPRESS,  # kept for compatibility; directories are always searched recursively now
    )
    return parser.parse_args()


def is_setupcfg(fn: Path) -> bool:
    content = fn.read_text(encoding="utf8")
    if content == SETUPCFG:
        return True
    lines = content.splitlines(keepends=False)
    return bool(lines[0] == L1 and lines[1] == L2 and lines[2] == L3)


if __name__ == "__main__":
    args = parse_args()
    targets = []
    seen = set()
    for base in map(Path, args.paths):
        if base.is_dir():
            cands = base.rglob("*")
        elif base.is_file():
            cands = [base]
        else:
            print(f"warning: path not found: {base}", file=sys.stderr)
            continue
        for item in cands:
            key = item.resolve()
            if key not in seen:
                seen.add(key)
                targets.append(item)
    for item in targets:
        if item.is_dir() and item.name in ("build", "dist", "target"):
            shutil.rmtree(str(item))
            print(f"{item.name} removed.")
        if item.is_dir() and item.name.endswith("egg-info"):
            shutil.rmtree(str(item))
            print(f"{item.name} removed.")
        if item.is_file() and item.name == "PKG-INFO":
            item.unlink()
            print(f"{item.name} removed.")
        if item.is_file() and item.name == "setup.cfg" and is_setupcfg(item):
            item.unlink()
            print(f"{item.name} removed.")
