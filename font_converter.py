#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: font_converter.py, a parallel ttf/otf/woff/woff2 converter CLI.

PURPOSE & SCOPE
- Implement font_converter.py, a single-file Python 3.11+ CLI that batch-converts font files
  between ttf/otf/woff/woff2 using fontTools, in a thread pool, with atomic writes, optional
  removal of originals, skip-if-fresh logic, inline per-file status lines and a summary table.
- Hard dependency: fontTools. The module MUST import WOFF2FlavorData from
  fontTools.ttLib.woff2 at module level (marked unused/noqa) purely to ensure woff2 codec
  support is registered; the heavy TTFont import happens inside convert_one.

CONSTANTS
- SUPPORTED_EXTS: frozenset[str] = {".ttf", ".otf", ".woff", ".woff2"}; OUTPUT_EXTS: tuple =
  ("ttf", "otf", "woff", "woff2"); DEFAULT_FORMAT = "woff2"; DEFAULT_WORKERS = 4; CHUNK = 1 <<
  16 (64 KiB streaming-write chunk constant); log = logging.getLogger("font_converter").

FILE GLOB HELPER (must use os.scandir, not Path.glob)
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]: a
  drop-in for Path.glob()/Path.rglob() with the same pattern semantics but driven by
  os.scandir. Rules: reject absolute patterns (NotImplementedError "Non-relative patterns are
  unsupported"); split on "/" discarding empty and "." components, keeping a trailing "" when
  the pattern ends with "/"; recursive=True prepends "**", otherwise a non-empty pattern is
  required (ValueError f"Unacceptable pattern: {pattern!r}"); "**" only as an entire component
  (ValueError "Invalid pattern: '**' can only be an entire path component" otherwise);
  per-component matchers re.compile(fnmatch.translate(part)).match for distinct components
  except "", "**" and "..". iter_dirs yields a directory then descendants depth-first in
  scandir order; "**" never descends into symlinked directories (is_dir(follow_symlinks=
  False)); ".." components navigate up; select() recurses per component, requiring
  directories while components remain; OSError is swallowed per entry; nothing is yielded
  when root is not a directory.

DATA CLASSES
- @dataclass(slots=True) WorkerResult: source: Path, destination: Path, source_size: int,
  dest_size: int, elapsed: float, success: bool, removed_source: bool, error: str | None =
  None, skipped: bool = False, skipped_reason: str | None = None.
- @dataclass(slots=True) SummaryStats: total/converted/failed/skipped: int = 0, in_bytes/
  out_bytes: int = 0, elapsed: float = 0.0, per_format: dict[str, int] = field(
  default_factory=dict); add(self, r: WorkerResult) -> None counts every result, sums elapsed,
  and for successful conversions accumulates in/out bytes and increments per_format keyed by
  destination suffix without the dot.

HELPERS
- human_size(n: int) -> str: f"{n} B" below 1024; otherwise divide by 1024.0 across the units
  ("KiB", "MiB", "GiB", "TiB") returning f"{f:.2f} {u}" at the first value under 1024.0, else
  f"{f:.2f} PiB".
- gather_inputs(inputs: list[Path]) -> list[Path]: empty inputs -> log.info("No inputs given
  " + chr(0x2014) + " recursively walking current directory.") and use [Path.cwd()]; per item:
  non-existent -> log.warning("Skipping non-existent path: %s", item); files kept when the
  lowercased suffix is in SUPPORTED_EXTS; directories expanded via sorted(_scandir_glob(item,
  "*", recursive=True)) keeping regular files with supported suffixes; dedupe by Path
  identity, preserving first-seen order.

CONVERSION (convert_one(src: Path, out_ext: str, remove_original: bool) -> WorkerResult)
- Never raises; all outcomes are reported through the returned WorkerResult. dest =
  src.with_suffix(f".{out_ext}").
- Skip conditions: dest == src -> skipped, reason "source and target format are identical";
  dest exists with mtime >= src mtime -> skipped, reason "target already up to date".
- Otherwise: open with fontTools TTFont(src, recalcBBoxes=False, recalcTimestamp=False,
  lazy=False); set font.flavor = out_ext, except "ttf"/"otf" mean plain SFNT so flavor = None;
  save atomically: tmp = dest.with_suffix(dest.suffix + ".tmp"), font.save(str(tmp)),
  os.replace(tmp, dest), dest_size from the new file, success = True; the tmp file is
  unlinked in a finally block when it still exists (OSError ignored); font.close() in a
  finally block. TTLibError/OSError/ValueError are caught as error = f"{type).__name__}:
  {exc}" ( TypeName: message); any other Exception as error = f"Unexpected {TypeName}: {exc}".
- After a successful conversion with remove_original and dest != src: src.unlink() and
  removed_source = True; unlink OSError -> error = "Converted OK but could not remove source:
  {exc}".
- elapsed from time.perf_counter(); source size read up front via src.stat().st_size.

PARALLEL ORCHESTRATION (run(files, out_ext, max_workers, remove_original) -> tuple[
list[WorkerResult], float])
- Empty input -> ([], 0.0). workers = min(max_workers, len(files)) or 1. ThreadPoolExecutor(
  max_workers=workers, thread_name_prefix="fontconv"); submit one convert_one per file;
  consume via as_completed; a future raising (defensive) yields a failure WorkerResult with
  error f"Worker crashed: {TypeName}: {exc}" and destination = source; each result is printed
  immediately via _print_inline. KeyboardInterrupt is caught, logging log.error("Interrupted
  by user. Partial results will be reported."), keeping partial results. Afterwards results
  are re-sorted into submission order (by files.index(r.source)); return (results,
  wall-clock seconds from perf_counter).

REPORTING
- _print_inline(r): status label "SKIP" / "OK  " (two trailing spaces) / "FAIL"; extra is
  f" ({skipped_reason})" when skipped; for successes " " + human_size(source) + " " +
  chr(0x2192) + " " + human_size(dest) + " (" + ("+" when delta >= 0 else "") +
  human_size(abs(delta)) + " " + ("removed src" when the source was removed else "") +
  ").strip()" (the literal characters ).strip() are part of the emitted text and must be
  reproduced); for failures f" " + chr(0x2014) + " {error}" when error is set. Line:
  f"[{status}] {r.source} " + chr(0x2192) + f" {r.destination.name} ({r.elapsed * 1000:.0f}
  ms){extra}".
- print_summary(results: Iterable[WorkerResult], total_time: float) -> SummaryStats: build
  stats via add(); print a blank line then "=" * 72, "Summary", "=" * 40, then these exact
  rows (label text then value): "  Total files processed : {total}", "  Converted            :
  {converted}", "  Skipped              : {skipped}", "  Failed               : {failed}",
  "  Input bytes          : {human_size(in)}", "  Output bytes         : {human_size(out)}",
  "  Net size change      : {sign}{human_size(abs(delta))}" (sign "+" when >= 0), "  Worker
  elapsed (sum) : {stats.elapsed:.2f} s", "  Wall-clock elapsed   : {total_time:.2f} s"; when
  per_format is non-empty "  Output formats       : {k=v, k=v sorted, comma-joined}"; finish
  with "=" * 40. Return the stats.

CLI SURFACE (exact argparse; prog "font_converter", description "Convert font files between
ttf/otf/woff/woff2 in parallel.", formatter_class=argparse.RawDescriptionHelpFormatter,
epilog=__doc__ (the module docstring, i.e. this specification text, is reused verbatim as the
help epilog)
- positional inputs: nargs="*", type=Path, help "Files and/or directories to process. If
  omitted, recursively processes the current directory."
- --to: choices=OUTPUT_EXTS, default=DEFAULT_FORMAT, metavar="FORMAT", help "Target format
  (default: woff2)."
- -r/--remove-original: store_true, help "Remove the original font file after a successful
  conversion."
- --max-workers: type=int, default=DEFAULT_WORKERS, help "Maximum parallel workers (default:
  4)."
- -v/--verbose: action="count", default=0, help "Increase logging verbosity (-v=INFO,
  -vv=DEBUG)."
- setup_logging(verbosity: int) -> None: logging.WARNING by default, INFO at 1, DEBUG at >= 2;
  logging.basicConfig(level=level, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
  datefmt="%H:%M:%S").

MAIN FLOW (main(argv: list[str] | None = None) -> int)
- parse_args(argv); setup_logging(args.verbose); --max-workers < 1 -> log.error(
  "--max-workers must be >= 1"), return 2; gather_inputs; no files -> log.error("No font
  files found to process."), return 1; log.info("Converting %d file(s) to .%s using up to %d
  workers.", len(files), args.to, min(args.max_workers, len(files))); run the pool;
  print_summary; return 1 when stats.failed else 0. Entry point:
  "if __name__ == '__main__': raise SystemExit(main())".

EDGE CASES & NON-FUNCTIONAL
- Conversions are atomic (tmp + os.replace) so partial files never replace originals; stale
  .tmp files are cleaned up; up-to-date destinations and same-format requests are skipped,
  not errors; per-file failures never abort the batch; Ctrl-C keeps and reports partial
  results; conversion order in the summary matches input order even though completion order
  differs; workers capped at file count; TYPE_CHECKING imports Iterator from
  collections.abc."""

from __future__ import annotations
import argparse
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from fnmatch import translate
import logging
import os
from pathlib import Path
import re
import time
from typing import TYPE_CHECKING, Iterable

from fontTools.ttLib.woff2 import WOFF2FlavorData  # noqa: F401  (ensures woff2 support)


if TYPE_CHECKING:
    from collections.abc import Iterator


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


# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
SUPPORTED_EXTS: frozenset[str] = frozenset({".ttf", ".otf", ".woff", ".woff2"})
OUTPUT_EXTS: tuple[str, ...] = ("ttf", "otf", "woff", "woff2")
DEFAULT_FORMAT: str = "woff2"
DEFAULT_WORKERS: int = 4
CHUNK: int = 1 << 16  # 64 KiB streaming write chunk

log = logging.getLogger("font_converter")


# --------------------------------------------------------------------------- #
# Data classes
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class WorkerResult:
    """Result of converting a single file."""

    source: Path
    destination: Path
    source_size: int
    dest_size: int
    elapsed: float
    success: bool
    removed_source: bool
    error: str | None = None
    skipped: bool = False
    skipped_reason: str | None = None


@dataclass(slots=True)
class SummaryStats:
    total: int = 0
    converted: int = 0
    failed: int = 0
    skipped: int = 0
    in_bytes: int = 0
    out_bytes: int = 0
    elapsed: float = 0.0
    per_format: dict[str, int] = field(default_factory=dict)

    def add(self, r: WorkerResult) -> None:
        self.total += 1
        self.elapsed += r.elapsed
        if r.skipped:
            self.skipped += 1
            return
        if r.success:
            self.converted += 1
            self.in_bytes += r.source_size
            self.out_bytes += r.dest_size
            ext = r.destination.suffix.lower().lstrip(".")
            self.per_format[ext] = self.per_format.get(ext, 0) + 1
        else:
            self.failed += 1


# --------------------------------------------------------------------------- #
# Filesystem helpers
# --------------------------------------------------------------------------- #
def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    units = ("KiB", "MiB", "GiB", "TiB")
    f = float(n)
    for u in units:
        f /= 1024.0
        if f < 1024.0:
            return f"{f:.2f} {u}"
    return f"{f:.2f} PiB"


def gather_inputs(inputs: list[Path]) -> list[Path]:
    """Expand the CLI inputs into a deduplicated list of font files."""
    if not inputs:
        log.info("No inputs given — recursively walking current directory.")
        inputs = [Path.cwd()]

    files: list[Path] = []
    seen: set[Path] = set()

    for item in inputs:
        if not item.exists():
            log.warning("Skipping non-existent path: %s", item)
            continue
        if item.is_file():
            if item.suffix.lower() in SUPPORTED_EXTS and item not in seen:
                files.append(item)
                seen.add(item)
        elif item.is_dir():
            for p in sorted(_scandir_glob(item, "*", recursive=True)):
                if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS and p not in seen:
                    files.append(p)
                    seen.add(p)
    return files


# --------------------------------------------------------------------------- #
# Conversion core
# --------------------------------------------------------------------------- #
def convert_one(src: Path, out_ext: str, remove_original: bool) -> WorkerResult:
    """Convert a single font file. Never raises — returns WorkerResult."""
    from fontTools.ttLib import TTFont, TTLibError

    t0 = time.perf_counter()
    src_size = src.stat().st_size
    dest = src.with_suffix(f".{out_ext}")
    skipped = False
    skipped_reason: str | None = None
    removed_source = False
    error: str | None = None
    success = False
    dest_size = 0

    # ---- Skip if output already identical to source ------------------------
    if dest == src:
        skipped = True
        skipped_reason = "source and target format are identical"
    elif dest.exists() and dest.stat().st_mtime >= src.stat().st_mtime:
        skipped = True
        skipped_reason = "target already up to date"

    if not skipped:
        try:
            font = TTFont(src, recalcBBoxes=False, recalcTimestamp=False, lazy=False)
            try:
                # Atomic write: write to a temp file then os.replace() into place.
                tmp = dest.with_suffix(dest.suffix + ".tmp")
                try:
                    font.flavor = out_ext  # 'ttf'/'otf' are SFNT (flavor=None)
                    if out_ext in ("ttf", "otf"):
                        font.flavor = None
                    font.save(tmp.getvalue if False else str(tmp))
                    os.replace(tmp, dest)
                    dest_size = dest.stat().st_size
                    success = True
                finally:
                    try:
                        if tmp.exists():
                            tmp.unlink()
                    except OSError:
                        pass
            finally:
                font.close()
        except (TTLibError, OSError, ValueError) as exc:
            error = f"{type(exc).__name__}: {exc}"
        except Exception as exc:  # noqa: BLE001 — last-resort guard for prod safety
            error = f"Unexpected {type(exc).__name__}: {exc}"

        if success and remove_original and dest != src:
            try:
                src.unlink()
                removed_source = True
            except OSError as exc:
                error = f"Converted OK but could not remove source: {exc}"

    elapsed = time.perf_counter() - t0
    return WorkerResult(
        source=src,
        destination=dest,
        source_size=src_size,
        dest_size=dest_size,
        elapsed=elapsed,
        success=success,
        removed_source=removed_source,
        error=error,
        skipped=skipped,
        skipped_reason=skipped_reason,
    )


# --------------------------------------------------------------------------- #
# Parallel orchestration
# --------------------------------------------------------------------------- #
def run(files: list[Path], out_ext: str, max_workers: int, remove_original: bool) -> tuple[list[WorkerResult], float]:
    if not files:
        return [], 0.0

    # Cap worker count to the file count.
    workers = min(max_workers, len(files)) or 1
    results: list[WorkerResult] = []

    t_start = time.perf_counter()
    try:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="fontconv") as pool:
            future_to_idx: dict[Future[WorkerResult], int] = {
                pool.submit(convert_one, f, out_ext, remove_original): i for i, f in enumerate(files)
            }
            for fut in as_completed(future_to_idx):
                idx = future_to_idx[fut]
                try:
                    res = fut.result()
                except Exception as exc:  # noqa: BLE001 — defensive
                    res = WorkerResult(
                        source=files[idx],
                        destination=files[idx],
                        source_size=0,
                        dest_size=0,
                        elapsed=0.0,
                        success=False,
                        removed_source=False,
                        error=f"Worker crashed: {type(exc).__name__}: {exc}",
                    )
                results.append(res)
                _print_inline(res)
    except KeyboardInterrupt:
        log.error("Interrupted by user. Partial results will be reported.")
    total_time = time.perf_counter() - t_start

    # Restore submission order for the final summary table.
    results.sort(key=lambda r: files.index(r.source))
    return results, total_time


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
def _print_inline(r: WorkerResult) -> None:
    status = "SKIP" if r.skipped else "OK  " if r.success else "FAIL"
    extra = ""
    if r.skipped:
        extra = f" ({r.skipped_reason})"
    elif r.success:
        delta = r.dest_size - r.source_size
        sign = "+" if delta >= 0 else ""
        extra = (
            f" {human_size(r.source_size)} → {human_size(r.dest_size)} "
            f"({sign}{human_size(abs(delta))} {('removed src' if r.removed_source else '')}).strip()"
        )
    elif r.error:
        extra = f" — {r.error}"
    print(f"[{status}] {r.source} → {r.destination.name} ({r.elapsed * 1000:.0f} ms){extra}")


def print_summary(results: Iterable[WorkerResult], total_time: float) -> SummaryStats:
    stats = SummaryStats()
    for r in results:
        stats.add(r)

    print("\n" + "=" * 72)
    print("Summary")
    print("=" * 40)
    print(f"  Total files processed : {stats.total}")
    print(f"  Converted            : {stats.converted}")
    print(f"  Skipped              : {stats.skipped}")
    print(f"  Failed               : {stats.failed}")
    print(f"  Input bytes          : {human_size(stats.in_bytes)}")
    print(f"  Output bytes         : {human_size(stats.out_bytes)}")
    delta = stats.out_bytes - stats.in_bytes
    sign = "+" if delta >= 0 else ""
    print(f"  Net size change      : {sign}{human_size(abs(delta))}")
    print(f"  Worker elapsed (sum) : {stats.elapsed:.2f} s")
    print(f"  Wall-clock elapsed   : {total_time:.2f} s")
    if stats.per_format:
        fmts = ", ".join(f"{k}={v}" for k, v in sorted(stats.per_format.items()))
        print(f"  Output formats       : {fmts}")
    print("=" * 40)
    return stats


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="font_converter",
        description="Convert font files between ttf/otf/woff/woff2 in parallel.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument(
        "inputs",
        nargs="*",
        type=Path,
        help="Files and/or directories to process. If omitted, recursively processes the current directory.",
    )
    p.add_argument(
        "--to",
        choices=OUTPUT_EXTS,
        default=DEFAULT_FORMAT,
        metavar="FORMAT",
        help=f"Target format (default: {DEFAULT_FORMAT}).",
    )
    p.add_argument(
        "-r",
        "--remove-original",
        action="store_true",
        help="Remove the original font file after a successful conversion.",
    )
    p.add_argument(
        "--max-workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Maximum parallel workers (default: {DEFAULT_WORKERS}).",
    )
    p.add_argument(
        "-v", "--verbose", action="count", default=0, help="Increase logging verbosity (-v=INFO, -vv=DEBUG)."
    )
    return p.parse_args(argv)


def setup_logging(verbosity: int) -> None:
    level = logging.WARNING
    if verbosity == 1:
        level = logging.INFO
    elif verbosity >= 2:
        level = logging.DEBUG
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%H:%M:%S")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup_logging(args.verbose)

    if args.max_workers < 1:
        log.error("--max-workers must be >= 1")
        return 2

    files = gather_inputs(args.inputs)
    if not files:
        log.error("No font files found to process.")
        return 1

    log.info(
        "Converting %d file(s) to .%s using up to %d workers.", len(files), args.to, min(args.max_workers, len(files))
    )

    results, wall = run(files, out_ext=args.to, max_workers=args.max_workers, remove_original=args.remove_original)
    stats = print_summary(results, wall)

    if stats.failed:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
