#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: xinfo.py prints an archive's folder tree without extracting it.

PURPOSE & SCOPE
- Standalone CLI utility (single file, Python 3.11+, Termux-friendly shebang
  "#!/data/data/com.termux/files/usr/bin/env python") that lists the
  directory tree stored inside an archive without extracting it.
- Containers: tar (plain, or compressed as .tar.gz/.tgz, .tar.bz2,
  .tar.xz, .tar.zst, .tar.lz4, .tar.br, .tar.sz -- content-detected under
  any name), zip (including .whl), and 7z (needs py7zr).
- Single-file codecs: gzip, bz2, xz, zstd, lz4, brotli, snappy (framed).
- Directory arguments are walked recursively for archives.

CLI SURFACE (argparse, description "Show the folder tree inside an archive.")
- positional "archives": nargs="*", help "archive path(s); directories are
  scanned recursively (default: current directory)".
- "-s" / "--sizes": action="store_true", help "show file sizes".
- "-L" / "--max-depth": type=int, default=None, help "limit tree depth".
- Entry point: def main() -> int, guarded by
  "if __name__ == '__main__': raise SystemExit(main())".

FUNCTIONAL REQUIREMENTS
- No path arguments means collect archives from "." .
- When no archive files are found: print "error: no archive files found"
  to stderr and return 1.
- For each archive, in order: load entries; print
  os.path.basename(archive) + "/" as the root line; print the tree; then
  print a blank line plus "{dirs} directories, {files} files" (the blank
  line comes from a leading "\n" inside that format string).
- Exit 0 when all archives were listed, 1 when at least one failed.
- Failure handling per archive: catch (ArchiveError, OSError,
  zipfile.BadZipFile), print "error: {e}" to stderr, continue with the
  remaining archives (zipfile is imported inside main()).
- Tree rendering: children sorted directories-first, then files, each
  group alphabetically by lowercased name. Last-item connector is
  chr(0x2514) + chr(0x2500) * 2 + " "; other items use
  chr(0x251C) + chr(0x2500) * 2 + " ". The child prefix is 4 spaces under
  a last item, else chr(0x2502) + 3 spaces. Directories print with a
  trailing "/". Files print with suffix "  ({size})" (2 spaces, parens)
  only when --sizes is on and the recorded size is not None.

PUBLIC INTERFACE (exact signatures; annotations as in source)
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False)
  -> Iterator[Path] -- drop-in replacement for Path.glob()/Path.rglob()
  with identical pattern semantics (fnmatch components, whole-component
  "**", dotfiles matched, no descent into symlinked directories); walks
  with os.scandir; raises NotImplementedError for patterns starting with
  "/" and ValueError for an empty non-recursive pattern.
- CODEC_EXT: dict[str, str] -- {".gz": "gzip", ".bz2": "bz2", ".xz": "xz",
  ".zst": "zstd", ".zstd": "zstd", ".lz4": "lz4", ".br": "brotli",
  ".sz": "snappy"}.
- MAGIC: list[tuple[bytes, str]] -- ordered magic prefixes, given here as
  hex/ascii: ("1f 8b", gzip), ("BZh", bz2), ("fd 37 7a 58 5a 00", xz),
  ("28 b5 2f fd", zstd), ("04 22 4d 18", lz4),
  ("ff 06 00 00" + b"sNaPpY", snappy).
- SEVENZIP_MAGIC: bytes = hex 37 7a bc af 27 1c.
- ZIP_MAGICS: tuple[bytes, bytes] = (hex 50 4b 03 04, hex 50 4b 05 06).
- class ArchiveError(Exception) -- raised for every decode/parse failure.
- def _need(module_name: str, pip_name: str) -- lazy importlib import; on
  ImportError raise ArchiveError("missing module '{module_name}', install
  with: pip install {pip_name}").
- Decoder wrappers, all taking the raw bytes and returning the plain
  bytes: _dec_gzip/_dec_bz2/_dec_xz (stdlib gzip/bz2/lzma .decompress);
  _dec_zstd (try stdzstd.decompress from the sibling module imported as
  "from compression import zstd as stdzstd"; on ImportError fall back to
  the zstandard package via _need("zstandard", "zstandard") using
  ZstdDecompressor().stream_reader(io.BytesIO(data)).read());
  _dec_lz4 (_need("lz4.frame", "lz4"), lz4.frame.decompress);
  _dec_brotli (_need("brotli", "brotli"), brotli.decompress);
  _dec_snappy (_need("cramjam", "cramjam"); try framed
  cramjam.snappy.decompress, and on any Exception fall back to
  cramjam.snappy.decompress_raw; both wrapped in bytes(...)).
- DECODERS: dict[str, Any] -- codec name to decoder function.
- def decompress(codec: str, data: Any) -- dispatch through DECODERS;
  ArchiveError propagates unchanged; any other exception is re-raised as
  ArchiveError("failed to decompress {codec}: {e}").
- def tar_entries(path: str | None = None, data: Any = None) -- open with
  tarfile.open(path, "r:*") when path is given, else
  tarfile.open(fileobj=io.BytesIO(data), mode="r:*"); return
  [(m.name, m.isdir(), m.size) for m in tf.getmembers()]; tarfile.TarError
  becomes ArchiveError("not a valid tar stream: {e}").
- def zip_entries(path: str) -> list[tuple[bool,]] -- (annotation kept
  verbatim for API parity) actually returns, per zipfile.ZipFile.infolist
  entry, the triple (i.filename, i.is_dir(), i.file_size).
- def sevenzip_entries(path: str) -- via _need("py7zr", "py7zr"); returns
  (i.filename, bool(i.is_directory), i.uncompressed if that is an int
  else None) for each SevenZipFile.list() entry.
- def detect_codec(head: str, name: str) -- head is the first 512 bytes
  of the file (bytes despite the annotation); return the codec whose
  MAGIC prefix matches head, in list order; else CODEC_EXT.get(extension
  of the lowercased name); else None.
- def strip_codec_ext(name: str) -> str -- drop the final extension only
  when it is a key of CODEC_EXT, else return name unchanged.
- def load_entries(path: str) -> list of (path, is_dir, size_or_None):
  read the first 512 bytes; zip when head[:4] is either ZIP magic or the
  lowercased basename ends with ".zip" or ".whl"; 7z when head startswith
  SEVENZIP_MAGIC or the name ends with ".7z"; else detect_codec -- None
  means treat the file as a plain tar; otherwise read the whole file,
  decompress, and try tar_entries(data=raw); if that raises ArchiveError
  the payload is a single compressed file and the result is
  [(strip_codec_ext(basename), False, len(raw))].
- def build_tree(entries: list[Any]) -> dict -- nested dicts; split each
  entry path on "/" after replacing "\\" with "/", dropping empty and
  "." components (skip entries with no components left); intermediate
  components become dicts (a non-dict child is replaced); a directory
  leaf becomes {} unless a dict is already there; a file leaf stores its
  size (possibly None) unless a dict is already there.
- def count_nodes(node: dict[str, Any]) -> tuple[int, int] -- recursive
  (directories, files) count: dict values are directories (counted and
  descended into), every other value is a file; an empty tree is (0, 0).
- def human(n: int) -> str | None -- sizes in B (format "{n:.0f}B"), then
  KiB/MiB/GiB (format "{n:.1f}{unit}") dividing by 1024 while n >= 1024;
  GiB always terminates.
- def print_tree(node: dict[str, Any], prefix: str = "", sizes: bool =
  False, max_depth: int | None = None, depth: int = 1) -> None -- render
  as described in FUNCTIONAL REQUIREMENTS; recursion stops (returns)
  when max_depth is not None and depth > max_depth.
- ARCHIVE_EXTS: frozenset[str] -- {".tar", ".tgz", ".zip", ".whl", ".7z",
  ".gz", ".bz2", ".xz", ".zst", ".zstd", ".lz4", ".br", ".sz"}.
- def collect_archives(paths: list[str]) -> list[str] -- per path: a
  directory yields files from _scandir_glob(path, "*", recursive=True)
  whose suffix.lower() is in ARCHIVE_EXTS; a plain file passes through;
  anything else prints "warning: path not found: {raw}" to stderr and is
  skipped. Deduplicate by resolved path (first occurrence wins, original
  strings kept, order preserved).
- def main() -> int -- CLI wiring as described above.

ARCHITECTURE & ALGORITHMS
- Detection is magic-first (512-byte head), extension-second; a file with
  neither a known magic nor a known codec extension is assumed to be an
  uncompressed tar.
- Compressed payloads are fully materialized in memory before the tar
  attempt; container readers (tarfile/zipfile/py7zr) stream via their
  libraries.
- The tree is a plain nested dict; directories are dict nodes, files are
  int-or-None size leaves.
- Type checking imports (Iterator) live under "if TYPE_CHECKING:".

EDGE CASES & ERROR HANDLING
- Missing optional dependency: ArchiveError naming the module and the pip
  package to install (message format above); it is reported per archive
  like any other failure.
- Corrupt compressed data: wrapped into ArchiveError("failed to
  decompress {codec}: {e}").
- Corrupt tar: ArchiveError("not a valid tar stream: {e}").
- Backslash separators and "./" prefixes inside archive member names are
  normalized by build_tree; entries whose normalized path is empty are
  skipped.
- Warnings (path not found) go to stderr and never change the exit code.
- Deep trees recurse (print_tree/count_nodes); no recursion-limit
  manipulation is performed.

NON-FUNCTIONAL
- Deterministic output: fixed sort order, no timestamps.
- Read-only: nothing is extracted to disk and no files are written.
- Output uses UTF-8 box-drawing characters (code points given above);
  everything else in the output is ASCII.
- Stdlib-only for gzip/bz2/xz/tar/zip; optional deps (zstandard, lz4,
  brotli, cramjam, py7zr) and the sibling "compression" module are
  demanded only when the corresponding format is actually decoded."""

from __future__ import annotations
import argparse
import bz2
from fnmatch import translate
import gzip
import io
import lzma
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any

from compression import zstd as stdzstd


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


# Compression wrappers recognised by extension (used when there is no magic).
CODEC_EXT: dict[str, str] = {
    ".gz": "gzip",
    ".bz2": "bz2",
    ".xz": "xz",
    ".zst": "zstd",
    ".zstd": "zstd",
    ".lz4": "lz4",
    ".br": "brotli",
    ".sz": "snappy",
}

# Magic bytes for codecs that have a reliable signature.
# snappy framing format
MAGIC: list[tuple[bytes, str]] = [
    (b"\x1f\x8b", "gzip"),
    (b"BZh", "bz2"),
    (b"\xfd7zXZ\x00", "xz"),
    (b"\x28\xb5\x2f\xfd", "zstd"),
    (b"\x04\x22\x4d\x18", "lz4"),
    (b"\xff\x06\x00\x00sNaPpY", "snappy"),
]

SEVENZIP_MAGIC: bytes = b"7z\xbc\xaf\x27\x1c"
ZIP_MAGICS: tuple[bytes, bytes] = (b"PK\x03\x04", b"PK\x05\x06")


class ArchiveError(Exception):
    pass


# ---------------------------------------------------------------- decompression


def _need(module_name: str, pip_name: str):
    import importlib

    try:
        return importlib.import_module(module_name)
    except ImportError:
        msg = f"missing module '{module_name}', install with: pip install {pip_name}"
        raise ArchiveError(msg)


def _dec_gzip(data: Any):
    return gzip.decompress(data)


def _dec_bz2(data: Any):
    return bz2.decompress(data)


def _dec_xz(data: Any):
    return lzma.decompress(data)


def _dec_zstd(data: Any):
    try:
        return stdzstd.decompress(data)
    except ImportError:
        zstandard = _need("zstandard", "zstandard")
        dctx = zstandard.ZstdDecompressor()
        with dctx.stream_reader(io.BytesIO(data)) as reader:
            return reader.read()


def _dec_lz4(data: Any):
    lz4frame = _need("lz4.frame", "lz4")
    return lz4frame.decompress(data)


def _dec_brotli(data: Any):
    brotli = _need("brotli", "brotli")
    return brotli.decompress(data)


def _dec_snappy(data: Any) -> bytes:
    cramjam = _need("cramjam", "cramjam")
    # Framed format first (.sz files are normally framed); raw as fallback.
    try:
        return bytes(cramjam.snappy.decompress(data))
    except Exception:
        return bytes(cramjam.snappy.decompress_raw(data))


DECODERS: dict[str, Any] = {
    "gzip": _dec_gzip,
    "bz2": _dec_bz2,
    "xz": _dec_xz,
    "zstd": _dec_zstd,
    "lz4": _dec_lz4,
    "brotli": _dec_brotli,
    "snappy": _dec_snappy,
}


def decompress(codec: str, data: Any):
    try:
        return DECODERS[codec](data)
    except ArchiveError:
        raise
    except Exception as e:
        msg = f"failed to decompress {codec}: {e}"
        raise ArchiveError(msg)


# ---------------------------------------------------------------- format readers
# Every reader returns a list of (path, is_dir, size_or_None).


def tar_entries(path: str | None = None, data: Any = None):
    import tarfile

    try:
        if path is not None:
            tf = tarfile.open(path, "r:*")
        else:
            tf = tarfile.open(fileobj=io.BytesIO(data), mode="r:*")
        with tf:
            return [(m.name, m.isdir(), m.size) for m in tf.getmembers()]
    except tarfile.TarError as e:
        msg = f"not a valid tar stream: {e}"
        raise ArchiveError(msg)


def zip_entries(path: str) -> list[tuple[bool,]]:
    import zipfile

    with zipfile.ZipFile(path) as z:
        return [(i.filename, i.is_dir(), i.file_size) for i in z.infolist()]


def sevenzip_entries(path: str):
    py7zr = _need("py7zr", "py7zr")
    with py7zr.SevenZipFile(path, "r") as z:
        out = []
        for i in z.list():
            size = i.uncompressed if isinstance(i.uncompressed, int) else None
            out.append((i.filename, bool(i.is_directory), size))
        return out


# ---------------------------------------------------------------- detection


def detect_codec(head: str, name: str):
    for magic, codec in MAGIC:
        if head.startswith(magic):
            return codec
    return CODEC_EXT.get(os.path.splitext(name)[1])


def strip_codec_ext(name: str) -> str:
    root, ext = os.path.splitext(name)
    return root if ext in CODEC_EXT else name


def load_entries(path: str):
    name = os.path.basename(path)
    lname = name.lower()

    with open(path, "rb") as f:
        head = f.read(512)

    if head[:4] in ZIP_MAGICS or lname.endswith((".zip", ".whl")):
        return zip_entries(path)

    if head.startswith(SEVENZIP_MAGIC) or lname.endswith(".7z"):
        return sevenzip_entries(path)

    codec = detect_codec(head, lname)
    if codec is None:
        # Plain (uncompressed) tar.
        return tar_entries(path=path)

    with open(path, "rb") as f:
        data = f.read()
    raw = decompress(codec, data)

    # Compressed tar?  Otherwise it is a single compressed file.
    try:
        return tar_entries(data=raw)
    except ArchiveError:
        return [(strip_codec_ext(name), False, len(raw))]


# ---------------------------------------------------------------- tree building


def build_tree(entries: list[Any]):
    root = {}
    for path, is_dir, size in entries:
        parts = [p for p in path.replace("\\", "/").split("/") if p not in ("", ".")]
        if not parts:
            continue
        node = root
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        leaf = parts[-1]
        if is_dir:
            if not isinstance(node.get(leaf), dict):
                node[leaf] = {}
        elif not isinstance(node.get(leaf), dict):
            node[leaf] = size  # file: value is its size (may be None)
    return root


def count_nodes(node: dict[str, Any]) -> tuple[int, int]:
    dirs = files = 0
    for value in node.values():
        if isinstance(value, dict):
            dirs += 1
            d, f = count_nodes(value)
            dirs += d
            files += f
        else:
            files += 1
            return dirs, files
    return None


def human(n: int) -> str | None:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            if unit == "B":
                return f"{n:.0f}{unit}"
            else:
                return f"{n:.1f}{unit}"

        n /= 1024
    return None


def print_tree(
    node: dict[str, Any], prefix: str = "", sizes: bool = False, max_depth: int | None = None, depth: int = 1
) -> None:
    if max_depth is not None and depth > max_depth:
        return
    # Directories first, then files, each alphabetically.
    items = sorted(node.items(), key=lambda kv: (not isinstance(kv[1], dict), kv[0].lower()))
    for i, (name, value) in enumerate(items):
        last = i == len(items) - 1
        connector = "└── " if last else "├── "
        if isinstance(value, dict):
            print(f"{prefix}{connector}{name}/")
            print_tree(value, prefix + ("    " if last else "│   "), sizes, max_depth, depth + 1)
        else:
            label = f"  ({human(value)})" if sizes and value is not None else ""
            print(f"{prefix}{connector}{name}{label}")


# Extensions treated as archives when collecting directories recursively.
ARCHIVE_EXTS: frozenset[str] = frozenset({
    ".tar",
    ".tgz",
    ".zip",
    ".whl",
    ".7z",
    ".gz",
    ".bz2",
    ".xz",
    ".zst",
    ".zstd",
    ".lz4",
    ".br",
    ".sz",
})


def collect_archives(paths: list[str]) -> list[str]:
    """Collect archive paths from the given paths (directories are walked recursively)."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            candidates = [
                p for p in _scandir_glob(path, "*", recursive=True) if p.is_file() and p.suffix.lower() in ARCHIVE_EXTS
            ]
        elif path.is_file():
            candidates = [path]
        else:
            print(f"warning: path not found: {raw}", file=sys.stderr)
            continue
        for candidate in candidates:
            resolved = str(candidate.resolve())
            if resolved not in seen:
                seen.add(resolved)
                out.append(str(candidate))
    return out


def main() -> int:
    import zipfile

    parser = argparse.ArgumentParser(description="Show the folder tree inside an archive.")
    parser.add_argument(
        "archives", nargs="*", help="archive path(s); directories are scanned recursively (default: current directory)"
    )
    parser.add_argument("-s", "--sizes", action="store_true", help="show file sizes")
    parser.add_argument("-L", "--max-depth", type=int, default=None, help="limit tree depth")
    args = parser.parse_args()

    archives = collect_archives(list(args.archives) if args.archives else ["."])
    if not archives:
        print("error: no archive files found", file=sys.stderr)
        return 1

    failures = 0
    for archive in archives:
        try:
            entries = load_entries(archive)
        except (ArchiveError, OSError, zipfile.BadZipFile) as e:
            print(f"error: {e}", file=sys.stderr)
            failures += 1
            continue

        tree = build_tree(entries)
        print(os.path.basename(archive) + "/")
        print_tree(tree, sizes=args.sizes, max_depth=args.max_depth)

        dirs, files = count_nodes(tree)
        print(f"\n{dirs} directories, {files} files")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
