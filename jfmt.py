#!/data/data/com.termux/files/usr/bin/env python

import os
import sys
import tokenize
from pathlib import Path

from codeutils import CodeFormatter
from dh import atomic_write, mpf, gsz, rrs, get_pyfiles


def process_file(filename: str) -> None:
    path = Path(filename)
    before = gsz(path)
    try:
        with tokenize.open(path) as source_file:
            code = source_file.read()
            encoding = source_file.encoding

        new_code = CodeFormatter(
            max_line_length=120, collapse=("collections", "calls", "comprehensions"), silent=True
        ).run(code)
        atomic_write(path, new_code)
        after = gsz(path)
        rrs(path, before, after)
        return
    except Exception:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
    return


def main() -> None:
    cwd = Path.cwd()
    args = sys.argv[1:]
    files = [Path(p) for p in args] if args else get_pyfiles(cwd)
    mpf(process_file, files)


if __name__ == "__main__":
    raise SystemExit(main())
