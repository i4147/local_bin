#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: xztool.py - recursive xz/lzma/7z compression toolkit CLI.

PURPOSE & SCOPE
- Implement xztool.py, a single-file Python 3.11+ CLI consolidating recursive
  LZMA/XZ/7Z compression workflows into four subcommands: compress (files, optional
  tar-subdirs-first mode), decompress (.xz/.tar.xz/.lzma/.7z/.tar.7z), archive (one
  verified .tar.xz per top-level subdirectory) and pack (whole directory into
  ../<name>.tar.xz with verification, then source removal).
- __version__ = "1.0.0". Stdlib first; optional third-party packages used only when
  importable: lzma_mt (multi-threaded XZ), pylzma (the 7z backend), rich (pretty
  reports on TTYs). Hard external deps: loguru (module-level LOG = logger) and the
  shared helper module dh (atomic_write(path, data: bytes) - atomic byte writes).

FUNCTIONAL REQUIREMENTS - SUBCOMMANDS
- Parser (build_parser()): argparse description "Recursive LZMA/XZ/7Z compression
  toolkit merged from 13 sibling scripts."; --version prints "%(prog)s 1.0.0";
  subparsers with dest="command" and per-subcommand handler defaults.
- compress: roots nargs="*" default ["."] ("file(s) and/or director(y/ies) to
  process (default: current directory, recursive)"); -f/--backend choices sorted
  BACKEND_SUFFIX keys, default "xz"; -p/--preset type=int choices 0-9 default 9;
  -t/--tar-subdirs (tar top-level subdirectories first, then compress them);
  --threads type=int default 4 (lzma_mt threads per file); -w/--workers type=int
  default 0 (auto); -k/--keep-original; --overwrite; --extreme (LZMA
  PRESET_EXTREME); --only-if-smaller; --min-size type=int default 0; -e/--ext
  action="append" default [] (only these extensions); --exclude action="append"
  default [] (substring exclusion); --include-media; --no-skip-compressed (own
  outputs still skipped); --out type=Path (archives into DIR, relative tree
  preserved); --report choices ["plain","rich","auto"] default "auto"; --dry-run;
  -v/--verbose.
- decompress: roots; -k/--keep-original; --no-extract-tar (.tar.xz -> .tar instead
  of extracting); --overwrite; -w/--workers; --exclude; --out; --report;
  --dry-run; -v/--verbose.
- archive: roots ("director(y/ies) containing subdirs (default: current
  directory)"); -p/--preset choices 0-9 default 9; -w/--workers;
  -k/--keep-original; --no-verify; -v/--verbose.
- pack: roots; -p/--preset default 6 ("xz preset (default: 6, as in the original
  ptrr.py)"); -v/--verbose.
- Each handler loops over roots (Path(raw).expanduser().resolve()), accumulating a
  non-zero status; main(argv: Sequence[str] | None = None) -> int parses,
  configures logging, calls args.handler(args), and maps KeyboardInterrupt to
  "\nInterrupted by user" on stderr + exit 130. Guard: if __name__ == "__main__":
  raise SystemExit(main()).
- compress flow per root: nonexistent path -> LOG.error("not a directory: %s") and
  1; skip set = OWN_OUTPUT_EXTS with --no-skip-compressed, else ARCHIVE_EXTS plus
  MEDIA_EXTS unless --include-media; --out directory created; "[dry-run mode - no
  files will be modified]" printed first under --dry-run; -t on a directory runs
  run_tar_subdirs_then_compress, on a file logs LOG.warning("--tar-subdirs ignored
  for a file input: %s"); otherwise run_file_compression; always
  report_file_results(mode="compress"); exit 1 iff any result has status "error".
- decompress flow: same shape with run_file_decompression and mode="decompress".
- archive flow: non-directory -> LOG.error + status 1; archive_subdirectories;
  status 1 unless every SubdirResult succeeded.
- pack flow: pack_directory per root inside try/except; failure -> LOG.error(
  "pack failed: %s", exc) and status 1; success prints f"{OK-glyph} packed
  {root.name}/ -> {archive} ({human_size(archive.stat().st_size)})" where the
  leading glyph is U+2705.

PUBLIC INTERFACE - CONSTANTS
- ARCHIVE_EXTS frozenset (33): .7z .Z .br .bz .bz2 .bz3 .deb .deflate .egg .gz .ipa
  .jar .lz .lz4 .lzma .lzo .rar .rpm .snappy .sz .tar .tbz .tbz2 .tgz .tlz .txz
  .whl .xza .xz .zip .zlib .zst .apk
- MEDIA_EXTS frozenset (55): .3gp .aac .alac .avi .bmp .class .dll .dmg .doc .docx
  .dylib .flac .flv .gif .heic .heif .ico .img .iso .jpeg .jpg .m4a .m4v .mkv .mov
  .mp3 .mp4 .mpeg .mpg .o .obj .odp .ods .odt .ogg .opus .pdf .png .ppt .pptx .pyc
  .pyo .so .svg .tiff .wav .wavpack .wasm .webm .webp .wma .wmv .xls .xlsx .avif
- OWN_OUTPUT_EXTS = {".xz", ".lzma", ".7z"}; DEFAULT_SKIP_EXTS = ARCHIVE_EXTS |
  MEDIA_EXTS; EXCLUDED_DIRS = {".git", ".hg", ".svn", ".venv", "__pycache__",
  ".env", "node_modules", "venv"}; DECOMPRESS_SUFFIXES = {".xz", ".lzma", ".7z"};
  BACKEND_SUFFIX = {"xz": ".xz", "lzma": ".lzma", "7z": ".7z"}; MIN_SIZE_DEFAULT =
  0; LZMA_CHUNK_THRESHOLD = 512 * 1024; LZMA_CHUNK_SIZE = 1024 * 1024; COPY_CHUNK =
  1024 * 1024; _LZMA_MAX_CHUNKS = 10_000_000; SEVEN_Z_FILTERS = {"algorithm": 2,
  "fastBytes": 273, "dictionary": 64 * 1024 * 1024}.
- _LZMA_MT / _PYLZMA: modules loaded at import via _try_import(name) (importlib,
  None on any exception); class BackendUnavailableError(RuntimeError).

PUBLIC INTERFACE - TYPES AND FUNCTIONS
- @dataclass(frozen=True) class Options: root: Path; backend: str = "xz"; preset:
  int = 9; threads: int = 4; workers: int = 0 (0 -> auto); keep_original: bool =
  False; dry_run: bool = False; verbose: bool = False; overwrite: bool = False;
  extreme: bool = False; only_if_smaller: bool = False; min_size: int =
  MIN_SIZE_DEFAULT; only_exts: frozenset[str] = frozenset(); skip_exts:
  frozenset[str] = DEFAULT_SKIP_EXTS; exclude: tuple[str, ...] = (); extract_tar:
  bool = True; verify: bool = True; out_dir: Path | None = None; report: str =
  "auto"; top_level_only: bool = False; plus def effective_workers(self,
  item_count: int) -> int = max(1, min(workers or default_workers(), max(1,
  item_count))).
- @dataclass(frozen=True) class FileResult: source: Path; target: Path | None;
  status: str; message: str = ""; original_size: int = 0; result_size: int = 0;
  elapsed: float = 0.0; deleted: bool = False; tarred: bool = False; @property ok
  = status == "ok". Statuses: "ok" | "skipped" | "dryrun" | "error".
- @dataclass(frozen=True) class SubdirResult: subdir: str; success: bool; message:
  str; start: str; end: str; elapsed: float; original_size: int; compressed_size:
  int; ratio: float.
- def default_workers() -> int = min(8, os.cpu_count() or 1).
- def human_size(num: float) -> str: two decimals over B/KB/MB/GB/TB (divide by
  1024 per step), overflow "{size:.2f} PB".
- def dir_size(path: Path) -> int: recursive sum of regular non-symlink file sizes.
- def _now_stamp() -> str: datetime.now().strftime("%Y-%m-%d %H:%M:%S").
- def _normalize_exts(exts) -> frozenset[str]: lowercase, leading dot added.
- def _excluded(path: Path, root: Path, exclude: Sequence[str]) -> bool: any
  parent component of the root-relative path in EXCLUDED_DIRS, or any exclude
  substring in the relative posix path.
- def _run_jobs(job: Callable[[_T], _R], items: Sequence[_T], workers: int) ->
  list[_R]: empty -> []; workers <= 1 or a single item -> in-process map; else
  ProcessPoolExecutor(max_workers=min(workers, len(items))) with pool.map.
- def count_by_ext(paths) -> dict[str, int]: per lowercase suffix (or "[no
  extension]"), sorted by count descending.
- def find_compress_targets(root: Path, opts: Options) -> list[Path]: root file ->
  [root]; top_level_only -> root.iterdir(); else recursive _scandir_glob(root,
  "*"); keep regular non-symlink files not excluded, dropping suffixes in
  skip_exts, keeping only only_exts when set, dropping files below min_size;
  sorted.
- def find_decompress_targets(root, opts, suffixes=DECOMPRESS_SUFFIXES) ->
  list[Path]: same walk, keeping suffixes in the set; sorted.
- def _xz_filters(preset, extreme) -> list[dict[str, int]]: [{"id":
  lzma.FILTER_LZMA2, "preset": preset | lzma.PRESET_EXTREME if extreme}].
- def _compress_xz_file(src, dst, preset, extreme, threads) -> int: when lzma_mt
  is importable and threads > 1 and not extreme, one-shot _LZMA_MT.compress(
  src.read_bytes(), preset=preset, threads=threads) written via atomic_write
  (returns its length); otherwise stream lzma.LZMACompressor(format=
  lzma.FORMAT_XZ, check=lzma.CHECK_CRC64, filters=_xz_filters(...)) over COPY_CHUNK
  reads into dst, returning bytes written.
- def compress_bytes_lzma(data: bytes, *, preset: int = 9, extreme: bool = True,
  chunk_size: int = LZMA_CHUNK_SIZE, workers: int = 1) -> bytes: inputs below
  LZMA_CHUNK_THRESHOLD become one plain .lzma stream (lzma.compress,
  format=lzma.FORMAT_ALONE, FILTER_LZMA1 preset, extreme ORed in); larger inputs
  split into chunk_size chunks compressed independently (ProcessPoolExecutor when
  workers > 1 and more than one chunk) and packed big-endian as [4-byte chunk
  count][8-byte length + chunk bytes]...
- def decompress_bytes_lzma(data: bytes) -> bytes: probe data[:4] as chunk count
  and data[4:12] as first length; only when 0 < count < 10_000_000 and 0 <
  first_len <= len(data) try the container decoder (offset 4; per chunk 8-byte
  length then lzma.decompress; trailing bytes -> ValueError "trailing bytes after
  last chunk"), falling back to plain lzma.decompress on any failure or when the
  probe is implausible.
- def compress_bytes_7z(data) / decompress_bytes_7z(data): pylzma compress (with
  **SEVEN_Z_FILTERS) / decompress; missing pylzma raises BackendUnavailableError
  ("backend '7z' requires the optional 'pylzma' package (pip install pylzma)" /
  "decompressing '.7z' requires the optional 'pylzma' package (pip install
  pylzma)").
- tar helpers: make_tar(src_dir, tar_path) -> int (tarfile "w", arcname =
  src_dir.name, recursive); make_tar_xz(src_dir, target, *, preset) -> int
  (lzma.open(target, "wb", preset=preset, check=lzma.CHECK_CRC64) wrapped by
  tarfile mode "w"); verify_tar_xz(archive) -> list[str] (open "r:xz", iterate
  members collecting names, fully reading every regular file; unreadable member ->
  OSError f"cannot read member: {name}"); extract_tar_payload(payload, dest);
  _extract_members(tar, dest) uses extractall(filter="data") with a TypeError
  fallback for Python < 3.12; _extract_tar_dir(payload, stem, parent) -> Path
  extracts into parent when every member's top segment equals stem, else into
  parent/stem (avoiding stem/stem nesting).
- def _output_parent(path, opts) -> Path: path.parent, or opts.out_dir with the
  path's root-relative parent appended when --out is set.
- def compress_file(path: Path, opts: Options) -> FileResult: target =
  _output_parent(path, opts) / (path.name + BACKEND_SUFFIX[backend]); not a
  regular file or a symlink -> error "not a regular file"; stat failure ->
  "cannot stat: {exc}"; existing target without --overwrite -> skipped
  f"{target.name} already exists"; --dry-run -> "would compress to {target.name}";
  backends: xz -> _compress_xz_file; lzma -> compress_bytes_lzma(preset, extreme,
  workers=opts.effective_workers(4)) + atomic_write; 7z -> compress_bytes_7z +
  atomic_write; unknown -> ValueError. Per-file exceptions unlink the target and
  return error f"{type(exc).__name__}: {exc}"; BackendUnavailableError becomes an
  error result. --only-if-smaller with result_size >= original_size unlinks the
  archive and returns ok "no space saved - original kept"; the source is deleted
  unless --keep-original; success message f"compressed to {target.name}".
- def decompress_file(path: Path, opts: Options) -> FileResult: classify by
  lowercase name: .tar.xz / .tar.7z / .xz / .lzma / .7z (else error "unsupported
  archive type"; empty stem -> "cannot derive output name"); tar kinds extract
  into parent/stem when opts.extract_tar (via _extract_tar_dir) or produce
  parent/stem.tar otherwise; plain kinds write parent/stem via atomic_write;
  same skip/dry-run/error handling as compress_file; result_size is dir_size for
  directories else file size; source archive deleted unless --keep-original;
  success message f"decompressed to {target.name}".
- Worker shims _compress_job/_decompress_job (tuple (Path, Options) -> FileResult)
  and _archive_job (tuple -> SubdirResult): archive refuses to overwrite
  (FileExistsError "refusing to overwrite existing archive: {name}"), tars with
  make_tar_xz, errors on empty archives (OSError "created archive is empty"),
  verifies via verify_tar_xz when opts.verify, removes the source directory with
  shutil.rmtree unless keep_original, and on failure deletes only an archive this
  attempt created; messages f"OK {subdir}" / f"FAIL {subdir}: {exc}".
- def _progress_line(index, total, result, root) -> str: f"[{pct:5.1f}%]
  {index}/{total} {glyph} {rel}: {result.message}" with glyphs ok U+2713, skipped
  U+2013, dryrun U+00B7, other (error) U+2717, rel being the root-relative source
  path.
- def run_file_compression(root, opts) -> list[FileResult]: find targets; none ->
  LOG.info("No files found to compress in %s", root) and []; verbose prints the
  top ten count_by_ext entries as "  {U+2022} {ext}: {n} file(s)" and "  total
  size: {human_size(sum sizes)}"; --dry-run returns synthetic dryrun results
  ("would compress to {name}{suffix}"); otherwise _run_jobs over (target, opts)
  pairs printing one _progress_line per result (1-based).
- def run_file_decompression(root, opts): same shape ("No archives found to
  decompress in %s", dry-run message "would decompress").
- def run_tar_subdirs_then_compress(root, opts) -> list[FileResult]: for each
  sorted non-hidden non-symlink top-level directory: dry-run prints f"{U+00B7}
  {name}/ -> {target.name} (dry-run)"; else make_tar into <name>.tar (failure ->
  unlink + error "tar failed: {type}: {exc}"), compress_file on the tar with
  keep_original forced False (the intermediate tar is always consumed), removing
  the source directory when the archive exists and --keep-original is unset;
  results carry tarred=True and message f"{name}/ -> {target.name}: {msg}";
  finally run_file_compression(root, replace(opts, top_level_only=True)).
- def archive_subdirectories(root, opts) -> list[SubdirResult]: parallel
  _archive_job per subdirectory; prints per result f"{U+2705} {message:<38}
  start={start}  end={end}  took={elapsed:.1f}s  {human_size(original)} ->
  {human_size(compressed)} ({ratio * 100:.1f}% of original)" for successes,
  f"{U+274C} {message:<38} start={start}  end={end}  took={elapsed:.1f}s" for
  failures, then f"\nFinished: {ok} successful, {failed} failed".
- def pack_directory(root, opts) -> Path: resolve; non-directory -> NotADirectoryError
  f"not a directory: {root}"; filesystem root -> ValueError "refusing to pack the
  filesystem root"; existing archive -> FileExistsError f"archive already exists:
  {archive}"; walk recursively collecting regular files (all symlinks skipped,
  broken ones logged LOG.warning("Skipping broken symlink: %s")); no files ->
  RuntimeError f"no files found to archive in: {root}"; write tarfile.open(
  archive, mode="w:xz", preset=opts.preset, format=tarfile.PAX_FORMAT) adding
  every sorted file as "{root.name}/{relative posix}" via gettarinfo + addfile;
  then verify (non-empty size, all member names start with f"{root.name}/", count
  matches), unlinking the archive and re-raising on any failure; finally
  shutil.rmtree(root) and return the archive path.
- def report_file_results(results, root, *, mode, elapsed, report="auto"): rich
  renderer when report == "rich" or ("auto", stdout is a tty and rich imports);
  plain renderer prints: "Failed items:" with up to ten "  {U+2717} {source}:
  {message}" lines plus "  ... and {n} more failures", a 40-character U+2500
  rule, then "Total processed : {n}", optional "Dry-run items   : {n}", f"Total
  {verb:<11}: {ok}" (verb "compressed"/"decompressed"), "Total skipped   : {n}",
  "Total failed    : {n}", and when any succeeded "Total input size : {...}",
  "Total output size: {...}", "Disk space freed : {...} ({pct:.1f}%)" (compress)
  or "Disk space used  : {...} ({-pct:.1f}% expansion)" (decompress), "Elapsed
  {space:10}: {elapsed:.2f}s (avg {elapsed / ok:.3f}s per item)".
- def _rich_report(results, root, *, mode, elapsed): rich Table titled
  f"{U+1F5DC}{U+FE0F}  XZTOOL {mode.capitalize()} Results" (rounded box) listing
  the top twenty successes by original size (columns Item/Original/Result/Time/
  Status, status U+2705 prefixed with U+1F5D1 U+FE0F when the source was deleted),
  then red error lines, then a summary Panel (U+1F4CA heading, U+1F4C1 directory,
  counts, U+1F4BE input, U+1F4E6 output, "U+1F389 Freed"/"U+1F4BE Used" and
  U+23F1 U+FE0F elapsed lines).
- def _configure_logging(verbose: bool) -> None: logger.remove(); logger.add(
  sys.stderr, level="DEBUG" if verbose else "INFO", format="<level>{level: <1.1}
  </level> {message}") - one-letter level tags on stderr; results stay on stdout.
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: os.scandir-based drop-in for Path.glob/rglob with identical
  pattern semantics (*, ?, [...], whole-component **, dotfiles matched, no descent
  into symlinked dirs); NotImplementedError for patterns starting with "/",
  ValueError for an empty non-recursive pattern or "**" inside a component; yields
  nothing when root is not a directory.

ARCHITECTURE & ALGORITHMS
- Imports: io, lzma, os, re, shutil, sys, tarfile, time, argparse, dataclasses
  (dataclass, replace), datetime, fnmatch.translate, pathlib.Path, typing
  (TYPE_CHECKING, Any, TypeVar; collections.abc and types.ModuleType only under
  TYPE_CHECKING), dh.atomic_write, loguru.logger.
- Parallelism: files are processed by _run_jobs with a ProcessPoolExecutor sized
  min(workers, items); single-worker runs stay in-process; Options is a picklable
  frozen dataclass so (Path, Options) tuples cross process boundaries.
- The xz backend streams with the stdlib compressor unless lzma_mt is available
  with threads > 1 and no --extreme; the lzma backend buffers whole files and
  parallelizes per-chunk; the 7z backend is whole-buffer pylzma.
- Deletion safety: archives are only removed when the failed run created them
  (archive command); pack removes its archive on any verification failure before
  re-raising; sources are removed only after success (or after target creation for
  tar-subdirs mode).

EDGE CASES & ERROR HANDLING
- Unreadable/stat-failing paths are skipped or reported per item ("cannot stat");
  every per-file error becomes a FileResult/SubdirResult with status "error" and
  never aborts the run; the subcommand exits 1 when any error occurred.
- Existing outputs are skipped ("skipped" status) unless --overwrite; the archive
  command refuses instead of skipping.
- --dry-run reports what would happen without touching anything (synthetic
  dryrun results, "[dry-run mode - no files will be modified]" banner).
- A missing pylzma only fails 7z operations with BackendUnavailableError.
- Extraction uses the tar "data" filter when available (Python 3.12+), plain
  extractall otherwise.
- No subcommand given: the parsed namespace has no handler attribute, so main
  fails with an uncaught AttributeError (replicate by reading args.handler
  directly); reproduce this literally rather than adding a guard.
- KeyboardInterrupt anywhere in a handler prints "\nInterrupted by user" to
  stderr and exits 130.

NON-FUNCTIONAL
- Progress on stdout, diagnostics on stderr (loguru one-letter levels); rich only
  on TTYs or explicit --report rich.
- I/O is chunked at 1 MiB (COPY_CHUNK / LZMA_CHUNK_SIZE); dir sizes are computed
  by walking with the scandir glob helper (no du subprocess).
- Deterministic ordering everywhere: sorted target lists, sorted subdirectory
  lists, sorted archive members.
- Exit codes: 0 success, 1 any failed item / bad root, 130 interrupt."""

from __future__ import annotations
from dataclasses import dataclass, replace
from datetime import datetime
from fnmatch import translate
import io
import lzma
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import time
from typing import TYPE_CHECKING, Any, TypeVar


_T = TypeVar("_T")
_R = TypeVar("_R")

import argparse

from dh import atomic_write
from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence
    from types import ModuleType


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


__version__: str = "1.0.0"

LOG = logger

# ---------------------------------------------------------------------------
# Optional third-party back-ends (stdlib fallbacks are always available).
# ---------------------------------------------------------------------------


def _try_import(name: str) -> ModuleType | None:
    """Import *name* and return the module, or ``None`` when unavailable."""
    import importlib

    try:
        return importlib.import_module(name)
    except Exception:  # pragma: no cover - depends on environment
        return None


_LZMA_MT: ModuleType | None = _try_import("lzma_mt")
_PYLZMA: ModuleType | None = _try_import("pylzma")


class BackendUnavailableError(RuntimeError):
    """Raised when a compression back-end's optional dependency is missing."""


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: Archive / already-compressed extensions that are never re-compressed
#: (union of the exclusion sets of every original script).
ARCHIVE_EXTS: frozenset[str] = frozenset({
    ".7z",
    ".Z",
    ".br",
    ".bz",
    ".bz2",
    ".bz3",
    ".deb",
    ".deflate",
    ".egg",
    ".gz",
    ".ipa",
    ".jar",
    ".lz",
    ".lz4",
    ".lzma",
    ".lzo",
    ".rar",
    ".rpm",
    ".snappy",
    ".sz",
    ".tar",
    ".tbz",
    ".tbz2",
    ".tgz",
    ".tlz",
    ".txz",
    ".whl",
    ".xza",
    ".xz",
    ".zip",
    ".zlib",
    ".zst",
    ".apk",
})

#: Media / binary formats that compress poorly; skipped by default
#: (union of the "media" exclusion sets of the original scripts).
MEDIA_EXTS: frozenset[str] = frozenset({
    ".3gp",
    ".aac",
    ".alac",
    ".avi",
    ".bmp",
    ".class",
    ".dll",
    ".dmg",
    ".doc",
    ".docx",
    ".dylib",
    ".flac",
    ".flv",
    ".gif",
    ".heic",
    ".heif",
    ".ico",
    ".img",
    ".iso",
    ".jpeg",
    ".jpg",
    ".m4a",
    ".m4v",
    ".mkv",
    ".mov",
    ".mp3",
    ".mp4",
    ".mpeg",
    ".mpg",
    ".o",
    ".obj",
    ".odp",
    ".ods",
    ".odt",
    ".ogg",
    ".opus",
    ".pdf",
    ".png",
    ".ppt",
    ".pptx",
    ".pyc",
    ".pyo",
    ".so",
    ".svg",
    ".tiff",
    ".wav",
    ".wavpack",
    ".wasm",
    ".webm",
    ".webp",
    ".wma",
    ".wmv",
    ".xls",
    ".xlsx",
    ".avif",
})

#: Output extensions produced by this tool itself; never re-compressed even
#: with ``--no-skip-compressed`` (mirrors ``xz_compressor.py``).
OWN_OUTPUT_EXTS: frozenset[str] = frozenset({".xz", ".lzma", ".7z"})

#: Default skip set: everything that will not benefit from LZMA.
DEFAULT_SKIP_EXTS: frozenset[str] = ARCHIVE_EXTS | MEDIA_EXTS

#: Directories never descended into (union of the originals' exclusion sets).
EXCLUDED_DIRS: frozenset[str] = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "__pycache__",
    ".env",
    "node_modules",
    "venv",
})

#: Suffixes considered decompressible by the ``decompress`` command.
DECOMPRESS_SUFFIXES: frozenset[str] = frozenset({".xz", ".lzma", ".7z"})

#: CLI back-end name -> output file suffix.
BACKEND_SUFFIX: dict[str, str] = {"xz": ".xz", "lzma": ".lzma", "7z": ".7z"}

#: Files smaller than this are left alone by the ``lzma`` back-end of
#: ``pylzmaer.py``; exposed here as ``--min-size`` (default 0 keeps the
#: behaviour of the other scripts).
MIN_SIZE_DEFAULT: int = 0

#: ``pylzmaer.py`` only switched to its chunked container for files of at
#: least this size; smaller files were stored as plain ``.lzma`` streams.
LZMA_CHUNK_THRESHOLD: int = 512 * 1024

#: Size of each chunk inside the chunked ``.lzma`` container (the original
#: used 32 KiB; the container format is self-describing so any size round-trips).
LZMA_CHUNK_SIZE: int = 1024 * 1024

#: Streaming block size used when reading files / pumping XZ data.
COPY_CHUNK: int = 1024 * 1024

#: Maximum plausible chunk count for the chunked ``.lzma`` container probe.
_LZMA_MAX_CHUNKS: int = 10_000_000

# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Options:
    """Immutable run configuration shared by all operations.

    Instances are passed to worker processes, hence the choice of a picklable
    frozen dataclass with only immutable field defaults.
    """

    root: Path
    backend: str = "xz"
    preset: int = 9
    threads: int = 4
    workers: int = 0  # 0 -> automatic
    keep_original: bool = False
    dry_run: bool = False
    verbose: bool = False
    overwrite: bool = False
    extreme: bool = False
    only_if_smaller: bool = False
    min_size: int = MIN_SIZE_DEFAULT
    only_exts: frozenset[str] = frozenset()
    skip_exts: frozenset[str] = DEFAULT_SKIP_EXTS
    exclude: tuple[str, ...] = ()
    extract_tar: bool = True
    verify: bool = True
    out_dir: Path | None = None
    report: str = "auto"
    top_level_only: bool = False

    def effective_workers(self, item_count: int) -> int:
        """Return the worker count to use for *item_count* jobs."""
        base = self.workers if self.workers > 0 else default_workers()
        return max(1, min(base, max(1, item_count)))


@dataclass(frozen=True)
class FileResult:
    """Outcome of compressing or decompressing a single file."""

    source: Path
    target: Path | None
    status: str  # "ok" | "skipped" | "dryrun" | "error"
    message: str = ""
    original_size: int = 0
    result_size: int = 0
    elapsed: float = 0.0
    deleted: bool = False  # source removed
    tarred: bool = False  # source was a directory packed as tar first

    @property
    def ok(self) -> bool:
        """True when the operation fully succeeded."""
        return self.status == "ok"


@dataclass(frozen=True)
class SubdirResult:
    """Outcome of archiving one subdirectory (``archive`` command)."""

    subdir: str
    success: bool
    message: str
    start: str
    end: str
    elapsed: float
    original_size: int
    compressed_size: int
    ratio: float  # compressed / original


# ---------------------------------------------------------------------------
# Small generic helpers
# ---------------------------------------------------------------------------


def default_workers() -> int:
    """Return the default number of parallel workers (mirrors the originals: 8)."""
    return min(8, os.cpu_count() or 1)


def human_size(num: float) -> str:
    """Format *num* bytes using binary units, e.g. ``'1.50 MB'``.

    Same formatting convention as the shared ``dh.fsz`` helper of the
    original scripts.
    """
    size = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0:
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} PB"


def dir_size(path: Path) -> int:
    """Recursively sum the sizes of all regular files below *path*."""
    total = 0
    for child in _scandir_glob(path, "*", recursive=True):
        try:
            if child.is_file() and not child.is_symlink():
                total += child.stat().st_size
        except OSError:
            continue
    return total


def _now_stamp() -> str:
    """Current local time formatted for archive reports."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _normalize_exts(exts: Iterable[str]) -> frozenset[str]:
    """Normalise user supplied extensions to lowercase dotted form."""
    return frozenset(e.lower() if e.startswith(".") else f".{e.lower()}" for e in exts)


def _excluded(path: Path, root: Path, exclude: Sequence[str]) -> bool:
    """True when *path* sits in an excluded directory or matches an exclude pattern."""
    try:
        rel = path.relative_to(root)
    except ValueError:
        rel = Path(path.name)
    if any(part in EXCLUDED_DIRS for part in rel.parts[:-1]):
        return True
    posix = rel.as_posix()
    return any(pattern in posix for pattern in exclude)


def _run_jobs(job: Callable[[_T], _R], items: Sequence[_T], workers: int) -> list[_R]:
    """Map *job* over *items*, in-process when a single worker is enough."""
    from concurrent.futures import ProcessPoolExecutor

    if not items:
        return []
    if workers <= 1 or len(items) == 1:
        return [job(item) for item in items]
    with ProcessPoolExecutor(max_workers=min(workers, len(items))) as pool:
        return list(pool.map(job, items))


def count_by_ext(paths: Iterable[Path]) -> dict[str, int]:
    """Count *paths* per (lowercase) extension, most frequent first."""
    counts: dict[str, int] = {}
    for path in paths:
        ext = path.suffix.lower() or "[no extension]"
        counts[ext] = counts.get(ext, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: kv[1], reverse=True))


# ---------------------------------------------------------------------------
# Target discovery
# ---------------------------------------------------------------------------


def find_compress_targets(root: Path, opts: Options) -> list[Path]:
    """Return the sorted list of files under *root* eligible for compression.

    Applies, in order: regular-file/symlink checks, excluded directories,
    user exclude patterns, the skip-extension set, the optional
    only-these-extensions filter and the minimum size threshold.
    """
    targets: list[Path] = []
    if root.is_file():
        candidates: Iterator[Path] = iter([root])
    else:
        candidates = root.iterdir() if opts.top_level_only else _scandir_glob(root, "*", recursive=True)
    for path in candidates:
        try:
            if not path.is_file() or path.is_symlink():
                continue
        except OSError:
            continue
        if _excluded(path, root, opts.exclude):
            continue
        suffix = path.suffix.lower()
        if suffix and suffix in opts.skip_exts:
            continue
        if opts.only_exts and suffix not in opts.only_exts:
            continue
        if opts.min_size > 0:
            try:
                if path.stat().st_size < opts.min_size:
                    continue
            except OSError:
                continue
        targets.append(path)
    return sorted(targets)


def find_decompress_targets(root: Path, opts: Options, suffixes: frozenset[str] = DECOMPRESS_SUFFIXES) -> list[Path]:
    """Return the sorted list of archives under *root* eligible for decompression."""
    targets: list[Path] = []
    if root.is_file():
        roots_iter: Iterator[Path] = iter([root])
    else:
        roots_iter = _scandir_glob(root, "*", recursive=True)
    for path in roots_iter:
        try:
            if not path.is_file() or path.is_symlink():
                continue
        except OSError:
            continue
        if _excluded(path, root, opts.exclude):
            continue
        if path.suffix.lower() not in suffixes:
            continue
        targets.append(path)
    return sorted(targets)


# ---------------------------------------------------------------------------
# Byte-level codecs
# ---------------------------------------------------------------------------


def _xz_filters(preset: int, extreme: bool) -> list[dict[str, int]]:
    """LZMA2 filter chain for the ``xz`` back-end."""
    level = preset | lzma.PRESET_EXTREME if extreme else preset
    return [{"id": lzma.FILTER_LZMA2, "preset": level}]


def _compress_xz_file(src: Path, dst: Path, preset: int, extreme: bool, threads: int) -> int:
    """Compress file *src* into *dst* using the ``xz`` back-end.

    Uses ``lzma_mt`` for genuine multi-threaded encoding when available and
    requested, otherwise streams through the stdlib incremental compressor
    (constant memory).  Returns the number of bytes written.
    """
    if _LZMA_MT is not None and threads > 1 and not extreme:
        payload = _LZMA_MT.compress(src.read_bytes(), preset=preset, threads=threads)
        atomic_write(dst, payload)
        return len(payload)
    compressor = lzma.LZMACompressor(
        format=lzma.FORMAT_XZ, check=lzma.CHECK_CRC64, filters=_xz_filters(preset, extreme)
    )
    written = 0
    with src.open("rb") as fin, dst.open("wb") as fout:
        while chunk := fin.read(COPY_CHUNK):
            block = compressor.compress(chunk)
            if block:
                fout.write(block)
                written += len(block)
        tail = compressor.flush()
        if tail:
            fout.write(tail)
            written += len(tail)
    return written


def _lzma_alone_chunk(args: tuple[bytes, int, bool]) -> bytes:
    """Compress one chunk as a self-contained raw LZMA1 (``.lzma``) stream."""
    data, preset, extreme = args
    level = preset | lzma.PRESET_EXTREME if extreme else preset
    return lzma.compress(data, format=lzma.FORMAT_ALONE, filters=[{"id": lzma.FILTER_LZMA1, "preset": level}])


def compress_bytes_lzma(
    data: bytes, *, preset: int = 9, extreme: bool = True, chunk_size: int = LZMA_CHUNK_SIZE, workers: int = 1
) -> bytes:
    """Compress *data* with the raw LZMA1 back-end of ``pylzmaer.py``.

    Small inputs become a plain ``.lzma`` stream; inputs of at least
    ``LZMA_CHUNK_THRESHOLD`` bytes are split into independent chunks that are
    compressed (optionally in parallel) and packed into a self-describing
    container: ``[4B chunk count][8B length + chunk]...`` (all big-endian).
    """
    from concurrent.futures import ProcessPoolExecutor

    if len(data) < LZMA_CHUNK_THRESHOLD:
        return _lzma_alone_chunk((data, preset, extreme))
    chunks = [data[i : i + chunk_size] for i in range(0, len(data), chunk_size)]
    jobs: list[tuple[bytes, int, bool]] = [(c, preset, extreme) for c in chunks]
    if workers > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(max_workers=min(workers, len(jobs))) as pool:
            encoded = list(pool.map(_lzma_alone_chunk, jobs))
    else:
        encoded = [_lzma_alone_chunk(job) for job in jobs]
    out = bytearray(len(chunks).to_bytes(4, "big"))
    for blob in encoded:
        out += len(blob).to_bytes(8, "big")
        out += blob
    return bytes(out)


def _lzma_dechunk(data: bytes, count: int) -> bytes:
    """Decode the chunked ``.lzma`` container written by :func:`compress_bytes_lzma`.

    Layout: ``[4B chunk count][8B length + chunk bytes] * count`` (big-endian),
    identical to the reader in ``pylzmaer.py`` (lengths start at offset 4).
    """
    offset = 4
    parts: list[bytes] = []
    for _ in range(count):
        length = int.from_bytes(data[offset : offset + 8], "big")
        offset += 8
        parts.append(lzma.decompress(data[offset : offset + length]))
        offset += length
    if offset != len(data):
        msg = "trailing bytes after last chunk"
        raise ValueError(msg)
    return b"".join(parts)


def decompress_bytes_lzma(data: bytes) -> bytes:
    """Decompress ``.lzma`` data, auto-detecting the chunked container.

    The probe mirrors ``pylzmaer.py``: the first four bytes are read as the
    chunk count and the next eight as the first chunk length; only if both
    are plausible is the container path attempted, with a plain-stream
    fallback.
    """
    if len(data) >= 12:
        count = int.from_bytes(data[:4], "big")
        first_len = int.from_bytes(data[4:12], "big")
        if 0 < count < _LZMA_MAX_CHUNKS and 0 < first_len <= len(data):
            try:
                return _lzma_dechunk(data, count)
            except Exception:
                pass  # fall through to the plain .lzma decoder
    return lzma.decompress(data)


SEVEN_Z_FILTERS: dict[str, int] = {"algorithm": 2, "fastBytes": 273, "dictionary": 64 * 1024 * 1024}


def compress_bytes_7z(data: bytes) -> bytes:
    """Compress *data* with ``pylzma`` (7-Zip LZMA), raising if unavailable."""
    if _PYLZMA is None:
        msg = "backend '7z' requires the optional 'pylzma' package (pip install pylzma)"
        raise BackendUnavailableError(msg)
    return _PYLZMA.compress(data, **SEVEN_Z_FILTERS)


def decompress_bytes_7z(data: bytes) -> bytes:
    """Decompress ``pylzma`` produced data, raising if unavailable."""
    if _PYLZMA is None:
        msg = "decompressing '.7z' requires the optional 'pylzma' package (pip install pylzma)"
        raise BackendUnavailableError(msg)
    return _PYLZMA.decompress(data)


# ---------------------------------------------------------------------------
# tar helpers
# ---------------------------------------------------------------------------


def make_tar(src_dir: Path, tar_path: Path) -> int:
    """Create an uncompressed ``.tar`` of *src_dir* (arcname = directory name)."""
    with tarfile.open(tar_path, "w") as tar:
        tar.add(src_dir, arcname=src_dir.name, recursive=True)
    return tar_path.stat().st_size


def make_tar_xz(src_dir: Path, target: Path, *, preset: int) -> int:
    """Stream *src_dir* into a ``.tar.xz`` archive (``csubdirxz.py`` style)."""
    with (
        lzma.open(target, "wb", preset=preset, check=lzma.CHECK_CRC64) as xz,
        tarfile.open(fileobj=xz, mode="w") as tar,
    ):
        tar.add(src_dir, arcname=src_dir.name, recursive=True)
    return target.stat().st_size


def verify_tar_xz(archive: Path) -> list[str]:
    """Fully read back *archive* to prove it decodes; return member names."""
    with tarfile.open(archive, "r:xz") as tar:
        names: list[str] = []
        for member in tar:
            names.append(member.name)
            if member.isfile():
                handle = tar.extractfile(member)
                if handle is None:
                    msg = f"cannot read member: {member.name}"
                    raise OSError(msg)
                while handle.read(COPY_CHUNK):
                    pass
        return names


def extract_tar_payload(payload: bytes, dest: Path) -> None:
    """Extract an in-memory tar *payload* into *dest* (safe-members filter)."""
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as tar:
        _extract_members(tar, dest)


def _extract_members(tar: tarfile.TarFile, dest: Path) -> None:
    """Extract *tar* into *dest* using the safe ``data`` filter when available."""
    try:
        tar.extractall(path=dest, filter="data")
    except TypeError:  # Python < 3.12 has no filter= parameter
        tar.extractall(path=dest)


def _extract_tar_dir(payload: bytes, stem: str, parent: Path) -> Path:
    """Choose the natural extraction destination for a ``.tar.xz`` payload.

    Archives produced by ``archive``/``pack`` (and ``tar`` in general) store
    their members below the directory name, so extracting ``alpha.tar.xz``
    (members ``alpha/...``) directly into *parent* reproduces ``alpha/``.
    Payloads without that self-prefix go into an isolated ``parent/stem``
    directory instead.  Returns the chosen destination.
    """
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as tar:
        top_segments = {member.name.split("/", 1)[0] for member in tar.getmembers()}
        dest = parent if top_segments == {stem} else parent / stem
        _extract_members(tar, dest)
    return dest


# ---------------------------------------------------------------------------
# Single-file operations (worker entry points)
# ---------------------------------------------------------------------------


def _output_parent(path: Path, opts: Options) -> Path:
    """Return the directory that must hold *path*'s archive.

    Normally the source directory itself; with ``opts.out_dir`` the relative
    location of *path* below ``opts.root`` is preserved inside the output
    directory (``--out`` never flattens the tree).
    """
    if opts.out_dir is None:
        return path.parent
    try:
        rel_parent = path.parent.relative_to(opts.root)
    except ValueError:
        rel_parent = Path()
    return opts.out_dir / rel_parent


def compress_file(path: Path, opts: Options) -> FileResult:
    """Compress a single file according to *opts*.

    The archive is written next to the source (or into ``opts.out_dir``,
    preserving relative paths) as ``<name><backend suffix>``.  Existing
    outputs are skipped unless ``opts.overwrite`` is set; the source is
    removed after success unless ``opts.keep_original``; with
    ``opts.only_if_smaller`` an archive that did not shrink the file is
    discarded and the original kept.
    """
    suffix = BACKEND_SUFFIX[opts.backend]
    target = _output_parent(path, opts) / (path.name + suffix)

    def result(status: str, message: str = "", **kw: Any) -> FileResult:
        return FileResult(source=path, target=target, status=status, message=message, **kw)

    try:
        if not path.is_file() or path.is_symlink():
            return result("error", "not a regular file")
    except OSError as exc:
        return result("error", f"cannot stat: {exc}")
    if target.exists() and not opts.overwrite:
        return result("skipped", f"{target.name} already exists")
    if opts.dry_run:
        return result("dryrun", f"would compress to {target.name}")

    started = time.perf_counter()
    try:
        original_size = path.stat().st_size
        target.parent.mkdir(parents=True, exist_ok=True)
        if opts.backend == "xz":
            result_size = _compress_xz_file(path, target, opts.preset, opts.extreme, opts.threads)
        elif opts.backend == "lzma":
            payload = compress_bytes_lzma(
                path.read_bytes(), preset=opts.preset, extreme=opts.extreme, workers=opts.effective_workers(4)
            )
            atomic_write(target, payload)
            result_size = len(payload)
        elif opts.backend == "7z":
            payload = compress_bytes_7z(path.read_bytes())
            atomic_write(target, payload)
            result_size = len(payload)
        else:
            msg = f"unknown backend: {opts.backend}"
            raise ValueError(msg)
    except BackendUnavailableError as exc:
        return result("error", str(exc))
    except Exception as exc:  # noqa: BLE001 - reported per file, like the originals
        target.unlink(missing_ok=True)
        return result("error", f"{type(exc).__name__}: {exc}")
    elapsed = time.perf_counter() - started

    if opts.only_if_smaller and result_size >= original_size:
        target.unlink(missing_ok=True)
        return result("ok", "no space saved - original kept", original_size=original_size, elapsed=elapsed)
    deleted = False
    if not opts.keep_original:
        path.unlink(missing_ok=True)
        deleted = True
    return result(
        "ok",
        f"compressed to {target.name}",
        original_size=original_size,
        result_size=result_size,
        elapsed=elapsed,
        deleted=deleted,
    )


def decompress_file(path: Path, opts: Options) -> FileResult:
    """Decompress a single ``.xz``/``.tar.xz``/``.lzma``/``.7z``/``.tar.7z`` file.

    ``.tar.xz`` / ``.tar.7z`` archives are extracted into a directory named
    after the archive stem when ``opts.extract_tar`` is set (``uxz.py`` /
    ``xzer.py`` behaviour); when the members already carry that ``stem/``
    prefix the archive is extracted into the parent directory instead, so
    no ``stem/stem/`` double nesting occurs.  With ``extract_tar`` disabled
    a plain ``.tar`` file is produced (``compress_files.py`` behaviour).
    """
    name = path.name
    lower = name.lower()
    if lower.endswith(".tar.xz"):
        kind, stem = "tar.xz", name[: -len(".tar.xz")]
    elif lower.endswith(".tar.7z"):
        kind, stem = "tar.7z", name[: -len(".tar.7z")]
    elif path.suffix.lower() == ".xz":
        kind, stem = "xz", name[: -len(".xz")]
    elif path.suffix.lower() == ".lzma":
        kind, stem = "lzma", name[: -len(".lzma")]
    elif path.suffix.lower() == ".7z":
        kind, stem = "7z", name[: -len(".7z")]
    else:
        return FileResult(source=path, target=None, status="error", message="unsupported archive type")
    if not stem:
        return FileResult(source=path, target=None, status="error", message="cannot derive output name")

    to_dir = kind in ("tar.xz", "tar.7z") and opts.extract_tar
    parent = _output_parent(path, opts)
    if to_dir:
        target = parent / stem
    elif kind in ("tar.xz", "tar.7z"):
        target = parent / (stem + ".tar")  # compress_files.py -d behaviour
    else:
        target = parent / stem

    def result(status: str, message: str = "", **kw: Any) -> FileResult:
        return FileResult(source=path, target=target, status=status, message=message, **kw)

    if target.exists() and not opts.overwrite:
        return result("skipped", f"{target.name} already exists")
    if opts.dry_run:
        return result("dryrun", f"would decompress to {target.name}")

    started = time.perf_counter()
    wrote_output = False
    try:
        original_size = path.stat().st_size
        target.parent.mkdir(parents=True, exist_ok=True)
        if kind in ("xz", "tar.xz"):
            payload = lzma.decompress(path.read_bytes())
        elif kind == "lzma":
            payload = decompress_bytes_lzma(path.read_bytes())
        elif kind in ("7z", "tar.7z"):
            payload = decompress_bytes_7z(path.read_bytes())
        else:  # pragma: no cover - kind is always one of the above
            msg = f"unknown kind: {kind}"
            raise ValueError(msg)
        if to_dir:
            _extract_tar_dir(payload, stem, parent)
        else:
            atomic_write(target, payload)
        wrote_output = True
    except BackendUnavailableError as exc:
        return result("error", str(exc))
    except Exception as exc:  # noqa: BLE001 - reported per file, like the originals
        if wrote_output and target.is_file():
            target.unlink(missing_ok=True)
        return result("error", f"{type(exc).__name__}: {exc}")
    elapsed = time.perf_counter() - started

    result_size = dir_size(target) if target.is_dir() else target.stat().st_size
    deleted = False
    if not opts.keep_original:
        path.unlink(missing_ok=True)
        deleted = True
    return result(
        "ok",
        f"decompressed to {target.name}",
        original_size=original_size,
        result_size=result_size,
        elapsed=elapsed,
        deleted=deleted,
    )


# Worker shims: (path, Options) tuples keep the pool payloads picklable.


def _compress_job(args: tuple[Path, Options]) -> FileResult:
    """Process-pool entry point for :func:`compress_file`."""
    path, opts = args
    return compress_file(path, opts)


def _decompress_job(args: tuple[Path, Options]) -> FileResult:
    """Process-pool entry point for :func:`decompress_file`."""
    path, opts = args
    return decompress_file(path, opts)


def _archive_job(args: tuple[Path, Options]) -> SubdirResult:
    """Process-pool entry point: tar+compress+verify one subdirectory."""
    subdir, opts = args
    target = subdir.parent / (subdir.name + ".tar.xz")
    start = _now_stamp()
    started = time.perf_counter()
    created = False
    original = 0
    try:
        if not subdir.is_dir():
            msg = f"source directory missing: {subdir}"
            raise NotADirectoryError(msg)
        if target.exists():
            msg = f"refusing to overwrite existing archive: {target.name}"
            raise FileExistsError(msg)
        original = dir_size(subdir)
        make_tar_xz(subdir, target, preset=opts.preset)
        created = True
        compressed = target.stat().st_size
        if compressed <= 0:
            msg = "created archive is empty"
            raise OSError(msg)
        if opts.verify:
            verify_tar_xz(target)
        if not opts.keep_original:
            shutil.rmtree(subdir)
        return SubdirResult(
            subdir=subdir.name,
            success=True,
            message=f"OK {subdir.name}",
            start=start,
            end=_now_stamp(),
            elapsed=time.perf_counter() - started,
            original_size=original,
            compressed_size=compressed,
            ratio=(compressed / original) if original else 0.0,
        )
    except Exception as exc:  # noqa: BLE001 - reported per directory
        # Only remove the archive if *this* attempt created it (the original
        # csubdirxz.py erroneously deleted pre-existing archives here too).
        if created:
            target.unlink(missing_ok=True)
        return SubdirResult(
            subdir=subdir.name,
            success=False,
            message=f"FAIL {subdir.name}: {exc}",
            start=start,
            end=_now_stamp(),
            elapsed=time.perf_counter() - started,
            original_size=original,
            compressed_size=0,
            ratio=0.0,
        )


# ---------------------------------------------------------------------------
# Bulk operations
# ---------------------------------------------------------------------------


def _progress_line(index: int, total: int, result: FileResult, root: Path) -> str:
    """Render one ``[  xx.x%] i/n ✓ rel/path: message`` progress line."""
    pct = index / total * 100 if total else 100.0
    glyph = {"ok": "✓", "skipped": "–", "dryrun": "·"}.get(result.status, "✗")
    try:
        rel = result.source.relative_to(root)
    except ValueError:
        rel = result.source
    return f"[{pct:5.1f}%] {index}/{total} {glyph} {rel}: {result.message}"


def run_file_compression(root: Path, opts: Options) -> list[FileResult]:
    """Compress every eligible file under *root* (optionally in parallel)."""
    targets = find_compress_targets(root, opts)
    if not targets:
        LOG.info("No files found to compress in %s", root)
        return []
    workers = opts.effective_workers(len(targets))
    LOG.info(
        "Compressing %d file(s) in %s (backend=%s, preset=%d, workers=%d)",
        len(targets),
        root,
        opts.backend,
        opts.preset,
        workers,
    )
    if opts.verbose:
        for ext, n in list(count_by_ext(targets).items())[:10]:
            print(f"  • {ext}: {n} file(s)")
        print(f"  total size: {human_size(sum(t.stat().st_size for t in targets))}")
    if opts.dry_run:
        return [
            FileResult(
                source=t,
                target=None,
                status="dryrun",
                message=f"would compress to {t.name}{BACKEND_SUFFIX[opts.backend]}",
            )
            for t in targets
        ]
    results = _run_jobs(_compress_job, [(t, opts) for t in targets], workers)
    for i, res in enumerate(results, 1):
        print(_progress_line(i, len(results), res, root))  # type: ignore[arg-type]
    return results  # type: ignore[return-value]


def run_file_decompression(root: Path, opts: Options) -> list[FileResult]:
    """Decompress every eligible archive under *root* (optionally in parallel)."""
    targets = find_decompress_targets(root, opts)
    if not targets:
        LOG.info("No archives found to decompress in %s", root)
        return []
    workers = opts.effective_workers(len(targets))
    LOG.info("Decompressing %d archive(s) in %s (workers=%d)", len(targets), root, workers)
    if opts.dry_run:
        return [FileResult(source=t, target=None, status="dryrun", message="would decompress") for t in targets]
    results = _run_jobs(_decompress_job, [(t, opts) for t in targets], workers)
    for i, res in enumerate(results, 1):
        print(_progress_line(i, len(results), res, root))  # type: ignore[arg-type]
    return results  # type: ignore[return-value]


def run_tar_subdirs_then_compress(root: Path, opts: Options) -> list[FileResult]:
    """``-t`` mode: tar every top-level subdirectory, compress the tar, then
    compress the loose files living directly in *root*.

    Mirrors ``lzmamter.py --tar-subdirs-first`` / ``xz_compressor.py -t``:
    the intermediate ``.tar`` is always consumed, and a source directory is
    only removed once its archive exists (unless ``--keep-original``).
    """
    results: list[FileResult] = []
    subdirs = sorted(d for d in root.iterdir() if d.is_dir() and not d.is_symlink() and not d.name.startswith("."))
    if subdirs:
        LOG.info("Tar-compressing %d top-level subdirectory/ies", len(subdirs))
    for subdir in subdirs:
        tar_path = subdir.parent / (subdir.name + ".tar")
        target = subdir.parent / (subdir.name + BACKEND_SUFFIX[opts.backend])
        if opts.dry_run:
            print(f"· {subdir.name}/ -> {target.name} (dry-run)")
            results.append(
                FileResult(
                    source=subdir,
                    target=target,
                    status="dryrun",
                    message=f"would tar+compress {subdir.name}/",
                    tarred=True,
                )
            )
            continue
        try:
            make_tar(subdir, tar_path)
        except Exception as exc:  # noqa: BLE001 - reported per directory
            tar_path.unlink(missing_ok=True)
            results.append(
                FileResult(
                    source=subdir,
                    target=None,
                    status="error",
                    message=f"tar failed: {type(exc).__name__}: {exc}",
                    tarred=True,
                )
            )
            continue
        # The intermediate tar is always consumed, regardless of --keep-original
        # (which refers to the source directory here).
        res = compress_file(tar_path, replace(opts, keep_original=False))
        deleted_dir = False
        if res.ok and res.target is not None and res.target.exists() and not opts.keep_original:
            shutil.rmtree(subdir)
            deleted_dir = True
        results.append(
            replace(
                res,
                source=subdir,
                tarred=True,
                deleted=deleted_dir,
                message=f"{subdir.name}/ -> {target.name}: {res.message}",
            )
        )
    results.extend(run_file_compression(root, replace(opts, top_level_only=True)))
    return results


def archive_subdirectories(root: Path, opts: Options) -> list[SubdirResult]:
    """Archive every top-level subdirectory of *root* into a verified ``.tar.xz``.

    This is the consolidated ``csubdirxz.py``: parallel workers, overwrite
    refusal, full read-back verification and source-directory removal on
    success.  Returns one :class:`SubdirResult` per subdirectory.
    """
    subdirs = sorted(d for d in root.iterdir() if d.is_dir() and not d.is_symlink() and not d.name.startswith("."))
    if not subdirs:
        LOG.info("No non-hidden top-level subdirectories found in %s", root)
        return []
    LOG.info(
        "Archiving %d subdirectory/ies of %s (preset=%d, workers=%d)",
        len(subdirs),
        root,
        opts.preset,
        opts.effective_workers(len(subdirs)),
    )
    results = _run_jobs(_archive_job, [(d, opts) for d in subdirs], opts.effective_workers(len(subdirs)))
    for res in results:  # type: ignore[union-attr]
        assert isinstance(res, SubdirResult)
        if res.success:
            print(
                f"✅ {res.message:<38} start={res.start}  end={res.end}  "
                f"took={res.elapsed:.1f}s  {human_size(res.original_size)} -> "
                f"{human_size(res.compressed_size)} ({res.ratio * 100:.1f}% of original)"
            )
        else:
            print(f"❌ {res.message:<38} start={res.start}  end={res.end}  took={res.elapsed:.1f}s")
    ok = sum(1 for r in results if r.success)  # type: ignore[union-attr]
    print(f"\nFinished: {ok} successful, {len(results) - ok} failed")
    return results  # type: ignore[return-value]


def pack_directory(root: Path, opts: Options) -> Path:
    """Pack the whole directory *root* into ``../<name>.tar.xz`` (``ptrr.py``).

    Steps: refuse to overwrite, collect regular files (warning about broken
    symlinks), write a PAX/XZ archive whose members all live under
    ``<name>/``, verify it (prefix + member count + full decode), and only
    then delete the source directory.
    """
    root = root.resolve()
    if not root.is_dir():
        msg = f"not a directory: {root}"
        raise NotADirectoryError(msg)
    if root == root.parent:
        msg = "refusing to pack the filesystem root"
        raise ValueError(msg)
    archive = root.parent / (root.name + ".tar.xz")
    if archive.exists():
        msg = f"archive already exists: {archive}"
        raise FileExistsError(msg)

    files: list[Path] = []
    for path in _scandir_glob(root, "*", recursive=True):
        if path.is_symlink():
            if not path.exists():
                LOG.warning("Skipping broken symlink: %s", path)
            continue
        if path.is_file():
            files.append(path)
    if not files:
        msg = f"no files found to archive in: {root}"
        raise RuntimeError(msg)
    files.sort()

    prefix = root.name
    with tarfile.open(archive, mode="w:xz", preset=opts.preset, format=tarfile.PAX_FORMAT) as tar:
        for file in files:
            arcname = f"{prefix}/{file.relative_to(root).as_posix()}"
            info = tar.gettarinfo(name=str(file), arcname=arcname)
            with file.open("rb") as fh:
                tar.addfile(info, fh)

    try:
        if archive.stat().st_size <= 0:
            msg = "created archive is empty"
            raise OSError(msg)
        with tarfile.open(archive, "r:xz") as tar:
            names = tar.getnames()
        expected_prefix = f"{prefix}/"
        outsiders = [n for n in names if not n.startswith(expected_prefix)]
        if outsiders:
            msg = f"archive contains members outside '{expected_prefix}': {outsiders[:5]}"
            raise RuntimeError(msg)
        if len(names) != len(files):
            msg = f"archive member count mismatch: expected {len(files)}, found {len(names)}"
            raise RuntimeError(msg)
    except Exception:
        archive.unlink(missing_ok=True)
        raise

    shutil.rmtree(root)
    return archive


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def report_file_results(
    results: Sequence[FileResult], root: Path, *, mode: str, elapsed: float, report: str = "auto"
) -> None:
    """Print the summary block for a compress/decompress run.

    ``report`` selects the renderer: ``plain``, ``rich`` (requires the
    optional ``rich`` package) or ``auto`` (rich only on TTYs).
    """
    ok = [r for r in results if r.status == "ok"]
    skipped = [r for r in results if r.status == "skipped"]
    errors = [r for r in results if r.status == "error"]
    dryrun = [r for r in results if r.status == "dryrun"]
    original_total = sum(r.original_size for r in ok)
    result_total = sum(r.result_size for r in ok)
    freed = original_total - result_total
    pct = (freed / original_total * 100) if original_total else 0.0

    if report == "rich" or (report == "auto" and sys.stdout.isatty() and _try_import("rich")):
        _rich_report(results, root, mode=mode, elapsed=elapsed)
        return

    if errors:
        print("Failed items:")
        for res in errors[:10]:
            print(f"  ✗ {res.source}: {res.message}")
        if len(errors) > 10:
            print(f"  ... and {len(errors) - 10} more failures")
    print("─" * 40)
    verb = "compressed" if mode == "compress" else "decompressed"
    print(f"Total processed : {len(results)}")
    if dryrun:
        print(f"Dry-run items   : {len(dryrun)}")
    print(f"Total {verb:<11}: {len(ok)}")
    print(f"Total skipped   : {len(skipped)}")
    print(f"Total failed    : {len(errors)}")
    if ok:
        print(f"Total input size : {human_size(original_total)}")
        print(f"Total output size: {human_size(result_total)}")
        if mode == "compress":
            print(f"Disk space freed : {human_size(freed)} ({pct:.1f}%)")
        else:
            print(f"Disk space used  : {human_size(-freed)} ({-pct:.1f}% expansion)")
        print(f"Elapsed          : {elapsed:.2f}s (avg {elapsed / len(ok):.3f}s per item)")


def _rich_report(results: Sequence[FileResult], root: Path, *, mode: str, elapsed: float) -> None:
    """Render the run summary with :mod:`rich` tables (``xz_compressor.py`` style)."""
    from rich import box
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text

    rich = _try_import("rich")
    assert rich is not None

    console = Console()
    ok = [r for r in results if r.status == "ok"]
    errors = [r for r in results if r.status == "error"]
    original_total = sum(r.original_size for r in ok)
    result_total = sum(r.result_size for r in ok)
    freed = original_total - result_total

    table = Table(
        title=f"🗜️  XZTOOL {mode.capitalize()} Results",
        box=box.ROUNDED,
        title_style="bold cyan",
        header_style="bold white",
    )
    table.add_column("Item", style="cyan", no_wrap=False)
    table.add_column("Original", justify="right", style="yellow")
    table.add_column("Result", justify="right", style="green")
    table.add_column("Time", justify="right", style="dim")
    table.add_column("Status", justify="center")
    for res in sorted(ok, key=lambda r: r.original_size, reverse=True)[:20]:
        try:
            rel = str(res.source.relative_to(root))
        except ValueError:
            rel = str(res.source)
        table.add_row(
            rel,
            human_size(res.original_size),
            human_size(res.result_size),
            f"{res.elapsed:.2f}s",
            "🗑️ ✅" if res.deleted else "✅",
        )
    if len(ok) > 20:
        table.add_row(f"... and {len(ok) - 20} more", "", "", "", "")
    console.print(table)
    for res in errors[:10]:
        console.print(f"[red]✗ {res.source}: {res.message}[/red]")

    summary = Text()
    summary.append("📊 Summary\n\n", style="bold cyan")
    summary.append(f"📁 Directory : {root}\n", style="bold white")
    summary.append(f"Processed: {len(results)}   Successful: {len(ok)}   Failed: {len(errors)}\n")
    summary.append(f"💾 Input size : {human_size(original_total)}\n", style="yellow")
    summary.append(f"📦 Output size: {human_size(result_total)}\n", style="green")
    summary.append(f"{'🎉 Freed' if mode == 'compress' else '💾 Used'}: {human_size(abs(freed))}\n", style="bold cyan")
    summary.append(f"⏱️  Elapsed   : {elapsed:.2f}s", style="white")
    console.print(Panel(summary, border_style="cyan"))


# ---------------------------------------------------------------------------
# Command line interface
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """Build the ``xztool`` argument parser (subcommand based)."""
    parser = argparse.ArgumentParser(
        description="Recursive LZMA/XZ/7Z compression toolkit merged from 13 sibling scripts."
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}", help="show program's version number and exit"
    )
    subparsers = parser.add_subparsers(dest="command")
    sub_0 = subparsers.add_parser("compress", help="compress files recursively")
    sub_0.add_argument(
        "roots",
        nargs="*",
        default=["."],
        help="file(s) and/or director(y/ies) to process (default: current directory, recursive)",
    )
    sub_0.add_argument(
        "-f", "--backend", choices=sorted(BACKEND_SUFFIX), default="xz", help="compression backend (default: xz)"
    )
    sub_0.add_argument("-p", "--preset", type=int, choices=range(10), default=9, help="LZMA preset 0-9 (default: 9)")
    sub_0.add_argument(
        "-t",
        "--tar-subdirs",
        action="store_true",
        default=False,
        help="tar top-level subdirectories first, then compress them",
    )
    sub_0.add_argument("--threads", type=int, default=4, help="threads per file for the lzma_mt backend (default: 4)")
    sub_0.add_argument("-w", "--workers", type=int, default=0, help="parallel worker processes (default: auto)")
    sub_0.add_argument(
        "-k", "--keep-original", action="store_true", default=False, help="keep original files after compression"
    )
    sub_0.add_argument(
        "--overwrite", action="store_true", default=False, help="overwrite existing outputs instead of skipping them"
    )
    sub_0.add_argument(
        "--extreme", action="store_true", default=False, help="enable LZMA PRESET_EXTREME (slower, slightly smaller)"
    )
    sub_0.add_argument(
        "--only-if-smaller",
        action="store_true",
        default=False,
        help="discard the archive when it does not shrink the file",
    )
    sub_0.add_argument(
        "--min-size", type=int, default=MIN_SIZE_DEFAULT, help="only compress files of at least this many bytes"
    )
    sub_0.add_argument(
        "-e", "--ext", action="append", default=[], help="compress only files with these extensions (e.g. txt log)"
    )
    sub_0.add_argument("--exclude", action="append", default=[], help="exclude paths containing these substrings")
    sub_0.add_argument(
        "--include-media",
        action="store_true",
        default=False,
        help="also compress media/binary files (jpg, mp4, pdf, ...)",
    )
    sub_0.add_argument(
        "--no-skip-compressed",
        action="store_true",
        default=False,
        help="also compress foreign archives (own outputs stay skipped)",
    )
    sub_0.add_argument(
        "--out", type=Path, default=None, help="write archives into this directory (relative paths preserved)"
    )
    sub_0.add_argument(
        "--report", choices=["plain", "rich", "auto"], default="auto", help="summary renderer (default: auto)"
    )
    sub_0.add_argument("--dry-run", action="store_true", default=False, help="show what would happen")
    sub_0.add_argument("-v", "--verbose", action="store_true", default=False, help="chatty output")
    sub_0.set_defaults(handler=_cmd_compress)
    sub_1 = subparsers.add_parser("decompress", help="decompress archives recursively")
    sub_1.add_argument(
        "roots",
        nargs="*",
        default=["."],
        help="file(s) and/or director(y/ies) to process (default: current directory, recursive)",
    )
    sub_1.add_argument(
        "-k", "--keep-original", action="store_true", default=False, help="keep the archive files after decompression"
    )
    sub_1.add_argument(
        "--no-extract-tar",
        action="store_true",
        default=False,
        help="turn .tar.xz into .tar files instead of extracting them",
    )
    sub_1.add_argument(
        "--overwrite", action="store_true", default=False, help="overwrite existing outputs instead of skipping them"
    )
    sub_1.add_argument("-w", "--workers", type=int, default=0, help="parallel worker processes (default: auto)")
    sub_1.add_argument("--exclude", action="append", default=[], help="exclude paths containing these substrings")
    sub_1.add_argument(
        "--out", type=Path, default=None, help="write results into this directory (relative paths preserved)"
    )
    sub_1.add_argument(
        "--report", choices=["plain", "rich", "auto"], default="auto", help="summary renderer (default: auto)"
    )
    sub_1.add_argument("--dry-run", action="store_true", default=False, help="show what would happen")
    sub_1.add_argument("-v", "--verbose", action="store_true", default=False, help="chatty output")
    sub_1.set_defaults(handler=_cmd_decompress)
    sub_2 = subparsers.add_parser("archive", help="verified .tar.xz per top-level subdirectory")
    sub_2.add_argument(
        "roots", nargs="*", default=["."], help="director(y/ies) containing subdirs (default: current directory)"
    )
    sub_2.add_argument("-p", "--preset", type=int, choices=range(10), default=9, help="xz preset (default: 9)")
    sub_2.add_argument("-w", "--workers", type=int, default=0, help="parallel worker processes (default: auto)")
    sub_2.add_argument(
        "-k", "--keep-original", action="store_true", default=False, help="keep source directories after archiving"
    )
    sub_2.add_argument("--no-verify", action="store_true", default=False, help="skip the read-back verification pass")
    sub_2.add_argument("-v", "--verbose", action="store_true", default=False, help="chatty output")
    sub_2.set_defaults(handler=_cmd_archive)
    sub_3 = subparsers.add_parser("pack", help="pack one directory into ../<name>.tar.xz")
    sub_3.add_argument("roots", nargs="*", default=["."], help="director(y/ies) to pack (default: current directory)")
    sub_3.add_argument(
        "-p",
        "--preset",
        type=int,
        choices=range(10),
        default=6,
        help="xz preset (default: 6, as in the original ptrr.py)",
    )
    sub_3.add_argument("-v", "--verbose", action="store_true", default=False, help="chatty output")
    sub_3.set_defaults(handler=_cmd_pack)
    return parser


def _configure_logging(verbose: bool) -> None:
    """Route xztool logs to stderr (results stay on stdout)."""
    logger.remove()
    level = "DEBUG" if verbose else "INFO"
    logger.add(sys.stderr, level=level, format="<level>{level: <1.1}</level> {message}")


def _cmd_compress(args: argparse.Namespace) -> int:
    """Implement the ``compress`` subcommand (one pass per input path)."""
    status = 0
    for raw in args.roots:
        status = _compress_root(Path(raw).expanduser().resolve(), args) or status
    return status


def _compress_root(root: Path, args: argparse.Namespace) -> int:
    """Run the compress flow for one input path (file or directory)."""
    if not root.is_dir() and not root.is_file():
        LOG.error("not a directory: %s", root)
        return 1
    if args.no_skip_compressed:
        skip: frozenset[str] = OWN_OUTPUT_EXTS
    else:
        merged = set(ARCHIVE_EXTS)
        if not args.include_media:
            merged |= MEDIA_EXTS
        skip = frozenset(merged)
    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)
    opts = Options(
        root=root,
        backend=args.backend,
        preset=args.preset,
        threads=args.threads,
        workers=args.workers,
        keep_original=args.keep_original,
        dry_run=args.dry_run,
        verbose=args.verbose,
        overwrite=args.overwrite,
        extreme=args.extreme,
        only_if_smaller=args.only_if_smaller,
        min_size=args.min_size,
        only_exts=_normalize_exts(args.ext),
        skip_exts=skip,
        exclude=tuple(args.exclude),
        out_dir=args.out,
        report=args.report,
    )
    started = time.perf_counter()
    if args.dry_run:
        print("[dry-run mode - no files will be modified]")
    if args.tar_subdirs and root.is_dir():
        results = run_tar_subdirs_then_compress(root, opts)
    else:
        if args.tar_subdirs:
            LOG.warning("--tar-subdirs ignored for a file input: %s", root)
        results = run_file_compression(root, opts)
    report_file_results(results, root, mode="compress", elapsed=time.perf_counter() - started, report=opts.report)
    return 1 if any(r.status == "error" for r in results) else 0


def _cmd_decompress(args: argparse.Namespace) -> int:
    """Implement the ``decompress`` subcommand (one pass per input path)."""
    status = 0
    for raw in args.roots:
        status = _decompress_root(Path(raw).expanduser().resolve(), args) or status
    return status


def _decompress_root(root: Path, args: argparse.Namespace) -> int:
    """Run the decompress flow for one input path (file or directory)."""
    if not root.is_dir() and not root.is_file():
        LOG.error("not a directory: %s", root)
        return 1
    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)
    opts = Options(
        root=root,
        keep_original=args.keep_original,
        dry_run=args.dry_run,
        verbose=args.verbose,
        overwrite=args.overwrite,
        workers=args.workers,
        exclude=tuple(args.exclude),
        extract_tar=not args.no_extract_tar,
        out_dir=args.out,
        report=args.report,
    )
    started = time.perf_counter()
    if args.dry_run:
        print("[dry-run mode - no files will be modified]")
    results = run_file_decompression(root, opts)
    report_file_results(results, root, mode="decompress", elapsed=time.perf_counter() - started, report=opts.report)
    return 1 if any(r.status == "error" for r in results) else 0


def _cmd_archive(args: argparse.Namespace) -> int:
    """Implement the ``archive`` subcommand (one pass per input path)."""
    status = 0
    for raw in args.roots:
        root = Path(raw).expanduser().resolve()
        if not root.is_dir():
            LOG.error("not a directory: %s", root)
            status = 1
            continue
        opts = Options(
            root=root,
            preset=args.preset,
            workers=args.workers,
            keep_original=args.keep_original,
            verify=not args.no_verify,
            verbose=args.verbose,
        )
        results = archive_subdirectories(root, opts)
        if not all(r.success for r in results):
            status = 1
    return status


def _cmd_pack(args: argparse.Namespace) -> int:
    """Implement the ``pack`` subcommand (one pass per input path)."""
    status = 0
    for raw in args.roots:
        root = Path(raw).expanduser().resolve()
        opts = Options(root=root, preset=args.preset, verbose=args.verbose)
        try:
            archive = pack_directory(root, opts)
        except Exception as exc:  # noqa: BLE001 - single fatal error for pack
            LOG.error("pack failed: %s", exc)
            status = 1
            continue
        print(f"✅ packed {root.name}/ -> {archive} ({human_size(archive.stat().st_size)})")
    return status


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; returns the process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(getattr(args, "verbose", False))
    handler: Callable[[Any], int] = args.handler
    try:
        return handler(args)
    except KeyboardInterrupt:
        print("\nInterrupted by user", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
