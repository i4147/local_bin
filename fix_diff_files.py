#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from secrets import randbelow
import sys
from typing import Iterable, Iterator, Optional

from dh import cprint


# fmt: off

SHEBANG = "#!/data/data/com.termux/files/usr/bin/env python"


def process_file(path: Path) -> tuple[Path, int, Optional[str]]:
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError) as exc:
        return path, 0, f"{type(exc).__name__}: {exc}"

    changed = 0
    out = []
    minus = []
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if SHEBANG not in line:
            continue
        if not line.startswith("-"):
            out.append(line)
        else:
            minus.append(line)

    if not out:
        return None
    r = randbelow(255)
    g = randbelow(255)
    b = randbelow(255)
    for line in lines:
        if line not in minus:
            print(line)
        else:
            cprint(line, color=(r, g, b))
    r = randbelow(255)
    g = randbelow(255)
    b = randbelow(255)
    cprint("".join(out), color=(r, g, b))
    ans = input()
    if ans != "y":
        return None
    try:
        path.write_text("".join(out), encoding="utf-8")
    except OSError as exc:
        return None

    return None


def collect_files(paths: list[str]) -> list[Path]:
    """Expand directory arguments to the .py files they contain, recursively."""
    out: list[Path] = []
    seen: set[str] = set()
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            candidates: Iterable[Path] = path.rglob("*.py")
        elif path.is_file():
            candidates = [path]
        else:
            print(f"warning: path not found: {raw}", file=sys.stderr)
            continue
        for candidate in candidates:
            key = str(candidate.resolve())
            if key not in seen:
                seen.add(key)
                out.append(candidate)
    return out


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Fix diff-contaminated shebang lines in Python files.")
    parser.add_argument("paths", nargs="*", help="files or directories to process (default: current directory, recursive)")
    args = parser.parse_args(argv)
    for f in collect_files(args.paths or ["."]):
        process_file(f)


if __name__ == "__main__":
    raise SystemExit(main())
