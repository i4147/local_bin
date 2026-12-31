#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: remove_pages_of_pdf.py, a CLI that removes a
contiguous 1-based page range from PDF files in place (temp file plus replace),
using the first importable of several PDF backends.

PURPOSE & SCOPE
- Termux/Linux script with shebang '#!/data/data/com.termux/files/usr/bin/env
  python'. Deletes pages START..END inclusive from each given PDF; at least one
  page must remain. Stdlib plus loguru; PDF work goes to pypdf/PyPDF2/pikepdf/
  pymupdf, imported lazily at run time.

FUNCTIONAL REQUIREMENTS
- Page range: '--start'/'--end' (1-based) or a legacy trailing pair of
  digit-only positional args peeled off argv before argparse (exactly 2
  trailing digits become START END; otherwise they are restored to argv).
  Explicit flags win over the positional pair.
- Positionals: PDF files or directories; directories expand recursively to
  '*.pdf' (sorted); default target list is [Path()] (cwd, recursive).
- parser.error (exit 2) for: missing path ("PDF file does not exist or is a
  directory: <p>"), no PDFs ("no PDF files found"), missing range ("page range
  required: give START END after the paths, or --start/--end"), start > end
  ("start must be <= end").
- Per file: write the trimmed PDF to tempfile.mkstemp(suffix='.pdf',
  dir=pdf.parent), then shutil.move it over the original. Success prints
  '[<backend>] removed pages <start>-<end> from <pdf>' to stdout. On any
  Exception: unlink the temp file, print 'error: [<backend>] failed on <pdf>:
  <exc>' to stderr, count the file as failed, keep going.
- Exit code 1 if any file failed, else 0.

PUBLIC INTERFACE
- RemoveFn = Callable[[Path, Path, int, int], None]; Backend = tuple[str, RemoveFn].
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: shared glob helper, specified under ARCHITECTURE.
- _validate(total: int, start: int, end: int) -> None: 0-based invariants;
  raises ValueError 'page indices must be >= 0' / 'start must be <= end' /
  'end page index {end} >= total pages {total}' / 'cannot remove all pages
  from document' for negative indices, start > end, end >= total, or a range
  covering every page.
- _try_pypdf() -> Backend | None: import the first importable of ('pypdf',
  'PyPDF2') (backend name = that module string); remove() uses PdfReader,
  validates, then writes a PdfWriter with every page whose index is outside
  [start, end].
- _try_pikepdf() -> Backend | None: None when pikepdf is missing; remove()
  opens via pikepdf.open, validates, does 'del pdf.pages[start:end+1]', saves.
- _try_pymupdf() -> Backend | None: None when fitz is missing; remove() opens
  via fitz.open, validates, doc.delete_pages(list(range(start, end + 1))),
  doc.save, doc.close in a finally block; name 'pymupdf'.
- _pick_backend() -> Backend: first non-None of (_try_pypdf, _try_pikepdf,
  _try_pymupdf); else RuntimeError('No PDF backend available; install one of:
  pypdf, PyPDF2, pikepdf, pymupdf').
- _positive_int(value: str) -> int: int(value); < 1 raises
  argparse.ArgumentTypeError('must be >= 1').
- build_parser() -> argparse.ArgumentParser: description 'Remove a range of
  pages from a PDF file in place.'; positional 'pdf' (type=Path, nargs='*',
  help "PDF files or directories (default: collect *.pdf recursively from
  '.')."); '--start'/'--end' (type=_positive_int, default=None, help 'First
  1-based page number to remove.' / 'Last 1-based page number to remove.').
- _extract_trailing_range(argv: list[str] | None) -> tuple[list[str],
  'int | None', 'int | None']: pops trailing args where arg.isdigit().
- _collect_pdfs(paths: list[Path]) -> tuple[list[Path], list[Path]]: returns
  (pdfs, missing); files pass through, directories expand, dedupe by
  Path.resolve() keeping first-seen order.
- main(argv: list[str] | None = None) -> int: full CLI flow (imports tempfile
  locally). __main__ guard: raise SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Import-time loguru setup: logger.remove() then logger.add(sys.stderr,
  level=os.environ.get('LOGURU_LEVEL', 'INFO'), format='<green>{time:HH:mm:ss}
  </green> | <level>{level: <8}</level> | <level>{message}</level>').
- _scandir_glob reproduces Path.glob()/Path.rglob() semantics exactly ('*',
  '?', '[...]', whole-component '**'; dotfiles matched; '**' never descends
  into symlinked directories) but walks with os.scandir so entries are
  classified without extra stat() calls; OSError on any entry or directory is
  swallowed; a non-directory root yields nothing. Validation: leading '/' ->
  NotImplementedError('Non-relative patterns are unsupported'); empty pattern
  in non-recursive mode -> ValueError(f'Unacceptable pattern: {pattern!r}');
  '**' inside a larger component -> ValueError("Invalid pattern: '**' can only
  be an entire path component"). Mechanics: split on '/' dropping empty and
  '.' parts; a trailing '/' appends an empty part; recursive=True prepends
  '**'; matchers are re.compile(translate(part)).match cached per distinct
  component (excluding '', '**', '..'; '..' recurses into directory/'..');
  iter_dirs() yields a directory then its subdirectories depth-first
  (children from os.scandir with is_dir(follow_symlinks=False)); select()
  descends one component at a time, matching directories only when more
  components remain, deduping double-'**' results through a seen set.

EDGE CASES & ERROR HANDLING
- A range covering every page is rejected before any write.
- Temp file is created beside the target so the replace stays on one
  filesystem; it is unlinked on failure.
- 1-based CLI values are converted to 0-based (start-1, end-1) before the
  backend call; one failing PDF never aborts the batch.

NON-FUNCTIONAL
- Atomic per-file replacement: the original is untouched until the new PDF is
  fully written. Deterministic ordering (sorted directory listings, dedupe by
  resolved path). Success lines on stdout; errors and loguru on stderr."""

from __future__ import annotations
import argparse
from collections.abc import Callable, Iterator
from fnmatch import translate
import os
from pathlib import Path
import re
import shutil
import sys

from loguru import logger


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
    import importlib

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
    import pikepdf

    try:
        pass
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
    import fitz

    try:
        pass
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
        "pdf", type=Path, nargs="*", help="PDF files or directories (default: collect *.pdf recursively from '.')."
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
            candidates: list[Path] = sorted(_scandir_glob(p, "*.pdf", recursive=True))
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
    import tempfile

    remaining, pos_start, pos_end = _extract_trailing_range(argv)
    parser = build_parser()
    args = parser.parse_args(remaining)
    start = args.start if args.start is not None else pos_start
    end = args.end if args.end is not None else pos_end
    pdfs, missing = _collect_pdfs(args.pdf or [Path()])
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
