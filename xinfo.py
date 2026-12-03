#!/data/data/com.termux/files/usr/bin/env python
"""
archive_tree.py - print the folder tree inside an archive without extracting it.

Supported:
  .tar, .zip, .whl, .7z (py7zr)
  .gz, .bz2, .xz, .zst, .lz4, .br, .sz (snappy, via cramjam)
  Compressed tars: .tar.gz/.tgz, .tar.bz2, .tar.xz, .tar.zst, .tar.lz4,
                   .tar.br, .tar.sz (and any other name, detected by content)

Usage:
  python3 archive_tree.py ARCHIVE [-s] [-L DEPTH]
"""

import argparse
import bz2
import gzip
import io
import importlib
import lzma
import os
import sys
import tarfile
import zipfile

# Compression wrappers recognised by extension (used when there is no magic).
CODEC_EXT = {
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
MAGIC = [
    (b"\x1f\x8b", "gzip"),
    (b"BZh", "bz2"),
    (b"\xfd7zXZ\x00", "xz"),
    (b"\x28\xb5\x2f\xfd", "zstd"),
    (b"\x04\x22\x4d\x18", "lz4"),
    (b"\xff\x06\x00\x00sNaPpY", "snappy"),  # snappy framing format
]

SEVENZIP_MAGIC = b"7z\xbc\xaf\x27\x1c"
ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06")


class ArchiveError(Exception):
    pass


# ---------------------------------------------------------------- decompression


def _need(module_name, pip_name):
    try:
        return importlib.import_module(module_name)
    except ImportError:
        raise ArchiveError(f"missing module '{module_name}', install with: pip install {pip_name}")


def _dec_gzip(data):
    return gzip.decompress(data)


def _dec_bz2(data):
    return bz2.decompress(data)


def _dec_xz(data):
    return lzma.decompress(data)


def _dec_zstd(data):
    try:
        # Python 3.14+ ships zstd in the standard library.
        from compression import zstd as stdzstd

        return stdzstd.decompress(data)
    except ImportError:
        zstandard = _need("zstandard", "zstandard")
        dctx = zstandard.ZstdDecompressor()
        with dctx.stream_reader(io.BytesIO(data)) as reader:
            return reader.read()


def _dec_lz4(data):
    lz4frame = _need("lz4.frame", "lz4")
    return lz4frame.decompress(data)


def _dec_brotli(data):
    brotli = _need("brotli", "brotli")
    return brotli.decompress(data)


def _dec_snappy(data):
    cramjam = _need("cramjam", "cramjam")
    # Framed format first (.sz files are normally framed); raw as fallback.
    try:
        return bytes(cramjam.snappy.decompress(data))
    except Exception:
        return bytes(cramjam.snappy.decompress_raw(data))


DECODERS = {
    "gzip": _dec_gzip,
    "bz2": _dec_bz2,
    "xz": _dec_xz,
    "zstd": _dec_zstd,
    "lz4": _dec_lz4,
    "brotli": _dec_brotli,
    "snappy": _dec_snappy,
}


def decompress(codec, data):
    try:
        return DECODERS[codec](data)
    except ArchiveError:
        raise
    except Exception as e:
        raise ArchiveError(f"failed to decompress {codec}: {e}")


# ---------------------------------------------------------------- format readers
# Every reader returns a list of (path, is_dir, size_or_None).


def tar_entries(path=None, data=None):
    try:
        if path is not None:
            tf = tarfile.open(path, "r:*")
        else:
            tf = tarfile.open(fileobj=io.BytesIO(data), mode="r:*")
        with tf:
            return [(m.name, m.isdir(), m.size) for m in tf.getmembers()]
    except tarfile.TarError as e:
        raise ArchiveError(f"not a valid tar stream: {e}")


def zip_entries(path):
    with zipfile.ZipFile(path) as z:
        return [(i.filename, i.is_dir(), i.file_size) for i in z.infolist()]


def sevenzip_entries(path):
    py7zr = _need("py7zr", "py7zr")
    with py7zr.SevenZipFile(path, "r") as z:
        out = []
        for i in z.list():
            size = i.uncompressed if isinstance(i.uncompressed, int) else None
            out.append((i.filename, bool(i.is_directory), size))
        return out


# ---------------------------------------------------------------- detection


def detect_codec(head, name):
    for magic, codec in MAGIC:
        if head.startswith(magic):
            return codec
    return CODEC_EXT.get(os.path.splitext(name)[1])


def strip_codec_ext(name):
    root, ext = os.path.splitext(name)
    return root if ext in CODEC_EXT else name


def load_entries(path):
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


def build_tree(entries):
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
        else:
            if not isinstance(node.get(leaf), dict):
                node[leaf] = size  # file: value is its size (may be None)
    return root


def count_nodes(node):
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


def human(n):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024


def print_tree(node, prefix="", sizes=False, max_depth=None, depth=1):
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


def main():
    parser = argparse.ArgumentParser(description="Show the folder tree inside an archive.")
    parser.add_argument("archive", help="path to the archive")
    parser.add_argument("-s", "--sizes", action="store_true", help="show file sizes")
    parser.add_argument("-L", "--max-depth", type=int, default=None, help="limit tree depth")
    args = parser.parse_args()

    try:
        entries = load_entries(args.archive)
    except (ArchiveError, OSError, zipfile.BadZipFile) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    tree = build_tree(entries)
    print(os.path.basename(args.archive) + "/")
    print_tree(tree, sizes=args.sizes, max_depth=args.max_depth)

    dirs, files = count_nodes(tree)
    print(f"\n{dirs} directories, {files} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
