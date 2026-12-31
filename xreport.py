#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: xreport.py -- "xreport", a unified archive scanner and
uncompressed-size reporter CLI with two subcommands (scan: detect archives, check
integrity, report sizes, optionally auto-extract; sizes: accurately measure
uncompressed sizes and disk headroom); single-file tool for Linux/Termux (shebang
'#!/data/data/com.termux/files/usr/bin/env python'), Python 3.11+.

PURPOSE & SCOPE
- scan walks files, detects known archive extensions (longest-suffix match), analyzes
  each archive (extracted size, file count, integrity), prints a colorized report and
  can auto-extract everything into an "extracted_archives" directory.
- sizes walks files, dispatches per-extension handlers that decompress and count bytes
  exactly, prints a table plus totals and free-disk-space warnings.
- Hard imports: from dh import SKIP_DIRS, atomic_write (shared utility module;
  atomic_write(path, data_bytes) writes bytes atomically; SKIP_DIRS is a set of
  directory names to prune) and from loguru import logger.
- Optional third-party modules, each imported in try/except and set to None when
  missing: py7zr, pylzma (via importlib), zstandard as zstd, lz4.frame as lz4_frame,
  snappy, brotli. Every use site must handle the None case.

FUNCTIONAL REQUIREMENTS
- Logging setup at import time: logger.remove(); logger.add(sys.stderr,
  level=os.environ.get("LOGURU_LEVEL", "INFO"), format "<green>{time:HH:mm:ss}</green>
  | <level>{level: <8}</level> | <level>{message}</level>").
- Exact argparse surface (build_parser, prog "xreport", description "Unified archive
  scanner and uncompressed-size reporter.", subparsers dest "command", not required):
  scan -- paths (nargs="*", default current directory recursive), -a/--auto-extract-all
  (store_true, extract into <dir>/extracted_archives), -t/--test-integrity (store_true,
  actually prints the ASCII banner), -v/--verbose (detail line per archive), -j/--json
  (JSON output); sizes -- paths (nargs="*").
- main(argv: Iterable[str] | None = None) -> int: default argv is sys.argv[1:]; when
  the first argument is not one of "scan", "sizes", "--help" (or there are no args),
  prepend "scan"; after parsing, a namespace without func prints help and returns 2,
  else calls args.func(args) (subcommand dispatch via set_defaults lambdas that map
  empty paths lists to ["."]).
- scan behaviour (_scan_one): resolve the path; a file scans just itself, a directory
  scans every file below it (via _scandir_glob recursive). --json prints
  json.dumps(results, indent=2) of analyze_archive dicts for detected archives only
  and returns 0. Text mode prints "\x1b[38;5;39mScanning directory recursively:
  \x1b[0m {root}", the optional ASCII-art banner (green, containing "[ INTEGRITY
  VALIDATION & EXTRACTED SIZE SCANNER v1.4.2 ]"), optional verbose per-archive lines
  "->Found:{filename}|Type:{archive_type}|Comp:{fsz(comp)}->Ext:{fsz(ext)}|" plus
  green [PASS] or red [FAIL], a 40-dash rule, a bold-white header row with columns
  FILENAME(<32) ARCHIVE TYPE(<26) COMPRESSED(<12) EXTRACTED(<12) INTEGRITY(<10),
  one row per archive (filename truncated to 31 chars, type to 25, fsz sizes,
  PASSED in green / FAILED in red / SKIP in gray when integrity is None), a 40-equals
  rule, "SUMMARY: Found {n} archive files." (bold cyan), "Total Compressed Size :
  {fsz}", "Total Extracted Size  : {fsz}" (bold green), and when total_comp > 0
  "Overall Expansion      : {ratio:.2f}x ({fsz(diff)} saved)". With -a and results,
  extract every archive into (root if directory else root.parent)/"extracted_archives",
  printing "[-a] Auto-extracting {n} archives into: {dest}" (orange 38;5;214) and per
  archive either "  [check-mark] Extracted {filename} -> {out}" (green, check mark is
  chr(0x2713)) or "  [cross-mark] Failed {filename}: {out}" (red, chr(0x2717)). Always
  returns 0.
- sizes behaviour (_sizes_one): resolve; file scans itself; directory scans sorted
  files; neither prints "Error: {root} is not a directory" and returns 1. Prints
  "Scanning {root}..." plus a blank line, a header via the format
  "{:<30} {:<10} {:>15} {:>15} {:>8}" with labels File, Format, Compressed,
  Uncompressed, Ratio, a 40-dash rule, then one row per matching file: skip paths with
  any component in SKIP_DIRS; match handlers by suffix in SIZE_HANDLERS order; compute
  the exact uncompressed size (or "Error"/"Error" when the handler fails); truncate
  displayed names longer than 30 chars to 27 plus "..."; ratio printed "{r:.2f}x".
  Totals: "Total files: {n}", "Total compressed: {fsz}", "Total uncompressed: {fsz}";
  then shutil.disk_usage(root) (OSError ignored): "Free disk space: {fsz}" and when
  total uncompressed exceeds free space a warning line containing chr(0x26A0) +
  chr(0xFE0F), "WARNING: Not enough space to extract all files! (Shortfall: {fsz})".
  Returns 0.

PUBLIC INTERFACE
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]
  (Iterator, Callable, Iterable from collections.abc): os.scandir-based drop-in for
  Path.glob/Path.rglob with identical pattern semantics -- *, ?, [...] and
  whole-component ** wildcards; dotfiles matched; ** does not descend into symlinked
  directories; component names matched with re.compile(fnmatch.translate(part)).match;
  non-relative patterns raise NotImplementedError("Non-relative patterns are
  unsupported"); empty pattern without recursive raises ValueError
  f"Unacceptable pattern: {pattern!r}"; "**" only as a whole component; recursive
  prepends "**"; trailing "/" matches directories only; listing errors are skipped.
- fsz(n: float) -> str: human-readable size over units B, KB, MB, GB, TB, PB, dividing
  by 1024.0; bytes render as "{int} B", everything else "{value:.2f} {unit}".
- ARCHIVE_TYPES: dict[str, str] mapping every supported extension to a display name:
  .tar "TAR Archive (.tar)"; .tar.gz/.tgz "GZip Tarball"; .tar.xz/.txz "XZ Tarball";
  .tar.bz2/.tbz2 "BZip2 Tarball"; .tar.lz4 "LZ4 Tarball"; .tar.zst/.tzst "Zstandard
  Tarball"; .tar.br "Brotli Tarball"; .tar.7z "7-Zip Tarball"; .tar.bz3 "BZip3
  Tarball"; .tar.snappy "Snappy Tarball"; .zip "ZIP Archive"; .whl "Python Wheel";
  .7z "7-Zip Archive"; .snappy "Snappy Stream"; .zst "Zstandard Stream"; .gz "GZip
  Stream"; .bz3 "BZip3 Stream"; .bz2 "BZip2 Stream"; .xz "XZ Compressed"; .br
  "Brotli Stream"; .lz4 "LZ4 Frame" (each with the extension in the name).
  _SORTED_EXTS: tuple of the keys sorted by length descending.
- detect_archive(path: Path) -> tuple[str | None, str | None]: lowercase name matched
  against _SORTED_EXTS via endswith; (None, None) when no match.
- _gzip_stream_size(path: Path) -> int: read the last 4 bytes and interpret
  little-endian (gzip ISIZE trailer); any failure falls back to int(size * 2.8).
- _zstd_frame_size(path: Path) -> int: read a 1024-byte head, read frame parameters
  via zstd.get_frame_parameters when available else
  zstd.ZstdDecompressor().frame_parameters, return content_size (or
  uncompressed_size) when positive; otherwise int(size * 3.2).
- analyze_archive(path: Path) -> dict[str, Any] with keys path, filename, ext
  ("unknown" when undetected), archive_type ("Unknown Archive"), compressed_size,
  extracted_size, file_count, ratio (extracted/size, or 1.0 when size is 0),
  integrity (True/False/None), error: .zip/.whl -- zipfile infolist sum of file_size,
  count, integrity = testzip() is None; tar family (extension starting ".tar" or
  .tgz/.txz/.tbz2/.tzst) -- tarfile mode r:* (r:gz/r:bz2/r:xz for the specific
  double extensions), sum member sizes for regular files, count all members,
  integrity True; on tar failure with zstd available and a .tar.zst/.tzst file,
  retry via zstd stream_reader wrapped in tarfile mode "r|*"; otherwise extracted =
  int(size * 3.5), integrity False, error recorded; .7z -- py7zr
  archive_info().uncompressed plus len(getnames()) when available, else pylzma whole-
  file decompress (count 1), else extracted = int(size * 4.1) with error "7z
  extraction modules failed"; .gz -- _gzip_stream_size, count 1; .zst --
  _zstd_frame_size, count 1; .bz2/.xz/.lz4/.br/.snappy/.bz3/.tar.bz3/.tar.snappy --
  estimate via ratios {".bz2": 2.9, ".xz": 3.8, ".lz4": 2.4, ".br": 3.1} default 3.0,
  count 1; anything else int(size * 2.5); an outer exception sets integrity False,
  error text, extracted = size.
- extract_archive(path: Path, dest_root: Path) -> tuple[bool, str]: destination
  dest_root / f"{path.name}_extracted" (mkdir parents, exist_ok). .zip/.whl --
  extractall; tar family -- tarfile r:* with extractall(filter="data") falling back to
  plain extractall on TypeError; .7z -- py7zr extractall(path=dest), else pylzma
  decompress written via atomic_write(dest / path.stem, data); .gz -- gzip-open
  copyfileobj to dest / path.stem; any other detected type -- plain copy to
  dest / f"{name}.decompressed"; exceptions return (False, str(exc)). Success returns
  (True, str(dest)) (or the error string from the pylzma failure path).
- cmd_scan(paths: list[str], auto_extract: bool, banner: bool, verbose: bool,
  as_json: bool) -> int and cmd_sizes(paths: list[str]) -> int: loop over paths
  running _scan_one/_sizes_one, OR-ing the statuses together.
- _count_stream(reader: Any) -> int: sum of 1 MiB (1 << 20) reads until EOF.
- _SizeHandler = Callable[[Path], tuple[int | None, str | None]].
- SIZE_HANDLERS: dict[str, tuple[str, _SizeHandler]] in this order: .zst ("zstd",
  _h_zstd), .xz ("xz", _h_xz), .gz ("gzip", _h_gzip), .bz2 ("bzip2", _h_bz2), .7z
  ("7zip", _h_7z), .zip ("zip", _h_zip), .whl ("wheel", _h_zip), .tar ("tar",
  _h_tar). Handlers: _h_tar sums regular-file member sizes (tarfile r:*); _h_zstd
  returns (None, "zstandard not installed") without the module, else frame-parameter
  content size or a streamed count via ZstdDecompressor().stream_reader over a
  32-byte head probe; _h_xz/_h_gzip/_h_bz2 count lzma.open/gzip.open/bz2.open
  streams; _h_7z sums py7zr list() uncompressed sizes, falls back to pylzma
  decompress length, else (None, "py7zr and pylzma not installed or failed"); _h_zip
  sums infolist file sizes. Every handler returns (None, str(exc)) on exceptions.
- build_parser() -> argparse.ArgumentParser and main(argv: Iterable[str] | None =
  None) -> int as described above.
- Guard "if __name__ == '__main__': raise SystemExit(main())".

ARCHITECTURE & ALGORITHMS
- Extension dispatch everywhere: scan matches ARCHIVE_TYPES suffixes longest-first;
  sizes matches SIZE_HANDLERS suffixes in dict order (so .tar.gz hits ".gz" but a
  plain .tar hits ".tar").
- Exact measurement (sizes) decompresses fully in 1 MiB chunks; scan uses cheap
  metadata when available and documented ratio estimates (2.4x-4.1x) otherwise.
- The gzip ISIZE trailer (last 4 bytes, little-endian) is the fast path for .gz.
- stdlib: argparse, bz2, gzip, importlib, json, lzma, os, pathlib, re, shutil, sys,
  tarfile (imported lazily inside analyze_archive/extract_archive/_h_tar), zipfile;
  fnmatch.translate for glob matching.
- Subcommand dispatch via parser set_defaults(func=lambda args: ...) so main stays a
  thin shim.

EDGE CASES & ERROR HANDLING
- Missing optional decompressors never crash: each handler/analyze branch degrades to
  an estimate (scan) or an "Error" table cell (sizes).
- Corrupt archives: scan records integrity False with the error text; sizes shows
  "Error"; extraction failures are reported per archive without aborting the loop.
- tarfile extractall uses filter="data" when the Python version supports it.
- Paths under SKIP_DIRS are skipped only by the sizes scan.
- A scan path that is neither file nor directory prints an error and returns 1
  (sizes); scan always returns 0.

NON-FUNCTIONAL
- Deterministic output ordering: directory scans are sorted for sizes; scan uses the
  _scandir_glob walk order.
- Streaming decompression bounded to 1 MiB chunks -- no whole-file buffering except
  the pylzma fallbacks.
- ANSI colors are emitted unconditionally (no tty detection); LOGURU_LEVEL env var
  controls the stderr log level."""

from __future__ import annotations
import argparse
import bz2
from collections.abc import Callable, Iterable, Iterator
from fnmatch import translate
import gzip
import importlib
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Any
import zipfile

from dh import SKIP_DIRS, atomic_write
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

try:
    import py7zr
except ImportError:
    py7zr = None
try:
    pylzma: Any = importlib.import_module("pylzma")
except ImportError:
    pylzma = None
try:
    import zstandard as zstd
except ImportError:
    zstd = None
try:
    import lz4.frame as lz4_frame
except ImportError:
    lz4_frame = None
try:
    import snappy
except ImportError:
    snappy = None
try:
    import brotli
except ImportError:
    brotli = None


def fsz(n: float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(n) < 1024.0 or unit == "PB":
            return f"{int(n)} B" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024.0
    return f"{n:.2f} PB"


ARCHIVE_TYPES: dict[str, str] = {
    ".tar": "TAR Archive (.tar)",
    ".tar.gz": "GZip Tarball (.tar.gz)",
    ".tgz": "GZip Tarball (.tgz)",
    ".tar.xz": "XZ Tarball (.tar.xz)",
    ".txz": "XZ Tarball (.txz)",
    ".tar.bz2": "BZip2 Tarball (.tar.bz2)",
    ".tbz2": "BZip2 Tarball (.tbz2)",
    ".tar.lz4": "LZ4 Tarball (.tar.lz4)",
    ".tar.zst": "Zstandard Tarball (.tar.zst)",
    ".tzst": "Zstandard Tarball (.tzst)",
    ".tar.br": "Brotli Tarball (.tar.br)",
    ".tar.7z": "7-Zip Tarball (.tar.7z)",
    ".tar.bz3": "BZip3 Tarball (.tar.bz3)",
    ".tar.snappy": "Snappy Tarball (.tar.snappy)",
    ".zip": "ZIP Archive (.zip)",
    ".whl": "Python Wheel (.whl)",
    ".7z": "7-Zip Archive (.7z)",
    ".snappy": "Snappy Stream (.snappy)",
    ".zst": "Zstandard Stream (.zst)",
    ".gz": "GZip Stream (.gz)",
    ".bz3": "BZip3 Stream (.bz3)",
    ".bz2": "BZip2 Stream (.bz2)",
    ".xz": "XZ Compressed (.xz)",
    ".br": "Brotli Stream (.br)",
    ".lz4": "LZ4 Frame (.lz4)",
}
_SORTED_EXTS: tuple[str, ...] = tuple(sorted(ARCHIVE_TYPES, key=len, reverse=True))


def detect_archive(path: Path) -> tuple[str | None, str | None]:
    "Detect archive."
    name: str = path.name.lower()
    for ext in _SORTED_EXTS:
        if name.endswith(ext):
            return ext, ARCHIVE_TYPES[ext]
    return None, None


def _gzip_stream_size(path: Path) -> int:
    try:
        with open(path, "rb") as f:
            f.seek(-4, os.SEEK_END)
            return int.from_bytes(f.read(4), "little")
    except Exception:
        return int(path.stat().st_size * 2.8)


def _zstd_frame_size(path: Path) -> int:
    if zstd is not None:
        try:
            with open(path, "rb") as f:
                head: bytes = f.read(1024)
            params: Any = (
                zstd.get_frame_parameters(head)
                if hasattr(zstd, "get_frame_parameters")
                else zstd.ZstdDecompressor().frame_parameters(head)
            )
            size: int = getattr(params, "content_size", 0) or getattr(params, "uncompressed_size", 0)
            if size and size > 0:
                return int(size)
        except Exception:
            pass
    return int(path.stat().st_size * 3.2)


def analyze_archive(path: Path) -> dict[str, Any]:
    """Analyze archive."""
    import tarfile

    ext: str | None
    desc: str | None
    ext, desc = detect_archive(path)
    size: int = path.stat().st_size
    extracted: int = 0
    count: int = 0
    integrity: bool | None = None
    err: str = ""
    try:
        if ext in (".zip", ".whl"):
            with zipfile.ZipFile(path, "r") as zf:
                infos: list[zipfile.ZipInfo] = zf.infolist()
                extracted = sum(i.file_size for i in infos)
                count = len(infos)
                integrity = zf.testzip() is None
        elif ext and (ext.startswith(".tar") or ext in (".tgz", ".txz", ".tbz2", ".tzst")):
            mode: str = "r:*"
            if ext in (".tar.gz", ".tgz"):
                mode = "r:gz"
            elif ext in (".tar.bz2", ".tbz2"):
                mode = "r:bz2"
            elif ext in (".tar.xz", ".txz"):
                mode = "r:xz"
            try:
                with tarfile.open(path, mode) as tf:
                    for m in tf:
                        if m.isfile():
                            extracted += m.size
                        count += 1
                    integrity = True
            except Exception as te:
                if zstd is not None and ext in (".tar.zst", ".tzst"):
                    dec: Any = zstd.ZstdDecompressor()
                    with open(path, "rb") as f, dec.stream_reader(f) as sr, tarfile.open(fileobj=sr, mode="r|*") as tf:
                        for m in tf:
                            if m.isfile():
                                extracted += m.size
                            count += 1
                        integrity = True
                else:
                    extracted = int(size * 3.5)
                    integrity, err = False, str(te)
        elif ext == ".7z":
            success: bool = False
            if py7zr is not None:
                try:
                    with py7zr.SevenZipFile(path, "r") as sz:
                        extracted = sz.archive_info().uncompressed
                        count = len(sz.getnames())
                        integrity = True
                        success = True
                except Exception:
                    pass
            if not success and pylzma is not None:
                try:
                    with open(path, "rb") as f:
                        data: bytes = f.read()
                    dec_data: bytes = pylzma.decompress(data)
                    extracted = len(dec_data)
                    count = 1
                    integrity = True
                    success = True
                except Exception as pve:
                    err = str(pve)
            if not success:
                extracted, integrity, err = (int(size * 4.1), False, err or "7z extraction modules failed")
        elif ext == ".gz":
            extracted, count, integrity = _gzip_stream_size(path), 1, True
        elif ext == ".zst":
            extracted, count, integrity = _zstd_frame_size(path), 1, True
        elif ext in (".bz2", ".xz", ".lz4", ".br", ".snappy", ".bz3", ".tar.bz3", ".tar.snappy"):
            ratios: dict[str, float] = {".bz2": 2.9, ".xz": 3.8, ".lz4": 2.4, ".br": 3.1}
            extracted = int(size * ratios.get(ext, 3.0))
            count, integrity = 1, True
        else:
            extracted, count, integrity = int(size * 2.5), 1, True
    except Exception as e:
        integrity, err, extracted = False, str(e), size
    return {
        "path": str(path),
        "filename": path.name,
        "ext": ext or "unknown",
        "archive_type": desc or "Unknown Archive",
        "compressed_size": size,
        "extracted_size": extracted,
        "file_count": count,
        "ratio": extracted / size if size > 0 else 1.0,
        "integrity": integrity,
        "error": err,
    }


def extract_archive(path: Path, dest_root: Path) -> tuple[bool, str]:
    "Extract archive."
    import tarfile

    ext: str | None
    ext, _ = detect_archive(path)
    dest: Path = dest_root / f"{path.name}_extracted"
    dest.mkdir(parents=True, exist_ok=True)
    try:
        if ext in (".zip", ".whl"):
            with zipfile.ZipFile(path, "r") as zf:
                zf.extractall(dest)
            return True, str(dest)
        if ext and (ext.startswith(".tar") or ext in (".tgz", ".txz", ".tbz2", ".tzst")):
            with tarfile.open(path, "r:*") as tf:
                try:
                    tf.extractall(dest, filter="data")
                except TypeError:
                    tf.extractall(dest)
            return True, str(dest)
        if ext == ".7z":
            extracted_ok: bool = False
            if py7zr is not None:
                try:
                    with py7zr.SevenZipFile(path, "r") as sz:
                        sz.extractall(path=dest)
                    extracted_ok = True
                except Exception:
                    pass
            if not extracted_ok and pylzma is not None:
                try:
                    with open(path, "rb") as f:
                        data: bytes = f.read()
                    dec_data: bytes = pylzma.decompress(data)
                    out_file: Path = dest / path.stem
                    atomic_write(out_file, dec_data)
                    extracted_ok = True
                except Exception as pve:
                    return False, str(pve)
            if extracted_ok:
                return True, str(dest)
            return False, "py7zr and pylzma failed to extract"
        if ext == ".gz":
            out: Path = dest / path.stem
            with gzip.open(path, "rb") as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            return True, str(dest)
        shutil.copyfile(path, dest / f"{path.name}.decompressed")
        return True, str(dest)
    except Exception as e:
        return False, str(e)


def cmd_scan(paths: list[str], auto_extract: bool, banner: bool, verbose: bool, as_json: bool) -> int:
    """Run the scan subcommand (one scan per input path)."""
    status: int = 0
    for raw in paths:
        status = _scan_one(raw, auto_extract, banner, verbose, as_json) or status
    return status


def _scan_one(directory: str, auto_extract: bool, banner: bool, verbose: bool, as_json: bool) -> int:
    """Scan one file or directory for archives."""
    root: Path = Path(directory).resolve()
    scan_files: list[Path] = (
        [root] if root.is_file() else [p for p in _scandir_glob(root, "*", recursive=True) if p.is_file()]
    )
    if as_json:
        results: list[dict[str, Any]] = [analyze_archive(p) for p in scan_files if detect_archive(p)[0]]
        print(json.dumps(results, indent=2))
        return 0
    print(f"\x1b[38;5;39mScanning directory recursively:\x1b[0m {root}")
    if banner:
        print(
            "\x1b[38;5;82m\n    ___                 __     _                  _____\n   / _ | ___________ / /_    (_)_  _____  / ___/______ ____  ___ ____\n  / __ |/ __/ __/ -_) __/   / / _ \\/ ___/ / /__/ __/ _ `/ _ \\/ -_) __/\n /_/ |_/_/  \\__/\\__/\\__/   /_/\\___/_/     \\___/\\__/\\_,_/ .__/\\__/_/\n                                                       /_/\n  [ INTEGRITY VALIDATION & EXTRACTED SIZE SCANNER v1.4.2 ]\x1b[0m"
        )
    results = []
    for p in scan_files:
        if not detect_archive(p)[0]:
            continue
        info: dict[str, Any] = analyze_archive(p)
        results.append(info)
        if verbose:
            status: str = "\x1b[32m[PASS]\x1b[0m" if info["integrity"] else "\x1b[31m[FAIL]\x1b[0m"
            print(
                f"->Found:{info['filename']}|Type:{info['archive_type']}"
                f"|Comp:{fsz(info['compressed_size'])}"
                f"->Ext:{fsz(info['extracted_size'])}|{status}"
            )
    print("-" * 40)
    print(
        f"\x1b[1;37m{'FILENAME':<32} {'ARCHIVE TYPE':<26} {'COMPRESSED':<12} {'EXTRACTED':<12} {'INTEGRITY':<10}\x1b[0m"
    )
    print("-" * 40)
    total_comp: int = sum(i["compressed_size"] for i in results)
    total_ext: int = sum(i["extracted_size"] for i in results)
    for info in results:
        st: str
        if info["integrity"] is True:
            st = "\x1b[32mPASSED\x1b[0m"
        elif info["integrity"] is False:
            st = "\x1b[31mFAILED\x1b[0m"
        else:
            st = "\x1b[90mSKIP\x1b[0m"
        print(
            f"{info['filename'][:31]:<32} {info['archive_type'][:25]:<26} "
            f"{fsz(info['compressed_size']):<12} "
            f"{fsz(info['extracted_size']):<12} {st}"
        )
    print("=" * 40)
    print(f"\x1b[1;36mSUMMARY:\x1b[0m Found {len(results)} archive files.")
    print(f"Total Compressed Size : {fsz(total_comp)}")
    print(f"Total Extracted Size  : \x1b[1;32m{fsz(total_ext)}\x1b[0m")
    if total_comp > 0:
        print(f"Overall Expansion      : {total_ext / total_comp:.2f}x ({fsz(total_ext - total_comp)} saved)")
    if auto_extract and results:
        dest_root: Path = (root if root.is_dir() else root.parent) / "extracted_archives"
        print(f"\n\x1b[38;5;214m[-a] Auto-extracting {len(results)} archives into:\x1b[0m {dest_root}")
        for info in results:
            ok: bool
            out: str
            ok, out = extract_archive(Path(info["path"]), dest_root)
            if ok:
                print(f"  \x1b[32m[\u2713]\x1b[0m Extracted {info['filename']} -> {out}")
            else:
                print(f"  \x1b[31m[\u2717]\x1b[0m Failed {info['filename']}: {out}")
    return 0


def _count_stream(reader: Any) -> int:
    total: int = 0
    while True:
        chunk: bytes = reader.read(1 << 20)
        if not chunk:
            break
        total += len(chunk)
    return total


_SizeHandler = Callable[[Path], tuple[int | None, str | None]]


def _h_tar(path: Path) -> tuple[int | None, str | None]:
    import tarfile

    try:
        with tarfile.open(path, "r:*") as tf:
            sz_sum: int = 0
            for m in tf:
                if m.isfile():
                    sz_sum += m.size
            return sz_sum, None
    except Exception as e:
        return None, str(e)


def _h_zstd(path: Path) -> tuple[int | None, str | None]:
    if zstd is None:
        return None, "zstandard not installed"
    try:
        with open(path, "rb") as f:
            head: bytes = f.read(32)
            dec: Any = zstd.ZstdDecompressor()
            params: Any = (
                zstd.get_frame_parameters(head) if hasattr(zstd, "get_frame_parameters") else dec.frame_parameters(head)
            )
            size: int = getattr(params, "content_size", 0) or getattr(params, "uncompressed_size", 0)
            if size:
                return int(size), None
            f.seek(0)
            return _count_stream(dec.stream_reader(f)), None
    except Exception as e:
        return None, str(e)


def _h_xz(path: Path) -> tuple[int | None, str | None]:
    try:
        with lzma.open(path, "rb") as f:
            return _count_stream(f), None
    except Exception as e:
        return None, str(e)


def _h_gzip(path: Path) -> tuple[int | None, str | None]:
    try:
        with gzip.open(path, "rb") as f:
            return _count_stream(f), None
    except Exception as e:
        return None, str(e)


def _h_bz2(path: Path) -> tuple[int | None, str | None]:
    try:
        with bz2.open(path, "rb") as f:
            return _count_stream(f), None
    except Exception as e:
        return None, str(e)


def _h_7z(path: Path) -> tuple[int | None, str | None]:
    if py7zr is not None:
        try:
            with py7zr.SevenZipFile(path, "r") as z:
                return (sum(f.uncompressed for f in z.list() if f.uncompressed is not None), None)
        except Exception:
            pass
    if pylzma is not None:
        try:
            with open(path, "rb") as f:
                data: bytes = f.read()
            dec_data: bytes = pylzma.decompress(data)
            return len(dec_data), None
        except Exception as e:
            return None, str(e)
    return None, "py7zr and pylzma not installed or failed"


def _h_zip(path: Path) -> tuple[int | None, str | None]:
    try:
        with zipfile.ZipFile(path, "r") as z:
            return sum(i.file_size for i in z.infolist()), None
    except Exception as e:
        return None, str(e)


SIZE_HANDLERS: dict[str, tuple[str, _SizeHandler]] = {
    ".zst": ("zstd", _h_zstd),
    ".xz": ("xz", _h_xz),
    ".gz": ("gzip", _h_gzip),
    ".bz2": ("bzip2", _h_bz2),
    ".7z": ("7zip", _h_7z),
    ".zip": ("zip", _h_zip),
    ".whl": ("wheel", _h_zip),
    ".tar": ("tar", _h_tar),
}


def cmd_sizes(paths: list[str]) -> int:
    """Run the sizes subcommand (one report per input path)."""
    status: int = 0
    for raw in paths:
        status = _sizes_one(raw) or status
    return status


def _sizes_one(directory: str) -> int:
    """Report uncompressed sizes for one file or directory."""
    root: Path = Path(directory).resolve()
    if root.is_file():
        scan_files: list[Path] = [root]
    elif root.is_dir():
        scan_files = [p for p in sorted(_scandir_glob(root, "*", recursive=True)) if p.is_file()]
    else:
        print(f"Error: {root} is not a directory")
        return 1
    print(f"Scanning {root}...\n")
    fmt: str = "{:<30} {:<10} {:>15} {:>15} {:>8}"
    print(fmt.format("File", "Format", "Compressed", "Uncompressed", "Ratio"))
    print("-" * 40)
    count: int = 0
    total_comp: int = 0
    total_uncomp: int = 0
    for p in scan_files:
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        handler: tuple[str, _SizeHandler] | None = next(
            ((name, fn) for ext, (name, fn) in SIZE_HANDLERS.items() if p.name.endswith(ext)), None
        )
        if handler is None:
            continue
        name: str
        fn: _SizeHandler
        name, fn = handler
        size: int = p.stat().st_size
        uncomp: int | None
        _err: str | None
        uncomp, _err = fn(p)
        count += 1
        total_comp += size
        if uncomp is not None:
            total_uncomp += uncomp
            ratio: float = uncomp / size if size > 0 else 0.0
            ratio_s: str = f"{ratio:.2f}x"
            size_s: str = fsz(uncomp)
        else:
            ratio_s = "Error"
            size_s = "Error"
        display: str = p.name[:27] + "..." if len(p.name) > 30 else p.name
        print(fmt.format(display, name, fsz(size), size_s, ratio_s))
    print("-" * 40)
    print(f"Total files: {count}")
    print(f"Total compressed: {fsz(total_comp)}")
    print(f"Total uncompressed: {fsz(total_uncomp)}")
    try:
        _, _, free = shutil.disk_usage(root)
        print(f"Free disk space: {fsz(free)}")
        if total_uncomp > free:
            shortfall: int = total_uncomp - free
            print(f"\n\u26a0\ufe0f  WARNING: Not enough space to extract all files! (Shortfall: {fsz(shortfall)})")
    except OSError:
        pass
    return 0


def build_parser() -> argparse.ArgumentParser:
    "Build parser."
    parser = argparse.ArgumentParser(
        prog="xreport", description="Unified archive scanner and uncompressed-size reporter."
    )
    sub: argparse._SubParsersAction[Any] = parser.add_subparsers(dest="command")
    sp_scan: argparse.ArgumentParser = sub.add_parser(
        "scan", help="Full archive scan with integrity check + auto-extract (≈ xreport.py / xreport2.py)."
    )
    sp_scan.add_argument(
        "paths", nargs="*", help="File(s) and/or director(y/ies) to scan (default: current directory, recursive)."
    )
    sp_scan.add_argument(
        "-a",
        "--auto-extract-all",
        action="store_true",
        help="Extract every discovered archive into <dir>/extracted_archives.",
    )
    sp_scan.add_argument(
        "-t",
        "--test-integrity",
        action="store_true",
        help="Print the ASCII banner at the start of the scan (preserved from the original scripts).",
    )
    sp_scan.add_argument(
        "-v", "--verbose", action="store_true", help="Print a detail line for every archive as it is analysed."
    )
    sp_scan.add_argument("-j", "--json", action="store_true", help="Emit the scan result as JSON and exit.")
    sp_scan.set_defaults(
        func=lambda a: cmd_scan(list(a.paths) or ["."], a.auto_extract_all, a.test_integrity, a.verbose, a.json)
    )
    sp_sizes: argparse.ArgumentParser = sub.add_parser(
        "sizes", help="Report *accurately measured* uncompressed sizes and disk-space headroom (≈ zreport.py)."
    )
    sp_sizes.add_argument(
        "paths", nargs="*", help="File(s) and/or director(y/ies) to scan (default: current directory, recursive)."
    )
    sp_sizes.set_defaults(func=lambda a: cmd_sizes(list(a.paths) or ["."]))
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    "Run the command-line interface."
    argv_list: list[str] = list(sys.argv[1:] if argv is None else argv)
    known: set[str] = {"scan", "sizes", "--help"}
    if not argv_list or argv_list[0] not in known:
        argv_list = ["scan", *argv_list]
    parser: argparse.ArgumentParser = build_parser()
    args: argparse.Namespace = parser.parse_args(argv_list)
    if not hasattr(args, "func"):
        parser.print_help()
        return 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
