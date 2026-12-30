#!/data/data/com.termux/files/usr/bin/env python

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
