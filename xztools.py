#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: xztools.py, a unified compression/decompression CLI
with six subcommands (compress, decompress, tar-dirs, archive-cwd, 7z, lzma-chunk) that
xz-compresses trees in parallel, extracts .xz/.tar.xz, packs each top-level subdirectory
into its own .tar.xz, archives the current working directory, and provides pylzma-based
.7z/.tar.7z and chunked .lzma codecs.

PURPOSE & SCOPE
- Single-file executable, shebang "#!/data/data/com.termux/files/usr/bin/env python",
  Python 3.11+, Linux and Termux/Android.
- Depends on a sibling module dh for MAX_WORKERS (int process-pool size), SKIP_DIRS
  (directory names never descended into) and atomic_write(path, data) (atomic bytes
  write). loguru is a hard import, configured at import time (logger.remove();
  logger.add(sys.stderr, level=os.environ.get("LOGURU_LEVEL", "INFO"), format
  "<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}
  </level>"). A defensive re-import of loguru with a print-based _FallbackLogger class
  exists but can never trigger (the top-level import is unconditional); replicate only if
  trivial.
- Optional modules imported via importlib.import_module inside try/except ImportError:
  lzma_mt (multithreaded xz) and pylzma (LZMA1 ".7z" codec); absence sets _HAS_LZMA_MT /
  _HAS_PYLZMA False and only disables those backends/subcommands.

CONSTANTS
- Suffixes: XZ_SUFFIX ".xz", SEVENZ_SUFFIX ".7z", TAR_SUFFIX ".tar", TAR_XZ_SUFFIX
  ".tar.xz", LZMA_SUFFIX ".lzma". Tunables: DEFAULT_THREADS = 4; DEFAULT_PRESET = 9;
  DEFAULT_CHUNK_SIZE = 1024*1024; DEFAULT_PYLZMA_CHUNK = 512*1024;
  DEFAULT_PYLZMA_DICT = 256*1024*1024; PYLZMA_MEM_THRESHOLD = 512*1024.
- DEFAULT_SKIP_EXTS is a set of lowercase suffixes never compressed by default:
  .zip .br .xz .gz .bz2 .bz3 .zst .7z .lz4 .rar .tar .tgz .tbz .tbz2 .z .lz .lzma .xza
  .mkv .mp4 .webm .avi .mov .flv .wmv .m4v .mpg .mpeg .mp3 .aac .flac .wav .m4a .opus
  .ogg .wma .alac .jpg .jpeg .png .gif .bmp .webp .svg .tiff .ico .heic .pdf .doc .docx
  .xls .xlsx .ppt .pptx .exe .dll .so .dylib .bin .iso .img .pyc .pyo .class .o .obj
- When pylzma is importable, module constant _PYLZMA_FILTERS = [{"id":
  pylzma.FILTER_LZMA1, "preset": 9 | pylzma.PRESET_EXTREME, "dict_size":
  DEFAULT_PYLZMA_DICT}] (else an empty list).

FUNCTIONAL REQUIREMENTS - CLI SURFACE
- argparse.ArgumentParser(description="Unified compression / decompression CLI.") with
  subparsers dest="command" (not required). Subcommands and flags exactly:
- compress: --preset (int, choices 0-9, default 9); --threads (int, default 4);
  --backend (choices auto/lzma_mt/lzmamt/lzma, default auto); -e/--extensions (append,
  default None); --no-skip-compressed; --tar-subdirs; --auto-tar-dirs (same as
  --tar-subdirs but afterwards only top-level files are compressed, i.e. discovery
  becomes non-recursive); --dry-run; --verbose; --no-size-stats; --chunk-size (int,
  default 1048576); plus the common options.
- decompress: --handle-tar-xz (extract *.tar.xz into directories); plus common options.
- Common options (helper _add_common_xz_opts): paths nargs="*" default ["."];
  --sequential (run in-process, no multiprocessing); --keep-orig; --exclude nargs="+"
  default [] metavar PAT (substring match against the full path string).
- tar-dirs: paths nargs="*" default ["."]; --preset (int, choices 0-9, default 9);
  --keep-orig; --no-verify.
- archive-cwd: no flags.
- 7z: paths nargs="*"; -d/--decompress; -k/--keep; --output-dir (default None, created
  with parents when given); --tar-subdirs (accepted for parity; unused).
- lzma-chunk: paths nargs="*" default ["."]; -c/--compress (BooleanOptionalAction,
  default True; decorative - mode is decided solely by --decompress); -d/--decompress;
  --chunk-size (int, default 524288); --keep-orig.
- main(argv: Sequence[str] | None = None) -> int parses, then calls args.func(args);
  KeyboardInterrupt -> logger.warning("Interrupted by user"), return 130; any other
  Exception -> logger.error(f"Unexpected error: {exc}"), return 1 (this also swallows a
  missing subcommand). Entry guard raises SystemExit(main()).

FUNCTIONAL REQUIREMENTS - CORE HELPERS
- format_size(n: float) -> str: iterate units B, KB, MB, GB, TB dividing by 1024.0;
  return f"{int(n)} B" for the B unit, else f"{n:.2f} {unit}"; after the loop return
  f"{n:.2f} PB".
- dir_size(path) sums st_size of every file under the tree via _scandir_glob.
- discover_files(root, *, mode="compress", extensions=None, skip_extensions=None,
  exclude_patterns=None, skip_dirs=None, recursive=True, skip_symlinks=True) ->
  sorted list of Paths: files only; symlinks skipped when requested; any path part in
  skip_dirs (default dh.SKIP_DIRS) excluded; exclude_patterns are substrings of the full
  path; extensions normalized to dotted lowercase and matched against the lowercased
  suffix; decompress mode keeps only ".xz"; compress mode applies the extension filter
  and the skip_extensions set; returns sorted results.
- compress_bytes(data, *, preset=9, threads=4, backend="auto") -> bytes: use
  lzma_mt.compress(data, preset=..., threads=...) when backend is auto/lzma_mt/lzmamt
  and lzma_mt is installed; an explicit lzma_mt/lzmamt request without the package
  raises RuntimeError("lzma_mt requested but not installed. `pip install lzma_mt` or
  pass --backend lzma"); otherwise lzma.compress(data, format=lzma.FORMAT_XZ,
  preset=preset | lzma.PRESET_EXTREME when preset == 9 else preset).
- decompress_bytes(data, *, backend="auto") -> bytes: lzma_mt.decompress when auto and
  installed; explicit request without install raises RuntimeError; else
  lzma.decompress(data, format=lzma.FORMAT_XZ).
- FileResult dataclass: path: Path, success: bool, message: str = "", original_size:
  int = 0, processed_size: int = 0, duration: float = 0.0, was_tarred: bool = False.

FUNCTIONAL REQUIREMENTS - compress
- Per input path (resolved): files go through the single-file flow (skip when the suffix
  is ".xz" or in DEFAULT_SKIP_EXTS unless --no-skip-compressed, printing "Skipping
  already-compressed file: {path}"; apply the -e extension filter with "Skipping {path}
  (extension filter)"; --dry-run prints "[dry-run] would compress {path}"); otherwise
  the worker runs and the result prints via _print_file_result(path.parent, r, 1, 1);
  exit 1 on failure. Directories: log error and return 1 when neither file nor dir.
- --dry-run prints "[dry-run] no files will be modified" then, after discovery, one
  "  [dry-run] would compress {relative path}" line per file and returns 0.
- --tar-subdirs / --auto-tar-dirs first packs every top-level subdirectory (dirs only,
  no symlinks, no dot-prefixed names, names not in SKIP_DIRS) into {name}.tar.xz via
  _tar_top_level_dirs (always verify=True and remove the source directory), printing
  "Taring {n} top-level subdirectories..." then per-dir results.
- Skip set: {".xz"} when --no-skip-compressed else DEFAULT_SKIP_EXTS. Discovery is
  recursive except with --auto-tar-dirs (top level only). No files: "No files found to
  compress", return 0.
- Banner: "Compressing {n} file(s) with {'sequential mode'|'{MAX_WORKERS} workers'}"
  and "Preset: {preset}, threads/job: {threads}, backend: {backend}".
- Execution: sequentially (or single file) or via multiprocessing.Pool(MAX_WORKERS) with
  apply_async per file and fut.get() in submission order; per-file result printing only
  with --verbose; final size summary via _print_summary unless --no-size-stats. Returns
  0. The per-file worker: destination {name}.xz; existing destination -> failure
  "{dst} already exists - skipped"; read whole file, compress, atomic_write the bytes,
  unlink the source unless --keep-orig; success message "-> {dst}" (arrow is chr(0x2192))
  with sizes and duration; on any exception delete the partial destination and return
  failure "Error: {exc}".

FUNCTIONAL REQUIREMENTS - decompress
- File inputs must end ".xz" (else "Skipping non-.xz file: {path}"); directory inputs
  are discovered in decompress mode; empty -> "No .xz files found to decompress";
  banner "Decompressing {n} file(s)...". Per-file results always print (no verbose
  gate); summary always prints. Returns 0.
- Worker: non-".xz" -> failure "not a .xz file". With --handle-tar-xz and a ".tar.xz"
  name: extract into a sibling directory named {stem} (mkdir exist_ok) using
  tarfile.open(src, "r:xz") + extractall(filter="data"); processed size is the
  recursively summed size of the output dir. Otherwise: read, decompress, atomic_write
  to the suffix-stripped path. Source unlinked unless --keep-orig.

FUNCTIONAL REQUIREMENTS - tar-dirs
- Per path (expanduser + resolve): must be a directory (logger.error "Not a directory:
  {root}", exit 1). Subdirectories: direct children that are dirs, non-symlinked, not
  dot-prefixed, sorted by lowercased name; none -> "No non-hidden top-level
  subdirectories found in: {root}", exit 0.
- Header block: "Directory:      {root}", "Subdirectories: {n}", "Workers:
  {min(MAX_WORKERS, n)}", "xz preset:      {preset}", blank line.
- Each subdir is processed in a Pool (imap_unordered): create {name}.tar.xz by opening
  lzma.open(dst, "wb", preset=preset, check=lzma.CHECK_CRC64) wrapped in
  tarfile.open(fileobj=..., mode="w", dereference=False) and tar.add(src,
  arcname=src.name, recursive=True); unless --no-verify, reopen with "r:xz" and fully
  read every regular member in 1 MiB chunks; reject empty archives; unless --keep-orig,
  shutil.rmtree the source. Success line: "{check-mark} {message:<45} took={elapsed:.1f}s
  {orig} -> {comp} ({ratio:.1f}%)"; failure: "{cross} {message}  took={elapsed:.1f}s"
  (marks are chr(0x2705) and chr(0x274C)); messages "OK   {name}" / "FAIL {name}: {exc}".
- Footer: blank line, "Finished", "Successful: {ok}", "Failed:     {fail}"; exit 1 when
  any failed. On failure the partial archive is deleted. Worker results are dicts with
  keys subdir, success, message, start/end ("YYYY-MM-DD HH:MM:SS" timestamps), elapsed,
  original_size, compressed_size.

FUNCTIONAL REQUIREMENTS - archive-cwd
- No arguments. cwd = Path.cwd().resolve(); archive = parent / f"{cwd.name}.tar.xz".
  Print "Current directory: {cwd}" and "Target archive:    {archive}". Existing archive:
  logger.error, exit 1. Collect every regular non-symlink file under cwd (broken
  symlinks are logged as "Skipping broken symlink: {p}" warnings); no files -> error,
  exit 1.
- "Reading {n} file(s) with {MAX_WORKERS} worker(s)..." - a Pool maps _read_file_bytes
  over the files, loading all contents into memory. "Writing archive: {archive}" -
  tarfile.open(name, "w:xz", preset=6, format=tarfile.PAX_FORMAT); each file added as a
  TarInfo named "{cwd.name}/{relative path}" with size and st_mtime, from BytesIO.
- Verification: reopen "r:xz" and getnames(); every name must start with "{cwd.name}/"
  (up to 5 offenders reported) and the member count must equal the file count; any
  mismatch deletes the archive and exits 1. On success: os.chdir(parent), print
  "Removing original directory: {cwd}", shutil.rmtree(cwd), logger.success("Done.
  Archive: {archive}"), exit 0.

FUNCTIONAL REQUIREMENTS - 7z (requires pylzma)
- Without pylzma: logger.error("pylzma is required for the `7z` subcommand. Install it
  with `pip install pylzma`."), exit 1. Mode: decompress when -d else compress.
  --output-dir is expanded, resolved and created; outputs land inside it when given.
- Target collection: no paths -> walk cwd (compress: every file not ending ".7z";
  decompress: every "*.7z"). With paths: missing -> logger.warning skip; a path equal
  to cwd and a directory -> walk cwd; decompress + directory -> walk it; otherwise the
  resolved entry itself. Targets under the output directory are filtered out; results
  deduped preserving order. Empty -> "No items found to {mode}", exit 0.
- Banner "{Mode}ing {n} item(s) with {MAX_WORKERS} workers..." (capitalized mode) plus
  "Output directory: {dir}" when set; Pool imap_unordered; line "  {check/cross mark}
  {path}: {message}" (chr(0x2713)/chr(0x2717)).
- Compress worker: directories are tarred in-memory (tarfile mode "w", arcname = dir
  name) then pylzma-compressed into "{name}.tar.7z" (was_tarred=True, source removed
  with shutil.rmtree unless -k); files compress to "{name}.7z" (source unlinked unless
  -k). Compression uses pylzma.compress(data, filters=_PYLZMA_FILTERS).
- Decompress worker: only files; ".tar.7z" names decompress and extract into a "{stem}"
  directory (mkdir parents, tarfile "r" from BytesIO, extractall filter="data");
  plain ".7z" names decompress to the suffix-stripped path; anything else fails with
  "not a .7z / .tar.7z file". Sources removed unless -k. All writes via atomic_write.

FUNCTIONAL REQUIREMENTS - lzma-chunk (requires pylzma)
- Without pylzma: logger.error("pylzma is required for the `lzma-chunk` subcommand."),
  exit 1. Roots default to ["."]. Compress side collects files (dirs walked recursively
  and sorted; symlinks skipped) excluding names ending .lzma/.xz/.7z/.gz/.bz2/.zip and
  files smaller than 1024 bytes; decompress side keeps only ".lzma" files; missing
  paths warn "warning: path not found: {path}"; results deduped by resolved string.
- Banners: "Compressing {n} file(s) with chunk size {human chunk size}..." /
  "Decompressing {n} archive(s)..."; empty sets print "No files to compress" /
  "No .lzma files to decompress" and return 0.
- Compress worker: destination {name}.lzma (existing -> "{dst} exists - skipped"); when
  the file is smaller than PYLZMA_MEM_THRESHOLD (512 KiB) compress as one blob, else
  chunk: read the whole file, split into chunk_size pieces, compress each with a
  Pool(workers).map, and write a 4-byte big-endian chunk count followed by, per chunk,
  an 8-byte big-endian length and the compressed blob. Outputs of size 0 are rejected
  ("empty output") and outputs not smaller than the input are discarded ("no space
  saved - discarded") - both unlink the destination and count as failures. Source
  unlinked unless --keep-orig.
- Decompress worker: only ".lzma" names; sniff the chunked container from the first 12
  bytes (4-byte count n and 8-byte first-chunk size, chunked when 0 < n < 10_000_000
  and 0 < first size <= file size); chunked input streams through the container
  (validating 4/8-byte headers and exact blob lengths, raising ValueError "invalid
  chunked header" / "truncated chunk size" / "truncated chunk"), otherwise a plain
  pylzma decompress. Destination is the ".lzma"-stripped path.
- Per-result line "  {mark} {name}: {message}" plus, on success with sizes, " ({orig}
  -> {comp}, {pct:.1f}% saved)" where pct = (1 - processed/original) * 100. Footer:
  chr(0x2500) * 40, "Succeeded: {ok} / {total}", and when any succeeded "Total
  original:   ...", "Total processed:  ...", "Space saved:      {abs(saved)}
  ({pct:.1f}%)". Returns 0.

PUBLIC INTERFACE (exact names and signatures)
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]
  (drop-in Path.glob/rglob replacement over os.scandir: *, ?, [...], whole-component
  **, dotfiles matched, no descent into symlinked dirs for **, absolute patterns raise
  NotImplementedError, empty non-recursive pattern raises ValueError).
- format_size(n: float) -> str; dir_size(path: Path) -> int; _is_skipped_dir(path:
  Path, skip_dirs: set[str] | frozenset[str]) -> bool; _matches_exclude(path: Path,
  patterns: Sequence[str]) -> bool; discover_files(root: Path, *, mode: str =
  "compress", extensions: Sequence[str] | None = None, skip_extensions: set[str] |
  None = None, exclude_patterns: Sequence[str] | None = None, skip_dirs: set[str] |
  frozenset[str] | None = None, recursive: bool = True, skip_symlinks: bool = True) ->
  list[Path]; compress_bytes(data: bytes, *, preset: int = DEFAULT_PRESET, threads:
  int = DEFAULT_THREADS, backend: str = "auto") -> bytes; decompress_bytes(data:
  bytes, *, backend: str = "auto") -> bytes.
- Pool workers (plain module-level functions taking one tuple): _worker_compress_xz(
  args: tuple[str, int, int, str, bool, bool]) -> FileResult; _worker_decompress_xz(
  args: tuple[str, bool, bool]) -> FileResult; _worker_tar_dir(args: tuple[str, int,
  bool, bool]) -> dict[str, Any]; _read_file_bytes(args: tuple[str]) -> tuple[str,
  bytes]; _pylzma_compress_blob(data: bytes) -> bytes; _pylzma_decompress_blob(data:
  bytes) -> bytes; _worker_pylzma_7z(args: tuple[str, bool, str | None, bool]) ->
  FileResult; _worker_pylzma_un7z(args: tuple[str, bool, str | None, bool]) ->
  FileResult; _pylzma_compress_chunk(chunk: bytes) -> bytes; _chunked_compress_file(
  src: Path, dst: Path, chunk_size: int, workers: int) -> bool;
  _chunked_decompress_file(src: Path, dst: Path) -> bool; _worker_lzma_chunk_compress(
  args: tuple[str, int, int, bool]) -> FileResult; _worker_lzma_chunk_decompress(
  args: tuple[str, bool]) -> FileResult.
- Reporting: _print_file_result(root: Path, r: FileResult, index: int = 0, total: int =
  0) -> None (optional "[{pct:5.1f}%] {i}/{n} " prefix, chr(0x2713)/chr(0x2717) mark,
  relative path, message, size extra "({orig} -> {proc}, {ratio:.1f}%)");
  _print_summary(results: Sequence[FileResult]) -> None (chr(0x2500) * 40 rule,
  "Total successful:", "Total failed:", size totals, "Space saved:"/"Size increase:").
- Drivers: _tar_top_level_dirs(root: Path, preset: int, workers: int) ->
  list[dict[str, Any]]; _compress_single_file(path: Path, args: argparse.Namespace) ->
  int; _compress_one(root: Path, args: argparse.Namespace) -> int; cmd_compress(args)
  -> int; _decompress_one(root: Path, args: argparse.Namespace) -> int; cmd_decompress(
  args) -> int; _tar_dirs_one(root: Path, args: argparse.Namespace) -> int;
  cmd_archive_cwd(args) -> int; _collect_7z_targets(paths: Sequence[str], mode: str,
  cwd: Path, output_dir: Path | None) -> list[Path]; cmd_7z(args) -> int;
  cmd_tar_dirs(args) -> int; _collect_lzma_chunk_files(paths: list[str], decompress:
  bool) -> list[Path]; cmd_lzma_chunk(args) -> int (all cmd_* take argparse.Namespace
  and return int).
- Parser/entry: _add_common_xz_opts(p: argparse.ArgumentParser) -> None; build_parser()
  -> argparse.ArgumentParser; main(argv: Sequence[str] | None = None) -> int; __main__
  guard raises SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Stdlib: argparse, contextlib, dataclasses, datetime, fnmatch.translate, importlib,
  io, lzma, os, re, shutil, sys, time, pathlib.Path, typing (TYPE_CHECKING Any;
  collections.abc Callable/Iterator/Sequence under TYPE_CHECKING). Third-party: dh
  (required), loguru (required), lzma_mt and pylzma (optional). tarfile and
  multiprocessing.Pool are imported lazily inside the functions that use them.
- Every worker is a module-level function taking a single tuple so Pool.apply_async /
  imap_unordered / map can call it directly; FileResult and the tar-dirs result dicts
  are picklable. Timing uses time.monotonic().
- Compression strategy: xz path reads whole files into memory (lzma or lzma_mt);
  pylzma path uses LZMA1 with the extreme preset and a 256 MiB dictionary; the chunked
  container trades compression ratio for bounded memory on files >= 512 KiB.
- All artifact writes use dh.atomic_write; every failure path deletes the partial
  output before reporting.

EDGE CASES & ERROR HANDLING
- Existing destinations are never overwritten (skip with an explicit message).
- Symlinks: skipped during discovery by default; broken symlinks are reported as
  warnings during archive-cwd; tar-dirs skips symlinked subdirectories; tarfile is
  opened with dereference=False.
- The lzma-chunk compressor discards outputs that save no space (or are empty) and
  reports them as failures.
- decompress of a ".tar.xz" without --handle-tar-xz writes the plain tar to the
  suffix-stripped name; with the flag it extracts into a directory.
- KeyboardInterrupt anywhere in main returns 130; unexpected exceptions return 1 with a
  logged "Unexpected error: {exc}".
- archive-cwd deletes the source tree only after all verification passes; any
  verification failure removes the archive and exits 1.
- 7z and lzma-chunk refuse to run without pylzma (exit 1 with install hint).

NON-FUNCTIONAL
- Determinism: discovered file lists are sorted; tar-dirs sorts by lowercased name;
  results print in submission order for apply_async pools.
- Safety: atomic writes, dry-run for compress, keep-original flags everywhere,
  verification pass for tar-dirs and archive-cwd, never overwriting existing outputs.
- Performance: parallelism via multiprocessing pools capped at MAX_WORKERS (tar-dirs
  caps at the subdir count); chunked pylzma compression parallelizes per chunk;
  --sequential disables pools; whole-file reads mean memory scales with the largest
  file.
- Portability: pure Python; no external binaries; Termux shebang; --exclude uses
  plain substrings rather than shell globs."""

from __future__ import annotations
import argparse
import contextlib
from dataclasses import dataclass
from datetime import datetime
from fnmatch import translate
import importlib
import io
import lzma
import os
from pathlib import Path
import re
import shutil
import sys
import time
from typing import TYPE_CHECKING, Any

from dh import MAX_WORKERS, SKIP_DIRS, atomic_write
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
    lzma_mt: Any = importlib.import_module("lzma_mt")

    _HAS_LZMA_MT: bool = True
except ImportError:
    lzma_mt = None
    _HAS_LZMA_MT = False
try:
    pylzma: Any = importlib.import_module("pylzma")

    _HAS_PYLZMA: bool = True
except ImportError:
    pylzma = None
    _HAS_PYLZMA = False
try:
    from loguru import logger

    _HAS_LOGURU = True
except ImportError:
    _HAS_LOGURU = False

    class _FallbackLogger:
        def info(self, m: str) -> None:
            print(m)

        def warning(self, m: str) -> None:
            print(f"WARN: {m}", file=sys.stderr)

        def error(self, m: str) -> None:
            print(f"ERROR: {m}", file=sys.stderr)

        def exception(self, m: str) -> None:
            print(f"ERROR: {m}", file=sys.stderr)

        def success(self, m: str) -> None:
            print(m)

        def debug(self, m: str) -> None:
            pass

        def remove(self) -> None:
            pass

        def add(self, *a: Any, **k: Any) -> None:
            pass

    logger = _FallbackLogger()
DEFAULT_SKIP_EXTS: set[str] = {
    ".zip",
    ".br",
    ".xz",
    ".gz",
    ".bz2",
    ".bz3",
    ".zst",
    ".7z",
    ".lz4",
    ".rar",
    ".tar",
    ".tgz",
    ".tbz",
    ".tbz2",
    ".z",
    ".lz",
    ".lzma",
    ".xza",
    ".mkv",
    ".mp4",
    ".webm",
    ".avi",
    ".mov",
    ".flv",
    ".wmv",
    ".m4v",
    ".mpg",
    ".mpeg",
    ".mp3",
    ".aac",
    ".flac",
    ".wav",
    ".m4a",
    ".opus",
    ".ogg",
    ".wma",
    ".alac",
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".bmp",
    ".webp",
    ".svg",
    ".tiff",
    ".ico",
    ".heic",
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".bin",
    ".iso",
    ".img",
    ".pyc",
    ".pyo",
    ".class",
    ".o",
    ".obj",
}
DEFAULT_THREADS: int = 4
DEFAULT_PRESET: int = 9
DEFAULT_CHUNK_SIZE: int = 1024 * 1024
DEFAULT_PYLZMA_CHUNK: int = 512 * 1024
DEFAULT_PYLZMA_DICT: int = 256 * 1024 * 1024
PYLZMA_MEM_THRESHOLD: int = 512 * 1024
XZ_SUFFIX: str = ".xz"
SEVENZ_SUFFIX: str = ".7z"
TAR_SUFFIX: str = ".tar"
TAR_XZ_SUFFIX: str = ".tar.xz"
LZMA_SUFFIX: str = ".lzma"
if _HAS_PYLZMA and pylzma is not None:
    _PYLZMA_FILTERS = [
        {"id": pylzma.FILTER_LZMA1, "preset": 9 | pylzma.PRESET_EXTREME, "dict_size": DEFAULT_PYLZMA_DICT}
    ]
else:
    _PYLZMA_FILTERS = []


def format_size(n: float) -> str:
    "Format size."
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024.0 or unit == "TB":
            return f"{int(n)} B" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024.0
    return f"{n:.2f} PB"


def dir_size(path: Path) -> int:
    total = 0
    for p in _scandir_glob(path, "*", recursive=True):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            continue
    return total


def _is_skipped_dir(path: Path, skip_dirs: set[str] | frozenset[str]) -> bool:
    return any(part in skip_dirs for part in path.parts)


def _matches_exclude(path: Path, patterns: Sequence[str]) -> bool:
    if not patterns:
        return False
    s = str(path)
    return any(p in s for p in patterns)


def discover_files(
    root: Path,
    *,
    mode: str = "compress",
    extensions: Sequence[str] | None = None,
    skip_extensions: set[str] | None = None,
    exclude_patterns: Sequence[str] | None = None,
    skip_dirs: set[str] | frozenset[str] | None = None,
    recursive: bool = True,
    skip_symlinks: bool = True,
) -> list[Path]:
    "Discover files."
    effective_skip_dirs: set[str] | frozenset[str] = skip_dirs or SKIP_DIRS
    exclude_patterns = list(exclude_patterns or [])
    ext_filter: set[str] = set()
    if extensions:
        for e in extensions:
            ext_filter.add((e if e.startswith(".") else "." + e).lower())
    iterator = _scandir_glob(root, "*", recursive=True) if recursive else _scandir_glob(root, "*")
    out: list[Path] = []
    for p in iterator:
        if skip_symlinks and p.is_symlink():
            continue
        if not p.is_file():
            continue
        if _is_skipped_dir(p, effective_skip_dirs):
            continue
        if _matches_exclude(p, exclude_patterns):
            continue
        suffix = p.suffix.lower()
        if mode == "decompress":
            if suffix != XZ_SUFFIX:
                continue
        else:
            if ext_filter and suffix not in ext_filter:
                continue
            if skip_extensions and suffix in skip_extensions:
                continue
        out.append(p)
    return sorted(out)


def compress_bytes(
    data: bytes, *, preset: int = DEFAULT_PRESET, threads: int = DEFAULT_THREADS, backend: str = "auto"
) -> bytes:
    """Compress bytes."""
    if backend in ("auto", "lzma_mt", "lzmamt") and _HAS_LZMA_MT and lzma_mt is not None:
        return lzma_mt.compress(data, preset=preset, threads=threads)
    if backend in ("lzma_mt", "lzmamt"):
        msg = "lzma_mt requested but not installed. `pip install lzma_mt` or pass --backend lzma"
        raise RuntimeError(msg)
    lvl = preset | lzma.PRESET_EXTREME if preset == 9 else preset
    return lzma.compress(data, format=lzma.FORMAT_XZ, preset=lvl)


def decompress_bytes(data: bytes, *, backend: str = "auto") -> bytes:
    if backend in ("auto", "lzma_mt", "lzmamt") and _HAS_LZMA_MT and lzma_mt is not None:
        return lzma_mt.decompress(data)
    if backend in ("lzma_mt", "lzmamt"):
        msg = "lzma_mt requested but not installed."
        raise RuntimeError(msg)
    return lzma.decompress(data, format=lzma.FORMAT_XZ)


@dataclass
class FileResult:
    "Store path, success, message, original_size, processed_size and related state."

    path: Path
    success: bool
    message: str = ""
    original_size: int = 0
    processed_size: int = 0
    duration: float = 0.0
    was_tarred: bool = False


def _worker_compress_xz(args: tuple[str, int, int, str, bool, bool]) -> FileResult:
    path_str, preset, threads, backend, remove_orig, dry_run = args
    src = Path(path_str)
    dst = src.with_name(src.name + XZ_SUFFIX)
    t0 = time.monotonic()
    if dry_run:
        return FileResult(src, True, f"[dry-run] would compress → {dst.name}")
    if dst.exists():
        return FileResult(src, False, f"{dst.name} already exists — skipped")
    try:
        data = src.read_bytes()
        cdata = compress_bytes(data, preset=preset, threads=threads, backend=backend)
        atomic_write(dst, cdata)
        if remove_orig:
            src.unlink()
        return FileResult(
            path=src,
            success=True,
            message=f"→ {dst.name}",
            original_size=len(data),
            processed_size=len(cdata),
            duration=time.monotonic() - t0,
        )
    except Exception as exc:
        with contextlib.suppress(OSError):
            if dst.exists():
                dst.unlink()
        return FileResult(src, False, f"Error: {exc}", duration=time.monotonic() - t0)


def _worker_decompress_xz(args: tuple[str, bool, bool]) -> FileResult:
    import tarfile

    path_str, remove_orig, handle_tar_xz = args
    src = Path(path_str)
    t0 = time.monotonic()
    if src.suffix.lower() != XZ_SUFFIX:
        return FileResult(src, False, "not a .xz file")
    try:
        if handle_tar_xz and src.name.endswith(TAR_XZ_SUFFIX):
            out_dir = src.with_name(src.name[: -len(TAR_XZ_SUFFIX)])
            out_dir.mkdir(exist_ok=True)
            with tarfile.open(src, "r:xz") as tar:
                tar.extractall(path=out_dir, filter="data")
            if remove_orig:
                src.unlink()
            size = dir_size(out_dir)
            return FileResult(
                src,
                True,
                f"extracted → {out_dir.name}/",
                original_size=src.stat().st_size if src.exists() else 0,
                processed_size=size,
                duration=time.monotonic() - t0,
            )
        data = src.read_bytes()
        out = decompress_bytes(data)
        dst = src.with_suffix("")
        atomic_write(dst, out)
        if remove_orig:
            src.unlink()
        return FileResult(
            path=src,
            success=True,
            message=f"→ {dst.name}",
            original_size=len(data),
            processed_size=len(out),
            duration=time.monotonic() - t0,
        )
    except Exception as exc:
        return FileResult(src, False, f"Error: {exc}", duration=time.monotonic() - t0)


def _worker_tar_dir(args: tuple[str, int, bool, bool]) -> dict[str, Any]:
    import tarfile

    dir_str, preset, verify, remove_orig = args
    src = Path(dir_str)
    dst = src.with_name(src.name + TAR_XZ_SUFFIX)
    t0 = time.monotonic()
    start = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    orig_size = 0
    try:
        if not src.is_dir():
            msg = f"Not a directory: {src}"
            raise FileNotFoundError(msg)
        if dst.exists():
            msg = f"archive exists: {dst.name}"
            raise FileExistsError(msg)
        orig_size = dir_size(src)
        with (
            lzma.open(dst, "wb", preset=preset, check=lzma.CHECK_CRC64) as xz_f,
            tarfile.open(fileobj=xz_f, mode="w", dereference=False) as tar,
        ):
            tar.add(src, arcname=src.name, recursive=True)
        if verify:
            with tarfile.open(dst, "r:xz") as tar:
                for member in tar:
                    if member.isfile():
                        fh = tar.extractfile(member)
                        if fh is not None:
                            while fh.read(1024 * 1024):
                                pass
        comp_size = dst.stat().st_size
        if comp_size <= 0:
            msg = "Created archive is empty"
            raise OSError(msg)
        if remove_orig:
            shutil.rmtree(src)
        return {
            "subdir": src.name,
            "success": True,
            "message": f"OK   {src.name}",
            "start": start,
            "end": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "elapsed": time.monotonic() - t0,
            "original_size": orig_size,
            "compressed_size": comp_size,
        }
    except Exception as exc:
        with contextlib.suppress(OSError):
            if dst.exists():
                dst.unlink()
        return {
            "subdir": src.name,
            "success": False,
            "message": f"FAIL {src.name}: {exc}",
            "start": start,
            "end": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "elapsed": time.monotonic() - t0,
            "original_size": orig_size,
            "compressed_size": 0,
        }


def _read_file_bytes(args: tuple[str]) -> tuple[str, bytes]:
    (path_str,) = args
    return (path_str, Path(path_str).read_bytes())


def _pylzma_compress_blob(data: bytes) -> bytes:
    if not _HAS_PYLZMA or pylzma is None:
        msg = "pylzma is not installed (`pip install pylzma`)."
        raise RuntimeError(msg)
    return pylzma.compress(data, filters=_PYLZMA_FILTERS)


def _pylzma_decompress_blob(data: bytes) -> bytes:
    if not _HAS_PYLZMA or pylzma is None:
        msg = "pylzma is not installed."
        raise RuntimeError(msg)
    return pylzma.decompress(data)


def _worker_pylzma_7z(args: tuple[str, bool, str | None, bool]) -> FileResult:
    import tarfile

    path_str, keep, out_dir_str, _tar_subdirs = args
    src = Path(path_str)
    out_dir = Path(out_dir_str) if out_dir_str else None
    t0 = time.monotonic()
    try:
        if src.is_dir():
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tar:
                tar.add(src, arcname=src.name)
            cdata = _pylzma_compress_blob(buf.getvalue())
            dst = (
                (out_dir / f"{src.name}{TAR_SUFFIX}{SEVENZ_SUFFIX}")
                if out_dir
                else src.with_name(f"{src.name}{TAR_SUFFIX}{SEVENZ_SUFFIX}")
            )
            atomic_write(dst, cdata)
            if not keep:
                shutil.rmtree(src)
            return FileResult(
                src,
                True,
                f"→ {dst}",
                original_size=dir_size(src) if src.exists() else 0,
                processed_size=len(cdata),
                duration=time.monotonic() - t0,
                was_tarred=True,
            )
        else:
            data = src.read_bytes()
            cdata = _pylzma_compress_blob(data)
            dst = (out_dir / f"{src.name}{SEVENZ_SUFFIX}") if out_dir else src.with_name(f"{src.name}{SEVENZ_SUFFIX}")
            atomic_write(dst, cdata)
            if not keep:
                src.unlink()
            return FileResult(
                src,
                True,
                f"→ {dst}",
                original_size=len(data),
                processed_size=len(cdata),
                duration=time.monotonic() - t0,
            )
    except Exception as exc:
        return FileResult(src, False, f"Error: {exc}", duration=time.monotonic() - t0)


def _worker_pylzma_un7z(args: tuple[str, bool, str | None, bool]) -> FileResult:
    import tarfile

    path_str, keep, out_dir_str, _ = args
    src = Path(path_str)
    out_dir = Path(out_dir_str) if out_dir_str else None
    t0 = time.monotonic()
    try:
        if not src.is_file():
            return FileResult(src, False, "not a file")
        data = src.read_bytes()
        raw = _pylzma_decompress_blob(data)
        if src.name.endswith(f"{TAR_SUFFIX}{SEVENZ_SUFFIX}"):
            stem = src.name[: -len(f"{TAR_SUFFIX}{SEVENZ_SUFFIX}")]
            target_dir = (out_dir / stem) if out_dir else src.with_name(stem)
            target_dir.mkdir(parents=True, exist_ok=True)
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r") as tar:
                tar.extractall(path=target_dir, filter="data")
            if not keep:
                src.unlink()
            return FileResult(
                src,
                True,
                f"→ {target_dir}/",
                original_size=len(data),
                processed_size=dir_size(target_dir),
                duration=time.monotonic() - t0,
                was_tarred=True,
            )
        if src.name.endswith(SEVENZ_SUFFIX):
            stem = src.name[: -len(SEVENZ_SUFFIX)]
            dst = (out_dir / stem) if out_dir else src.with_name(stem)
            atomic_write(dst, raw)
            if not keep:
                src.unlink()
            return FileResult(
                src, True, f"→ {dst}", original_size=len(data), processed_size=len(raw), duration=time.monotonic() - t0
            )
        return FileResult(src, False, "not a .7z / .tar.7z file")
    except Exception as exc:
        return FileResult(src, False, f"Error: {exc}", duration=time.monotonic() - t0)


def _pylzma_compress_chunk(chunk: bytes) -> bytes:
    return _pylzma_compress_blob(chunk)


def _chunked_compress_file(src: Path, dst: Path, chunk_size: int, workers: int) -> bool:
    from multiprocessing import Pool

    data = src.read_bytes()
    total = len(data)
    n_chunks = (total + chunk_size - 1) // chunk_size
    chunks = [data[i * chunk_size : (i + 1) * chunk_size] for i in range(n_chunks)]
    with Pool(processes=workers) as pool:
        compressed = pool.map(_pylzma_compress_chunk, chunks)
    with dst.open("wb") as fh:
        fh.write(n_chunks.to_bytes(4, "big"))
        for blob in compressed:
            fh.write(len(blob).to_bytes(8, "big"))
            fh.write(blob)
    return True


def _chunked_decompress_file(src: Path, dst: Path) -> bool:
    with src.open("rb") as fin, dst.open("wb") as fout:
        header = fin.read(4)
        if len(header) != 4:
            msg = "invalid chunked header"
            raise ValueError(msg)
        n_chunks = int.from_bytes(header, "big")
        for _ in range(n_chunks):
            size_raw = fin.read(8)
            if len(size_raw) != 8:
                msg = "truncated chunk size"
                raise ValueError(msg)
            size = int.from_bytes(size_raw, "big")
            blob = fin.read(size)
            if len(blob) != size:
                msg = "truncated chunk"
                raise ValueError(msg)
            fout.write(_pylzma_decompress_blob(blob))
    return True


def _worker_lzma_chunk_compress(args: tuple[str, int, int, bool]) -> FileResult:
    path_str, chunk_size, workers, remove_orig = args
    src = Path(path_str)
    dst = src.with_suffix(src.suffix + LZMA_SUFFIX)
    t0 = time.monotonic()
    if dst.exists():
        return FileResult(src, False, f"{dst.name} exists — skipped")
    try:
        size = src.stat().st_size
        if size < PYLZMA_MEM_THRESHOLD:
            cdata = _pylzma_compress_blob(src.read_bytes())
            atomic_write(dst, cdata)
        else:
            _chunked_compress_file(src, dst, chunk_size, workers)
        csize = dst.stat().st_size
        if csize == 0:
            dst.unlink()
            return FileResult(src, False, "empty output")
        if csize >= size:
            dst.unlink()
            return FileResult(src, False, "no space saved — discarded")
        if remove_orig:
            src.unlink()
        return FileResult(
            src, True, f"→ {dst.name}", original_size=size, processed_size=csize, duration=time.monotonic() - t0
        )
    except Exception as exc:
        with contextlib.suppress(OSError):
            if dst.exists():
                dst.unlink()
        return FileResult(src, False, f"Error: {exc}", duration=time.monotonic() - t0)


def _worker_lzma_chunk_decompress(args: tuple[str, bool]) -> FileResult:
    path_str, remove_orig = args
    src = Path(path_str)
    if not src.name.endswith(LZMA_SUFFIX):
        return FileResult(src, False, "not a .lzma file")
    dst = src.with_suffix("")
    t0 = time.monotonic()
    try:
        data_head = src.read_bytes()[:12]
        is_chunked = False
        if len(data_head) == 12:
            n = int.from_bytes(data_head[:4], "big")
            first = int.from_bytes(data_head[4:12], "big")
            if 0 < n < 10_000_000 and 0 < first <= src.stat().st_size:
                is_chunked = True
        if is_chunked:
            _chunked_decompress_file(src, dst)
        else:
            atomic_write(dst, _pylzma_decompress_blob(src.read_bytes()))
        if remove_orig:
            src.unlink()
        return FileResult(
            src,
            True,
            f"→ {dst.name}",
            original_size=src.stat().st_size if src.exists() else 0,
            processed_size=dst.stat().st_size,
            duration=time.monotonic() - t0,
        )
    except Exception as exc:
        with contextlib.suppress(OSError):
            if dst.exists():
                dst.unlink()
        return FileResult(src, False, f"Error: {exc}", duration=time.monotonic() - t0)


def _print_file_result(root: Path, r: FileResult, index: int = 0, total: int = 0) -> None:
    prefix = ""
    if total:
        pct = index / total * 100
        prefix = f"[{pct:5.1f}%] {index}/{total} "
    mark = "✓" if r.success else "✗"
    try:
        rel = r.path.relative_to(root)
    except ValueError:
        rel = r.path
    extra = ""
    if r.success and r.original_size and r.processed_size:
        ratio = r.processed_size / r.original_size * 100
        extra = f"  ({format_size(r.original_size)} → {format_size(r.processed_size)}, {ratio:.1f}%)"
    print(f"{prefix}{mark} {rel}: {r.message}{extra}")


def _print_summary(results: Sequence[FileResult]) -> None:
    ok = [r for r in results if r.success]
    fail = [r for r in results if not r.success]
    print("─" * 40)
    print(f"Total successful: {len(ok)}")
    print(f"Total failed:     {len(fail)}")
    if ok:
        orig = sum(r.original_size for r in ok)
        proc = sum(r.processed_size for r in ok)
        if orig:
            print(f"Total original size:   {format_size(orig)}")
            print(f"Total processed size:  {format_size(proc)}")
            if proc <= orig:
                print(f"Space saved:           {format_size(orig - proc)} ({(orig - proc) / orig * 100:.1f}%)")
            else:
                print(f"Size increase:         {format_size(proc - orig)} ({(proc - orig) / orig * 100:.1f}%)")


def _tar_top_level_dirs(root: Path, preset: int, workers: int) -> list[dict[str, Any]]:
    from multiprocessing import Pool

    subdirs = [
        p
        for p in root.iterdir()
        if p.is_dir() and not p.is_symlink() and not p.name.startswith(".") and p.name not in SKIP_DIRS
    ]
    if not subdirs:
        return []
    print(f"Taring {len(subdirs)} top-level subdirectories...")
    args = [(str(d), preset, True, True) for d in subdirs]
    with Pool(processes=min(workers, len(subdirs))) as pool:
        results = pool.map(_worker_tar_dir, args)
    for r in results:
        mark = "✅" if r["success"] else "❌"
        print(f"  {mark} {r['message']} ({format_size(r['original_size'])} → {format_size(r['compressed_size'])})")
    return results


def _compress_single_file(path: Path, args: argparse.Namespace) -> int:
    """Compress one explicitly given file with the same filters as discover_files."""
    suffix = path.suffix.lower()
    if not args.no_skip_compressed and (suffix == XZ_SUFFIX or suffix in DEFAULT_SKIP_EXTS):
        print(f"Skipping already-compressed file: {path}")
        return 0
    if args.extensions:
        ext_filter = {(e if e.startswith(".") else "." + e).lower() for e in args.extensions}
        if suffix not in ext_filter:
            print(f"Skipping {path} (extension filter)")
            return 0
    if args.dry_run:
        print(f"[dry-run] would compress {path}")
        return 0
    r = _worker_compress_xz((str(path), args.preset, args.threads, args.backend, not args.keep_orig, False))
    _print_file_result(path.parent, r, 1, 1)
    return 0 if r.success else 1


def _compress_one(root: Path, args: argparse.Namespace) -> int:
    """Run the compress flow for one input path (file or directory)."""
    from multiprocessing import Pool

    if root.is_file():
        return _compress_single_file(root, args)
    if not root.is_dir():
        logger.error(f"{root} is not a directory")
        return 1
    if args.dry_run:
        print("[dry-run] no files will be modified")
    if args.tar_subdirs or args.auto_tar_dirs:
        _tar_top_level_dirs(root, args.preset, MAX_WORKERS)
    if args.no_skip_compressed:
        skip_exts: set[str] = {XZ_SUFFIX}
    else:
        skip_exts = DEFAULT_SKIP_EXTS
    files = discover_files(
        root,
        mode="compress",
        extensions=args.extensions,
        skip_extensions=skip_exts,
        exclude_patterns=args.exclude,
        recursive=not args.auto_tar_dirs,
    )
    if not files:
        print("No files found to compress")
        return 0
    print(f"Compressing {len(files)} file(s) with {'sequential mode' if args.sequential else f'{MAX_WORKERS} workers'}")
    print(f"Preset: {args.preset}, threads/job: {args.threads}, backend: {args.backend}")
    if args.dry_run:
        for f in files:
            print(f"  [dry-run] would compress {f.relative_to(root)}")
        return 0
    worker_args = [(str(f), args.preset, args.threads, args.backend, not args.keep_orig, False) for f in files]
    results: list[FileResult] = []
    if args.sequential or len(files) == 1:
        for i, wa in enumerate(worker_args, 1):
            r = _worker_compress_xz(wa)
            results.append(r)
            if args.verbose:
                _print_file_result(root, r, i, len(files))
    else:
        with Pool(processes=MAX_WORKERS) as pool:
            futures = [pool.apply_async(_worker_compress_xz, (wa,)) for wa in worker_args]
            for i, fut in enumerate(futures, 1):
                r = fut.get()
                results.append(r)
                if args.verbose:
                    _print_file_result(root, r, i, len(files))
    if not args.no_size_stats:
        _print_summary(results)
    return 0


def cmd_compress(args: argparse.Namespace) -> int:
    """Run the compress subcommand (one pass per input path)."""
    status = 0
    for raw in args.paths:
        status = _compress_one(Path(raw).resolve(), args) or status
    return status


def _decompress_one(root: Path, args: argparse.Namespace) -> int:
    """Run the decompress flow for one input path (file or directory)."""
    from multiprocessing import Pool

    if root.is_file():
        if root.suffix.lower() != XZ_SUFFIX:
            print(f"Skipping non-.xz file: {root}")
            return 0
        r = _worker_decompress_xz((str(root), not args.keep_orig, args.handle_tar_xz))
        _print_file_result(root.parent, r, 1, 1)
        return 0 if r.success else 1
    if not root.is_dir():
        logger.error(f"{root} is not a directory")
        return 1
    files = discover_files(root, mode="decompress", exclude_patterns=args.exclude)
    if not files:
        print("No .xz files found to decompress")
        return 0
    print(f"Decompressing {len(files)} file(s)...")
    worker_args = [(str(f), not args.keep_orig, args.handle_tar_xz) for f in files]
    results: list[FileResult] = []
    if args.sequential or len(files) == 1:
        for i, wa in enumerate(worker_args, 1):
            r = _worker_decompress_xz(wa)
            results.append(r)
            _print_file_result(root, r, i, len(files))
    else:
        with Pool(processes=MAX_WORKERS) as pool:
            futures = [pool.apply_async(_worker_decompress_xz, (wa,)) for wa in worker_args]
            for i, fut in enumerate(futures, 1):
                r = fut.get()
                results.append(r)
                _print_file_result(root, r, i, len(files))
    _print_summary(results)
    return 0


def cmd_decompress(args: argparse.Namespace) -> int:
    """Run the decompress subcommand (one pass per input path)."""
    status = 0
    for raw in args.paths:
        status = _decompress_one(Path(raw).resolve(), args) or status
    return status


def _tar_dirs_one(root: Path, args: argparse.Namespace) -> int:
    """Run the tar-dirs flow for one input directory."""
    from multiprocessing import Pool

    if not root.is_dir():
        logger.error(f"Not a directory: {root}")
        return 1
    subdirs = sorted(
        (p for p in root.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")),
        key=lambda p: p.name.lower(),
    )
    if not subdirs:
        print(f"No non-hidden top-level subdirectories found in: {root}")
        return 0
    workers = min(MAX_WORKERS, len(subdirs))
    print(f"Directory:      {root}")
    print(f"Subdirectories: {len(subdirs)}")
    print(f"Workers:        {workers}")
    print(f"xz preset:      {args.preset}")
    print()
    worker_args = [(str(d), args.preset, not args.no_verify, not args.keep_orig) for d in subdirs]
    ok = fail = 0
    with Pool(processes=workers) as pool:
        for r in pool.imap_unordered(_worker_tar_dir, worker_args):
            mark = "✅" if r["success"] else "❌"
            if r["success"]:
                ratio = r["compressed_size"] / r["original_size"] * 100 if r["original_size"] else 0.0
                print(
                    f"{mark} {r['message']:<45} took={r['elapsed']:.1f}s "
                    f"{format_size(r['original_size'])} → "
                    f"{format_size(r['compressed_size'])} ({ratio:.1f}%)"
                )
                ok += 1
            else:
                print(f"{mark} {r['message']}  took={r['elapsed']:.1f}s")
                fail += 1
    print()
    print("Finished")
    print(f"Successful: {ok}")
    print(f"Failed:     {fail}")
    return 0 if fail == 0 else 1


def cmd_archive_cwd(args: argparse.Namespace) -> int:
    """Run the archive cwd subcommand."""
    from multiprocessing import Pool
    import tarfile

    cwd = Path.cwd().resolve()
    parent = cwd.parent
    archive = parent / f"{cwd.name}{TAR_XZ_SUFFIX}"
    print(f"Current directory: {cwd}")
    print(f"Target archive:    {archive}")
    if archive.exists():
        logger.error(f"Archive already exists: {archive}")
        return 1
    files: list[Path] = []
    for p in _scandir_glob(cwd, "*", recursive=True):
        if p.is_file() and not p.is_symlink():
            files.append(p)
        elif p.is_symlink() and not p.exists():
            logger.warning(f"Skipping broken symlink: {p}")
    if not files:
        logger.error(f"No files found in {cwd}")
        return 1
    print(f"Reading {len(files)} file(s) with {MAX_WORKERS} worker(s)...")
    with Pool(processes=MAX_WORKERS) as pool:
        payload = pool.map(_read_file_bytes, [(str(f),) for f in files])
    print(f"Writing archive: {archive}")
    try:
        with tarfile.open(name=str(archive), mode="w:xz", preset=6, format=tarfile.PAX_FORMAT) as tar:
            for path_str, data in payload:
                src = Path(path_str)
                try:
                    rel = src.relative_to(cwd)
                except ValueError:
                    rel = Path(src.name)
                arcname = Path(cwd.name) / rel
                info = tarfile.TarInfo(name=str(arcname))
                info.size = len(data)
                info.mtime = src.stat().st_mtime
                tar.addfile(info, io.BytesIO(data))
    except Exception as exc:
        logger.exception(f"Writing archive failed: {exc}")
        with contextlib.suppress(OSError):
            archive.unlink()
        return 1
    try:
        with tarfile.open(archive, "r:xz") as tar:
            names = tar.getnames()
    except Exception as exc:
        logger.error(f"Verification failed: {exc}")
        with contextlib.suppress(OSError):
            archive.unlink()
        return 1
    prefix = f"{cwd.name}/"
    bad = [n for n in names if not n.startswith(prefix)]
    if bad:
        logger.error(f"Archive contains members outside '{prefix}': {bad[:5]}")
        archive.unlink()
        return 1
    if len(names) != len(files):
        logger.error(f"Member count mismatch: expected {len(files)}, got {len(names)}")
        archive.unlink()
        return 1
    os.chdir(parent)
    print(f"Removing original directory: {cwd}")
    shutil.rmtree(cwd)
    logger.success(f"Done. Archive: {archive}")
    return 0


def _collect_7z_targets(paths: Sequence[str], mode: str, cwd: Path, output_dir: Path | None) -> list[Path]:
    targets: list[Path] = []

    def add_compress_tree(base: Path) -> None:
        "Add compress tree."
        for p in _scandir_glob(base, "*", recursive=True):
            if p.is_file() and not p.name.endswith(SEVENZ_SUFFIX):
                targets.append(p.resolve())

    def add_decompress_tree(base: Path) -> None:
        "Add decompress tree."
        for p in _scandir_glob(base, f"*{SEVENZ_SUFFIX}", recursive=True):
            if p.is_file():
                targets.append(p.resolve())

    if not paths:
        if mode == "compress":
            add_compress_tree(cwd)
        else:
            add_decompress_tree(cwd)
    else:
        for raw in paths:
            p = Path(raw)
            if not p.exists():
                logger.warning(f"{p} does not exist, skipping")
                continue
            rp = p.resolve()
            if rp == cwd and p.is_dir():
                if mode == "compress":
                    add_compress_tree(cwd)
                else:
                    add_decompress_tree(cwd)
            elif mode == "decompress" and p.is_dir():
                add_decompress_tree(rp)
            else:
                targets.append(rp)
    if output_dir is not None:
        out_res = output_dir.resolve()
        targets = [t for t in targets if out_res not in t.parents and t != out_res]
    seen: set[Path] = set()
    ordered: list[Path] = []
    for t in targets:
        if t not in seen:
            seen.add(t)
            ordered.append(t)
    return ordered


def cmd_7z(args: argparse.Namespace) -> int:
    """Run the 7z subcommand."""
    from multiprocessing import Pool

    if not _HAS_PYLZMA:
        logger.error("pylzma is required for the `7z` subcommand. Install it with `pip install pylzma`.")
        return 1
    mode = "decompress" if args.decompress else "compress"
    out_dir: Path | None = None
    if args.output_dir:
        out_dir = Path(args.output_dir).expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
    targets = _collect_7z_targets(args.paths, mode, Path.cwd(), out_dir)
    if not targets:
        print(f"No items found to {mode}")
        return 0
    print(f"{mode.capitalize()}ing {len(targets)} item(s) with {MAX_WORKERS} workers...")
    if out_dir:
        print(f"Output directory: {out_dir}")
    worker = _worker_pylzma_un7z if mode == "decompress" else _worker_pylzma_7z
    worker_args = [(str(t), args.keep, str(out_dir) if out_dir else None, args.tar_subdirs) for t in targets]
    with Pool(processes=MAX_WORKERS) as pool:
        for r in pool.imap_unordered(worker, worker_args):
            mark = "✓" if r.success else "✗"
            print(f"  {mark} {r.path}: {r.message}")
    return 0


def cmd_tar_dirs(args: argparse.Namespace) -> int:
    """Run the tar dirs subcommand (one pass per input path)."""
    status = 0
    for raw in args.paths:
        status = _tar_dirs_one(Path(raw).expanduser().resolve(), args) or status
    return status


def _collect_lzma_chunk_files(paths: list[str], decompress: bool) -> list[Path]:
    """Collect files for the lzma-chunk subcommand (directories are walked recursively)."""
    out: list[Path] = []
    seen: set[str] = set()
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            candidates: list[Path] = sorted(_scandir_glob(path, "*", recursive=True))
        elif path.is_file():
            candidates = [path]
        else:
            print(f"warning: path not found: {path}")
            continue
        for candidate in candidates:
            if candidate.is_symlink() or not candidate.is_file():
                continue
            if decompress:
                if candidate.suffix != LZMA_SUFFIX:
                    continue
            elif (
                any(candidate.name.endswith(s) for s in (LZMA_SUFFIX, XZ_SUFFIX, SEVENZ_SUFFIX, ".gz", ".bz2", ".zip"))
                or candidate.stat().st_size < 1024
            ):
                continue
            resolved = str(candidate.resolve())
            if resolved not in seen:
                seen.add(resolved)
                out.append(candidate)
    return out


def cmd_lzma_chunk(args: argparse.Namespace) -> int:
    """Run the lzma chunk subcommand."""
    from multiprocessing import Pool

    if not _HAS_PYLZMA:
        logger.error("pylzma is required for the `lzma-chunk` subcommand.")
        return 1
    roots = list(args.paths) if getattr(args, "paths", None) else ["."]
    worker_args: list[Any]
    worker: Callable[[Any], FileResult]
    if args.decompress:
        files = _collect_lzma_chunk_files(roots, decompress=True)
        if not files:
            print("No .lzma files to decompress")
            return 0
        print(f"Decompressing {len(files)} archive(s)...")
        worker_args = [(str(f), not args.keep_orig) for f in files]
        worker = _worker_lzma_chunk_decompress
    else:
        files = _collect_lzma_chunk_files(roots, decompress=False)
        if not files:
            print("No files to compress")
            return 0
        print(f"Compressing {len(files)} file(s) with chunk size {format_size(args.chunk_size)}...")
        worker_args = [(str(f), args.chunk_size, MAX_WORKERS, not args.keep_orig) for f in files]
        worker = _worker_lzma_chunk_compress
    ok = 0
    total_orig = total_new = 0
    worker_fn: Any = worker
    with Pool(processes=MAX_WORKERS) as pool:
        for r in pool.imap_unordered(worker_fn, worker_args):
            mark = "✓" if r.success else "✗"
            extra = ""
            if r.success and r.original_size and r.processed_size:
                pct = (1 - r.processed_size / r.original_size) * 100
                extra = f" ({format_size(r.original_size)} → {format_size(r.processed_size)}, {pct:.1f}% saved)"
            print(f"  {mark} {r.path.name}: {r.message}{extra}")
            if r.success:
                ok += 1
                total_orig += r.original_size
                total_new += r.processed_size
    print("─" * 40)
    print(f"Succeeded: {ok} / {len(files)}")
    if ok and total_orig:
        saved = total_orig - total_new
        pct = saved / total_orig * 100
        print(f"Total original:   {format_size(total_orig)}")
        print(f"Total processed:  {format_size(total_new)}")
        print(f"Space saved:      {format_size(abs(saved))} ({pct:.1f}%)")
    return 0


def _add_common_xz_opts(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "paths",
        nargs="*",
        default=["."],
        help="File(s) and/or director(y/ies) to process (default: current directory, recursive)",
    )
    p.add_argument("--sequential", action="store_true", help="Disable multiprocessing (run in-process)")
    p.add_argument("--keep-orig", action="store_true", help="Keep original files after processing")
    p.add_argument(
        "--exclude", nargs="+", default=[], metavar="PAT", help="Skip paths containing any of these substrings"
    )


def build_parser() -> argparse.ArgumentParser:
    """Build parser."""
    parser = argparse.ArgumentParser(description="Unified compression / decompression CLI.")
    subparsers = parser.add_subparsers(dest="command")
    sub_0 = subparsers.add_parser("compress", help="Recursively compress files to .xz")
    sub_0.add_argument(
        "--preset",
        type=int,
        choices=range(10),
        default=DEFAULT_PRESET,
        help=f"xz preset 0-9 (default: {DEFAULT_PRESET})",
    )
    sub_0.add_argument(
        "--threads", type=int, default=DEFAULT_THREADS, help=f"Threads per compression job (default: {DEFAULT_THREADS})"
    )
    sub_0.add_argument(
        "--backend",
        choices=["auto", "lzma_mt", "lzmamt", "lzma"],
        default="auto",
        help="Compression backend (default: auto)",
    )
    sub_0.add_argument(
        "-e", "--extensions", action="append", default=None, help="Only compress files with these extensions"
    )
    sub_0.add_argument(
        "--no-skip-compressed", action="store_true", default=False, help="Do not skip already-compressed extensions"
    )
    sub_0.add_argument(
        "--tar-subdirs", action="store_true", default=False, help="Tar top-level subdirs first, then compress"
    )
    sub_0.add_argument(
        "--auto-tar-dirs",
        action="store_true",
        default=False,
        help="(xzer.py) Same as --tar-subdirs but only top-level files are subsequently compressed",
    )
    sub_0.add_argument("--dry-run", action="store_true", default=False, help="Show what would be done; modify nothing")
    sub_0.add_argument("--verbose", action="store_true", default=False, help="Print per-file results")
    sub_0.add_argument("--no-size-stats", action="store_true", default=False, help="Skip the size summary at the end")
    sub_0.add_argument(
        "--chunk-size",
        type=int,
        default=DEFAULT_CHUNK_SIZE,
        help=f"Chunk size for large files (default: {DEFAULT_CHUNK_SIZE})",
    )
    _add_common_xz_opts(sub_0)
    sub_0.set_defaults(func=cmd_compress)
    sub_1 = subparsers.add_parser("decompress", help="Recursively decompress .xz files")
    sub_1.add_argument(
        "--handle-tar-xz", action="store_true", default=False, help="Extract `*.tar.xz` files into directories"
    )
    _add_common_xz_opts(sub_1)
    sub_1.set_defaults(func=cmd_decompress)
    sub_2 = subparsers.add_parser("tar-dirs", help="Pack each top-level subdirectory into .tar.xz")
    sub_2.add_argument(
        "paths",
        nargs="*",
        default=["."],
        help="Director(y/ies) containing the subdirectories (default: current directory)",
    )
    sub_2.add_argument(
        "--preset",
        type=int,
        choices=range(10),
        default=DEFAULT_PRESET,
        help=f"xz preset 0-9 (default: {DEFAULT_PRESET})",
    )
    sub_2.add_argument("--keep-orig", action="store_true", default=False, help="Keep the source subdirectory")
    sub_2.add_argument(
        "--no-verify", action="store_true", default=False, help="Skip archive verification (faster, riskier)"
    )
    sub_2.set_defaults(func=cmd_tar_dirs)
    sub_3 = subparsers.add_parser("archive-cwd", help="Archive cwd to ../<cwd>.tar.xz and delete it")
    sub_3.set_defaults(func=cmd_archive_cwd)
    sub_4 = subparsers.add_parser("7z", help="pylzma-based .7z / .tar.7z codec")
    sub_4.add_argument("paths", nargs="*", help="Files / directories (default: cwd recursively)")
    sub_4.add_argument("-d", "--decompress", action="store_true", default=False, help="Decompress mode")
    sub_4.add_argument("-k", "--keep", action="store_true", default=False, help="Keep originals after processing")
    sub_4.add_argument(
        "--output-dir", default=None, help="Write outputs into this directory (compress_pylzma.py behaviour)"
    )
    sub_4.add_argument(
        "--tar-subdirs", action="store_true", default=False, help="(Accepted for parity; directories are always tarred)"
    )
    sub_4.set_defaults(func=cmd_7z)
    sub_5 = subparsers.add_parser("lzma-chunk", help="pylzma chunked .lzma codec (max compression)")
    sub_5.add_argument(
        "paths", nargs="*", default=["."], help="File(s) and/or director(y/ies) (default: current directory, recursive)"
    )
    sub_5.add_argument(
        "-c", "--compress", action=argparse.BooleanOptionalAction, default=True, help="Compress (default)"
    )
    sub_5.add_argument("-d", "--decompress", action="store_true", default=False, help="Decompress .lzma files")
    sub_5.add_argument(
        "--chunk-size",
        type=int,
        default=DEFAULT_PYLZMA_CHUNK,
        help=f"Chunk size in bytes (default: {DEFAULT_PYLZMA_CHUNK})",
    )
    sub_5.add_argument("--keep-orig", action="store_true", default=False, help="Keep original files after processing")
    sub_5.set_defaults(func=cmd_lzma_chunk)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    "Run the command-line interface."
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        logger.warning("Interrupted by user")
        return 130
    except Exception as exc:
        logger.error(f"Unexpected error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
