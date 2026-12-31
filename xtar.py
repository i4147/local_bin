#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: xtar.py, a CLI that extracts supported archives in place
(tar, zip, 7z, zstd, brotli, lz4 variants), deletes each archive after success, and recurses
into nested archives.

PURPOSE & SCOPE
- Scan files/directories (default: recursive scan of the current directory) for supported
  archive suffixes, verify each archive's integrity, extract it next to itself, remove the
  original on success, then recursively extract any archives that appeared among the
  extracted members. Process top-level archives on a 4-worker multiprocessing Pool.
- Hard third-party deps: lz4 (block + frame), py7zr, zstandard, and brotli with the
  fallback "import brotlicffi as brotli" when the brotli import fails; loguru (imported at
  module load: logger.remove() then logger.add(sys.stderr,
  level=os.environ.get("LOGURU_LEVEL", "INFO"), format="<green>{time:HH:mm:ss}</green> |
  <level>{level: <8}</level> | <level>{message}</level>"); no records are emitted during
  normal operation).
- Stdlib: argparse, contextlib.contextmanager, fnmatch.translate, gzip, io, lzma, os, re,
  shutil, sys, tarfile, zipfile, typing (TYPE_CHECKING, Any, BinaryIO, Literal);
  collections.abc Generator/Iterator under `if TYPE_CHECKING:`.
- Shebang (first line above the docstring): the Termux env path
  /data/data/com.termux/files/usr/bin/env followed by "python".

CONSTANTS (exact)
- MAX_WORKERS: int = 4; CHUNK_SIZE: int = 1024 * 1024.
- SUFFIX_TYPES: ordered tuple mapping suffix -> type (first match wins, comparison on the
  lowercased file name with str.endswith): ".tar.gz"->"gz", ".tgz"->"gz", ".tar.xz"->"xz",
  ".tar.zst"->"tar.zst", ".tar.br"->"tar.br", ".tar.bz2"->"bz2", ".tar.lz4"->"tar.lz4",
  ".tar.7z"->"7z", ".tar"->"tar", ".zip"->"zip", ".whl"->"zip", ".zst"->"zst", ".br"->"br",
  ".lz4"->"lz4", ".7z"->"7z". SUPPORTED_EXTENSIONS is the set of those suffixes.
- TARFILE_MODES: {"tar": "r:", "gz": "r:gz", "xz": "r:xz", "bz2": "r:bz2"}.
- STREAM_BACKENDS: {"tar.zst": "zstd", "zst": "zstd", "tar.br": "brotli", "br": "brotli",
  "tar.lz4": "lz4", "lz4": "lz4"}.
- RAW_TYPES: frozenset({"zst", "br", "lz4"}) - single-file compressed streams.
- PY7ZR_ERRORS: tuple of py7zr.exceptions attributes named "Py7zrError", "ArchiveError",
  "Bad7zFile" that exist (getattr/hasattr pattern, for version tolerance).
- ARCHIVE_ERRORS: (tarfile.TarError, lzma.LZMAError, gzip.BadGzipFile,
  zipfile.BadZipFile, OSError, EOFError, ValueError, RuntimeError, *PY7ZR_ERRORS,
  zstandard.ZstdError, brotli.error, lz4.block.LZ4BlockError).

PUBLIC INTERFACE (exact)
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  fast os.scandir-based drop-in for Path.glob()/rglob() with identical pattern semantics
  (*, ?, [...]; dotfiles matched; whole-component **; ** never enters symlinked
  directories). Absolute patterns raise NotImplementedError("Non-relative patterns are
  unsupported"); split on "/" dropping empty/"." parts; trailing "/" appends an empty
  part; recursive prepends "**"; non-recursive empty pattern raises
  ValueError(f"Unacceptable pattern: {pattern!r}"); "**" only as a whole component (else
  ValueError "Invalid pattern: '**' can only be an entire path component"); other parts
  matched with re.compile(fnmatch.translate(part)).match; depth-first walk; nothing
  yields when root is not a directory.
- def get_compression_type(path: Path) -> str | None: first matching SUFFIX_TYPES entry
  for the lowercased name, else None.
- class BrotliStreamReader(io.RawIOBase): wraps a binary source with a
  brotli.Decompressor. __init__(source: BinaryIO) keeps the source, a fresh
  Decompressor, an empty bytes buffer, and a finished flag. readable() -> True. _fill()
  reads CHUNK_SIZE from the source; on EOF with an unfinished decompressor raise
  brotli.error("Truncated brotli stream"), else mark finished; otherwise extend the
  buffer with decompressor.process(chunk). read(size: int = -1) -> bytes: negative or
  None size drains until finished and returns everything; otherwise fill until the
  buffer covers size or the stream ends, then return buffer[:size] and keep the rest.
- def zstd_reader(source: BinaryIO) -> BinaryIO: zstandard.ZstdDecompressor().stream_reader
  (source, read_across_frames=True), falling back to stream_reader(source) on TypeError
  for older zstandard versions.
- @contextmanager def decompression_stream(path: Path, compression_type: str) ->
  Generator[Any]: look up STREAM_BACKENDS (unknown -> ValueError
  f"Unsupported stream compression: {compression_type}"). Backend "lz4":
  lz4.frame.open(str(path), "rb") yielded directly. Otherwise open the file "rb" and wrap
  with zstd_reader (zstd) or BrotliStreamReader (brotli); close the reader, then the
  source, in finally.
- @contextmanager def open_tar(path: Path, compression_type: str) ->
  Generator[tarfile.TarFile]: types in TARFILE_MODES open via tarfile.open(path, mode);
  every other type goes through decompression_stream and
  tarfile.open(fileobj=reader, mode="r|") (streaming mode).
- def check_integrity(archive_path: Path) -> bool: unknown suffix -> False. "zip" ->
  zipfile.ZipFile(...).testzip() is None. "7z" -> py7zr.SevenZipFile(...).test() then
  True. RAW_TYPES -> drain the decompression stream in CHUNK_SIZE reads. Otherwise
  open_tar and tar.getmembers(). Any ARCHIVE_ERRORS member prints
  f"Integrity check failed for {archive_path.name}: {e}" (stdout) and returns False.
- def scan_archives(directory: Path) -> list[Path]: union over SUPPORTED_EXTENSIONS of
  _scandir_glob(directory, "*" + suffix, recursive=True) keeping files; sorted result.
- def nested_candidates(extract_dir: Path, names: list[str]) -> list[Path]: from the
  given member names keep those that are files inside extract_dir, have a supported
  suffix, and resolve inside extract_dir (Path.is_relative_to of the resolved base);
  sorted.
- def extract_archive(archive_path: Path) -> bool: missing path -> False. Print
  f"Processing: {archive_path.name}". Failed integrity -> print f"Skipping {name}
  (integrity check failed)" and False; unknown suffix -> f"Skipping {name}
  (unsupported format)" and False. Extract into archive_path.parent: "zip" ->
  ZipFile.extractall + namelist(); "7z" -> SevenZipFile.extractall + getnames();
  RAW_TYPES -> decompress to archive_path.with_suffix("") via shutil.copyfileobj (when
  that equals the original name, raise ValueError f"Cannot derive decompressed name for
  {name}"); everything else -> open_tar, tar.extractall(path=..., filter="data"), names
  = file members only. On success unlink the archive (missing_ok), print
  f"Successfully extracted and removed: {name}". Any ARCHIVE_ERRORS prints
  f"Extraction failed for {name}: {e}" and returns False. Finally, recurse:
  extract_archive over nested_candidates(extract_dir, names); then return True.
- def find_archives(directory: str = '.') -> list[Path]: scan_archives(Path(directory)).
- def _build_parser() -> argparse.ArgumentParser: description "Extract supported
  archives; originals are removed after successful extraction."; positional archives
  (nargs="*", type=Path, help "archive file(s) and/or director(ies) to extract;
  directories are scanned recursively; defaults to a recursive scan of the current
  directory").
- def main() -> None: lazy-import multiprocessing.Pool. With positional arguments,
  collect candidates (directory -> scan_archives, file -> itself, missing -> stderr
  f"warning: path not found: {path}") and dedupe+sort by resolved path; without
  arguments use find_archives(). When empty: print "No archive files found or
  specified.", print f"Supported formats: {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
  parser.print_usage(), sys.exit(1). Then print f"Found {len(archives)} archive(s) to
  process", f"Using {MAX_WORKERS} workers", and "-" * 40; run Pool(processes=
  MAX_WORKERS).map(extract_archive, archives); print "-" * 40 and f"Summary:
  {successful} successful, {failed} failed/skipped". Guard:
  raise SystemExit(main()).

EDGE CASES & NON-FUNCTIONAL
- All per-archive progress, skip, and failure messages go to STDOUT; only the missing
  path warning goes to stderr.
- Nested archive extraction happens recursively in the same worker after the parent
  succeeds (depth-first, unbounded nesting); a failed parent never deletes the original
  and never recurses.
- Extraction uses tarfile's filter="data" for tar archives (safe member filtering,
  Python 3.12+); zip/7z use their libraries' extractall.
- ".whl" files are treated as zip; plain ".gz"/".bz2"/".xz" without ".tar" are not in
  the supported set.
- The zstd/brotli/lz4 stream readers make tar extraction streaming (mode "r|"); raw
  single-file types decompress with 1 MiB chunks via shutil.copyfileobj.
- Exit code: 1 only when no archives were found; extraction failures still exit 0
  (reported in the summary line)."""

from __future__ import annotations
import argparse
from contextlib import contextmanager
from fnmatch import translate
import gzip
import io
import lzma
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
from typing import TYPE_CHECKING, Any, BinaryIO, Literal
import zipfile

from loguru import logger
import lz4.block
import lz4.frame
import py7zr
import zstandard


if TYPE_CHECKING:
    from collections.abc import Generator, Iterator


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

try:
    import brotli
except ImportError:
    import brotlicffi as brotli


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


MAX_WORKERS: int = 4
CHUNK_SIZE: int = 1024 * 1024

SUFFIX_TYPES: tuple[tuple[str, str], ...] = (
    (".tar.gz", "gz"),
    (".tgz", "gz"),
    (".tar.xz", "xz"),
    (".tar.zst", "tar.zst"),
    (".tar.br", "tar.br"),
    (".tar.bz2", "bz2"),
    (".tar.lz4", "tar.lz4"),
    (".tar.7z", "7z"),
    (".tar", "tar"),
    (".zip", "zip"),
    (".whl", "zip"),
    (".zst", "zst"),
    (".br", "br"),
    (".lz4", "lz4"),
    (".7z", "7z"),
)
SUPPORTED_EXTENSIONS: set[str] = {suffix for suffix, _ in SUFFIX_TYPES}
TARFILE_MODES: dict[str, Literal["r:", "r:gz", "r:xz", "r:bz2"]] = {
    "tar": "r:",
    "gz": "r:gz",
    "xz": "r:xz",
    "bz2": "r:bz2",
}
STREAM_BACKENDS: dict[str, str] = {
    "tar.zst": "zstd",
    "zst": "zstd",
    "tar.br": "brotli",
    "br": "brotli",
    "tar.lz4": "lz4",
    "lz4": "lz4",
}
RAW_TYPES: frozenset[str] = frozenset({"zst", "br", "lz4"})
PY7ZR_ERRORS: tuple[type[BaseException], ...] = tuple(
    getattr(py7zr.exceptions, name)
    for name in ("Py7zrError", "ArchiveError", "Bad7zFile")
    if hasattr(py7zr.exceptions, name)
)
ARCHIVE_ERRORS: tuple[type[BaseException], ...] = (
    tarfile.TarError,
    lzma.LZMAError,
    gzip.BadGzipFile,
    zipfile.BadZipFile,
    OSError,
    EOFError,
    ValueError,
    RuntimeError,
    *PY7ZR_ERRORS,
    zstandard.ZstdError,
    brotli.error,
    lz4.block.LZ4BlockError,
)


def get_compression_type(path: Path) -> str | None:
    "Return compression type."
    name: str = path.name.lower()
    for suffix, compression_type in SUFFIX_TYPES:
        if name.endswith(suffix):
            return compression_type
    return None


class BrotliStreamReader(io.RawIOBase):
    "Provide a raw I/O stream for decompression."

    def __init__(self, source: BinaryIO) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__()
        self._source: BinaryIO = source
        self._decompressor: brotli.Decompressor = brotli.Decompressor()
        self._buffer: bytes = b""
        self._finished: bool = False

    def readable(self) -> bool:
        """Return whether readable."""
        return True

    def _fill(self) -> None:
        chunk: bytes = self._source.read(CHUNK_SIZE)
        if not chunk:
            if not self._decompressor.is_finished():
                msg = "Truncated brotli stream"
                raise brotli.error(msg)
            self._finished = True
            return
        self._buffer += self._decompressor.process(chunk)

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            while not self._finished:
                self._fill()
            data: bytes = self._buffer
            self._buffer = b""
            return data
        while len(self._buffer) < size and not self._finished:
            self._fill()
        data = self._buffer[:size]
        self._buffer = self._buffer[size:]
        return data


def zstd_reader(source: BinaryIO) -> BinaryIO:
    dctx: zstandard.ZstdDecompressor = zstandard.ZstdDecompressor()
    try:
        return dctx.stream_reader(source, read_across_frames=True)
    except TypeError:
        return dctx.stream_reader(source)


@contextmanager
def decompression_stream(path: Path, compression_type: str) -> Generator[Any]:
    """Yield decompression stream from the supplied input."""
    backend: str | None = STREAM_BACKENDS.get(compression_type)
    if backend is None:
        msg = f"Unsupported stream compression: {compression_type}"
        raise ValueError(msg)
    if backend == "lz4":
        with lz4.frame.open(str(path), "rb") as source:
            yield source
        return
    source: BinaryIO = open(path, "rb")
    try:
        reader: Any = zstd_reader(source) if backend == "zstd" else BrotliStreamReader(source)
        try:
            yield reader
        finally:
            reader.close()
    finally:
        source.close()


@contextmanager
def open_tar(path: Path, compression_type: str) -> Generator[tarfile.TarFile]:
    "Open tar."
    mode = TARFILE_MODES.get(compression_type)
    if mode is not None:
        with tarfile.open(path, mode) as tar:
            yield tar
        return
    with decompression_stream(path, compression_type) as reader, tarfile.open(fileobj=reader, mode="r|") as tar:
        yield tar


def check_integrity(archive_path: Path) -> bool:
    "Check integrity."
    compression_type: str | None = get_compression_type(archive_path)
    if compression_type is None:
        return False
    try:
        if compression_type == "zip":
            with zipfile.ZipFile(archive_path, "r") as zf:
                return zf.testzip() is None
        if compression_type == "7z":
            with py7zr.SevenZipFile(archive_path, mode="r") as z:
                z.test()
            return True
        if compression_type in RAW_TYPES:
            with decompression_stream(archive_path, compression_type) as reader:
                while reader.read(CHUNK_SIZE):
                    pass
            return True
        with open_tar(archive_path, compression_type) as tar:
            tar.getmembers()
        return True
    except ARCHIVE_ERRORS as e:
        print(f"Integrity check failed for {archive_path.name}: {e}")
        return False


def scan_archives(directory: Path) -> list[Path]:
    "Scan archives."
    found: set[Path] = set()
    for pattern in SUPPORTED_EXTENSIONS:
        found.update(path for path in _scandir_glob(directory, f"*{pattern}", recursive=True) if path.is_file())
    return sorted(found)


def nested_candidates(extract_dir: Path, names: list[str]) -> list[Path]:
    base: Path = extract_dir.resolve()
    candidates: set[Path] = set()
    for name in names:
        path: Path = extract_dir / name
        if not path.is_file():
            continue
        if get_compression_type(path) is None:
            continue
        if not path.resolve().is_relative_to(base):
            continue
        candidates.add(path)
    return sorted(candidates)


def extract_archive(archive_path: Path) -> bool:
    "Extract archive."
    archive_path = Path(archive_path)
    if not archive_path.exists():
        return False
    print(f"Processing: {archive_path.name}")
    if not check_integrity(archive_path):
        print(f"Skipping {archive_path.name} (integrity check failed)")
        return False
    compression_type: str | None = get_compression_type(archive_path)
    if compression_type is None:
        print(f"Skipping {archive_path.name} (unsupported format)")
        return False
    extract_dir: Path = archive_path.parent
    names: list[str] = []
    try:
        if compression_type == "zip":
            with zipfile.ZipFile(archive_path, "r") as zf:
                zf.extractall(path=extract_dir)
                names = zf.namelist()
        elif compression_type == "7z":
            with py7zr.SevenZipFile(archive_path, mode="r") as z:
                z.extractall(path=extract_dir)
                names = z.getnames()
        elif compression_type in RAW_TYPES:
            target: Path = archive_path.with_suffix("")
            if target == archive_path:
                msg = f"Cannot derive decompressed name for {archive_path.name}"
                raise ValueError(msg)
            src: BinaryIO
            dst: BinaryIO
            with decompression_stream(archive_path, compression_type) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            names = [target.name]
        else:
            with open_tar(archive_path, compression_type) as tar:
                tar.extractall(path=extract_dir, filter="data")
                names = [member.name for member in tar.getmembers() if member.isfile()]
        archive_path.unlink(missing_ok=True)
        print(f"Successfully extracted and removed: {archive_path.name}")
    except ARCHIVE_ERRORS as e:
        print(f"Extraction failed for {archive_path.name}: {e}")
        return False
    for nested in nested_candidates(extract_dir, names):
        extract_archive(nested)
    return True


def find_archives(directory: str = ".") -> list[Path]:
    "Find archives."
    return scan_archives(Path(directory))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extract supported archives; originals are removed after successful extraction."
    )
    parser.add_argument(
        "archives",
        nargs="*",
        type=Path,
        help="archive file(s) and/or director(ies) to extract; directories are scanned recursively; defaults to a recursive scan of the current directory",
    )
    return parser


def main() -> None:
    "Run the command-line interface."
    from multiprocessing import Pool

    parser = _build_parser()
    args: argparse.Namespace = parser.parse_args()
    archives: list[Path]
    if args.archives:
        candidates: list[Path] = []
        for path in args.archives:
            if path.is_dir():
                candidates.extend(scan_archives(path))
            elif path.is_file():
                candidates.append(path)
            else:
                print(f"warning: path not found: {path}", file=sys.stderr)
        archives = sorted({path.resolve() for path in candidates})
    else:
        archives = find_archives()
    if not archives:
        print("No archive files found or specified.")
        print(f"Supported formats: {', '.join(sorted(SUPPORTED_EXTENSIONS))}")
        parser.print_usage()
        sys.exit(1)
    print(f"Found {len(archives)} archive(s) to process")
    print(f"Using {MAX_WORKERS} workers")
    print("-" * 40)
    with Pool(processes=MAX_WORKERS) as pool:
        results: list[bool] = pool.map(extract_archive, archives)
    successful: int = sum(1 for result in results if result)
    failed: int = sum(1 for result in results if not result)
    print("-" * 40)
    print(f"Summary: {successful} successful, {failed} failed/skipped")


if __name__ == "__main__":
    raise SystemExit(main())
