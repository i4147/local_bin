#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: sortplan.py - plan, apply and undo rule-based file organization.

PURPOSE & SCOPE
- Implement sortplan, a single-file Python 3.12+ CLI that organizes files: it classifies files
  under scan roots with TOML rules, writes a persistent JSON plan of proposed moves plus
  duplicate-quarantine entries, applies plans with a durable JSONL undo journal, and undoes
  applies. Duplicate content is never deleted; extra copies are moved to a quarantine.
- Target platform is Linux/Termux (Android); begin the file with the Termux env-python shebang.
- Stdlib-only core. Hard import: loguru (a stderr sink is configured at import time but no log
  records are ever emitted). Optional, imported lazily: python-magic (required by sniff(), so a
  rule using 'mime' needs it), pypdf and Pillow (only inside the metadata subprocess worker).

CLI SURFACE (argparse, subparsers with dest='command'; the parser sets no description/epilog)
- plan ROOT ...: roots nargs='*' metavar ROOT default ['.']; flags --config, --recursive,
  --follow-symlinks, --keep choices ('oldest','newest','shallowest') default 'oldest',
  --max-inspect-ms int default 200, --json, --state-dir default str(DEFAULT_STATE).
- dedupe ROOT ...: the same scan options plus --by choices ['content'] default 'content'.
- apply: --plan (required), --yes flag default False.
- undo: --last flag default False, --plan-id default None, --json flag default False,
  --state-dir.
- explain FILE ...: file nargs='+'; --config (required), --max-inspect-ms int default 200,
  --json flag default False.
- Exit codes: 0 success; 1 when apply/undo finished but its result 'errors' list is non-empty;
  2 on any escaping OSError, ValueError, RuntimeError, KeyError, TypeError or
  tomllib.TOMLDecodeError (stderr line 'sortplan: {exc}') and when no subcommand is given.
- plan/dedupe build one independent plan per root, printed sequentially; with --json they print
  json.dumps(plan, indent=2, ensure_ascii=True), otherwise print_plan(plan). apply/undo always
  print json.dumps(result, indent=2). explain prints one JSON object per file and adds key
  'destination' (str(destination(path, result))) only when a rule matched.

PUBLIC INTERFACE - pin every top-level name and signature exactly as follows
- VERSION: int = 1; DEFAULT_STATE = Path.home() / '.sortplan'; CHUNK: int = 1024 * 1024.
- ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,80}$'); DATE_RE = a compiled regex matching
  (19xx|20xx) then month then day separated by '-', '_', '.' or space (module constant,
  unused at runtime but part of the surface).
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  os.scandir-based drop-in for Path.glob/rglob; same semantics (*, ?, [...], whole-component
  '**', dotfiles matched, '**' never enters symlinked dirs); rejects absolute patterns
  (NotImplementedError), empty non-recursive patterns (ValueError) and non-component '**'.
- absolute(path: str | Path) -> Path: Path(path).expanduser().resolve().
- safe_id(value: str) -> str: fullmatch ID_RE else ValueError('invalid plan id').
- utc_now() -> str: dt.datetime.now(dt.UTC).isoformat(timespec='seconds') with '+00:00'
  replaced by 'Z'.
- digest(path: Path) -> str: sha256 hex of regular-file bytes streamed in CHUNK blocks, or of
  os.fsencode(os.readlink(path)) for a symlink.
- fingerprint(path: Path) -> dict[str, Any]: lstat; kind 'symlink' or 'file' (any other type
  raises ValueError 'not a regular file: {path}'); hash; lstat again and raise RuntimeError
  'file changed while hashing: {path}' when (st_dev, st_ino, st_size, st_mtime_ns) differ;
  return keys 'sha256', 'size', 'mtime_ns', 'kind'.
- same_content(path: Path, item: Mapping[str, Any], *, mtime: bool = False) -> bool:
  fingerprint and compare kind, size and sha256 (plus mtime_ns when mtime); False on any
  OSError/ValueError/RuntimeError.
- size_value(value: str | float) -> int: reject bool and negative numbers; strings must
  fullmatch (case-insensitive) r'\s*(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB|KIB|MIB|GIB|TIB)?\s*';
  decimal units are powers of 1000, *IB units powers of 1024, default unit B.
- load_config(path: str | Path | None) -> dict[str, Any]: tomllib.load when a path is given,
  else {'general': {}, 'rule': []}; validate general.on_conflict in ('rename', 'skip',
  'conflicts_dir') default 'rename' and min_age_days non-negative default 1; each rule needs
  str name, str dest and a non-empty dict match with keys drawn only from 'glob', 'ext',
  'filename', 'mime', 'min_size', 'max_size', 'text'; compile 'filename'/'text' as regexes
  and validate sizes via size_value. general.root is never read by the code.
- sniff(path: Path) -> str: begins with 'import magic' (so python-magic must be installed
  whenever sniff runs); read the first 4096 bytes and map magic prefixes to MIME: b'%PDF-' ->
  application/pdf; PNG signature -> image/png; b'\xff\xd8\xff' -> image/jpeg; b'\x7fELF' ->
  application/x-executable; b'MZ' -> application/x-dosexec; b'PK\x03\x04' -> application/zip;
  b'ustar' at bytes 257:262 (only when len > 262) -> application/x-tar; b'ID3' -> audio/mpeg.
  For b'BZh', b'\x1f\x8b' or b'\xfd7zXZ\x00' decompress at most 512 bytes (bz2, zlib with
  wbits=31, lzma with memlimit 16 MiB) to detect a tar header, else return application/x-bzip2,
  application/gzip or application/x-xz (also the fallback when decompression fails). Then use
  magic.from_buffer(data, mime=True) unless it is empty or 'application/octet-stream'; final
  fallback 'application/octet-stream'.
- _metadata_worker(path: str, conn: Any) -> None: child-process body; imports
  xml.etree.ElementTree, zipfile, PIL.Image and pypdf.PdfReader locally; extracts: .pdf ->
  'date' from metadata /CreationDate and 'text' from page 0 extract_text() truncated to 100000
  chars; .jpg/.jpeg/.png/.tif/.tiff/.webp -> EXIF tag 36867 (fallback: IFD 34665 lookup);
  .docx/.xlsx/.pptx -> docProps/core.xml (entry at most 1000000 bytes) element whose tag ends
  with '}created'; .mp3 -> hand-rolled ID3v2.3/v2.4 reader over the first 262144 bytes finding
  TDRC/TYER frames (v2.4 synchsafe sizes; encoding byte selects latin-1/utf-16/utf-16-be/
  utf-8, trailing NULs stripped); swallow all extraction errors; conn.send(result) then
  conn.close().
- metadata(path: Path, budget_ms: int) -> tuple[dict[str, str], str]: when budget_ms <= 0 or
  the lowercase suffix is not one of .pdf .jpg .jpeg .png .tif .tiff .webp .docx .xlsx .pptx
  .mp3 return ({}, 'not inspected'); otherwise a 'spawn' multiprocessing Process runs
  _metadata_worker with a duplex=False Pipe; parent.poll(budget_ms / 1000) -> received dict
  with 'inspected', timeout -> ({}, 'inspection timed out'), launch failure -> ({},
  'inspection unavailable: {ExceptionTypeName}'); finally close both ends and terminate then
  kill a still-alive child.
- parsed_date(value: str) -> dict[str, str]: find r'(19\d{2}|20\d{2})[-:_. ]?(\d{2})[-:_. ]?(\d{2})'
  and validate via dt.date -> {'year': 4-digit, 'month': 2-digit, 'day': 2-digit}; a value that
  is exactly a 4-digit year -> {'year': ...}; otherwise {}.
- _values(value: Any) -> list[str]: a str becomes a one-item list; an all-str list passes
  through; anything else raises ValueError.
- classify(path: Path, config: Mapping[str, Any], budget_ms: int) -> dict[str, Any]: first
  matching rule in config order wins; conditions inside one rule are ANDed, evaluated
  cheapest-first: glob (fnmatch.fnmatchcase on the file name, any pattern), ext (lowercase
  suffix without leading dot), min_size/max_size (vs lstat size), filename (re.search on the
  name; non-None named groups captured), mime (sniff lazily), text (re.search on the metadata
  first-page text; named groups captured). Date fields: filename date first (date_source
  'filename'); a captured group 'year' that is exactly 4 digits overrides the year
  ('rule capture'); missing fields borrow from embedded metadata via date = {**extracted,
  **date} ('embedded metadata'); mtime fills the rest ('mtime fallback', or ' (missing fields
  from mtime)' appended when the primary source was partial). Return keys: rule, dest_template,
  groups, date, date_source, mime, inspection, matched; when nothing matched: rule None,
  groups {}, reason 'no matching rule', mime, inspection.
- destination(path: Path, result: Mapping[str, Any]) -> Path: fields = {'ext': lowercase
  suffix without dot or 'no-extension'} + date fields + capture groups; every value must be a
  str other than '', '.', '..' containing no '/', '\' or NUL (ValueError 'unsafe template
  value for {key}'); render the dest template with str.format_map (format errors ->
  ValueError 'bad destination template: {exc}'); return absolute(rendered) / path.name.
- available(path: Path, reserved: set[str]) -> bool: False when the case-folded path string is
  in reserved, the path exists or is a symlink, or the parent listing holds a case-fold-equal
  name; FileNotFoundError in the parent -> True.
- suffix_name(name: str, n: int) -> str: insert ' (n)' before the suffix, truncating the stem
  so the encoded component fits 255 bytes; empty stem -> ValueError.
- choose_destination(target: Path, policy: str, reserved: set[str], state: Path, plan_id: str)
  -> Path | None: take the target when available (reserving its case-folded form); policy
  'skip' -> None; policy 'conflicts_dir' retargets to state/conflicts/{plan_id}/{name}; then
  numbered ' (n)' candidates n = 1..99999; exhaustion -> RuntimeError 'too many naming
  collisions'.
- scan(root: Path, recursive: bool, follow_symlinks: bool, state: Path) -> Iterator[Path]:
  ValueError 'not a directory: {root}' when root is not a directory; entries sorted by
  (name.casefold(), name); skip the state directory itself and any entry named '.sortplan';
  yield regular files; yield symlinked files only when follow_symlinks; recurse into real
  subdirectories only when recursive; never descend symlinked directories; skip OSError rows.
- _atomic_json(path: Path, obj: Any) -> None: tempfile.mkstemp(prefix='.plan-', dir=parent),
  json.dump(obj, indent=2, ensure_ascii=True) plus a trailing newline, flush + fsync,
  os.replace onto the target, sync_dir(parent), unlink tmp on failure.
- sync_dir(path: Path) -> None: best-effort fsync of an O_RDONLY|O_DIRECTORY fd; ignore OSError.
- build_plan(root: str | Path, config: Mapping[str, Any], *, state: str | Path =
  DEFAULT_STATE, recursive: bool = False, follow_symlinks: bool = False, keep: str = 'oldest',
  budget_ms: int = 200, dedupe_only: bool = False, now: float | None = None) -> dict[str, Any].
- append_record(journal: Path, record: Mapping[str, Any]) -> None: one compact JSON line
  (separators (',', ':'), ensure_ascii) appended via os.open(O_WRONLY|O_CREAT|O_APPEND,
  0o600), full-write loop (short write -> OSError 'short journal write'), fsync, sync_dir.
- read_records(journal: Path) -> list[dict[str, Any]]: tolerate only an incomplete final line
  (no trailing newline); any other bad line -> ValueError 'corrupt journal at line {n}'.
- repair_journal_tail(journal: Path) -> None: truncate a torn final record or append the
  missing newline; fsync.
- make_destination_dirs(path: Path, journal: Path) -> None: for missing ancestors, shallowest
  first: 'mkdir_intent' record, mkdir (FileExistsError tolerated for directories), then
  'mkdir_created' record + sync_dir of the parent.
- move_noreplace(src: Path, dst: Path, expected: Mapping[str, Any]) -> None: see ALGORITHMS.
- _journal_path(state: Path, plan_id: str) -> Path: state / 'journals' / (safe_id(plan_id) +
  '.jsonl').
- _apply_plan_unlocked(plan_path: str | Path, *, yes: bool = False, fail_after: int | None =
  None) -> dict[str, Any]; _undo_plan_unlocked(plan_id: str, *, state: str | Path =
  DEFAULT_STATE) -> dict[str, Any].
- operation_lock(state: Path, plan_id: str) -> @contextlib.contextmanager yielding None:
  flock(LOCK_EX|LOCK_NB) on state/locks/{safe_id(plan_id)}.lock (0o600); held lock ->
  RuntimeError 'another operation is using this journal'.
- apply_plan(plan_path: str | Path, *, yes: bool = False, fail_after: int | None = None) ->
  dict[str, Any]: validate yes, load the plan, lock, delegate to _apply_plan_unlocked.
- undo_plan(plan_id: str, *, state: str | Path = DEFAULT_STATE) -> dict[str, Any]: lock then
  delegate to _undo_plan_unlocked.
- last_plan_id(state: str | Path = DEFAULT_STATE) -> str: newest state/journals/*.jsonl by its
  'begin' record started_ns (ties by filename); none -> FileNotFoundError 'no journals found'.
- print_plan(plan: Mapping[str, Any]) -> None; make_parser() -> argparse.ArgumentParser;
  main(argv: Sequence[str] | None = None) -> int; logger configured via logger.remove() then
  logger.add(sys.stderr, level=os.environ.get('LOGURU_LEVEL', 'INFO'), format with
  '{time:HH:mm:ss}' green, '{level: <8}' and '{message}' level-colored).
- Guard: if __name__ == '__main__': raise SystemExit(main()).

ALGORITHMS & INVARIANTS
- build_plan: resolve root and state; equal -> ValueError 'state directory cannot be the scan
  root'; keep not in ('oldest','newest','shallowest') -> ValueError 'invalid keep policy';
  budget_ms < 0 -> ValueError 'inspection budget must be nonnegative'. plan_id = UTC strftime
  '%Y%m%dT%H%M%SZ' + '-' + uuid.uuid4().hex[:8]. Scan; entries younger than min_age_days are
  recorded in 'skipped' with reason 'younger than min_age_days'; fingerprint the rest (errors
  also go to 'skipped'). Group candidates with kind 'file' by (size, sha256); groups of two or
  more are duplicates; sort members by keep policy ('oldest' (mtime_ns, path), 'newest'
  (-mtime_ns, path), 'shallowest' (relative-path depth, path)); first member kept, others
  quarantined to state/quarantine/{plan_id}/{path relative to root} and excluded from rule
  classification. Remaining candidates (unless dedupe_only) are classified; matched files get
  destination(); a target equal to the source is unsorted with reason 'already at destination';
  choose_destination may yield a conflict-suffixed name (move flag 'conflict' True) or, under
  policy 'skip', unsorted reason 'destination collision (skip)'; classification/destination
  errors land in 'unsorted' with the exception text. Plan dict keys: version, id, created,
  root, state_dir, moves, duplicates, unsorted, skipped, keep, recursive, follow_symlinks,
  plan_path. Move dicts: src, dst, sha256, size, mtime_ns, kind, rule, details (the classify
  result), conflict. Persist with _atomic_json to state/plans/{plan_id}.json; planning writes
  nothing else. Duplicate dicts: keep, copies, reclaimable_bytes.
- apply: _apply_plan_unlocked requires yes (PermissionError 'apply requires explicit --yes');
  plan['version'] must equal VERSION (ValueError 'unsupported plan version'); create the
  journal exclusively with os.open(O_CREAT|O_EXCL|O_WRONLY, 0o600) + fsync + sync_dir so a
  plan can only be applied once; 'begin' record carries plan_id, absolute plan_path and
  started_ns = time.time_ns(). Per move: both paths must be absolute (ValueError 'plan paths
  must be absolute'); same_content(src, item, mtime=True) else error 'source missing or
  changed since planning'; available(dst, set()) else error 'destination now exists; re-plan';
  make_destination_dirs; write-ahead 'move' record (ts, op, index, src, dst, sha256, size,
  mtime_ns, kind, rule, conflict); move_noreplace; then 'moved' or 'move_error' record.
  End with 'apply_end' (completed, errors); return {'plan_id', 'journal', 'completed',
  'errors'}. fail_after is a test hook that raises RuntimeError 'simulated interruption' after
  that many completed moves (immediately when <= 0).
- move_noreplace: mkdir dst.parent; dst must be free (FileExistsError 'destination exists:
  {dst}'); prefer os.link(src, dst, follow_symlinks=False); on EXDEV/EPERM/EACCES/ENOTSUP/
  EOPNOTSUPP fall back: symlink -> os.symlink(os.readlink(src), dst) + best-effort utime
  restore; regular file -> exclusive O_WRONLY|O_CREAT|O_EXCL fd mode 0o600, copy with
  shutil.copyfileobj in CHUNK blocks, flush + fsync, shutil.copystat, verify
  same_content(dst, expected), and unlink dst on any failure. Before unlinking the source,
  verify same_content(src, expected, mtime=True) and same_content(dst, expected) (RuntimeError
  'source or destination changed during move; both retained'); then unlink src and sync_dir
  both parents.
- undo: repair_journal_tail, read_records, iterate 'move' records in reverse: src present and
  dst absent -> count 'already' when identical, else error 'original path exists but differs;
  refusing'; both present -> error 'both paths exist; manual resolution required'; both
  absent -> error 'both paths missing'; dst modified -> error 'destination modified; refusing
  to undo'; otherwise journal 'undo_intent' (src and dst swapped), move_noreplace(dst, src,
  item-with-current-mtime), os.utime restoring the original mtime_ns, 'undone' record.
  Afterwards rmdir (never force) exactly the directories recorded as mkdir_created, newest
  first, ignoring errors. Append 'undo_end' (restored, already, errors); return {'plan_id',
  'restored', 'already', 'errors'}.
- print_plan output, exactly: 'WOULD MOVE ({n} files, {total} bytes)'; one line per move
  '  {dst!r} <- {src!r} [{rule}; date={details[date_source]}]'; 'DUPLICATES ({n} groups;
  {bytes} bytes in extra copies; quarantined, not reclaimed)'; per group '  keep {keep!r};
  quarantine {copies!r}'; 'UNSORTED ({n}); SKIPPED ({n})'; per unsorted '  {path!r}: {reason
  or "unsorted"}'; per skipped '  skipped {path!r}: {reason}'; finally 'Apply: python
  sortplan.py apply --plan {plan_path!r} --yes'.

EDGE CASES & ERROR HANDLING
- Non-regular, non-symlink entries fail fingerprint (ValueError) and are skipped with the
  exception text; symlinks are hashed by target string and never join duplicate groups.
- Undo without --last or --plan-id passes plan_id None into safe_id -> TypeError, caught by
  main as exit 2 with the 'sortplan: {exc}' stderr line.
- min_age_days compares mtime against the planning-time now (injectable via build_plan(now=)).
- Journal corruption other than a torn final line is fatal (ValueError); a torn tail is
  repaired before undo appends.
- KeyboardInterrupt is not caught anywhere; it propagates with a traceback.

NON-FUNCTIONAL
- Deterministic scan order and case-fold collision checks; plans and journals are written
  atomically with fsync-before-replace ordering and write-ahead intents before every action;
  hashing streams 1 MiB chunks; metadata parsing is bounded (4096 magic bytes, 512 decompressed
  bytes, 256 KiB ID3, 100000 chars of PDF text, 1 MiB core.xml) and isolated in a killable
  subprocess under a wall-clock budget; filenames are never passed through a shell."""

from __future__ import annotations
import argparse
import bz2
import contextlib
import datetime as dt
import errno
import fcntl
import fnmatch
from fnmatch import translate
import hashlib
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time
from typing import TYPE_CHECKING, Any
import uuid
import zlib

from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator, Mapping, Sequence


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

VERSION: int = 1
DEFAULT_STATE = Path.home() / ".sortplan"
CHUNK: int = 1024 * 1024
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
DATE_RE = re.compile(
    r"(?<!\d)(?P<year>19\d{2}|20\d{2})[-_. ](?P<month>0?[1-9]|1[0-2])[-_. ](?P<day>0?[1-9]|[12]\d|3[01])(?!\d)"
)


def absolute(path: str | Path) -> Path:
    """Expand user home and make an absolute path without resolving symlinks."""
    return Path(path).expanduser().resolve()


def safe_id(value: str) -> str:
    """Reject traversal and malformed plan IDs."""
    if not ID_RE.fullmatch(value):
        msg = "invalid plan id"
        raise ValueError(msg)
    return value


def utc_now() -> str:
    """Return a UTC timestamp suitable for an audit record."""
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def digest(path: Path) -> str:
    """SHA-256 of regular file bytes, or of a symlink's stored target string."""
    h = hashlib.sha256()
    if path.is_symlink():
        h.update(os.fsencode(os.readlink(path)))
    else:
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(CHUNK), b""):
                h.update(block)
    return h.hexdigest()


def fingerprint(path: Path) -> dict[str, Any]:
    """Capture and verify the identity of a file without following symlinks."""
    before = path.lstat()
    kind = "symlink" if stat.S_ISLNK(before.st_mode) else "file"
    if kind == "file" and not stat.S_ISREG(before.st_mode):
        msg = f"not a regular file: {path}"
        raise ValueError(msg)
    sha = digest(path)
    after = path.lstat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        msg = f"file changed while hashing: {path}"
        raise RuntimeError(msg)
    return {"sha256": sha, "size": after.st_size, "mtime_ns": after.st_mtime_ns, "kind": kind}


def same_content(path: Path, item: Mapping[str, Any], *, mtime: bool = False) -> bool:
    """Check kind, length and hash (and optionally mtime), returning false on IO errors."""
    try:
        info = fingerprint(path)
        return all(info[k] == item[k] for k in ("kind", "size", "sha256")) and (
            not mtime or info["mtime_ns"] == item["mtime_ns"]
        )
    except (OSError, ValueError, RuntimeError):
        return False


def size_value(value: str | float) -> int:
    """Parse non-negative sizes such as 20MB, 12 MiB and integer bytes."""
    if isinstance(value, bool):
        msg = "boolean is not a size"
        raise ValueError(msg)
    if isinstance(value, (int, float)):
        if value < 0:
            msg = "negative size"
            raise ValueError(msg)
        return int(value)
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB|KIB|MIB|GIB|TIB)?\s*", value, re.IGNORECASE)
    if not m:
        msg = f"invalid size: {value!r}"
        raise ValueError(msg)
    unit = (m.group(2) or "B").upper()
    multipliers = {
        "B": 1,
        "KB": 1000,
        "MB": 1000**2,
        "GB": 1000**3,
        "TB": 1000**4,
        "KIB": 1024,
        "MIB": 1024**2,
        "GIB": 1024**3,
        "TIB": 1024**4,
    }
    return int(float(m.group(1)) * multipliers[unit])


def load_config(path: str | Path | None) -> dict[str, Any]:
    """Load and validate the supported TOML settings and ordered rules."""
    import tomllib

    config: dict[str, Any] = {"general": {}, "rule": []}
    if path:
        with open(path, "rb") as f:
            config = tomllib.load(f)
    general = config.setdefault("general", {})
    rules = config.setdefault("rule", [])
    if not isinstance(general, dict) or not isinstance(rules, list):
        msg = "invalid configuration"
        raise ValueError(msg)
    if general.get("on_conflict", "rename") not in ("rename", "skip", "conflicts_dir"):
        msg = "on_conflict must be rename, skip or conflicts_dir"
        raise ValueError(msg)
    if float(general.get("min_age_days", 1)) < 0:
        msg = "min_age_days must be nonnegative"
        raise ValueError(msg)
    for rule in rules:
        if (
            not isinstance(rule, dict)
            or not isinstance(rule.get("name"), str)
            or not isinstance(rule.get("dest"), str)
            or not isinstance(rule.get("match"), dict)
        ):
            msg = "every rule requires name, dest and a match table"
            raise ValueError(msg)
        match = rule["match"]
        if not match or set(match) - {"glob", "ext", "filename", "mime", "min_size", "max_size", "text"}:
            msg = f"unsupported or empty match in {rule['name']!r}"
            raise ValueError(msg)
        for key in ("filename", "text"):
            if key in match:
                re.compile(match[key])
        for key in ("min_size", "max_size"):
            if key in match:
                size_value(match[key])
    return config


def sniff(path: Path) -> str:
    """Return a best-effort MIME type from magic bytes; optional libmagic fallback."""
    import magic

    with path.open("rb") as f:
        data = f.read(4096)
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x7fELF"):
        return "application/x-executable"
    if data.startswith(b"MZ"):
        return "application/x-dosexec"
    if data.startswith(b"PK\x03\x04"):
        return "application/zip"
    if len(data) > 262 and data[257:262] == b"ustar":
        return "application/x-tar"
    if data.startswith((b"BZh", b"\x1f\x8b", b"\xfd7zXZ\x00")):
        # Inspect only 4 KiB of compressed input and at most 512 decompressed bytes.
        try:
            if data.startswith(b"BZh"):
                head = bz2.BZ2Decompressor().decompress(data, max_length=512)
                fallback = "application/x-bzip2"
            elif data.startswith(b"\x1f\x8b"):
                head = zlib.decompressobj(31).decompress(data, 512)
                fallback = "application/gzip"
            else:
                head = lzma.LZMADecompressor(memlimit=16 * 1024 * 1024).decompress(data, max_length=512)
                fallback = "application/x-xz"
            if len(head) > 262 and head[257:262] == b"ustar":
                return "application/x-tar"
            return fallback
        except Exception:
            if data.startswith(b"BZh"):
                return "application/x-bzip2"
            if data.startswith(b"\x1f\x8b"):
                return "application/gzip"
            return "application/x-xz"
    if data.startswith(b"ID3"):
        return "audio/mpeg"
    try:
        value = magic.from_buffer(data, mime=True)
        if value and value != "application/octet-stream":
            return str(value)
    except Exception:
        pass
    return "application/octet-stream"


def _metadata_worker(path: str, conn: Any) -> None:
    """Extract a bounded amount of optional metadata in an isolated process."""
    import xml.etree.ElementTree as ET
    import zipfile

    from PIL import Image
    from pypdf import PdfReader

    result: dict[str, str] = {}
    p = Path(path)
    try:
        ext = p.suffix.lower()
        if ext == ".pdf":
            try:
                reader = PdfReader(str(p))
                if reader.metadata and reader.metadata.get("/CreationDate"):
                    result["date"] = str(reader.metadata["/CreationDate"])
                if reader.pages:
                    result["text"] = (reader.pages[0].extract_text() or "")[:100_000]
            except Exception:
                pass
        elif ext in (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"):
            try:
                with Image.open(p) as im:
                    exif = im.getexif()
                    raw = exif.get(36867)
                    if not raw and hasattr(exif, "get_ifd"):
                        raw = exif.get_ifd(34665).get(36867)
                    if raw:
                        result["date"] = str(raw)
            except Exception:
                pass
        elif ext in (".docx", ".xlsx", ".pptx"):
            try:
                with zipfile.ZipFile(p) as z:
                    info = z.getinfo("docProps/core.xml")
                    if info.file_size <= 1_000_000:
                        root = ET.fromstring(z.read(info))
                        for el in root.iter():
                            if el.tag.endswith("}created") and el.text:
                                result["date"] = el.text
                                break
            except Exception:
                pass
        elif ext == ".mp3":
            # Minimal ID3v2.3/v2.4 text-date reader, bounded to 256 KiB.
            with p.open("rb") as f:
                data = f.read(262144)
            if data[:3] == b"ID3" and len(data) >= 10 and data[3] in (3, 4):
                pos = 10
                while pos + 10 <= len(data):
                    key, rawlen = data[pos : pos + 4], data[pos + 4 : pos + 8]
                    n = (
                        int.from_bytes(rawlen, "big")
                        if data[3] == 3
                        else sum((b & 127) << (7 * (3 - i)) for i, b in enumerate(rawlen))
                    )
                    if not n or n > len(data) - pos - 10:
                        break
                    raw = data[pos + 10 : pos + 10 + n]
                    if key in (b"TDRC", b"TYER") and raw:
                        encoding = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}.get(raw[0], "utf-8")
                        result["date"] = raw[1:].decode(encoding, errors="replace").strip("\x00")
                        break
                    pos += 10 + n
    except Exception:
        pass
    try:
        conn.send(result)
    except Exception:
        pass
    finally:
        conn.close()


def metadata(path: Path, budget_ms: int) -> tuple[dict[str, str], str]:
    """Run optional parsers in a killable subprocess with a wall-clock time budget.

    Process launch/cleanup has overhead outside the wait; OS scheduling cannot
    guarantee a strict end-to-end deadline on a stalled filesystem.
    """
    import multiprocessing as mp

    if budget_ms <= 0 or path.suffix.lower() not in (
        ".pdf",
        ".jpg",
        ".jpeg",
        ".png",
        ".tif",
        ".tiff",
        ".webp",
        ".docx",
        ".xlsx",
        ".pptx",
        ".mp3",
    ):
        return {}, "not inspected"

    ctx = mp.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_metadata_worker, args=(str(path), child), daemon=True)
    try:
        proc.start()
        child.close()
        if parent.poll(budget_ms / 1000):
            try:
                result = parent.recv()
            except (EOFError, OSError):
                result = {}
            return result, "inspected"
        return {}, "inspection timed out"
    except Exception as exc:
        return {}, f"inspection unavailable: {type(exc).__name__}"
    finally:
        parent.close()
        child.close()
        if proc.pid is not None:
            if proc.is_alive():
                proc.terminate()
            proc.join(timeout=0.1)
            if proc.is_alive():
                proc.kill()
                proc.join()


def parsed_date(value: str) -> dict[str, str]:
    """Parse common filename, EXIF, PDF and ISO date representations."""
    m = re.search(r"(19\d{2}|20\d{2})[-:_. ]?(\d{2})[-:_. ]?(\d{2})", value)
    if not m:
        year = re.fullmatch(r"(19\d{2}|20\d{2})", value.strip())
        return {"year": year.group(1)} if year else {}
    try:
        day = dt.date(*(int(x) for x in m.groups()))
    except ValueError:
        return {}
    return {"year": f"{day.year:04d}", "month": f"{day.month:02d}", "day": f"{day.day:02d}"}


def _values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(x, str) for x in value):
        return value
    msg = "expected a string or list of strings"
    raise ValueError(msg)


def classify(path: Path, config: Mapping[str, Any], budget_ms: int) -> dict[str, Any]:
    """Evaluate rules in configuration order; conditions within one rule are ANDed."""
    info = path.lstat()
    mime: str | None = None
    meta: dict[str, str] | None = None
    meta_status = "not inspected"
    for rule in config["rule"]:
        match = rule["match"]
        groups: dict[str, str] = {}
        if "glob" in match and not any(fnmatch.fnmatchcase(path.name, p) for p in _values(match["glob"])):
            continue
        if "ext" in match and path.suffix.lower().lstrip(".") not in [
            x.lower().lstrip(".") for x in _values(match["ext"])
        ]:
            continue
        if "min_size" in match and info.st_size < size_value(match["min_size"]):
            continue
        if "max_size" in match and info.st_size > size_value(match["max_size"]):
            continue
        if "filename" in match:
            found = re.search(match["filename"], path.name)
            if not found:
                continue
            groups.update({k: v for k, v in found.groupdict().items() if v is not None})
        if "mime" in match:
            if mime is None:
                mime = sniff(path)
            if mime not in _values(match["mime"]):
                continue
        if "text" in match:
            if meta is None:
                meta, meta_status = metadata(path, budget_ms)
            found = re.search(match["text"], meta.get("text", ""))
            if not found:
                continue
            groups.update({k: v for k, v in found.groupdict().items() if v is not None})
        filename_date = parsed_date(path.name)
        date = filename_date
        date_source = "filename" if date else ""
        # A year captured by a rule is a higher-priority signal, even without a full date.
        if groups.get("year") and re.fullmatch(r"\d{4}", groups["year"]):
            date = dict(date)
            date["year"] = groups["year"]
            date_source = "rule capture"
        if not date.get("year") or not date.get("month") or not date.get("day"):
            if meta is None:
                meta, meta_status = metadata(path, budget_ms)
            extracted = parsed_date(meta.get("date", ""))
            if extracted:
                if not date:
                    date_source = "embedded metadata"
                date = {**extracted, **date}
        fallback = dt.datetime.fromtimestamp(info.st_mtime).astimezone()
        if not date:
            date_source = "mtime fallback"
        elif {"year", "month", "day"} - date.keys():
            date_source += " (missing fields from mtime)"
        date = {"year": f"{fallback.year:04d}", "month": f"{fallback.month:02d}", "day": f"{fallback.day:02d}", **date}
        return {
            "rule": rule["name"],
            "dest_template": rule["dest"],
            "groups": groups,
            "date": date,
            "date_source": date_source,
            "mime": mime,
            "inspection": meta_status,
            "matched": dict(match),
        }
    return {"rule": None, "groups": {}, "reason": "no matching rule", "mime": mime, "inspection": meta_status}


def destination(path: Path, result: Mapping[str, Any]) -> Path:
    """Render a destination directory with path-safe capture groups and date fields."""
    fields = {"ext": path.suffix.lower().lstrip(".") or "no-extension", **result["date"], **result["groups"]}
    for key, value in fields.items():
        if not isinstance(value, str) or value in ("", ".", "..") or "/" in value or "\\" in value or "\x00" in value:
            msg = f"unsafe template value for {key}"
            raise ValueError(msg)
    try:
        directory = str(result["dest_template"]).format_map(fields)
    except (KeyError, ValueError, AttributeError, IndexError) as exc:
        msg = f"bad destination template: {exc}"
        raise ValueError(msg) from exc
    return absolute(directory) / path.name


def available(path: Path, reserved: set[str]) -> bool:
    """Conservatively treat case-fold-equivalent directory entries as collisions."""
    key = str(path).casefold()
    if key in reserved or path.is_symlink() or path.exists():
        return False
    try:
        return not any(entry.name.casefold() == path.name.casefold() for entry in os.scandir(path.parent))
    except FileNotFoundError:
        return True


def suffix_name(name: str, n: int) -> str:
    """Add a collision suffix while respecting the common 255-byte component limit."""
    suffix = Path(name).suffix
    stem = name[: -len(suffix)] if suffix else name
    addition = f" ({n})"
    limit = 255 - len(os.fsencode(addition + suffix))
    while len(os.fsencode(stem)) > limit:
        stem = stem[:-1]
    if not stem:
        msg = "cannot construct collision filename"
        raise ValueError(msg)
    return stem + addition + suffix


def choose_destination(target: Path, policy: str, reserved: set[str], state: Path, plan_id: str) -> Path | None:
    """Reserve a deterministic unused output name during planning."""
    if available(target, reserved):
        reserved.add(str(target).casefold())
        return target
    if policy == "skip":
        return None
    if policy == "conflicts_dir":
        target = state / "conflicts" / plan_id / target.name
    if available(target, reserved):
        reserved.add(str(target).casefold())
        return target
    for n in range(1, 100000):
        candidate = target.with_name(suffix_name(target.name, n))
        if available(candidate, reserved):
            reserved.add(str(candidate).casefold())
            return candidate
    msg = "too many naming collisions"
    raise RuntimeError(msg)


def scan(root: Path, recursive: bool, follow_symlinks: bool, state: Path) -> Iterator[Path]:
    """Yield files in a stable order; never traverse symlink directories."""
    if not root.is_dir():
        msg = f"not a directory: {root}"
        raise ValueError(msg)

    def visit(folder: Path) -> Iterator[Path]:
        with os.scandir(folder) as it:
            entries = sorted(it, key=lambda e: (e.name.casefold(), e.name))
        for e in entries:
            p = Path(e.path)
            if p == state or p.name == ".sortplan":
                continue
            try:
                if e.is_symlink():
                    if follow_symlinks and e.is_file(follow_symlinks=True):
                        yield p
                elif e.is_file(follow_symlinks=False):
                    yield p
                elif recursive and e.is_dir(follow_symlinks=False):
                    yield from visit(p)
            except OSError:
                continue

    yield from visit(root)


def _atomic_json(path: Path, obj: Any) -> None:
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".plan-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2, ensure_ascii=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        sync_dir(path.parent)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def sync_dir(path: Path) -> None:
    """Best-effort directory fsync; not all platforms support directory handles."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def build_plan(
    root: str | Path,
    config: Mapping[str, Any],
    *,
    state: str | Path = DEFAULT_STATE,
    recursive: bool = False,
    follow_symlinks: bool = False,
    keep: str = "oldest",
    budget_ms: int = 200,
    dedupe_only: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Create and persist a plan; source and destination file bytes are untouched.

    Hashes every eligible regular file to identify duplicate groups and validate
    apply. Disk throughput, not only file count, determines planning latency.
    """
    root = absolute(root)
    state = absolute(state)
    if root == state:
        msg = "state directory cannot be the scan root"
        raise ValueError(msg)
    if keep not in ("oldest", "newest", "shallowest"):
        msg = "invalid keep policy"
        raise ValueError(msg)
    if budget_ms < 0:
        msg = "inspection budget must be nonnegative"
        raise ValueError(msg)
    plan_id = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    policy = config.get("general", {}).get("on_conflict", "rename")
    age = float(config.get("general", {}).get("min_age_days", 1)) * 86400
    now = time.time() if now is None else now
    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for path in scan(root, recursive, follow_symlinks, state):
        try:
            if now - path.lstat().st_mtime < age:
                skipped.append({"path": str(path), "reason": "younger than min_age_days"})
                continue
            fp = fingerprint(path)
            candidates.append({"path": str(path), **fp})
        except (OSError, ValueError, RuntimeError) as exc:
            skipped.append({"path": str(path), "reason": str(exc)})
    groups: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for f in candidates:
        if f["kind"] == "file":
            groups.setdefault((f["size"], f["sha256"]), []).append(f)
    duplicates: list[dict[str, Any]] = []
    dupe_paths: set[str] = set()
    for members in groups.values():
        if len(members) < 2:
            continue
        if keep == "oldest":
            key: Callable[[dict[str, Any]], Any] = lambda x: (x["mtime_ns"], x["path"])
        elif keep == "newest":
            key = lambda x: (-x["mtime_ns"], x["path"])
        else:
            key = lambda x: (len(Path(x["path"]).relative_to(root).parts), x["path"])
        ordered = sorted(members, key=key)
        duplicates.append({
            "keep": ordered[0]["path"],
            "copies": [x["path"] for x in ordered[1:]],
            "reclaimable_bytes": sum(x["size"] for x in ordered[1:]),
        })
        dupe_paths.update(x["path"] for x in ordered[1:])
    reserved: set[str] = set()
    moves: list[dict[str, Any]] = []
    unsorted: list[dict[str, Any]] = []
    for f in candidates:
        path = Path(f["path"])
        try:
            if f["path"] in dupe_paths:
                rel = path.relative_to(root)
                target = state / "quarantine" / plan_id / rel
                reason: dict[str, Any] = {"rule": "duplicate-quarantine", "date_source": None, "groups": {}}
            elif dedupe_only:
                continue
            else:
                reason = classify(path, config, budget_ms)
                if reason["rule"] is None:
                    unsorted.append({"path": str(path), **reason})
                    continue
                target = destination(path, reason)
                if target == path:
                    unsorted.append({"path": str(path), "reason": "already at destination"})
                    continue
            chosen = choose_destination(target, policy, reserved, state, plan_id)
            if chosen is None:
                unsorted.append({"path": str(path), "reason": "destination collision (skip)"})
                continue
            moves.append({
                "src": str(path),
                "dst": str(chosen),
                **{k: f[k] for k in ("sha256", "size", "mtime_ns", "kind")},
                "rule": reason["rule"],
                "details": reason,
                "conflict": str(chosen) != str(target),
            })
        except (OSError, ValueError, RuntimeError) as exc:
            unsorted.append({"path": str(path), "reason": str(exc)})
    result: dict[str, Any] = {
        "version": VERSION,
        "id": plan_id,
        "created": utc_now(),
        "root": str(root),
        "state_dir": str(state),
        "moves": moves,
        "duplicates": duplicates,
        "unsorted": unsorted,
        "skipped": skipped,
        "keep": keep,
        "recursive": recursive,
        "follow_symlinks": follow_symlinks,
    }
    plan_path = state / "plans" / (plan_id + ".json")
    result["plan_path"] = str(plan_path)
    _atomic_json(plan_path, result)
    return result


def append_record(journal: Path, record: Mapping[str, Any]) -> None:
    """Append and fsync one JSONL record before/after an operation."""
    journal.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(dict(record), ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(journal, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        remaining = memoryview(data)
        while remaining:
            written = os.write(fd, remaining)
            if written <= 0:
                msg = "short journal write"
                raise OSError(msg)
            remaining = remaining[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    sync_dir(journal.parent)


def read_records(journal: Path) -> list[dict[str, Any]]:
    """Read a journal, tolerating only an incomplete final line from a crash."""
    raw = journal.read_bytes()
    lines = raw.splitlines(keepends=True)
    records = []
    for i, line in enumerate(lines):
        try:
            records.append(json.loads(line))
        except (json.JSONDecodeError, UnicodeDecodeError):
            if i == len(lines) - 1 and not line.endswith(b"\n"):
                break
            msg = f"corrupt journal at line {i + 1}"
            raise ValueError(msg)
    return records


def repair_journal_tail(journal: Path) -> None:
    """Finish or discard a torn final JSONL record before appending new records."""
    with journal.open("r+b") as stream:
        data = stream.read()
        if not data or data.endswith(b"\n"):
            return
        boundary = data.rfind(b"\n") + 1
        try:
            json.loads(data[boundary:])
        except (json.JSONDecodeError, UnicodeDecodeError):
            stream.truncate(boundary)
        else:
            stream.seek(0, os.SEEK_END)
            stream.write(b"\n")
        stream.flush()
        os.fsync(stream.fileno())


def make_destination_dirs(path: Path, journal: Path) -> None:
    """Create and journal missing destination directories, shallowest first."""
    missing: list[Path] = []
    parent = path
    while not parent.exists():
        missing.append(parent)
        if parent == parent.parent:
            break
        parent = parent.parent
    for directory in reversed(missing):
        append_record(journal, {"ts": utc_now(), "op": "mkdir_intent", "path": str(directory)})
        try:
            directory.mkdir()
        except FileExistsError:
            if not directory.is_dir():
                raise
        else:
            append_record(journal, {"ts": utc_now(), "op": "mkdir_created", "path": str(directory)})
            sync_dir(directory.parent)


def move_noreplace(src: Path, dst: Path, expected: Mapping[str, Any]) -> None:
    """Move an entry without clobbering an existing path.

    Hard-link+unlink gives no-replace semantics on the same filesystem. On EXDEV
    or filesystems that disallow hardlinks, an exclusive-created copy is fsynced
    and verified before unlinking the source. A symlink itself, not its target,
    is moved. This intentionally avoids unsafe POSIX rename/shutil.move, both of
    which can overwrite after a race. Never pass filenames through a shell.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not available(dst, set()):
        msg = f"destination exists: {dst}"
        raise FileExistsError(msg)
    try:
        os.link(src, dst, follow_symlinks=False)
    except OSError as exc:
        if exc.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES, errno.ENOTSUP, errno.EOPNOTSUPP):
            raise
        if expected["kind"] == "symlink":
            os.symlink(os.readlink(src), dst)
            with contextlib.suppress(OSError, NotImplementedError):
                os.utime(dst, ns=(src.lstat().st_atime_ns, expected["mtime_ns"]), follow_symlinks=False)
        else:
            fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as out, src.open("rb") as inp:
                    shutil.copyfileobj(inp, out, CHUNK)
                    out.flush()
                    os.fsync(out.fileno())
                shutil.copystat(src, dst, follow_symlinks=False)
                if not same_content(dst, expected):
                    msg = "copied file failed verification"
                    raise RuntimeError(msg)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(dst)
                raise
    # Recheck immediately before removing source; never delete a changed source.
    if not same_content(src, expected, mtime=True) or not same_content(dst, expected):
        msg = "source or destination changed during move; both retained"
        raise RuntimeError(msg)
    sync_dir(dst.parent)
    os.unlink(src)
    sync_dir(src.parent)


def _journal_path(state: Path, plan_id: str) -> Path:
    return state / "journals" / (safe_id(plan_id) + ".jsonl")


def _apply_plan_unlocked(plan_path: str | Path, *, yes: bool = False, fail_after: int | None = None) -> dict[str, Any]:
    """Apply a persisted plan once; a failure leaves a journal recoverable by undo.

    ``fail_after`` is a test hook that raises after N completed moves. No prompt
    is performed by this API; confirmation must be explicit via ``yes=True``.
    """
    if not yes:
        msg = "apply requires explicit --yes"
        raise PermissionError(msg)
    with open(plan_path, encoding="utf-8") as f:
        plan = json.load(f)
    if plan.get("version") != VERSION:
        msg = "unsupported plan version"
        raise ValueError(msg)
    state = absolute(plan["state_dir"])
    plan_id = safe_id(plan["id"])
    journal = _journal_path(state, plan_id)
    journal.parent.mkdir(parents=True, exist_ok=True)
    # Atomic creation prevents concurrent/repeated application of the same plan.
    fd = os.open(journal, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.fsync(fd)
    os.close(fd)
    sync_dir(journal.parent)
    append_record(
        journal,
        {
            "ts": utc_now(),
            "op": "begin",
            "plan_id": plan_id,
            "plan_path": str(absolute(plan_path)),
            "started_ns": time.time_ns(),
        },
    )
    completed = 0
    errors: list[dict[str, str]] = []
    if fail_after is not None and fail_after <= 0:
        msg = "simulated interruption"
        raise RuntimeError(msg)
    for i, item in enumerate(plan["moves"]):
        src, dst = Path(item["src"]), Path(item["dst"])
        if not src.is_absolute() or not dst.is_absolute():
            msg = "plan paths must be absolute"
            raise ValueError(msg)
        if not same_content(src, item, mtime=True):
            errors.append({"src": str(src), "error": "source missing or changed since planning"})
            continue
        if not available(dst, set()):
            errors.append({"src": str(src), "error": "destination now exists; re-plan"})
            continue
        try:
            make_destination_dirs(dst.parent, journal)
        except OSError as exc:
            errors.append({"src": str(src), "error": str(exc)})
            continue
        record = {
            "ts": utc_now(),
            "op": "move",
            "index": i,
            "src": str(src),
            "dst": str(dst),
            **{k: item[k] for k in ("sha256", "size", "mtime_ns", "kind", "rule")},
            "conflict": item.get("conflict", False),
        }
        append_record(journal, record)  # write-ahead, durable before move
        try:
            move_noreplace(src, dst, item)
            completed += 1
            append_record(journal, {"ts": utc_now(), "op": "moved", "index": i})
        except (OSError, RuntimeError) as exc:
            errors.append({"src": str(src), "error": str(exc)})
            append_record(journal, {"ts": utc_now(), "op": "move_error", "index": i, "error": str(exc)})
        if fail_after is not None and completed >= fail_after:
            msg = "simulated interruption"
            raise RuntimeError(msg)
    append_record(journal, {"ts": utc_now(), "op": "apply_end", "completed": completed, "errors": errors})
    return {"plan_id": plan_id, "journal": str(journal), "completed": completed, "errors": errors}


def _undo_plan_unlocked(plan_id: str, *, state: str | Path = DEFAULT_STATE) -> dict[str, Any]:
    """Reverse journaled moves in reverse order; never overwrite or lose modified data.

    If both ends exist (e.g. interruption between cross-device copy and unlink),
    or a destination has changed, report a conflict and leave both untouched.
    Repeating undo safely retries only entries that still need recovery.
    """
    journal = _journal_path(absolute(state), plan_id)
    repair_journal_tail(journal)
    records = read_records(journal)
    moves = [r for r in records if r.get("op") == "move"]
    restored = 0
    already = 0
    errors: list[dict[str, str]] = []
    for item in reversed(moves):
        src, dst = Path(item["src"]), Path(item["dst"])
        src_exists, dst_exists = ((src.is_symlink() or src.exists()), (dst.is_symlink() or dst.exists()))
        if src_exists and not dst_exists:
            if same_content(src, item):
                already += 1
            else:
                errors.append({"src": str(src), "error": "original path exists but differs; refusing"})
            continue
        if src_exists and dst_exists:
            errors.append({"src": str(src), "error": "both paths exist; manual resolution required"})
            continue
        if not src_exists and not dst_exists:
            errors.append({"src": str(src), "error": "both paths missing"})
            continue
        if not same_content(dst, item):
            errors.append({"src": str(src), "error": "destination modified; refusing to undo"})
            continue
        append_record(
            journal, {"ts": utc_now(), "op": "undo_intent", "index": item["index"], "src": str(dst), "dst": str(src)}
        )
        try:
            # Use the destination's current mtime for safe move verification, then restore original.
            current = dict(item)
            current["mtime_ns"] = dst.lstat().st_mtime_ns
            move_noreplace(dst, src, current)
            st = src.lstat()
            os.utime(src, ns=(st.st_atime_ns, item["mtime_ns"]), follow_symlinks=False)
            restored += 1
            append_record(journal, {"ts": utc_now(), "op": "undone", "index": item["index"]})
        except (OSError, RuntimeError, NotImplementedError) as exc:
            errors.append({"src": str(src), "error": str(exc)})
    # Remove only directories this apply recorded creating, and only if empty.
    for record in reversed(records):
        if record.get("op") == "mkdir_created":
            folder = Path(record["path"])
            try:
                folder.rmdir()
                sync_dir(folder.parent)
            except OSError:
                pass  # nonempty, already gone, or inaccessible: never force-remove
    append_record(
        journal, {"ts": utc_now(), "op": "undo_end", "restored": restored, "already": already, "errors": errors}
    )
    return {"plan_id": plan_id, "restored": restored, "already": already, "errors": errors}


@contextlib.contextmanager
def operation_lock(state: Path, plan_id: str) -> Generator[None]:
    """Prevent simultaneous apply/undo of one plan on POSIX/Termux."""

    folder = state / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / (safe_id(plan_id) + ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            msg = "another operation is using this journal"
            raise RuntimeError(msg) from exc
        yield
    finally:
        os.close(fd)


def apply_plan(plan_path: str | Path, *, yes: bool = False, fail_after: int | None = None) -> dict[str, Any]:
    """Lock and execute a plan; confirmation is mandatory."""
    if not yes:
        msg = "apply requires explicit --yes"
        raise PermissionError(msg)
    with open(plan_path, encoding="utf-8") as f:
        plan = json.load(f)
    state, plan_id = absolute(plan["state_dir"]), safe_id(plan["id"])
    with operation_lock(state, plan_id):
        return _apply_plan_unlocked(plan_path, yes=True, fail_after=fail_after)


def undo_plan(plan_id: str, *, state: str | Path = DEFAULT_STATE) -> dict[str, Any]:
    """Lock and safely reverse a plan's recorded moves."""
    state_path = absolute(state)
    with operation_lock(state_path, plan_id):
        return _undo_plan_unlocked(plan_id, state=state_path)


def last_plan_id(state: str | Path = DEFAULT_STATE) -> str:
    """Find the most recently created journal (including interrupted applies)."""
    folder = absolute(state) / "journals"
    files = list(_scandir_glob(folder, "*.jsonl")) if folder.exists() else []
    if not files:
        msg = "no journals found"
        raise FileNotFoundError(msg)

    def started(path: Path) -> tuple[int, str]:
        try:
            records = read_records(path)
            begin = next((r for r in records if r.get("op") == "begin"), {})
            return (int(begin.get("started_ns", 0)), path.name)
        except (OSError, ValueError, TypeError):
            return (0, path.name)

    return max(files, key=started).stem


def print_plan(plan: Mapping[str, Any]) -> None:
    """Print a human-readable, newline-safe plan summary."""
    print(f"WOULD MOVE ({len(plan['moves'])} files, {sum(m['size'] for m in plan['moves'])} bytes)")
    for m in plan["moves"]:
        print(f"  {m['dst']!r} <- {m['src']!r} [{m['rule']}; date={m['details'].get('date_source')}]")
    print(
        f"DUPLICATES ({len(plan['duplicates'])} groups; {sum(d['reclaimable_bytes'] for d in plan['duplicates'])} bytes in extra copies; quarantined, not reclaimed)"
    )
    for d in plan["duplicates"]:
        print(f"  keep {d['keep']!r}; quarantine {d['copies']!r}")
    print(f"UNSORTED ({len(plan['unsorted'])}); SKIPPED ({len(plan['skipped'])})")
    for u in plan["unsorted"]:
        print(f"  {u['path']!r}: {u.get('reason', 'unsorted')}")
    for s in plan["skipped"]:
        print(f"  skipped {s['path']!r}: {s['reason']}")
    print(f"Apply: python sortplan.py apply --plan {plan['plan_path']!r} --yes")


def make_parser() -> argparse.ArgumentParser:
    """Construct the CLI parser."""
    parser = argparse.ArgumentParser()

    def state_arg(p: argparse.ArgumentParser) -> None:
        p.add_argument("--state-dir", default=str(DEFAULT_STATE), help="state/journal directory (default: ~/.sortplan)")

    def scan_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--config", help="TOML config")
        p.add_argument(
            "--recursive", action="store_true", help="scan subdirectories, never traverse directory symlinks"
        )
        p.add_argument(
            "--follow-symlinks",
            action="store_true",
            help="inspect file symlinks and move the link itself, never its target",
        )
        p.add_argument("--keep", choices=("oldest", "newest", "shallowest"), default="oldest")
        p.add_argument("--max-inspect-ms", type=int, default=200, help="metadata worker timeout; 0 disables metadata")
        p.add_argument("--json", action="store_true", help="print machine-readable result")
        state_arg(p)

    subparsers = parser.add_subparsers(dest="command")
    sub_0 = subparsers.add_parser("plan", help="create a persistent dry-run plan")
    sub_0.add_argument(
        "roots", nargs="*", metavar="ROOT", default=["."], help="scan roots (default: .; overrides general.root)"
    )
    scan_args(sub_0)
    sub_1 = subparsers.add_parser("dedupe", help="plan duplicate quarantine (does not move anything)")
    sub_1.add_argument(
        "roots", nargs="*", metavar="ROOT", default=["."], help="scan roots (default: .; overrides general.root)"
    )
    sub_1.add_argument("--by", choices=["content"], default="content")
    scan_args(sub_1)
    sub_2 = subparsers.add_parser("apply", help="execute a plan with a durable undo journal")
    sub_2.add_argument("--plan", required=True)
    sub_2.add_argument("--yes", action="store_true", default=False, help="required confirmation")
    sub_3 = subparsers.add_parser("undo", help="undo a journal")
    sub_3.add_argument("--last", action="store_true", default=False)
    sub_3.add_argument("--plan-id", default=None)
    sub_3.add_argument("--json", action="store_true", default=False)
    state_arg(sub_3)
    sub_4 = subparsers.add_parser("explain", help="explain a rule match for an existing file")
    sub_4.add_argument("file", nargs="+")
    sub_4.add_argument("--config", required=True)
    sub_4.add_argument("--max-inspect-ms", type=int, default=200)
    sub_4.add_argument("--json", action="store_true", default=False)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI; return zero on success and nonzero for partial failures."""
    import tomllib

    args = make_parser().parse_args(argv)
    try:
        if args.command in ("plan", "dedupe"):
            config = load_config(args.config)
            for root in args.roots:
                plan = build_plan(
                    root,
                    config,
                    state=args.state_dir,
                    recursive=args.recursive,
                    follow_symlinks=args.follow_symlinks,
                    keep=args.keep,
                    budget_ms=args.max_inspect_ms,
                    dedupe_only=args.command == "dedupe",
                )
                if args.json:
                    print(json.dumps(plan, indent=2, ensure_ascii=True))
                else:
                    print_plan(plan)
            return 0
        if args.command == "apply":
            result = apply_plan(args.plan, yes=args.yes)
            print(json.dumps(result, indent=2, ensure_ascii=True))
            return 1 if result["errors"] else 0
        if args.command == "undo":
            plan_id = last_plan_id(args.state_dir) if args.last else args.plan_id
            result = undo_plan(plan_id, state=args.state_dir)
            print(json.dumps(result, indent=2, ensure_ascii=True))
            return 1 if result["errors"] else 0
        if args.command == "explain":
            config = load_config(args.config)
            for fname in args.file:
                path = absolute(fname)
                result = classify(path, config, args.max_inspect_ms)
                if result["rule"] is not None:
                    result["destination"] = str(destination(path, result))
                print(json.dumps(result, indent=2, ensure_ascii=True))
            return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, tomllib.TOMLDecodeError) as exc:
        print(f"sortplan: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
