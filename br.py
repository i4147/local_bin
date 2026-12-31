#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: br.py, a parallel Brotli compressor/decompressor CLI.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI (Termux shebang) that recursively compresses files to a custom
  parallel-Brotli container (.br) or decompresses them back, optionally tar-ing subdirectories
  first, verifying round-trips, and deleting originals by default.
- Dependencies: brotli (required); loguru (stderr logging); dh (private sibling module)
  exporting MAX_WORKERS (default process-pool size) and SKIP_DIRS (dir names to prune);
  rich (optional; if the import of box/Console/Panel/Progress helpers/Table/Text fails,
  set RICH_AVAILABLE=False and print "Tip: Install 'rich' for prettier output: pip install
  rich" prefixed with chr(0x1F4A1)).
- Type-checking-only imports (collections.abc Callable, Iterator, Sequence) under TYPE_CHECKING.

FUNCTIONAL REQUIREMENTS -- CLI SURFACE (argparse, built by _build_parser)
- description: "Recursively compress/decompress files using Brotli with parallel processing
  (deletes originals by default)" prefixed with chr(0x1F4E6).
- -c/--compress: argparse.BooleanOptionalAction, default True (so --no-compress exists).
- -d/--decompress: store_true, default False.
- -t/--tar-subdirs-first: store_true; tar subdirectories first, then compress the .tar files
  (compress only).
- paths: nargs="*"; files and/or directories; if omitted, uses current directory and tars
  subdirs first.
- -e/--extensions: append, default None; compress only specific extensions (e.g. txt log csv);
  compress only.
- -q/--quality: type=int, choices=range(12), default 11.
- -C/--chunk-size: type=int, default 4194304 (help mentions minimum 65536).
- -v/--verify: store_true; decompress each result in memory and compare SHA-256 with the
  source before deleting originals; compress only.
- -k/--keep-originals: store_true; keep original files after processing.
- -a/--allow-truncated: store_true; accept Brotli streams without an end-of-stream marker;
  decompress only.
- -E/--exclude: append, default []; directory/file patterns to exclude (substring match).
- -n/--no-parallel: store_true; disable parallel processing.
- -D/--dry-run: store_true; show what would be processed without modifying files.
- -N/--no-skip-compressed: store_true; do not skip already-compressed extensions (dangerous);
  compress only.
- -y/--yes: store_true; help "Skip the confirmation prompt shown before deleting originals";
  accepted but currently unused (no prompt is implemented anywhere).

FUNCTIONAL REQUIREMENTS -- MAIN FLOW (main() takes no argv; parses sys.argv)
- swallowed_directory(args): when no positional paths were given and the last value of
  --exclude or --extensions contains "/" or equals "." or ".." and Path(value).expanduser()
  is a directory, that value was eaten by the option; print
  "Error: '{stolen}' was consumed by -e/--extensions or --exclude, so no target path was
  provided." then "   Separate the target with --:  {prog} -c --exclude ... -- {stolen}"
  (both prefixed with chr(0x274C), first line after "Error:" pattern above) and return 2.
- operation = "decompress" if args.decompress else "compress". In decompress mode each of
  -t, -e, -N, -v prints "Error: <flag> is only valid with -c/--compress" (chr(0x274C)
  prefix) and returns 1.
- chunk size < 65536: "Error: --chunk-size must be at least 65536 bytes" (chr(0x274C)), exit 1.
- If no paths: paths = ["."] and compress mode forces tar_subdirs_first = True.
- Each path is expanduser().resolve()d; nonexistent: "Error: path does not exist: {p}"
  (chr(0x274C)), exit 1.
- Safety: if any input directory equals its filesystem root (Path(p.anchor)) and originals
  would be deleted (not --keep-originals, not --dry-run): "Error: refusing to run
  destructively on the filesystem root: {p}" (chr(0x274C)), exit 1.
- workers = 1 if --no-parallel else max(1, MAX_WORKERS); exclude_extensions = set() when
  --no-skip-compressed else EXCLUDED_EXTENSIONS.
- Compress: collect_compress_targets(...); --dry-run prints the dry-run report and exits 0;
  no files and no subdirs: "Nothing to compress" (chr(0x2728)) exit 0; print header; if
  tar mode with subdirs, run process_subdirs_with_tar; then for files print
  "Compressing {n} files with Brotli (quality: {q})..." (chr(0x1F5DC)+chr(0xFE0F) prefix,
  two spaces) and process_files.
- Decompress: collect_decompress_targets; dry-run; none: "No .br files found to decompress"
  (chr(0x2728)); header; "Decompressing {n} files..." (chr(0x1F4C2)); process; then
  extract_decompressed_tars and, when any tar processed, "Extracted {e} tar archive(s)"
  (chr(0x1F4E6)) with ", {f} failed" appended when failures occurred.
- KeyboardInterrupt: "\nInterrupted by user" (chr(0x26A0)+chr(0xFE0F) plus two spaces),
  return 130. Any other exception: "\nFatal error: {Type}: {e}" (chr(0x274C)), return 1.
- Empty results: "Nothing processed" (chr(0x2728)), return 0. Otherwise print the rich or
  basic report, then "Wall clock: {t:.2f}s" (chr(0x23F2)+chr(0xFE0F) plus two spaces);
  return 0 if at least one result succeeded else 1.

FUNCTIONAL REQUIREMENTS -- PROCESSING SEMANTICS
- Container format (ParallelBrotliCompressor): 8-byte magic b"PBRT0001", then uint32
  little-endian chunk count (written as 0 and patched after the stream), then per chunk:
  uint32 compressed length, uint32 original length, then the brotli-compressed payload.
  Compression splits input into chunk_size pieces compressed independently via a
  multiprocessing.Pool of self.workers (default cpu_count()) using
  brotli.compress(chunk, quality=quality, mode=mode). Decompression validates the magic
  (ValueError "Not a ParallelBrotli container"), reads the count, and per chunk raises
  OSError "Truncated chunk payload" on a short read before brotli.decompress.
- ParallelBrotliCompressor.__init__ raises ValueError "quality must be between 0 and 11"
  and "chunk_size should be at least 64KB". compress_file streams results in chunk order
  via pool.imap(_compress_worker, tasks, chunksize=1) and invokes progress_callback(
  bytes_done, total_size) per chunk. decompress_file is a @staticmethod.
  compress_bytes round-trips through temp files.
- compress_file_streaming: stat size 0 -> CompressionResult(success=False, error="Empty
  file"). Compress via compress_with_parallel; when verify, decompress to a temp file and
  compare size and SHA-256 against the source, raising ValueError "Verification failed:
  round-trip does not match source" on mismatch. Unless keep_original, unlink the input
  after a successful compress (original_deleted=True). On any exception the output file is
  unlinked and a failed CompressionResult is returned with error "{Type}: {e}" (or just the
  type name when str(e) is empty); was_tarred and verified flags are recorded.
- decompress_file_streaming: same shape for decompression (no verify), with allow_truncated
  forwarded; empty file -> "Empty file".
- tar_directory: tarfile.open(output_path, "w"); tar.add(directory, arcname=directory.name);
  optional shutil.rmtree(directory) after; returns (tar_size, True); on exception the
  partial tar is unlinked and the exception re-raised.
- untar_file: tarfile.open(tar_path, "r"); tar.extractall(extract_dir, filter="data") with a
  TypeError fallback to plain extractall (older Pythons); optional tar unlink; on exception
  prints "  Error extracting tar {name}: {e}" (chr(0x274C)) and returns False.
- Target discovery: should_compress_file rejects symlinks, non-files, suffixes in the
  exclusion set, ".br" and ".tar" always, and paths containing any exclude pattern as a
  substring. find_files_to_compress walks via _scandir_glob(directory, "*", recursive=True)
  (or per-extension globs "*" + normalized ext when -e given; a missing leading dot is
  added); skip_subdirs keeps only files whose parent is the directory itself. Results are
  sorted(set(...)). find_files_to_decompress globs "*.br" recursively with the same
  symlink/pattern filters. collect_compress_targets maps explicit files through
  should_compress_file and directories either into (subdirs-to-tar, top-level-only files)
  when tar mode or all files otherwise; collect_decompress_targets keeps explicit .br files
  and recurses directories.
- process_files: builds (input, output) jobs; an existing output yields a failed result
  "Output already exists: {name}"; runs jobs via run_jobs (compress or decompress) with a
  rich Progress (SpinnerColumn, TextColumn "[bold cyan]{task.description}", BarColumn,
  TextColumn "{task.completed}/{task.total}", TimeElapsedColumn) when rich is available,
  otherwise one plain line per result "  {ok|fail} [{i}/{n}] {rel}: {detail}".
- process_subdirs_with_tar: prints "Found {n} subdirectories to tar first" (chr(0x1F4C1)),
  "Step 1: Creating tar archives of subdirectories..." (chr(0x1F5DC)+chr(0xFE0F), two
  spaces), per subdir "  Tarring {name}..." (chr(0x1F4E6)) or "  {tar} already exists,
  skipping tar creation" (chr(0x26A0)+chr(0xFE0F)); after tarring prints
  "    Tarred {dirsize} -> {tarsize} (directory kept|directory deleted)" (chr(0x2705),
  arrow is chr(0x2192)); step 2 header "Step 2: Compressing {n} tar files with Brotli
  (quality: {q})..." then compress each tar (keep_original=False internally,
  was_tarred=True) with report_tar_result lines "  {ok} [{i}/{n}] {name} -> {name}.br" and
  "     {orig} -> {proc} ({ratio:.1f}% compression)" or "  {fail} [{i}/{n}] {name}: {error}";
  ends with "Failed to tar {n} directories:" listing "  {bullet} {name}: {error}"
  (chr(0x274C), bullet chr(0x2022)).
- extract_decompressed_tars: for each successful result whose file_path.name ends with
  ".tar.br", derive the tar path by stripping .br, require a .tar suffix and existence,
  untar into the tar's parent (deleting the tar unless keep_tar), printing
  "  Extracted {name}" (chr(0x1F4C2)); returns (extracted, failed, processed).
- Output naming: compressed_output_path appends ".br"; decompressed_output_path strips a
  trailing ".br" (when the name is longer than 3 chars) or appends ".out".
- format_size: binary units B, KB, MB, GB, TB with "{size:.2f} {unit}" (PB fallback).
- directory_size: sum of non-symlink file sizes under the tree via _scandir_glob.
- _hash_file: SHA-256 over 1 MiB blocks.

FUNCTIONAL REQUIREMENTS -- REPORTS
- print_header: "{box} Brotli {Compressing|Decompressing} -- {paths}" (chr(0x1F4E6) or
  chr(0x1F4C2), separator chr(0x2014)) plus a details line "quality: {q} | workers: {w} |
  keep originals|delete originals" extended with " | tar subdirs first" and
  " | verify round-trip" in compress mode; rich renders it as a cyan Panel, plain mode uses
  "=" separators.
- print_dry_run: "DRY RUN -- nothing will be modified ({operation})" (chr(0x1F50D),
  chr(0x2014)), "Base: {dir}" (chr(0x1F4C1)), optional "Subdirectories to tar first: {n}
  ({size})" listing up to 20, then "Files to be {compressed|decompressed}: {n} ({size})"
  (chr(0x1F4C4)), a "By type:" breakdown (top 15 extension counts, "{ext:<20} {count}"),
  and "Largest files:" (top 20 by size).
- Rich report: a Table titled "{box} Brotli {Compression|Decompression} Results"
  (box.ROUNDED, bold cyan title, bold white header) with columns File (cyan), Original
  (right, yellow), Compressed/Decompressed (right, green), Ratio (right, magenta, "{:.1f}%"),
  Time (right, dim, "{:.2f}s"), Type (center, "tar" with chr(0x1F4E6) / "file" with
  chr(0x1F4C4)), Status (center; chr(0x1F5D1)+chr(0xFE0F)+chr(0x2705) when the original was
  deleted, plus chr(0x1F510) when verified); top 20 successful rows sorted by original size
  descending plus an "... and {n} more files" overflow row; a "Failed Files" table (top 10);
  and a summary Panel: Base, Total files processed, Successful (chr(0x2705)), Failed
  (chr(0x274C)), From tarred directories (chr(0x1F4E6)), Round-trip verified (chr(0x1F510)),
  Originals deleted (chr(0x1F5D1)+chr(0xFE0F)), Total original size, Total compressed/
  decompressed size, Average compression/expansion "{:.1f}%", Disk space freed (with
  percentage) or Disk space used, Total time "{:.2f}s (avg {:.2f}s per file)".
- Basic (no-rich) report mirrors the same numbers with "=" * 80 and "=" * 40 separators and
  a fixed-column file table ("{name:<40} {orig:>12} {proc:>12} {ratio:>7.1f}% {time:>7.2f}s"
  plus " [tar]"), names truncated to 37 chars + "...".

PUBLIC INTERFACE (exact signatures)
- Constants: DEFAULT_CHUNK_SIZE: int = 4 * 1024 * 1024; MIN_CHUNK_SIZE: int = 64 * 1024;
  EXCLUDED_EXTENSIONS: set[str] containing (lowercased suffixes): .br .xz .zst .zstd .7z .gz
  .bz2 .zip .rar .tar .tgz .tbz2 .txz .tlz .lz .lz4 .lzma .lzo .sz .snappy .zlib .deflate
  .flac .mp3 .aac .ogg .wma .opus .m4a .wavpack .jpg .jpeg .png .gif .webp .avif .heic
  .heif .mp4 .avi .mkv .mov .wmv .flv .webm .m4v .pdf .docx .xlsx .pptx .odt .ods .odp
  .exe .dll .so .dylib .wasm .whl .egg .deb .rpm .apk .ipa .pyc .pyo .class .o .obj .lib
  .a .iso .img .dmg .vdi .vmdk .qcow2
- class ParallelBrotliCompressor: MAGIC: bytes = b"PBRT0001";
  __init__(self, quality: int = 1, chunk_size: int = 4 * 1024 * 1024, workers: int | None =
  None, mode: int = brotli.MODE_GENERIC, progress_callback: Callable[[int, int], None] |
  None = None) -> None; compress_file(self, input_path: str, output_path: str) -> None;
  decompress_file(input_path: str, output_path: str) -> None (staticmethod);
  compress_bytes(self, data: bytes) -> bytes; _iter_chunk_tasks(self, input_path: Path) ->
  Iterator[tuple[int, bytes, int, int]]
- _compress_worker(task: tuple[int, bytes, int, int]) -> tuple[int, bytes, int]
- @dataclass class CompressionResult: file_path: Path; original_size: int; processed_size:
  int; success: bool; error: str | None = None; duration: float = 0.0; original_deleted:
  bool = False; operation: str = "compress"; was_tarred: bool = False; verified: bool = False
- Functions: _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]; format_size(size_bytes: float) -> str; directory_size(directory: Path) ->
  int; compressed_output_path(path: Path) -> Path; decompressed_output_path(path: Path) ->
  Path; relative_display(path: Path, directory: Path) -> str (relative_to with plain-str
  fallback); _hash_file(path: Path) -> str; compress_with_parallel(input_path: Path,
  output_path: Path, quality: int, chunk_size: int, workers: int, hash_input: bool) ->
  tuple[int, str | None]; decompress_with_parallel(input_path: Path, output_path: Path |
  None, hash_output: bool, allow_truncated: bool = False) -> tuple[int, str | None];
  tar_directory(directory: Path, output_path: Path, delete_original: bool = False) ->
  tuple[int, bool]; compress_file_streaming(input_path: Path, output_path: Path, quality:
  int = 11, chunk_size: int = DEFAULT_CHUNK_SIZE, keep_original: bool = False, was_tarred:
  bool = False, verify: bool = False, workers: int = 1) -> CompressionResult;
  decompress_file_streaming(input_path: Path, output_path: Path, chunk_size: int =
  DEFAULT_CHUNK_SIZE, keep_original: bool = False, allow_truncated: bool = False, workers:
  int = 1) -> CompressionResult; untar_file(tar_path: Path, extract_dir: Path, delete_tar:
  bool = False) -> bool; find_subdirs_to_tar(directories: Sequence[Path], exclude_patterns:
  list[str] | None = None) -> list[Path]; report_tar_result(result: CompressionResult,
  index: int, total: int) -> None; process_subdirs_with_tar(subdirs: list[Path], quality:
  int = 11, workers: int = 4, keep_original: bool = False, chunk_size: int =
  DEFAULT_CHUNK_SIZE, verify: bool = False) -> list[CompressionResult]; should_compress_file(
  file_path: Path, exclude_extensions: set[str], exclude_patterns: list[str]) -> bool;
  find_files_to_compress(directory: Path, exclude_extensions: set[str] | None = None,
  exclude_patterns: list[str] | None = None, extensions_filter: Sequence[str] | None =
  None, skip_subdirs: bool = False) -> list[Path]; find_files_to_decompress(directory: Path,
  exclude_patterns: list[str] | None = None) -> list[Path]; collect_compress_targets(
  input_paths: Sequence[Path], exclude_extensions: set[str], exclude_patterns: list[str],
  extensions_filter: Sequence[str] | None, tar_subdirs_first: bool) -> tuple[list[Path],
  list[Path]]; collect_decompress_targets(input_paths: Sequence[Path], exclude_patterns:
  list[str]) -> list[Path]; get_file_type_stats(files: list[Path]) -> dict[str, int] (keys
  are suffixes or "[no extension]", values sorted by count descending); run_jobs(jobs:
  list[tuple[Path, Path]], operation: str, quality: int, chunk_size: int, keep_original:
  bool, workers: int, verify: bool, allow_truncated: bool) -> Iterator[CompressionResult];
  process_files(files: list[Path], base_dir: Path, operation: str, quality: int = 11,
  workers: int = 4, keep_original: bool = False, chunk_size: int = DEFAULT_CHUNK_SIZE,
  verify: bool = False, allow_truncated: bool = False) -> list[CompressionResult];
  extract_decompressed_tars(results: list[CompressionResult], keep_tar: bool) -> tuple[int,
  int, int]; print_results_rich(results, base_dir, operation) -> None; print_results_basic(
  results, base_dir, operation) -> None; print_dry_run(files: list[Path], base_dir: Path,
  operation: str, subdirs: list[Path] | None = None) -> None; print_header(operation: str,
  input_paths: Sequence[Path], quality: int, workers: int, keep_original: bool, tar_mode:
  bool, verify: bool) -> None; swallowed_directory(args: argparse.Namespace) -> str | None;
  _build_parser() -> argparse.ArgumentParser; main() -> int
- Logging wiring at import: logger.remove(); loguru sink on sys.stderr with level from env
  LOGURU_LEVEL (default "INFO") and format "<green>{time:HH:mm:ss}</green> | <level>
  {level: <8}</level> | <level>{message}</level>".
- Entry point: if __name__ == "__main__": mp.freeze_support(); raise SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- _scandir_glob is a drop-in replacement for Path.glob/Path.rglob with identical pattern
  semantics (*, ?, [...], whole-component ** which does not descend symlinked directories,
  dotfiles matched) but walks with os.scandir so entries are classified without extra
  stat calls. It raises NotImplementedError for patterns starting with "/", ValueError for
  an empty non-recursive pattern or "**" used inside a component, and mirrors glob
  ordering semantics via a recursive select() over pattern parts with fnmatch.translate
  regex matchers per component.
- Compression parallelism is per-chunk across the whole file (not per-file): the CLI
  processes files sequentially but each file's chunks go through a fresh Pool sized
  workers (or 1 with --no-parallel, which also disables the inner pool sizing).
- Time accounting uses time.time() per file (CompressionResult.duration) plus a wall
  clock around the whole run.
- Module layout: imports, _scandir_glob, logger setup, optional rich import, constants,
  ParallelBrotliCompressor, _compress_worker, CompressionResult, helper functions ordered
  roughly as listed above, CLI builders, main, __main__ guard.

EDGE CASES & ERROR HANDLING
- Existing outputs are never overwritten (failed result "Output already exists").
- Empty files fail with "Empty file"; failed compress/decompress attempts remove the
  partial output file.
- Symlinked files and directories are never processed; SKIP_DIRS names are pruned from
  subdir tar discovery.
- A truncated container raises unless --allow-truncated, in which case the partially
  written output is kept.
- Trailing "/" or "." / ".." option values that swallowed a path are detected before
  anything runs (exit 2).
- Filesystem-root inputs are refused when destructive (exit 1).
- git-less environments are fine; no git usage. All file operations use pathlib.

NON-FUNCTIONAL
- Deletes originals only after successful processing (and verification when -v).
- --dry-run touches nothing; it only stats and lists.
- Output is human-oriented: emoji-prefixed lines (code points given above), rich tables
  when available, plain aligned text otherwise; loguru logs to stderr.
- Streaming chunk size defaults to 4 MiB with a 64 KiB floor; memory use is bounded by
  roughly chunk_size per worker plus one output buffer."""

from __future__ import annotations
import argparse
from dataclasses import dataclass
from fnmatch import translate
import hashlib
import multiprocessing as mp
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import time
from typing import TYPE_CHECKING

import brotli
from dh import MAX_WORKERS, SKIP_DIRS
from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence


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

try:
    from rich import box
    from rich.console import Console
    from rich.panel import Panel
    from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
    from rich.table import Table
    from rich.text import Text

    RICH_AVAILABLE: bool = True
except ImportError:
    RICH_AVAILABLE = False
    print("💡 Tip: Install 'rich' for prettier output: pip install rich")
DEFAULT_CHUNK_SIZE: int = 4 * 1024 * 1024
MIN_CHUNK_SIZE: int = 64 * 1024
EXCLUDED_EXTENSIONS: set[str] = {
    ".br",
    ".xz",
    ".zst",
    ".zstd",
    ".7z",
    ".gz",
    ".bz2",
    ".zip",
    ".rar",
    ".tar",
    ".tgz",
    ".tbz2",
    ".txz",
    ".tlz",
    ".lz",
    ".lz4",
    ".lzma",
    ".lzo",
    ".sz",
    ".snappy",
    ".zlib",
    ".deflate",
    ".flac",
    ".mp3",
    ".aac",
    ".ogg",
    ".wma",
    ".opus",
    ".m4a",
    ".wavpack",
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".avif",
    ".heic",
    ".heif",
    ".mp4",
    ".avi",
    ".mkv",
    ".mov",
    ".wmv",
    ".flv",
    ".webm",
    ".m4v",
    ".pdf",
    ".docx",
    ".xlsx",
    ".pptx",
    ".odt",
    ".ods",
    ".odp",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".wasm",
    ".whl",
    ".egg",
    ".deb",
    ".rpm",
    ".apk",
    ".ipa",
    ".pyc",
    ".pyo",
    ".class",
    ".o",
    ".obj",
    ".lib",
    ".a",
    ".iso",
    ".img",
    ".dmg",
    ".vdi",
    ".vmdk",
    ".qcow2",
}


class ParallelBrotliCompressor:
    MAGIC: bytes = b"PBRT0001"

    def __init__(
        self,
        quality: int = 1,
        chunk_size: int = 4 * 1024 * 1024,
        workers: int | None = None,
        mode: int = brotli.MODE_GENERIC,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> None:
        "Initialize the instance state from the supplied arguments."

        from multiprocessing import Pool, cpu_count

        if not 0 <= quality <= 11:
            msg = "quality must be between 0 and 11"
            raise ValueError(msg)
        if chunk_size < 64 * 1024:
            msg = "chunk_size should be at least 64KB"
            raise ValueError(msg)
        self.quality: int = quality
        self.chunk_size: int = chunk_size
        self.workers: int = workers or cpu_count()
        self.mode: int = mode
        self.progress_callback: Callable[[int, int], None] | None = progress_callback

    def compress_file(self, input_path: str, output_path: str) -> None:
        """Compress file."""

        from multiprocessing import Pool, cpu_count

        in_path: Path = Path(input_path)
        out_path: Path = Path(output_path)
        total_size: int = in_path.stat().st_size
        tasks = self._iter_chunk_tasks(in_path)
        bytes_done: int = 0
        with open(out_path, "wb") as f_out:
            f_out.write(self.MAGIC)
            count_pos: int = f_out.tell()
            f_out.write(struct.pack("<I", 0))
            chunk_count: int = 0
            with Pool(processes=self.workers) as pool:
                for chunk_index, compressed, orig_len in pool.imap(_compress_worker, tasks, chunksize=1):
                    f_out.write(struct.pack("<I", len(compressed)))
                    f_out.write(struct.pack("<I", orig_len))
                    f_out.write(compressed)
                    chunk_count += 1
                    bytes_done += orig_len
                    if self.progress_callback:
                        self.progress_callback(bytes_done, total_size)
            end_pos: int = f_out.tell()
            f_out.seek(count_pos)
            f_out.write(struct.pack("<I", chunk_count))
            f_out.seek(end_pos)

    @staticmethod
    def decompress_file(input_path: str, output_path: str) -> None:

        with open(input_path, "rb") as f_in, open(output_path, "wb") as f_out:
            magic: bytes = f_in.read(len(ParallelBrotliCompressor.MAGIC))
            if magic != ParallelBrotliCompressor.MAGIC:
                msg = "Not a ParallelBrotli container"
                raise ValueError(msg)
            (chunk_count,) = struct.unpack("<I", f_in.read(4))
            for _ in range(chunk_count):
                (comp_len,) = struct.unpack("<I", f_in.read(4))
                (_orig_len,) = struct.unpack("<I", f_in.read(4))
                payload: bytes = f_in.read(comp_len)
                if len(payload) != comp_len:
                    msg = "Truncated chunk payload"
                    raise OSError(msg)
                f_out.write(brotli.decompress(payload))

    def compress_bytes(self, data: bytes) -> bytes:
        """Compress bytes."""

        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as tmp_in:
            tmp_in.write(data)
            tmp_in_path: str = tmp_in.name
        tmp_out_fd, tmp_out_path = tempfile.mkstemp()
        os.close(tmp_out_fd)
        try:
            self.compress_file(tmp_in_path, tmp_out_path)
            with open(tmp_out_path, "rb") as f:
                return f.read()
        finally:
            os.unlink(tmp_in_path)
            os.unlink(tmp_out_path)

    def _iter_chunk_tasks(self, input_path: Path) -> Iterator[tuple[int, bytes, int, int]]:
        index: int = 0
        with open(input_path, "rb") as f:
            while True:
                chunk: bytes = f.read(self.chunk_size)
                if not chunk:
                    break
                yield (index, chunk, self.quality, self.mode)
                index += 1


def _compress_worker(task: tuple[int, bytes, int, int]) -> tuple[int, bytes, int]:
    index, chunk, quality, mode = task
    compressed: bytes = brotli.compress(chunk, quality=quality, mode=mode)
    return index, compressed, len(chunk)


@dataclass
class CompressionResult:
    "Store file_path, original_size, processed_size, success, error and related state."

    file_path: Path
    original_size: int
    processed_size: int
    success: bool
    error: str | None = None
    duration: float = 0.0
    original_deleted: bool = False
    operation: str = "compress"
    was_tarred: bool = False
    verified: bool = False


def format_size(size_bytes: float) -> str:
    "Format size."
    size: float = float(size_bytes)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if size < 1024.0:
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} PB"


def directory_size(directory: Path) -> int:
    total: int = 0
    for item in _scandir_glob(directory, "*", recursive=True):
        if item.is_file() and not item.is_symlink():
            total += item.stat().st_size
    return total


def compressed_output_path(path: Path) -> Path:
    return path.with_name(path.name + ".br")


def decompressed_output_path(path: Path) -> Path:
    if path.name.endswith(".br") and len(path.name) > 3:
        return path.with_name(path.name[:-3])
    return path.with_name(path.name + ".out")


def relative_display(path: Path, directory: Path) -> str:
    try:
        return str(path.relative_to(directory))
    except ValueError:
        return str(path)


def _hash_file(path: Path) -> str:

    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def compress_with_parallel(
    input_path: Path, output_path: Path, quality: int, chunk_size: int, workers: int, hash_input: bool
) -> tuple[int, str | None]:
    """Compress with parallel."""
    compressor: ParallelBrotliCompressor = ParallelBrotliCompressor(
        quality=quality, chunk_size=chunk_size, workers=workers
    )
    compressor.compress_file(str(input_path), str(output_path))
    written: int = output_path.stat().st_size
    source_digest: str | None = None
    if hash_input:
        source_digest = _hash_file(input_path)
    return written, source_digest


def decompress_with_parallel(
    input_path: Path, output_path: Path | None, hash_output: bool, allow_truncated: bool = False
) -> tuple[int, str | None]:

    import tempfile

    tmp_path: Path | None = None
    target: Path
    if output_path is None:
        fd, tmp_name = tempfile.mkstemp()
        os.close(fd)
        tmp_path = Path(tmp_name)
        target = tmp_path
    else:
        target = output_path
    try:
        try:
            ParallelBrotliCompressor.decompress_file(str(input_path), str(target))
        except (OSError, ValueError):
            if not allow_truncated:
                raise
        written: int = target.stat().st_size
        digest: str | None = None
        if hash_output:
            digest = _hash_file(target)
        return written, digest
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()


def tar_directory(directory: Path, output_path: Path, delete_original: bool = False) -> tuple[int, bool]:

    import tarfile

    try:
        with tarfile.open(output_path, "w") as tar:
            tar.add(directory, arcname=directory.name)
        tar_size: int = output_path.stat().st_size
        if delete_original and output_path.exists():
            shutil.rmtree(directory)
        return tar_size, True
    except Exception:
        if output_path.exists():
            output_path.unlink()
        raise


def compress_file_streaming(
    input_path: Path,
    output_path: Path,
    quality: int = 11,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    keep_original: bool = False,
    was_tarred: bool = False,
    verify: bool = False,
    workers: int = 1,
) -> CompressionResult:
    """Compress file streaming."""

    start_time: float = time.time()
    try:
        original_size: int = input_path.stat().st_size
        if original_size == 0:
            return CompressionResult(
                file_path=input_path,
                original_size=0,
                processed_size=0,
                success=False,
                error="Empty file",
                duration=time.time() - start_time,
                operation="compress",
                was_tarred=was_tarred,
            )
        compressed_size, source_digest = compress_with_parallel(
            input_path, output_path, quality, chunk_size, workers, verify
        )
        if verify:
            check_size, check_digest = decompress_with_parallel(output_path, None, True)
            if check_size != original_size or check_digest != source_digest:
                msg = "Verification failed: round-trip does not match source"
                raise ValueError(msg)
        original_deleted: bool = False
        if not keep_original and output_path.exists():
            input_path.unlink()
            original_deleted = True
        return CompressionResult(
            file_path=input_path,
            original_size=original_size,
            processed_size=compressed_size,
            success=True,
            duration=time.time() - start_time,
            original_deleted=original_deleted,
            operation="compress",
            was_tarred=was_tarred,
            verified=verify,
        )
    except Exception as e:
        if output_path.exists():
            output_path.unlink()
        return CompressionResult(
            file_path=input_path,
            original_size=input_path.stat().st_size if input_path.exists() else 0,
            processed_size=0,
            success=False,
            error=f"{type(e).__name__}: {e}" if str(e) else type(e).__name__,
            duration=time.time() - start_time,
            operation="compress",
            was_tarred=was_tarred,
        )


def decompress_file_streaming(
    input_path: Path,
    output_path: Path,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    keep_original: bool = False,
    allow_truncated: bool = False,
    workers: int = 1,
) -> CompressionResult:

    start_time: float = time.time()
    try:
        original_size: int = input_path.stat().st_size
        if original_size == 0:
            return CompressionResult(
                file_path=input_path,
                original_size=0,
                processed_size=0,
                success=False,
                error="Empty file",
                duration=time.time() - start_time,
                operation="decompress",
            )
        decompressed_size, _ = decompress_with_parallel(input_path, output_path, False, allow_truncated)
        original_deleted: bool = False
        if not keep_original and output_path.exists():
            input_path.unlink()
            original_deleted = True
        return CompressionResult(
            file_path=input_path,
            original_size=original_size,
            processed_size=decompressed_size,
            success=True,
            duration=time.time() - start_time,
            original_deleted=original_deleted,
            operation="decompress",
        )
    except Exception as e:
        if output_path.exists():
            output_path.unlink()
        return CompressionResult(
            file_path=input_path,
            original_size=input_path.stat().st_size if input_path.exists() else 0,
            processed_size=0,
            success=False,
            error=f"{type(e).__name__}: {e}" if str(e) else type(e).__name__,
            duration=time.time() - start_time,
            operation="decompress",
        )


def untar_file(tar_path: Path, extract_dir: Path, delete_tar: bool = False) -> bool:
    """Return whether untar file."""

    import tarfile

    try:
        with tarfile.open(tar_path, "r") as tar:
            try:
                tar.extractall(extract_dir, filter="data")
            except TypeError:
                tar.extractall(extract_dir)
        if delete_tar:
            tar_path.unlink()
        return True
    except Exception as e:
        print(f"  ❌ Error extracting tar {tar_path.name}: {e}")
        return False


def find_subdirs_to_tar(directories: Sequence[Path], exclude_patterns: list[str] | None = None) -> list[Path]:
    "Find subdirs to tar."

    patterns: list[str] = exclude_patterns or []
    subdirs: list[Path] = []
    for directory in directories:
        if not directory.is_dir():
            continue
        for d in directory.iterdir():
            if not d.is_dir() or d.is_symlink():
                continue
            if d.name in SKIP_DIRS:
                continue
            if patterns and any(pattern in str(d) for pattern in patterns):
                continue
            subdirs.append(d)
    return sorted(set(subdirs))


def report_tar_result(result: CompressionResult, index: int, total: int) -> None:
    "Report tar result."
    if result.success:
        ratio: float = (1 - result.processed_size / result.original_size) * 100 if result.original_size else 0.0
        print(f"  ✅ [{index}/{total}] {result.file_path.name} → {result.file_path.name}.br")
        print(
            f"     {format_size(result.original_size)} → {format_size(result.processed_size)} "
            f"({ratio:.1f}% compression)"
        )
    else:
        print(f"  ❌ [{index}/{total}] {result.file_path.name}: {result.error}")


def process_subdirs_with_tar(
    subdirs: list[Path],
    quality: int = 11,
    workers: int = 4,
    keep_original: bool = False,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    verify: bool = False,
) -> list[CompressionResult]:
    "Process subdirs with tar."
    results: list[CompressionResult] = []
    if not subdirs:
        print("📁 No subdirectories found to tar")
        return results
    print(f"📁 Found {len(subdirs)} subdirectories to tar first")
    print("🗜️  Step 1: Creating tar archives of subdirectories...")
    tar_files: list[Path] = []
    tar_errors: list[tuple[Path, str]] = []
    for i, subdir in enumerate(subdirs, 1):
        try:
            tar_path: Path = subdir.parent / f"{subdir.name}.tar"
            if tar_path.exists():
                print(f"  ⚠️  [{i}/{len(subdirs)}] {tar_path.name} already exists, skipping tar creation")
                tar_files.append(tar_path)
                continue
            print(f"  📦 [{i}/{len(subdirs)}] Tarring {subdir.name}...")
            dir_size: int = directory_size(subdir)
            tar_size, success = tar_directory(subdir, tar_path, delete_original=not keep_original)
            if success:
                tar_files.append(tar_path)
                state: str = "directory kept" if keep_original else "directory deleted"
                print(f"    ✅ Tarred {format_size(dir_size)} → {format_size(tar_size)} ({state})")
            else:
                tar_errors.append((subdir, "Failed to create tar"))
        except Exception as e:
            print(f"  ❌ [{i}/{len(subdirs)}] Error tarring {subdir.name}: {e}")
            tar_errors.append((subdir, str(e)))
    jobs: list[tuple[Path, Path]] = []
    for tar_path in tar_files:
        output_path: Path = compressed_output_path(tar_path)
        if output_path.exists():
            print(f"  ⚠️  {output_path.name} already exists, skipping")
            continue
        jobs.append((tar_path, output_path))
    if jobs:
        print(f"\n🗜️  Step 2: Compressing {len(jobs)} tar files with Brotli (quality: {quality})...")
        for i, (tar_path, output_path) in enumerate(jobs, 1):
            result = compress_file_streaming(
                tar_path,
                output_path,
                quality=quality,
                chunk_size=chunk_size,
                keep_original=False,
                was_tarred=True,
                verify=verify,
                workers=workers,
            )
            results.append(result)
            report_tar_result(result, i, len(jobs))
    if tar_errors:
        print(f"\n❌ Failed to tar {len(tar_errors)} directories:")
        for subdir, error in tar_errors:
            print(f"  • {subdir.name}: {error}")
    return results


def should_compress_file(file_path: Path, exclude_extensions: set[str], exclude_patterns: list[str]) -> bool:
    """Return whether should compress file."""
    if file_path.is_symlink():
        return False
    if not file_path.is_file():
        return False
    if file_path.suffix.lower() in exclude_extensions:
        return False
    if file_path.suffix == ".br":
        return False
    if file_path.suffix == ".tar":
        return False
    if exclude_patterns:
        path_str: str = str(file_path)
        if any(pattern in path_str for pattern in exclude_patterns):
            return False
    return True


def find_files_to_compress(
    directory: Path,
    exclude_extensions: set[str] | None = None,
    exclude_patterns: list[str] | None = None,
    extensions_filter: Sequence[str] | None = None,
    skip_subdirs: bool = False,
) -> list[Path]:
    "Find files to compress."
    extensions: set[str] = EXCLUDED_EXTENSIONS if exclude_extensions is None else exclude_extensions
    patterns: list[str] = exclude_patterns or []
    files: list[Path] = []
    if extensions_filter:
        for raw_ext in extensions_filter:
            ext: str = raw_ext if raw_ext.startswith(".") else f".{raw_ext}"
            for file_path in _scandir_glob(directory, f"*{ext}", recursive=True):
                if should_compress_file(file_path, extensions, patterns):
                    if skip_subdirs and file_path.parent != directory:
                        continue
                    files.append(file_path)
    else:
        for file_path in _scandir_glob(directory, "*", recursive=True):
            if should_compress_file(file_path, extensions, patterns):
                if skip_subdirs and file_path.parent != directory:
                    continue
                files.append(file_path)
    return sorted(set(files))


def find_files_to_decompress(directory: Path, exclude_patterns: list[str] | None = None) -> list[Path]:
    "Find files to decompress."
    patterns: list[str] = exclude_patterns or []
    files: list[Path] = []
    for file_path in _scandir_glob(directory, "*.br", recursive=True):
        if file_path.is_symlink():
            continue
        if not file_path.is_file():
            continue
        if patterns and any(pattern in str(file_path) for pattern in patterns):
            continue
        files.append(file_path)
    return sorted(set(files))


def collect_compress_targets(
    input_paths: Sequence[Path],
    exclude_extensions: set[str],
    exclude_patterns: list[str],
    extensions_filter: Sequence[str] | None,
    tar_subdirs_first: bool,
) -> tuple[list[Path], list[Path]]:
    "Collect compress targets."
    files: list[Path] = []
    subdirs: list[Path] = []
    for p in input_paths:
        if p.is_file():
            if should_compress_file(p, exclude_extensions, exclude_patterns):
                files.append(p)
        elif p.is_dir():
            if tar_subdirs_first:
                subdirs.extend(find_subdirs_to_tar([p], exclude_patterns))
                files.extend(
                    find_files_to_compress(
                        p, exclude_extensions, exclude_patterns, extensions_filter, skip_subdirs=True
                    )
                )
            else:
                files.extend(
                    find_files_to_compress(
                        p, exclude_extensions, exclude_patterns, extensions_filter, skip_subdirs=False
                    )
                )
    return sorted(set(files)), sorted(set(subdirs))


def collect_decompress_targets(input_paths: Sequence[Path], exclude_patterns: list[str]) -> list[Path]:
    "Collect decompress targets."
    files: list[Path] = []
    for p in input_paths:
        if p.is_file():
            if p.name.endswith(".br") and p.is_file() and not p.is_symlink():
                if not exclude_patterns or not any(pattern in str(p) for pattern in exclude_patterns):
                    files.append(p)
        elif p.is_dir():
            files.extend(find_files_to_decompress(p, exclude_patterns))
    return sorted(set(files))


def get_file_type_stats(files: list[Path]) -> dict[str, int]:
    "Return file type stats."
    type_stats: dict[str, int] = {}
    for file_path in files:
        ext: str = file_path.suffix.lower() or "[no extension]"
        type_stats[ext] = type_stats.get(ext, 0) + 1
    return dict(sorted(type_stats.items(), key=lambda x: x[1], reverse=True))


def run_jobs(
    jobs: list[tuple[Path, Path]],
    operation: str,
    quality: int,
    chunk_size: int,
    keep_original: bool,
    workers: int,
    verify: bool,
    allow_truncated: bool,
) -> Iterator[CompressionResult]:
    "Run jobs."
    for input_path, output_path in jobs:
        if operation == "compress":
            yield compress_file_streaming(
                input_path,
                output_path,
                quality=quality,
                chunk_size=chunk_size,
                keep_original=keep_original,
                was_tarred=False,
                verify=verify,
                workers=workers,
            )
        else:
            yield decompress_file_streaming(
                input_path,
                output_path,
                chunk_size=chunk_size,
                keep_original=keep_original,
                allow_truncated=allow_truncated,
                workers=workers,
            )


def process_files(
    files: list[Path],
    base_dir: Path,
    operation: str,
    quality: int = 11,
    workers: int = 4,
    keep_original: bool = False,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    verify: bool = False,
    allow_truncated: bool = False,
) -> list[CompressionResult]:
    "Process files."
    results: list[CompressionResult] = []
    jobs: list[tuple[Path, Path]] = []
    for file_path in files:
        output_path: Path = (
            compressed_output_path(file_path) if operation == "compress" else decompressed_output_path(file_path)
        )
        if output_path.exists():
            results.append(
                CompressionResult(
                    file_path=file_path,
                    original_size=file_path.stat().st_size if file_path.exists() else 0,
                    processed_size=0,
                    success=False,
                    error=f"Output already exists: {output_path.name}",
                    operation=operation,
                )
            )
            continue
        jobs.append((file_path, output_path))
    if not jobs:
        return results
    label: str = "Compressing" if operation == "compress" else "Decompressing"
    stream: Iterator[CompressionResult] = run_jobs(
        jobs, operation, quality, chunk_size, keep_original, workers, verify, allow_truncated
    )
    if RICH_AVAILABLE:
        with Progress(
            SpinnerColumn(),
            TextColumn("[bold cyan]{task.description}"),
            BarColumn(),
            TextColumn("{task.completed}/{task.total}"),
            TimeElapsedColumn(),
        ) as progress:
            task = progress.add_task(label, total=len(jobs))
            for result in stream:
                results.append(result)
                progress.advance(task)
    else:
        for i, result in enumerate(stream, 1):
            results.append(result)
            status: str = "✅" if result.success else "❌"
            detail: str = (
                f"{format_size(result.original_size)} → {format_size(result.processed_size)}"
                if result.success
                else str(result.error)
            )
            print(f"  {status} [{i}/{len(jobs)}] {relative_display(result.file_path, base_dir)}: {detail}")
    return results


def extract_decompressed_tars(results: list[CompressionResult], keep_tar: bool) -> tuple[int, int, int]:
    "Extract decompressed tars."
    extracted: int = 0
    failed: int = 0
    processed: int = 0
    for result in results:
        if not result.success:
            continue
        if not result.file_path.name.endswith(".tar.br"):
            continue
        tar_path: Path = decompressed_output_path(result.file_path)
        if tar_path.suffix != ".tar" or not tar_path.exists():
            continue
        processed += 1
        if untar_file(tar_path, tar_path.parent, delete_tar=not keep_tar):
            extracted += 1
            print(f"  📂 Extracted {tar_path.name}")
        else:
            failed += 1
    return extracted, failed, processed


def print_results_rich(results: list[CompressionResult], base_dir: Path, operation: str) -> None:
    "Print results rich."
    console = Console()
    successful: list[CompressionResult] = [r for r in results if r.success]
    failed: list[CompressionResult] = [r for r in results if not r.success]
    total_original: int = sum(r.original_size for r in successful)
    total_processed: int = sum(r.processed_size for r in successful)
    total_duration: float = sum(r.duration for r in results)
    deleted_count: int = sum(1 for r in successful if r.original_deleted)
    tarred_count: int = sum(1 for r in successful if r.was_tarred)
    verified_count: int = sum(1 for r in successful if r.verified)
    if operation == "compress":
        space_saved: int = total_original - total_processed
        avg_ratio: float = (
            sum((1 - r.processed_size / r.original_size) * 100 for r in successful) / len(successful)
            if successful
            else 0.0
        )
        operation_emoji: str = "📦"
        operation_name: str = "Compression"
        size_label: str = "Compressed"
    else:
        space_saved = total_processed - total_original
        avg_ratio = (
            sum((r.processed_size / r.original_size - 1) * 100 for r in successful) / len(successful)
            if successful
            else 0.0
        )
        operation_emoji = "📂"
        operation_name = "Decompression"
        size_label = "Decompressed"
    table = Table(
        title=f"{operation_emoji} Brotli {operation_name} Results",
        box=box.ROUNDED,
        title_style="bold cyan",
        header_style="bold white",
    )
    table.add_column("File", style="cyan", no_wrap=False)
    table.add_column("Original", justify="right", style="yellow")
    table.add_column(size_label, justify="right", style="green")
    table.add_column("Ratio", justify="right", style="magenta")
    table.add_column("Time", justify="right", style="dim")
    table.add_column("Type", justify="center")
    table.add_column("Status", justify="center")
    for result in sorted(successful, key=lambda x: x.original_size, reverse=True)[:20]:
        if operation == "compress":
            ratio: float = (1 - result.processed_size / result.original_size) * 100 if result.original_size > 0 else 0.0
        else:
            ratio = (result.processed_size / result.original_size - 1) * 100 if result.original_size > 0 else 0.0
        status: str = "🗑️ ✅" if result.original_deleted else "✅"
        if result.verified:
            status += "🔐"
        file_type: str = "📦 tar" if result.was_tarred else "📄 file"
        table.add_row(
            relative_display(result.file_path, base_dir),
            format_size(result.original_size),
            format_size(result.processed_size),
            f"{ratio:.1f}%",
            f"{result.duration:.2f}s",
            file_type,
            status,
        )
    if len(successful) > 20:
        table.add_row(f"... and {len(successful) - 20} more files", "", "", "", "", "", "")
    console.print(table)
    if failed:
        fail_table = Table(title="❌ Failed Files", box=box.ROUNDED, title_style="bold red")
        fail_table.add_column("File", style="red")
        fail_table.add_column("Error", style="dim")
        for result in failed[:10]:
            fail_table.add_row(relative_display(result.file_path, base_dir), result.error or "Unknown error")
        if len(failed) > 10:
            fail_table.add_row(f"... and {len(failed) - 10} more failures", "")
        console.print(fail_table)
    summary_text = Text()
    summary_text.append(f"📊 {operation_name} Summary\n\n", style="bold cyan")
    summary_text.append("📁 Base: ", style="dim")
    summary_text.append(f"{base_dir}\n", style="bold white")
    summary_text.append("Total files processed: ", style="dim")
    summary_text.append(f"{len(results)}\n", style="bold white")
    summary_text.append("✅ Successful: ", style="dim")
    summary_text.append(f"{len(successful)}\n", style="bold green")
    summary_text.append("❌ Failed: ", style="dim")
    summary_text.append(f"{len(failed)}\n", style="bold red")
    if tarred_count > 0:
        summary_text.append("📦 From tarred directories: ", style="dim")
        summary_text.append(f"{tarred_count}\n", style="bold yellow")
    if verified_count > 0:
        summary_text.append("🔐 Round-trip verified: ", style="dim")
        summary_text.append(f"{verified_count}\n", style="bold green")
    summary_text.append("🗑️  Originals deleted: ", style="dim")
    summary_text.append(f"{deleted_count}\n", style="bold yellow")
    summary_text.append("\n💾 Total original size: ", style="dim")
    summary_text.append(f"{format_size(total_original)}\n", style="bold yellow")
    summary_text.append(f"{'📦' if operation == 'compress' else '📂'} Total {size_label.lower()} size: ", style="dim")
    summary_text.append(f"{format_size(total_processed)}\n", style="bold green")
    if operation == "compress":
        summary_text.append("📈 Average compression: ", style="dim")
        summary_text.append(f"{avg_ratio:.1f}%\n", style="bold magenta")
        summary_text.append("🎉 Disk space freed: ", style="dim")
        summary_text.append(f"{format_size(space_saved)} ", style="bold cyan")
        if total_original > 0:
            summary_text.append(f"({space_saved / total_original * 100:.1f}%)\n", style="bold cyan")
        else:
            summary_text.append("\n", style="bold cyan")
    else:
        summary_text.append("📈 Average expansion: ", style="dim")
        summary_text.append(f"{avg_ratio:.1f}%\n", style="bold magenta")
        summary_text.append("💾 Disk space used: ", style="dim")
        summary_text.append(f"{format_size(space_saved)}\n", style="bold cyan")
    summary_text.append("⏱️  Total time: ", style="dim")
    summary_text.append(f"{total_duration:.2f}s ", style="bold white")
    if results:
        summary_text.append(f"(avg {total_duration / len(results):.2f}s per file)", style="dim")
    console.print(Panel(summary_text, border_style="cyan"))


def print_results_basic(results: list[CompressionResult], base_dir: Path, operation: str) -> None:
    "Print results basic."
    successful: list[CompressionResult] = [r for r in results if r.success]
    failed: list[CompressionResult] = [r for r in results if not r.success]
    total_original: int = sum(r.original_size for r in successful)
    total_processed: int = sum(r.processed_size for r in successful)
    total_duration: float = sum(r.duration for r in results)
    deleted_count: int = sum(1 for r in successful if r.original_deleted)
    tarred_count: int = sum(1 for r in successful if r.was_tarred)
    verified_count: int = sum(1 for r in successful if r.verified)
    if operation == "compress":
        space_saved: int = total_original - total_processed
        avg_ratio: float = (
            sum((1 - r.processed_size / r.original_size) * 100 for r in successful) / len(successful)
            if successful
            else 0.0
        )
        operation_name: str = "Compression"
        size_label: str = "Compressed"
    else:
        space_saved = total_processed - total_original
        avg_ratio = (
            sum((r.processed_size / r.original_size - 1) * 100 for r in successful) / len(successful)
            if successful
            else 0.0
        )
        operation_name = "Decompression"
        size_label = "Decompressed"
    print("\n" + "=" * 80)
    print(f"📦 Brotli {operation_name} Results")
    print(f"📁 Base: {base_dir}")
    print("=" * 40)
    print(f"\n{'File':<40} {'Original':>12} {size_label:>12} {'Ratio':>8} {'Time':>8}")
    print("-" * 40)
    for result in sorted(successful, key=lambda x: x.original_size, reverse=True)[:20]:
        if operation == "compress":
            ratio: float = (1 - result.processed_size / result.original_size) * 100 if result.original_size > 0 else 0.0
        else:
            ratio = (result.processed_size / result.original_size - 1) * 100 if result.original_size > 0 else 0.0
        name: str = result.file_path.name
        file_name: str = name[:37] + "..." if len(name) > 40 else name
        type_indicator: str = "[tar]" if result.was_tarred else ""
        print(
            f"{file_name:<40} {format_size(result.original_size):>12} "
            f"{format_size(result.processed_size):>12} {ratio:>7.1f}% {result.duration:>7.2f}s {type_indicator}"
        )
    if len(successful) > 20:
        print(f"... and {len(successful) - 20} more files")
    if failed:
        print(f"\n❌ Failed files ({len(failed)}):")
        for result in failed[:10]:
            print(f"  • {relative_display(result.file_path, base_dir)}: {result.error}")
        if len(failed) > 10:
            print(f"  ... and {len(failed) - 10} more failures")
    print("\n" + "=" * 80)
    print(f"📊 {operation_name} Summary")
    print("=" * 40)
    print(f"Total files processed: {len(results)}")
    print(f"✅ Successful: {len(successful)}")
    print(f"❌ Failed: {len(failed)}")
    if tarred_count > 0:
        print(f"📦 From tarred directories: {tarred_count}")
    if verified_count > 0:
        print(f"🔐 Round-trip verified: {verified_count}")
    print(f"🗑️  Originals deleted: {deleted_count}")
    print(f"\n💾 Total original size: {format_size(total_original)}")
    print(
        f"{'📦' if operation == 'compress' else '📂'} Total {size_label.lower()} size: {format_size(total_processed)}"
    )
    if operation == "compress":
        pct: float = (space_saved / total_original * 100) if total_original > 0 else 0.0
        print(f"📈 Average compression: {avg_ratio:.1f}%")
        print(f"🎉 Disk space freed: {format_size(space_saved)} ({pct:.1f}%)")
    else:
        print(f"📈 Average expansion: {avg_ratio:.1f}%")
        print(f"💾 Disk space used: {format_size(space_saved)}")
    if results:
        print(f"⏱️  Total time: {total_duration:.2f}s (avg {total_duration / len(results):.2f}s per file)")
    print("=" * 80 + "\n")


def print_dry_run(files: list[Path], base_dir: Path, operation: str, subdirs: list[Path] | None = None) -> None:
    "Print dry run."
    total_size: int = 0
    for file_path in files:
        try:
            total_size += file_path.stat().st_size
        except OSError:
            continue
    label: str = "compressed" if operation == "compress" else "decompressed"
    print("\n" + "=" * 80)
    print(f"🔍 DRY RUN — nothing will be modified ({operation})")
    print(f"📁 Base: {base_dir}")
    print("=" * 40)
    if subdirs:
        print(
            f"\n📦 Subdirectories to tar first: {len(subdirs)} ({format_size(sum(directory_size(d) for d in subdirs))})"
        )
        for subdir in subdirs[:20]:
            print(f"  • {subdir.name}/  {format_size(directory_size(subdir))}")
        if len(subdirs) > 20:
            print(f"  ... and {len(subdirs) - 20} more directories")
    print(f"\n📄 Files to be {label}: {len(files)} ({format_size(total_size)})")
    if files:
        print("\nBy type:")
        for ext, count in list(get_file_type_stats(files).items())[:15]:
            print(f"  {ext:<20} {count}")
        print("\nLargest files:")
        for file_path in sorted(files, key=lambda p: p.stat().st_size if p.exists() else 0, reverse=True)[:20]:
            size: int = file_path.stat().st_size if file_path.exists() else 0
            print(f"  {relative_display(file_path, base_dir):<60} {format_size(size):>12}")
        if len(files) > 20:
            print(f"  ... and {len(files) - 20} more files")
    print("=" * 80 + "\n")


def print_header(
    operation: str,
    input_paths: Sequence[Path],
    quality: int,
    workers: int,
    keep_original: bool,
    tar_mode: bool,
    verify: bool,
) -> None:
    "Print header."
    emoji: str = "📦" if operation == "compress" else "📂"
    action: str = "Compressing" if operation == "compress" else "Decompressing"
    details: str = f"workers: {workers} | {'keep originals' if keep_original else 'delete originals'}"
    if operation == "compress":
        details = f"quality: {quality} | " + details
        if tar_mode:
            details += " | tar subdirs first"
        if verify:
            details += " | verify round-trip"
    paths_str: str = ", ".join(str(p) for p in input_paths)
    header: str = f"{emoji} Brotli {action} — {paths_str}"
    if RICH_AVAILABLE:
        Console().print(Panel(f"[bold cyan]{header}[/bold cyan]\n[dim]{details}[/dim]", border_style="cyan"))
    else:
        print("\n" + "=" * 80)
        print(header)
        print(details)
        print("=" * 40)


def swallowed_directory(args: argparse.Namespace) -> str | None:
    if args.paths:
        return None
    for values in (args.exclude, args.extensions):
        if not values:
            continue
        candidate: str = values[-1]
        if ("/" in candidate or candidate in (".", "..")) and Path(candidate).expanduser().is_dir():
            return candidate
    return None


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="📦 Recursively compress/decompress files using Brotli with parallel processing (deletes originals by default)"
    )
    parser.add_argument(
        "-c", "--compress", action=argparse.BooleanOptionalAction, default=True, help="Compress files (default)"
    )
    parser.add_argument("-d", "--decompress", action="store_true", default=False, help="Decompress .br files")
    parser.add_argument(
        "-t",
        "--tar-subdirs-first",
        action="store_true",
        default=False,
        help="Tar subdirectories first, then apply Brotli compression on the .tar files (only valid with -c/--compress)",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="Files and/or directories to process. If omitted, uses current directory and tars subdirs first.",
    )
    parser.add_argument(
        "-e",
        "--extensions",
        action="append",
        default=None,
        help="Compress only specific file extensions (e.g., txt log csv). Only valid with -c/--compress.",
    )
    parser.add_argument(
        "-q",
        "--quality",
        type=int,
        choices=range(12),
        default=11,
        help="Brotli compression quality (0-11, default: 11). Only valid with -c/--compress.",
    )
    parser.add_argument(
        "-C",
        "--chunk-size",
        type=int,
        default=DEFAULT_CHUNK_SIZE,
        help=f"Streaming chunk size in bytes (default: {DEFAULT_CHUNK_SIZE}, minimum: {MIN_CHUNK_SIZE})",
    )
    parser.add_argument(
        "-v",
        "--verify",
        action="store_true",
        default=False,
        help="Decompress each result in memory and compare SHA-256 with the source before deleting originals",
    )
    parser.add_argument(
        "-k",
        "--keep-originals",
        action="store_true",
        default=False,
        help="Keep original files after processing (default: delete originals)",
    )
    parser.add_argument(
        "-a",
        "--allow-truncated",
        action="store_true",
        default=False,
        help="Accept Brotli streams without an end-of-stream marker (only valid with -d/--decompress)",
    )
    parser.add_argument(
        "-E",
        "--exclude",
        action="append",
        default=[],
        help="Directory/file patterns to exclude from processing (e.g., node_modules .git)",
    )
    parser.add_argument("-n", "--no-parallel", action="store_true", default=False, help="Disable parallel processing")
    parser.add_argument(
        "-D",
        "--dry-run",
        action="store_true",
        default=False,
        help="Show what would be processed without actually modifying files",
    )
    parser.add_argument(
        "-N",
        "--no-skip-compressed",
        action="store_true",
        default=False,
        help="Do not skip already compressed files (dangerous, may double-compress). Only valid with -c/--compress.",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        default=False,
        help="Skip the confirmation prompt shown before deleting originals",
    )
    return parser


def main() -> int:
    "Run the command-line interface."

    parser = _build_parser()
    args = parser.parse_args()
    stolen: str | None = swallowed_directory(args)
    if stolen is not None:
        print(f"❌ Error: '{stolen}' was consumed by -e/--extensions or --exclude, so no target path was provided.")
        print(f"   Separate the target with --:  {parser.prog} -c --exclude ... -- {stolen}")
        return 2
    operation: str = "decompress" if args.decompress else "compress"
    if operation == "decompress":
        if args.tar_subdirs_first:
            print("❌ Error: -t/--tar-subdirs-first is only valid with -c/--compress")
            return 1
        if args.extensions:
            print("❌ Error: -e/--extensions is only valid with -c/--compress")
            return 1
        if args.no_skip_compressed:
            print("❌ Error: --no-skip-compressed is only valid with -c/--compress")
            return 1
        if args.verify:
            print("❌ Error: --verify is only valid with -c/--compress")
            return 1
    if args.chunk_size < MIN_CHUNK_SIZE:
        print(f"❌ Error: --chunk-size must be at least {MIN_CHUNK_SIZE} bytes")
        return 1
    if not args.paths:
        args.paths = ["."]
        if operation == "compress":
            args.tar_subdirs_first = True
    input_paths: list[Path] = []
    for raw in args.paths:
        p: Path = Path(raw).expanduser().resolve()
        if not p.exists():
            print(f"❌ Error: path does not exist: {p}")
            return 1
        input_paths.append(p)
    if not input_paths:
        input_paths = [Path.cwd().resolve()]
    base_dir: Path = Path.cwd().resolve()
    for p in input_paths:
        if p.is_dir() and p == Path(p.anchor) and not args.keep_originals and not args.dry_run:
            print(f"❌ Error: refusing to run destructively on the filesystem root: {p}")
            return 1
    workers: int = 1 if args.no_parallel else max(1, MAX_WORKERS)
    keep_original: bool = args.keep_originals
    exclude_patterns: list[str] = list(args.exclude)
    exclude_extensions: set[str] = set() if args.no_skip_compressed else set(EXCLUDED_EXTENSIONS)
    chunk_size: int = args.chunk_size
    results: list[CompressionResult] = []
    wall_start: float = time.time()
    try:
        if operation == "compress":
            files, subdirs = collect_compress_targets(
                input_paths, exclude_extensions, exclude_patterns, args.extensions, args.tar_subdirs_first
            )
            if args.dry_run:
                print_dry_run(files, base_dir, operation, subdirs)
                return 0
            if not files and not subdirs:
                print("✨ Nothing to compress")
                return 0
            print_header(
                operation, input_paths, args.quality, workers, keep_original, args.tar_subdirs_first, args.verify
            )
            if args.tar_subdirs_first and subdirs:
                results.extend(
                    process_subdirs_with_tar(subdirs, args.quality, workers, keep_original, chunk_size, args.verify)
                )
            if files:
                print(f"\n🗜️  Compressing {len(files)} files with Brotli (quality: {args.quality})...")
                results.extend(
                    process_files(
                        files, base_dir, operation, args.quality, workers, keep_original, chunk_size, args.verify
                    )
                )
        else:
            files = collect_decompress_targets(input_paths, exclude_patterns)
            if args.dry_run:
                print_dry_run(files, base_dir, operation)
                return 0
            if not files:
                print("✨ No .br files found to decompress")
                return 0
            print_header(operation, input_paths, args.quality, workers, keep_original, False, False)
            print(f"\n📂 Decompressing {len(files)} files...")
            results = process_files(
                files,
                base_dir,
                operation,
                args.quality,
                workers,
                keep_original,
                chunk_size,
                False,
                args.allow_truncated,
            )
            extracted, extract_failed, tar_processed = extract_decompressed_tars(results, keep_original)
            if tar_processed > 0:
                print(
                    f"\n📦 Extracted {extracted} tar archive(s)"
                    + (f", {extract_failed} failed" if extract_failed else "")
                )
    except KeyboardInterrupt:
        print("\n⚠️  Interrupted by user")
        return 130
    except Exception as e:
        print(f"\n❌ Fatal error: {type(e).__name__}: {e}")
        return 1
    if not results:
        print("✨ Nothing processed")
        return 0
    if RICH_AVAILABLE:
        print_results_rich(results, base_dir, operation)
    else:
        print_results_basic(results, base_dir, operation)
    print(f"⏲️  Wall clock: {time.time() - wall_start:.2f}s")
    successful: int = sum(1 for r in results if r.success)
    return 0 if successful else 1


if __name__ == "__main__":
    mp.freeze_support()
    raise SystemExit(main())
