#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: checksum_verifier.py, a CLI that computes
one or more file checksums (hashlib algorithms plus CRC32/Adler-32) for each
given file in a single read pass.

PURPOSE & SCOPE
- Termux/Linux script with shebang '#!/data/data/com.termux/files/usr/bin/env
  python'. Multi-algorithm digest tool: every selected algorithm is fed the
  same chunk stream, so a file is read exactly once regardless of how many
  checksums are requested.
- Stdlib only (argparse, hashlib, zlib, os, re, sys, fnmatch, pathlib).

FUNCTIONAL REQUIREMENTS
- CLI (argparse, description 'Compute one or more file checksums in a single
  pass.', formatter_class=argparse.RawDescriptionHelpFormatter, epilog
  'examples:' with these lines, each with two leading spaces):
    %(prog)s file.iso
    %(prog)s file.iso -a sha512 blake2b-256 crc32
    %(prog)s file.iso --all
    %(prog)s backup.tar -a sha3-256 --chunk-size 4194304
  then a blank line, 'notes:', and the two-line note 'md5, sha1, and crc32
  are fine for detecting accidental corruption / but should not be used to
  verify deliberate tampering.'.
- Arguments: positional 'paths' (nargs='*', default=None, metavar='PATH',
  help 'file(s) or director(ies) to hash, searched recursively (default:
  current directory)'); '-a/--algorithms' (nargs='+', choices=sorted(HASHERS)
  keys, default=['sha256', 'blake2b-256'], metavar='ALG', help
  f"algorithms to use (default: {' '.join(DEFAULT_ALGORITHMS)})"); '--all'
  (store_true, help 'use every supported algorithm'); '--chunk-size'
  (type=int, default=1048576, metavar='BYTES', help 'read buffer size in
  bytes (default: 1048576)').
- Post-parse validation: chunk_size <= 0 -> parser.error('--chunk-size must
  be a positive integer'); '--all' replaces the algorithm list with
  list(HASHERS) (dict insertion order).
- File collection: no paths means ['.']; a directory expands to every
  regular file below it (pattern '*', recursive, sorted); a file passes
  through; anything else prints 'warning: path not found: <p>' to stderr;
  de-duplicate by resolved path.
- Hashing: per file, de-duplicate algorithm names order-preservingly
  (dict.fromkeys), instantiate one hasher per name, open the file in 'rb'
  and feed each chunk (f.read(chunk_size) until b'') to every hasher in one
  pass. When several files are processed, each is preceded by the header
  '==> <path> <=='.
- Output per file and algorithm: '<NAME>:<13-wide left-justified>: <hex>'
  i.e. f'{name.upper():<13}: {hexdigest}' on stdout.
- Read failure (OSError): "error: cannot read '<path>': <strerror>" on
  stderr, that file is skipped, exit status becomes 1.
- Exit codes: 1 when the user supplied paths but nothing was found, or when
  any read failed; else 0. __main__ guard: sys.exit(main()).

PUBLIC INTERFACE
- class Checksum: wrapper giving zlib's CRC32/Adler-32 the hashlib
  update/hexdigest API; __init__(self, func, start) seeds self.value;
  update(self, data) does self.value = func(data, self.value);
  hexdigest(self) returns f'{self.value & 0xFFFFFFFF:08x}'.
- HASHERS: dict[str, callable] with keys in order 'md5', 'sha1', 'sha224',
  'sha256', 'sha384', 'sha512', 'sha3-224', 'sha3-256', 'sha3-384',
  'sha3-512', 'blake2b-256', 'blake2b-512', 'blake2s-256', 'crc32',
  'adler32'; hashlib constructors except 'blake2b-256' ->
  lambda: hashlib.blake2b(digest_size=32), 'crc32' -> lambda:
  Checksum(zlib.crc32, 0), 'adler32' -> lambda: Checksum(zlib.adler32, 1).
- DEFAULT_ALGORITHMS: list[str] = ['sha256', 'blake2b-256'].
- CHUNK_SIZE: int = 1 << 20 (1 MiB; fewer read calls than 64 KiB on large
  files).
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: shared glob helper, specified under ARCHITECTURE.
- collect_files(paths): expansion per above, returns the file list.
- parse_args(): builds and validates the parser, returns the namespace.
- main(): drives the pipeline, returns the exit status.

ARCHITECTURE & ALGORITHMS
- Single-pass fan-out: one chunked read feeds all hashers; memory use is
  O(chunk_size + digests).
- _scandir_glob reproduces Path.glob()/Path.rglob() semantics exactly ('*',
  '?', '[...]', whole-component '**'; dotfiles matched; '**' never descends
  into symlinked directories) but walks with os.scandir so entries are
  classified without extra stat() calls; OSError per entry or directory is
  swallowed; a non-directory root yields nothing. Validation: leading '/' ->
  NotImplementedError('Non-relative patterns are unsupported'); empty
  pattern in non-recursive mode -> ValueError(f'Unacceptable pattern:
  {pattern!r}'); '**' inside a larger component -> ValueError("Invalid
  pattern: '**' can only be an entire path component"). Split on '/' dropping
  empty and '.' parts; trailing '/' appends an empty part; recursive=True
  prepends '**'; matchers are re.compile(translate(part)).match cached per
  distinct component (excluding '', '**', '..'; '..' recurses into
  directory/'..'); iter_dirs() yields a directory then its subdirectories
  depth-first (children from os.scandir with is_dir(follow_symlinks=False));
  select() descends one component at a time, matching directories only when
  components remain, deduping double-'**' results via a seen set.

EDGE CASES & ERROR HANDLING
- Unknown algorithm names are rejected by argparse choices; duplicate '-a'
  names collapse to the first occurrence.
- Empty result set with explicit paths exits 1 silently; unreadable files
  are reported per file and never abort the batch.

NON-FUNCTIONAL
- Streaming: constant memory, tunable '--chunk-size'; deterministic output
  order (files sorted within directories, algorithm order as selected);
  digests on stdout, warnings and errors on stderr."""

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
