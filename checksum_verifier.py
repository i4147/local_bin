#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
import argparse
from fnmatch import translate
import hashlib
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING
import zlib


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


class Checksum:
    """Wrapper so zlib's CRC32/Adler-32 use the same update/hexdigest API as hashlib."""

    def __init__(self, func, start):
        self._func = func
        self.value = start

    def update(self, data):
        self.value = self._func(data, self.value)

    def hexdigest(self):
        return f"{self.value & 0xFFFFFFFF:08x}"


HASHERS = {
    "md5": hashlib.md5,
    "sha1": hashlib.sha1,
    "sha224": hashlib.sha224,
    "sha256": hashlib.sha256,
    "sha384": hashlib.sha384,
    "sha512": hashlib.sha512,
    "sha3-224": hashlib.sha3_224,
    "sha3-256": hashlib.sha3_256,
    "sha3-384": hashlib.sha3_384,
    "sha3-512": hashlib.sha3_512,
    "blake2b-256": lambda: hashlib.blake2b(digest_size=32),
    "blake2b-512": hashlib.blake2b,
    "blake2s-256": hashlib.blake2s,
    "crc32": lambda: Checksum(zlib.crc32, 0),
    "adler32": lambda: Checksum(zlib.adler32, 1),
}

DEFAULT_ALGORITHMS = ["sha256", "blake2b-256"]
CHUNK_SIZE = 1 << 20  # 1 MiB: fewer read calls than 64 KiB on large files


def collect_files(paths):
    """Expand directories recursively; return the list of files to hash."""
    out = []
    seen = set()
    for p in map(Path, paths):
        if p.is_dir():
            cands = sorted(_scandir_glob(p, "*", recursive=True))
        elif p.is_file():
            cands = [p]
        else:
            print(f"warning: path not found: {p}", file=sys.stderr)
            continue
        for f in cands:
            if f.is_file() and f.resolve() not in seen:
                seen.add(f.resolve())
                out.append(f)
    return out


def parse_args():
    parser = argparse.ArgumentParser(
        description="Compute one or more file checksums in a single pass.",
        epilog=(
            "examples:\n"
            "  %(prog)s file.iso\n"
            "  %(prog)s file.iso -a sha512 blake2b-256 crc32\n"
            "  %(prog)s file.iso --all\n"
            "  %(prog)s backup.tar -a sha3-256 --chunk-size 4194304\n\n"
            "notes:\n"
            "  md5, sha1, and crc32 are fine for detecting accidental corruption\n"
            "  but should not be used to verify deliberate tampering.\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=None,
        metavar="PATH",
        help="file(s) or director(ies) to hash, searched recursively (default: current directory)",
    )
    parser.add_argument(
        "-a",
        "--algorithms",
        nargs="+",
        choices=sorted(HASHERS),
        default=DEFAULT_ALGORITHMS,
        metavar="ALG",
        help=f"algorithms to use (default: {' '.join(DEFAULT_ALGORITHMS)})",
    )
    parser.add_argument("--all", action="store_true", help="use every supported algorithm")
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=CHUNK_SIZE,
        metavar="BYTES",
        help="read buffer size in bytes (default: 1048576)",
    )
    args = parser.parse_args()
    if args.chunk_size <= 0:
        parser.error("--chunk-size must be a positive integer")
    if args.all:
        args.algorithms = list(HASHERS)
    return args


def main():
    args = parse_args()
    files = collect_files(args.paths or ["."])
    if not files and args.paths:
        return 1
    status = 0

    for path in files:
        if len(files) > 1:
            print(f"==> {path} <==")

        # Create one hasher per selected algorithm, de-duplicated but order-preserving
        names = list(dict.fromkeys(args.algorithms))
        hashers = {name: HASHERS[name]() for name in names}

        try:
            with open(path, "rb") as f:
                # One read per chunk, fed to every hasher
                for block in iter(lambda: f.read(args.chunk_size), b""):
                    for h in hashers.values():
                        h.update(block)
        except OSError as e:
            print(f"error: cannot read '{path}': {e.strerror}", file=sys.stderr)
            status = 1
            continue

        for name, h in hashers.items():
            print(f"{name.upper():<13}: {h.hexdigest()}")

    return status


if __name__ == "__main__":
    sys.exit(main())
