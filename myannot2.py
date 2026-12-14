#!/data/data/com.termux/files/usr/bin/env python

from __future__ import annotations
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


def main(argv: list[str] | None = None) -> int:
    cwd = Path.cwd()
    args = sys.argv[1:]
    files = [Path(p) for p in args] if args else get_pyfiles(cwd)
    mpf(process_file, files)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
