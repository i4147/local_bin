#!/data/data/com.termux/files/usr/bin/env python

"""
Utilities for remove pages of pdf.

"""

from __future__ import annotations
import argparse
from collections.abc import Callable
import importlib
import os
from pathlib import Path
import shutil
import sys
import tempfile

from loguru import logger

logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

RemoveFn = Callable[[Path, Path, int, int], None]
Backend = tuple[str, RemoveFn]


def _validate(total: int, start: int, end: int) -> None:
    if start < 0 or end < 0:
        msg = "page indices must be >= 0"
        raise ValueError(msg)
    if start > end:
        msg = "start must be <= end"
        raise ValueError(msg)
    if end >= total:
        msg = f"end page index {end} >= total pages {total}"
        raise ValueError(msg)
    if end - start + 1 >= total:
        msg = "cannot remove all pages from document"
        raise ValueError(msg)


def _try_pypdf() -> Backend | None:
    mod = None
    name = ""
    for candidate in ("pypdf", "PyPDF2"):
        try:
            mod = importlib.import_module(candidate)
            name = candidate
            break
        except ImportError:
            continue
    if mod is None:
        return None
    PdfReader = mod.PdfReader
    PdfWriter = mod.PdfWriter

    def remove(src: Path, dst: Path, start: int, end: int) -> None:
        reader = PdfReader(str(src))
        total = len(reader.pages)
        _validate(total, start, end)
        writer = PdfWriter()
        for i in range(total):
            if start <= i <= end:
                continue
            writer.add_page(reader.pages[i])
        with open(dst, "wb") as f:
            writer.write(f)

    return name, remove


def _try_pikepdf() -> Backend | None:
    try:
        import pikepdf
    except ImportError:
        return None

    def remove(src: Path, dst: Path, start: int, end: int) -> None:
        with pikepdf.open(str(src)) as pdf:
            total = len(pdf.pages)
            _validate(total, start, end)
            del pdf.pages[start : end + 1]
            pdf.save(str(dst))

    return "pikepdf", remove


def _try_pymupdf() -> Backend | None:
    try:
        import fitz
    except ImportError:
        return None

    def remove(src: Path, dst: Path, start: int, end: int) -> None:
        doc = fitz.open(str(src))
        try:
            _validate(doc.page_count, start, end)
            doc.delete_pages(list(range(start, end + 1)))
            doc.save(str(dst))
        finally:
            doc.close()

    return "pymupdf", remove


def _pick_backend() -> Backend:
    for factory in (_try_pypdf, _try_pikepdf, _try_pymupdf):
        b = factory()
        if b is not None:
            return b
    msg = "No PDF backend available; install one of: pypdf, PyPDF2, pikepdf, pymupdf"
    raise RuntimeError(msg)


def _positive_int(value: str) -> int:
    num = int(value)
    if num < 1:
        msg = "must be >= 1"
        raise argparse.ArgumentTypeError(msg)
    return num


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(description="Remove a range of pages from a PDF file in place.")
    parser.add_argument(
        "pdf",
        type=Path,
        nargs="*",
        help="PDF files or directories (default: collect *.pdf recursively from '.').",
    )
    parser.add_argument("--start", type=_positive_int, default=None, help="First 1-based page number to remove.")
    parser.add_argument("--end", type=_positive_int, default=None, help="Last 1-based page number to remove.")
    return parser


def _extract_trailing_range(argv: list[str] | None) -> tuple[list[str], "int | None", "int | None"]:
    "Pull a trailing START END integer pair off argv (legacy positional page range)."
    args = list(argv) if argv is not None else sys.argv[1:]
    nums = []
    while args and args[-1].isdigit():
        nums.insert(0, int(args.pop()))
    if len(nums) == 2:
        return args, nums[0], nums[1]
    args.extend(str(n) for n in nums)
    return args, None, None


def _collect_pdfs(paths: "list[Path]") -> "tuple[list[Path], list[Path]]":
    "Expand directories recursively into *.pdf files; return (pdfs, missing)."
    out: list[Path] = []
    missing: list[Path] = []
    seen: set[Path] = set()
    for p in paths:
        if p.is_dir():
            candidates: list[Path] = sorted(p.rglob("*.pdf"))
        elif p.is_file():
            candidates = [p]
        else:
            missing.append(p)
            continue
        for f in candidates:
            rp = f.resolve()
            if rp not in seen:
                seen.add(rp)
                out.append(rp)
    return out, missing


def main(argv: list[str] | None = None) -> int:
    "Run the command-line interface."
    remaining, pos_start, pos_end = _extract_trailing_range(argv)
    parser = build_parser()
    args = parser.parse_args(remaining)
    start = args.start if args.start is not None else pos_start
    end = args.end if args.end is not None else pos_end
    pdfs, missing = _collect_pdfs(args.pdf or [Path(".")])
    if missing:
        parser.error(f"PDF file does not exist or is a directory: {missing[0]}")
    if not pdfs:
        parser.error("no PDF files found")
    if start is None or end is None:
        parser.error("page range required: give START END after the paths, or --start/--end")
    if start > end:
        parser.error("start must be <= end")
    name, remove = _pick_backend()
    failed = 0
    for pdf in pdfs:
        fd, tmp_str = tempfile.mkstemp(suffix=".pdf", dir=str(pdf.parent))
        os.close(fd)
        tmp_path = Path(tmp_str)
        try:
            remove(pdf, tmp_path, start - 1, end - 1)
            shutil.move(str(tmp_path), str(pdf))
        except Exception as exc:
            if tmp_path.exists():
                tmp_path.unlink()
            failed += 1
            print(f"error: [{name}] failed on {pdf}: {exc}", file=sys.stderr)
            continue
        print(f"[{name}] removed pages {start}-{end} from {pdf}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
