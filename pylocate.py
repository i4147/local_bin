#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: pylocate.py, a locate/updatedb CLI over a SQLite path DB.

PURPOSE & SCOPE
- Implement pylocate.py, a single-file Python 3.11+ CLI (Linux/Termux) with two modes: updatedb
  (build a compressed path database) and locate (find files by substring or regex in that
  database), mimicking GNU locate/plocate behavior with chunked zlib-compressed storage and
  per-chunk trigram Bloom filters for pruning.
- Depends on loguru only for optional stderr logging (rich console not used); everything else
  stdlib.

LOGGING & MODULE CONSTANTS
- Module level: logger.remove(); logger.add(sys.stderr, level=os.environ.get("LOGURU_LEVEL",
  "INFO"), format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>
  {message}</level>").
- DEFAULT_PRUNE: frozenset[str] = frozenset of "/proc", "/sys", "/dev", "/run", "/var/run",
  "/tmp", "/var/tmp", "/var/cache".
- ZLIB_LEVEL: int = 9; _HEADER_STRUCT = struct.Struct("<II") (path_count, payload_len);
  _ENTRY_STRUCT = struct.Struct("<HH") (prefix_len, suffix_len).
- SCHEMA_SQL: str executed on a fresh database; it must contain exactly these statements in
  order: "PRAGMA page_size = 4096;", "PRAGMA journal_mode = MEMORY;", "PRAGMA synchronous =
  OFF;", "PRAGMA temp_store = MEMORY;", "PRAGMA cache_size = -65536;", then CREATE TABLE
  meta (key TEXT PRIMARY KEY, value TEXT NOT NULL); CREATE TABLE chunks (id INTEGER PRIMARY
  KEY, data BLOB NOT NULL); CREATE TABLE chunk_filters (chunk_id INTEGER PRIMARY KEY, filter
  BLOB NOT NULL).

DATA MODEL
- @dataclass(frozen=True) MatcherConfig: ignore_case: bool, basename_only: bool, use_regex:
  bool, patterns: tuple[str, ...].
- @dataclass(frozen=True) IndexTuning: chunk_size: int, bloom_bytes: int, with property
  bloom_bits -> int returning bloom_bytes * 8.
- _tune_for_path_count(total_paths: int) -> IndexTuning: < 50_000 -> (256, 128); <= 500_000 ->
  (512, 256); else (1024, 512).
- _default_db() -> str: env LOCATE_DB (Path expanded) when set; else XDG_DATA_HOME or
  Path.home() / ".local" / "share", joined with "locate" / "locatedb.sqlite".

ROOT SELECTION (_pick_roots(cli_roots: list[str]) -> list[str])
- Source list: cli_roots when non-empty; else shlex.split of env LOCATE_ROOTS when set; else
  defaults: [str(Path.home())] plus the env PREFIX value (Termux) when set, plus "/sdcard" and
  "/storage/emulated/0" when they exist as directories.
- Each entry: Path(item).expanduser().absolute(); non-directories print
  "locate: skipping non-directory root: {path}" to stderr and are dropped. Candidates sorted by
  length ascending; a candidate equal to or starting with an already-kept root + os.sep is
  dropped (nested dedupe). Empty result: sys.exit("locate: no usable roots to index").

WALK & ENCODING
- _walk(roots, prune) -> Iterator[str]: yield each root, then a scandir-based stack walk
  (depth-first, order unspecified) yielding every entry path; descend into directories only
  when entry.is_dir(follow_symlinks=False) and the path is not in prune; OSError on scandir or
  is_dir is swallowed.
- _encode_chunk(paths: list[str]) -> bytes: input must be sorted; per path compute the common
  byte prefix with the previous path (capped at 0xFFFF) via os.fsencode; emit per entry
  _ENTRY_STRUCT.pack(prefix_len, len(suffix)) followed by the suffix bytes; prefix the payload
  with _HEADER_STRUCT.pack(len(paths), len(payload)); return zlib.compress(header + payload,
  level=ZLIB_LEVEL).
- _decode_chunk(blob: bytes) -> list[str]: zlib.decompress; read the II header; if
  header_size + payload_len exceeds the decompressed length raise ValueError("corrupt chunk
  payload length"); reconstruct each path as prev_bytes[:prefix_len] + suffix and fsdecode.
- Bloom filter: _trigram_bits(trigram: bytes, bloom_bits: int) -> tuple[int, int] maps a 3-byte
  window to two bit indices: h1 = zlib.crc32(trigram) % bloom_bits, h2 = zlib.adler32(trigram,
  1) % bloom_bits, and when equal h2 = (h2 + 1) % bloom_bits. _set_bit(buf, bit_idx) sets
  buf[bit_idx >> 3] |= 1 << (bit_idx & 7); _has_bit is the query counterpart.
- _build_chunk_filter(paths, bloom_bytes) -> bytes: bytearray(bloom_bytes); for each path, for
  each of {os.fsencode(path), os.fsencode(path.casefold())} (deduped set), for every 3-byte
  window, set both trigram bits (variants shorter than 3 bytes skipped); return
  zlib.compress(bytes(bits), level=ZLIB_LEVEL).

DATABASE ACCESS HELPERS
- _read_bloom_bytes(conn) -> int | None: SELECT value FROM meta WHERE key = 'bloom_bytes';
  parse int, return only when > 0; fall back to key 'bloom_bits' (int >= 8 -> bits // 8);
  otherwise None. Malformed values -> None.
- _pattern_trigram_sets(cfg, bloom_bits) -> list[list[tuple[int, int]]] | None: None (filter
  unusable) when cfg.use_regex or not cfg.patterns; per pattern: effective = casefolded when
  ignore_case; fsencode; any pattern shorter than 3 bytes -> None; otherwise the list of bit
  pairs for each 3-byte window.
- _chunk_might_match(filter_blob, per_pattern, expected_bytes) -> bool: decompress; when the
  length differs from expected_bytes return True (conservative); True iff for at least one
  pattern every (b1, b2) pair has both bits set.

SUBCOMMAND: updatedb (cmd_updatedb(args) -> None)
- db_path = Path(args.db).expanduser(); mkdir parents; tmp_path = db sibling named
  f"{db_path.name}.tmp"; delete tmp_path, tmp_path + "-wal", "-shm", "-journal" with
  FileNotFoundError suppressed.
- roots = _pick_roots(args.roots); prune = DEFAULT_PRUNE | absolute expanded args.prune paths.
- Collect every path from _walk into a set (skipping paths whose os.fsencode raises
  UnicodeEncodeError), then sorted(). tuning = _tune_for_path_count(total).
- sqlite3.connect(tmp_path); executescript(SCHEMA_SQL); for each consecutive slice of
  tuning.chunk_size sorted paths (chunk ids starting at 1): one row in chunks (encoded blob)
  and one row in chunk_filters (id, bloom filter); executemany inserts; then insert meta rows:
  ("format", "plocate-lite-bloom-v2"), ("path_count", str(total)), ("chunk_size", ...),
  ("bloom_bytes", ...), ("bloom_bits", str(tuning.bloom_bits)); commit; close; finally close.
- os.replace(tmp_path, db_path) (atomic swap). Unless -q: print to stderr
  f"locate: indexed {total:,} paths from {len(roots)} root(s) in {elapsed:.1f}s
  (chunk={chunk_size}, bloom={bloom_bytes}B), db size {size_bytes / 1e6:.2f} MB".

SUBCOMMAND: locate (cmd_locate(args) -> None)
- Missing database file: sys.exit(f"locate: database not found: {db_file} (run `{prog}
  updatedb` first)") with prog = Path(sys.argv[0]).name.
- cfg built from args (ignore_case, basename, regex, patterns tuple). Predicate:
  _build_predicate(cfg) -> Callable[[str], bool]: regex mode compiles each pattern with
  re.IGNORECASE when ignore_case and matches via regex.search on Path(path).name when
  basename_only else the full path; substring mode uses casefolded needles and casefolded
  target when ignore_case and any(needle in target). re.error ->
  sys.exit(f"locate: invalid regular expression: {exc}").
- Connect read-only: sqlite3.connect(f"file:{db_file}?mode=ro", uri=True) and
  "PRAGMA query_only = ON".
- Candidate iteration (_iter_candidate_paths(conn, cfg)): read bloom_bytes from meta; compute
  per-pattern trigram sets at bloom_bytes * 8 bits; when either is unavailable, stream
  "SELECT data FROM chunks ORDER BY id" and decode every chunk; otherwise stream the join of
  chunks and chunk_filters on chunk_id ordered by c.id and decode only chunks passing
  _chunk_might_match.
- Per candidate path: skip unless predicate(path); with -e/--existing also require
  Path(path).exists() or .is_symlink(); with -c/--count increment and continue; with -l/--limit
  N stop after N emitted matches; output each match as f"{path}\n" on stdout, or with
  -0/--null as os.fsencode(path) + b"\0" via sys.stdout.buffer. With --count print the total
  count at the end. Connection closed in finally.

CLI SURFACE (exact argparse)
- main(argv: list[str] | None = None) -> int: install SIGPIPE -> SIG_DFL when available; take
  args from argv or sys.argv[1:]; first token "updatedb" or "update" dispatches to updatedb
  parsing, "locate" to locate parsing; anything else is parsed as locate arguments directly.
  Always returns 0; fatal errors exit via sys.exit.
- Shared arg (_add_db_arg): -d/--db, default=_default_db(), help "database file (default:
  %(default)s)".
- updatedb parser: prog="locate.py updatedb", description="Build or rebuild the compressed
  file-name database."; -r/--root dest="roots", action="append", default=[], metavar="DIR",
  help "directory to index (repeatable)"; -p/--prune action="append" default=[] metavar="DIR"
  help "directory to skip (repeatable)"; -q/--quiet store_true help "suppress the summary
  line".
- locate parser: prog="locate.py", description="Find files by name in a compressed database.";
  -i/--ignore-case (store_true, no help); -b/--basename help "match against the basename
  only"; -r/--regex help "PATTERN is a Python regex"; -l/--limit type=int default=None
  metavar="N" help "stop after N matches"; -c/--count help "print the number of matches
  instead of paths"; -0/--null help "separate results with NUL instead of newline";
  -e/--existing help "only print paths that currently exist"; positional patterns nargs="+"
  metavar="PATTERN".

EDGE CASES & NON-FUNCTIONAL
- Database build is atomic (temp file + os.replace); stale -wal/-shm/-journal sidecars of the
  temp name are removed first; locate never writes to the database (URI read-only +
  query_only). Bloom filters are a pure optimization: any mismatch in stored filter size
  disables pruning conservatively; regex patterns and patterns shorter than 3 bytes always
  decode all chunks. Case-insensitive search works because both the index filter and the
  needles casefold. Unencodable (surrogate) paths are skipped at index time. Entry point:
  "if __name__ == '__main__': raise SystemExit(main())". TYPE_CHECKING imports Callable and
  Iterator from collections.abc."""

from __future__ import annotations
import argparse
import contextlib
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shlex
import signal
import sqlite3
import struct
import sys
import time
from typing import TYPE_CHECKING
import zlib

from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

DEFAULT_PRUNE: frozenset[str] = frozenset((
    "/proc",
    "/sys",
    "/dev",
    "/run",
    "/var/run",
    "/tmp",
    "/var/tmp",
    "/var/cache",
))

ZLIB_LEVEL: int = 9
_HEADER_STRUCT: struct.Struct = struct.Struct("<II")  # (path_count, payload_len)
_ENTRY_STRUCT: struct.Struct = struct.Struct("<HH")  # (prefix_len, suffix_len)

SCHEMA_SQL: str = """
PRAGMA page_size = 4096;
PRAGMA journal_mode = MEMORY;
PRAGMA synchronous = OFF;
PRAGMA temp_store = MEMORY;
PRAGMA cache_size = -65536;

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE chunks (
    id   INTEGER PRIMARY KEY,
    data BLOB NOT NULL
);

CREATE TABLE chunk_filters (
    chunk_id INTEGER PRIMARY KEY,
    filter   BLOB NOT NULL
);
"""


@dataclass(frozen=True)
class MatcherConfig:
    """Store ignore_case, basename_only, use_regex, patterns."""

    ignore_case: bool
    basename_only: bool
    use_regex: bool
    patterns: tuple[str, ...]


@dataclass(frozen=True)
class IndexTuning:
    """Store chunk_size, bloom_bytes."""

    chunk_size: int
    bloom_bytes: int

    @property
    def bloom_bits(self) -> int:
        """Return the bloom bits."""
        return self.bloom_bytes * 8


def _tune_for_path_count(total_paths: int) -> IndexTuning:
    """Select chunk_size and bloom_bytes dynamically based on total indexed paths."""
    if total_paths < 50_000:
        return IndexTuning(chunk_size=256, bloom_bytes=128)
    if total_paths <= 500_000:
        return IndexTuning(chunk_size=512, bloom_bytes=256)
    return IndexTuning(chunk_size=1024, bloom_bytes=512)


def _default_db() -> str:
    env = os.environ.get("LOCATE_DB")
    if env:
        return str(Path(env).expanduser())
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return str(base / "locate" / "locatedb.sqlite")


def _pick_roots(cli_roots: list[str]) -> list[str]:

    if cli_roots:
        raw = list(cli_roots)
    else:
        env = os.environ.get("LOCATE_ROOTS")
        if env:
            raw = shlex.split(env)
        else:
            raw = [str(Path.home())]
            prefix = os.environ.get("PREFIX")
            if prefix:
                raw.append(prefix)
            for extra in ("/sdcard", "/storage/emulated/0"):
                if Path(extra).is_dir():
                    raw.append(extra)

    candidates: list[str] = []
    for item in raw:
        normalized = Path(item).expanduser().absolute()
        if normalized.is_dir():
            candidates.append(str(normalized))
        else:
            print(f"locate: skipping non-directory root: {normalized}", file=sys.stderr)

    candidates.sort(key=len)
    roots: list[str] = []
    for candidate in candidates:
        if not any(candidate == existing or candidate.startswith(existing + os.sep) for existing in roots):
            roots.append(candidate)

    if not roots:
        sys.exit("locate: no usable roots to index")
    return roots


def _walk(roots: list[str], prune: frozenset[str]) -> Iterator[str]:
    yield from roots
    stack = list(roots)
    while stack:
        current_dir = stack.pop()
        try:
            entries = os.scandir(current_dir)
        except OSError:
            continue
        with entries:
            for entry in entries:
                path = entry.path
                yield path
                try:
                    if entry.is_dir(follow_symlinks=False) and path not in prune:
                        stack.append(path)
                except OSError:
                    pass


def _trigram_bits(trigram: bytes, bloom_bits: int) -> tuple[int, int]:
    """Map a 3-byte trigram to two bit indices in [0, bloom_bits)."""
    h1 = zlib.crc32(trigram) % bloom_bits
    h2 = zlib.adler32(trigram, 1) % bloom_bits
    if h2 == h1:
        h2 = (h2 + 1) % bloom_bits
    return h1, h2


def _set_bit(buf: bytearray, bit_idx: int) -> None:
    buf[bit_idx >> 3] |= 1 << (bit_idx & 7)


def _has_bit(buf: bytes | bytearray, bit_idx: int) -> bool:
    return bool(buf[bit_idx >> 3] & (1 << (bit_idx & 7)))


def _build_chunk_filter(paths: list[str], bloom_bytes: int) -> bytes:
    """Build a compressed chunk-level trigram Bloom filter across all paths in a chunk."""
    bloom_bits = bloom_bytes * 8
    bits = bytearray(bloom_bytes)
    for path in paths:
        variants = {os.fsencode(path), os.fsencode(path.casefold())}
        for raw in variants:
            if len(raw) < 3:
                continue
            for i in range(len(raw) - 2):
                b1, b2 = _trigram_bits(raw[i : i + 3], bloom_bits)
                _set_bit(bits, b1)
                _set_bit(bits, b2)
    return zlib.compress(bytes(bits), level=ZLIB_LEVEL)


def _encode_chunk(paths: list[str]) -> bytes:
    """Prefix-delta encode a sorted list of paths and compress with zlib."""
    raw_entries: list[tuple[int, bytes]] = []
    prev_bytes = b""
    for path in paths:
        cur_bytes = os.fsencode(path)
        max_prefix = min(len(prev_bytes), len(cur_bytes), 0xFFFF)
        prefix_len = 0
        while prefix_len < max_prefix and prev_bytes[prefix_len] == cur_bytes[prefix_len]:
            prefix_len += 1
        suffix = cur_bytes[prefix_len:]
        raw_entries.append((prefix_len, suffix))
        prev_bytes = cur_bytes

    payload = bytearray()
    for prefix_len, suffix in raw_entries:
        payload.extend(_ENTRY_STRUCT.pack(prefix_len, len(suffix)))
        payload.extend(suffix)

    header = _HEADER_STRUCT.pack(len(paths), len(payload))
    return zlib.compress(header + bytes(payload), level=ZLIB_LEVEL)


def _decode_chunk(blob: bytes) -> list[str]:
    """Decompress and reconstruct paths from a prefix-delta encoded chunk."""
    decompressed = zlib.decompress(blob)
    path_count, expected_payload_len = _HEADER_STRUCT.unpack_from(decompressed, 0)
    offset = _HEADER_STRUCT.size
    payload_end = offset + expected_payload_len
    if payload_end > len(decompressed):
        msg = "corrupt chunk payload length"
        raise ValueError(msg)

    paths: list[str] = []
    prev_bytes = b""
    for _ in range(path_count):
        prefix_len, suffix_len = _ENTRY_STRUCT.unpack_from(decompressed, offset)
        offset += _ENTRY_STRUCT.size
        suffix = decompressed[offset : offset + suffix_len]
        offset += suffix_len
        cur_bytes = prev_bytes[:prefix_len] + suffix
        paths.append(os.fsdecode(cur_bytes))
        prev_bytes = cur_bytes

    return paths


def _read_bloom_bytes(conn: sqlite3.Connection) -> int | None:
    """Read the stored Bloom filter byte size from meta, or None if unavailable."""
    row = conn.execute("SELECT value FROM meta WHERE key = 'bloom_bytes'").fetchone()
    if row is not None:
        try:
            val = int(row[0])
            return val if val > 0 else None
        except ValueError:
            return None
    bits_row = conn.execute("SELECT value FROM meta WHERE key = 'bloom_bits'").fetchone()
    if bits_row is not None:
        try:
            bits_val = int(bits_row[0])
            return (bits_val // 8) if bits_val >= 8 else None
        except ValueError:
            return None
    return None


def _pattern_trigram_sets(cfg: MatcherConfig, bloom_bits: int) -> list[list[tuple[int, int]]] | None:
    """Return trigram bit pairs per pattern if filter pruning is sound, else None."""
    if cfg.use_regex or not cfg.patterns:
        return None
    per_pattern: list[list[tuple[int, int]]] = []
    for pat in cfg.patterns:
        effective = pat.casefold() if cfg.ignore_case else pat
        raw = os.fsencode(effective)
        if len(raw) < 3:
            return None
        pairs = [_trigram_bits(raw[i : i + 3], bloom_bits) for i in range(len(raw) - 2)]
        per_pattern.append(pairs)
    return per_pattern


def _chunk_might_match(filter_blob: bytes, per_pattern: list[list[tuple[int, int]]], expected_bytes: int) -> bool:
    """Return True if at least one pattern's trigrams are all present in the chunk filter."""
    raw_filter = zlib.decompress(filter_blob)
    if len(raw_filter) != expected_bytes:
        return True
    return any(all(_has_bit(raw_filter, b1) and _has_bit(raw_filter, b2) for b1, b2 in pairs) for pairs in per_pattern)


def cmd_updatedb(args: argparse.Namespace) -> None:
    """Run the updatedb subcommand."""
    db_path = Path(args.db).expanduser()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_name(f"{db_path.name}.tmp")

    for suffix in ("", "-wal", "-shm", "-journal"):
        with contextlib.suppress(FileNotFoundError):
            Path(f"{tmp_path}{suffix}").unlink()

    roots = _pick_roots(args.roots)
    extra_prune = (str(Path(p).expanduser().absolute()) for p in args.prune)
    prune = DEFAULT_PRUNE | frozenset(extra_prune)

    t0 = time.monotonic()
    seen: set[str] = set()
    for raw_path in _walk(roots, prune):
        try:
            os.fsencode(raw_path)
        except UnicodeEncodeError:
            continue
        seen.add(raw_path)

    sorted_paths = sorted(seen)
    total_paths = len(sorted_paths)
    seen.clear()

    tuning = _tune_for_path_count(total_paths)

    conn = sqlite3.connect(str(tmp_path))
    try:
        conn.executescript(SCHEMA_SQL)
        chunk_rows: list[tuple[bytes]] = []
        filter_rows: list[tuple[int, bytes]] = []

        chunk_id = 0
        for idx in range(0, total_paths, tuning.chunk_size):
            chunk_id += 1
            slice_paths = sorted_paths[idx : idx + tuning.chunk_size]
            chunk_rows.append((_encode_chunk(slice_paths),))
            filter_rows.append((chunk_id, _build_chunk_filter(slice_paths, tuning.bloom_bytes)))

        conn.executemany("INSERT INTO chunks(data) VALUES (?)", chunk_rows)
        conn.executemany("INSERT INTO chunk_filters(chunk_id, filter) VALUES (?, ?)", filter_rows)
        conn.executemany(
            "INSERT INTO meta(key, value) VALUES (?, ?)",
            [
                ("format", "plocate-lite-bloom-v2"),
                ("path_count", str(total_paths)),
                ("chunk_size", str(tuning.chunk_size)),
                ("bloom_bytes", str(tuning.bloom_bytes)),
                ("bloom_bits", str(tuning.bloom_bits)),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    os.replace(tmp_path, db_path)
    elapsed = time.monotonic() - t0

    if not args.quiet:
        size_bytes = db_path.stat().st_size
        print(
            f"locate: indexed {total_paths:,} paths from {len(roots)} root(s) in {elapsed:.1f}s "
            f"(chunk={tuning.chunk_size}, bloom={tuning.bloom_bytes}B), "
            f"db size {size_bytes / 1e6:.2f} MB",
            file=sys.stderr,
        )


def _build_predicate(cfg: MatcherConfig) -> Callable[[str], bool]:
    if cfg.use_regex:
        flags = re.IGNORECASE if cfg.ignore_case else 0
        compiled = [re.compile(pat, flags) for pat in cfg.patterns]

        def match_regex(path: str) -> bool:
            target = Path(path).name if cfg.basename_only else path
            return any(regex.search(target) is not None for regex in compiled)

        return match_regex

    needles = [pat.casefold() for pat in cfg.patterns] if cfg.ignore_case else list(cfg.patterns)

    def match_substring(path: str) -> bool:
        target = Path(path).name if cfg.basename_only else path
        if cfg.ignore_case:
            target = target.casefold()
        return any(needle in target for needle in needles)

    return match_substring


def _iter_candidate_paths(conn: sqlite3.Connection, cfg: MatcherConfig) -> Iterator[str]:
    bloom_bytes = _read_bloom_bytes(conn)
    per_pattern = _pattern_trigram_sets(cfg, bloom_bytes * 8) if bloom_bytes is not None else None
    if per_pattern is None or bloom_bytes is None:
        for (blob,) in conn.execute("SELECT data FROM chunks ORDER BY id"):
            yield from _decode_chunk(blob)
        return

    rows = conn.execute("""
        SELECT c.data, f.filter
        FROM chunks AS c
        JOIN chunk_filters AS f ON f.chunk_id = c.id
        ORDER BY c.id
        """)
    for blob, filter_blob in rows:
        if not _chunk_might_match(filter_blob, per_pattern, bloom_bytes):
            continue
        yield from _decode_chunk(blob)


def cmd_locate(args: argparse.Namespace) -> None:
    """Run the locate subcommand."""
    db_file = Path(args.db).expanduser()
    if not db_file.is_file():
        prog = Path(sys.argv[0]).name
        sys.exit(f"locate: database not found: {db_file} (run `{prog} updatedb` first)")

    cfg = MatcherConfig(
        ignore_case=bool(args.ignore_case),
        basename_only=bool(args.basename),
        use_regex=bool(args.regex),
        patterns=tuple(args.patterns),
    )

    try:
        predicate = _build_predicate(cfg)
    except re.error as exc:
        sys.exit(f"locate: invalid regular expression: {exc}")

    conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only = ON")
        emitted = 0
        count = 0

        for path in _iter_candidate_paths(conn, cfg):
            if not predicate(path):
                continue
            if args.existing:
                p_obj = Path(path)
                if not (p_obj.exists() or p_obj.is_symlink()):
                    continue
            if args.count:
                count += 1
                continue
            if args.limit is not None and emitted >= args.limit:
                break

            if args.null:
                sys.stdout.buffer.write(os.fsencode(path) + b"\0")
            else:
                sys.stdout.write(f"{path}\n")
            emitted += 1

        if args.count:
            print(count)
    finally:
        conn.close()


def _add_db_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-d", "--db", default=_default_db(), help="database file (default: %(default)s)")


def _parse_updatedb(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="locate.py updatedb", description="Build or rebuild the compressed file-name database."
    )
    _add_db_arg(parser)
    parser.add_argument(
        "-r", "--root", dest="roots", action="append", default=[], metavar="DIR", help="directory to index (repeatable)"
    )
    parser.add_argument(
        "-p", "--prune", action="append", default=[], metavar="DIR", help="directory to skip (repeatable)"
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="suppress the summary line")
    return parser.parse_args(argv)


def _parse_locate(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="locate.py", description="Find files by name in a compressed database.")
    _add_db_arg(parser)
    parser.add_argument("-i", "--ignore-case", action="store_true")
    parser.add_argument("-b", "--basename", action="store_true", help="match against the basename only")
    parser.add_argument("-r", "--regex", action="store_true", help="PATTERN is a Python regex")
    parser.add_argument("-l", "--limit", type=int, default=None, metavar="N", help="stop after N matches")
    parser.add_argument("-c", "--count", action="store_true", help="print the number of matches instead of paths")
    parser.add_argument("-0", "--null", action="store_true", help="separate results with NUL instead of newline")
    parser.add_argument("-e", "--existing", action="store_true", help="only print paths that currently exist")
    parser.add_argument("patterns", nargs="+", metavar="PATTERN")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the command-line interface."""
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("updatedb", "update"):
        cmd_updatedb(_parse_updatedb(args[1:]))
    elif args and args[0] == "locate":
        cmd_locate(_parse_locate(args[1:]))
    else:
        cmd_locate(_parse_locate(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
