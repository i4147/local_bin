#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: html-minify.py, a parallel CLI that
minifies .html files in place by shelling out to the min-html binary,
printing per-file and total size savings, with atomic same-directory
replacement of every successfully minified file.

PURPOSE & SCOPE
- Single-file argparse CLI (Linux/Termux, Python 3.11+); hard runtime
  dependencies: the min-html binary and a sibling helper module dh; a
  loguru stderr logger is configured at import time.

FUNCTIONAL REQUIREMENTS
- CLI (description "Minify HTML files in the current directory in
  place."): '-b/--binary' default "min-html" help "min-html executable
  name or path (default: min-html)"; '-j/--workers' type=int default
  max(1, os.cpu_count() or 1) help "number of files to process
  concurrently"; positional 'paths' nargs='*' help "files or directories
  to process (default: current directory, recursive)".
- Collection: default ['.']; directories expand recursively to .html
  files via dh.get_files(path, ext=[".html"]); a plain file is a candidate
  itself; unknown paths print "warning: path not found: {raw}" to stderr;
  dedupe by string path, first occurrence wins. Zero files: print "No
  .html or .htm files found in the current directory." and exit 0.
  --workers < 1: print "Error: --workers must be at least 1." to stderr
  and exit 2.
- Per file: stat the size, then run [binary,
  --allow-noncompliant-unquoted-attribute-values, --allow-optimal-entities,
  --allow-removing-spaces-between-attributes, --minify-css, --minify-js,
  --minify-doctype, --remove-bangs, --remove-processing-instructions,
  --preserve-brace-template-syntax,
  --preserve-chevron-percent-template-syntax, str(path)] via dh.runcmd
  (show_output=False); on returncode 0 write the captured stdout text over
  the file via a mkstemp temp in the same directory (prefix ".{name}.",
  suffix ".tmp"), opened "w" UTF-8 newline "", flushed and fsynced, then
  os.replace; failures keep the original untouched.
- Per-file stdout: failures "ERROR {name}: {error or 'minification
  failed'}"; successes "{name}: {before} {arrow} {after} ({reduction})"
  where {arrow} is the single Unicode character U+2192, sizes go through
  format_bytes, reduction is "saved {X}" when the file shrank else "grew
  by {X}". Final stdout line: "Total space freed: {X}" when the net size
  decreased, else "Total size increase: {X}" (absolute value).
- Exit codes: 0 success, 1 any per-file error, 2 invalid --workers.

PUBLIC INTERFACE
- FileResult(NamedTuple): path: Path; before: int | None; after: int |
  None; returncode: int; error: str.
- minify_file(job: tuple[str, str]) -> FileResult: job is (binary,
  filename); before/after are byte sizes (None when unknown); error is
  str(exc) or the runcmd stderr text.
- format_bytes(size: int) -> str: units B, KB, MB, GB, TB; bytes render
  "{int:value:,} B"; larger units "{value:,.2f} {unit}"; divide by 1024
  per step, stop below 1024 or at TB.
- find_html_files(directory: Path) -> list[Path]: dh.get_files(directory,
  ext=[".html"]).
- collect_files(paths: list[str]) -> list[Path]: expansion + dedupe.
- _build_parser() -> argparse.ArgumentParser; parse_args() ->
  argparse.Namespace; main() -> int; guard raises SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Must import get_files and runcmd from sibling module dh at module level;
  contract: get_files(directory, ext=[...]) collects files recursively;
  runcmd(cmd, show_output=False) returns (returncode, stdout_text,
  stderr_text).
- Module-level logger.remove(); logger.add(sys.stderr, level=
  os.environ.get("LOGURU_LEVEL", "INFO"), format "<green>{time:HH:mm:ss}
  </green> | <level>{level: <8}</level> | <level>{message}</level>");
  runtime reporting uses plain print.
- ProcessPoolExecutor (tempfile and the pool imported inside functions)
  with max_workers = min(args.workers, len(jobs)); pool.map(minify_file,
  jobs) so results keep input order; on BaseException during the temp
  write, unlink the temp (suppressing OSError) and re-raise.

EDGE CASES & ERROR HANDLING
- Unstatable files (before None), spawn failures (OSError), non-zero
  min-html exits, and after-stat failures: original preserved, counted as
  errors, exit 1; message prefers stripped runcmd stderr, else "{binary}
  exited with status {rc}".
- Minified output larger than input: allowed, reported as "grew by".

NON-FUNCTIONAL
- Minified writes are atomic (same-dir temp + fsync + os.replace);
  concurrency defaults to CPU count, capped by the file count.
- Shebang '#!/data/data/com.termux/files/usr/bin/env python'."""

from __future__ import annotations
import argparse
import contextlib
import os
from pathlib import Path
import sys
from typing import NamedTuple

from dh import get_files, runcmd
from loguru import logger


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)


class FileResult(NamedTuple):
    """Store path, before, after, returncode, error."""

    path: Path
    before: int | None
    after: int | None
    returncode: int
    error: str


def minify_file(job: tuple[str, str]) -> FileResult:
    """Minify file."""
    import tempfile

    binary, filename = job
    path = Path(filename)

    try:
        before = path.stat().st_size
    except OSError as error:
        return FileResult(path, None, None, 1, str(error))

    try:
        returncode, txt, err = runcmd(
            [
                binary,
                "--allow-noncompliant-unquoted-attribute-values",
                "--allow-optimal-entities",
                "--allow-removing-spaces-between-attributes",
                "--minify-css",
                "--minify-js",
                "--minify-doctype",
                "--remove-bangs",
                "--remove-processing-instructions",
                "--preserve-brace-template-syntax",
                "--preserve-chevron-percent-template-syntax",
                str(path),
            ],
            show_output=False,
        )
    except OSError as error:
        return FileResult(path, before, None, 1, str(error))

    if returncode != 0:
        details = (err or "").strip() or f"{binary} exited with status {returncode}"
        return FileResult(path, before, None, returncode, details)

    # Write minified output to a temp file in the same directory, then atomically replace
    try:
        fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as tmp_file:
                tmp_file.write(txt)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_name, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
    except OSError as error:
        return FileResult(path, before, None, 1, str(error))

    try:
        after = path.stat().st_size
    except OSError as error:
        return FileResult(path, before, None, 1, str(error))

    return FileResult(path, before, after, 0, "")


def format_bytes(size: int) -> str:
    "Format bytes."
    units = ("B", "KB", "MB", "GB", "TB")
    value = float(size)

    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(value):,} {unit}"
            return f"{value:,.2f} {unit}"
        value /= 1024

    return f"{size:,} B"


def find_html_files(directory: Path) -> list[Path]:
    "Find html files."
    return get_files(directory, ext=[".html"])


def collect_files(paths: list[str]) -> list[Path]:
    "Collect .html files from the given paths, expanding directories recursively."
    out: list[Path] = []
    seen: set[str] = set()
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            candidates = get_files(path, ext=[".html"])
        elif path.is_file():
            candidates = [path]
        else:
            print(f"warning: path not found: {raw}", file=sys.stderr)
            continue
        for candidate in candidates:
            key = str(candidate)
            if key not in seen:
                seen.add(key)
                out.append(candidate)
    return out


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Minify HTML files in the current directory in place.")
    parser.add_argument(
        "-b", "--binary", default="min-html", help="min-html executable name or path (default: min-html)"
    )
    parser.add_argument(
        "-j", "--workers", type=int, default=max(1, os.cpu_count() or 1), help="number of files to process concurrently"
    )
    parser.add_argument(
        "paths", nargs="*", help="files or directories to process (default: current directory, recursive)"
    )
    return parser


def parse_args() -> argparse.Namespace:
    return _build_parser().parse_args()


def main() -> int:
    "Run the command-line interface."
    from concurrent.futures import ProcessPoolExecutor

    args = parse_args()

    if args.workers < 1:
        print("Error: --workers must be at least 1.", file=sys.stderr)
        return 2

    files = collect_files(args.paths or ["."])
    if not files:
        print("No .html or .htm files found in the current directory.")
        return 0

    jobs = [(args.binary, str(path)) for path in files]
    with ProcessPoolExecutor(max_workers=min(args.workers, len(jobs))) as pool:
        results = list(pool.map(minify_file, jobs))

    total_before = 0
    total_after = 0
    has_errors = False

    for result in results:
        if result.before is not None:
            total_before += result.before
        if result.after is not None:
            total_after += result.after

        if result.returncode != 0 or result.after is None:
            has_errors = True
            print(f"ERROR {result.path.name}: {result.error or 'minification failed'}")
            continue

        change = (result.before or 0) - result.after
        if change >= 0:
            reduction = f"saved {format_bytes(change)}"
        else:
            reduction = f"grew by {format_bytes(-change)}"

        print(f"{result.path.name}: {format_bytes(result.before or 0)} → {format_bytes(result.after)} ({reduction})")

    net_saved = total_before - total_after
    label = "Total space freed" if net_saved >= 0 else "Total size increase"
    print(f"{label}: {format_bytes(abs(net_saved))}")

    return 1 if has_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
