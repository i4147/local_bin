#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: sonic.py - sort/uniq-style line processor CLI.

PURPOSE & SCOPE
- Implement sonic.py, a single-file Python 3.11+ CLI (Termux/Linux) that sorts,
  deduplicates, filters, samples and transforms text lines with sort(1)/uniq(1)
  semantics: mmap-accelerated reading, external merge sort for large inputs, atomic
  in-place rewriting, plus analysis, check and structured-output modes.
- VERSION = "2.0.0"; Stats = dict[str, Any] (type alias).
- Hard dependency: loguru (imported as logger and configured at import time:
  logger.remove() then logger.add(sys.stderr, level=os.environ.get("LOGURU_LEVEL",
  "INFO"), format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> |
  <level>{message}</level>")); the module itself emits no log records - verbose
  diagnostics are plain "[INFO] {msg}" prints to stderr.

FUNCTIONAL REQUIREMENTS - PIPELINE
- Per input, process_file builds this stream: read lines (mmap when enabled and the
  file exceeds the mmap threshold, else buffered text I/O; stdin for "-") ->
  _CountingIterator -> 1-based inclusive --from-line/--to-line range filter ->
  LineFilter (comment drop, strip, whitespace normalize, empty skip, min/max length,
  regex match with invert, optional whole-order reversal) -> one of: random shuffle,
  external merge sort (when sorting and size > in-memory threshold and no --from-line),
  in-memory sort, or plain pass-through -> dedupe (adjacent-group coalesce after
  sort/shuffle; order-preserving Counter dedupe otherwise) -> --sample reservoir
  sampling -> --sample-rate Bernoulli filter -> --limit/--head truncation ->
  LineTransformer (lower/upper/prefix/suffix/numbering) -> LineFormatter ->
  OutputWriter.
- Every reader strips trailing "\r\n" from each raw line; the final newline of text
  output is the separator after the last line unless --no-trailing-newline.
- Lines are never implicitly trimmed; sorting and deduping are governed by
  SortKeyFactory (below).

FUNCTIONAL REQUIREMENTS - CLI
- _build_parser() description: "Sort and deduplicate lines in a file with sort(1)/
  uniq(1) semantics; uses mmap and external merge sort for large files."
- Positional filenames: nargs="*", metavar="FILE", help "Input file(s) or
  director(y/ies) (default: current directory, recursive); use '-' for stdin".
- Output: -o/--output (metavar="FILE", default None, "Output filename (default:
  overwrite each input; '-' for stdout)"); --output-dir (metavar="DIR", one output
  file per input inside DIR, created with parents).
- Content selection: --encoding/-e (default "utf-8"); --from-line/--to-line (type
  int, 1-based, to-line inclusive); -m/--match (metavar="REGEX", re.search);
  -v/--invert-match; --min-length/--max-length (type int); --strip;
  --ignore-comments with --comment-prefix (default "#"); --normalize-whitespace
  (runs of whitespace -> one space); --skip-empty; --reverse-lines (reverses the
  order before sorting).
- Sort controls: -s/--sort (BooleanOptionalAction, default True); -r/--reverse;
  -i/--case-insensitive (legacy alias of -f); -n/--numeric; -V/--version-sort;
  -R/--random (shuffle); -f/--ignore-case-sort; -b/--ignore-leading-blanks;
  -d/--dictionary-order (keep only [A-Za-z0-9 ]); --human-numeric (1K < 2M < 1G);
  -M/--month-sort; -K/--key (type int, 1-based field); -t/--field-separator
  (default whitespace split); --locale (metavar="NAME"); --sort-by-length.
- Dedupe controls: -u/--unique (BooleanOptionalAction, default True); -c/--count
  (prefix each line with its occurrence count); -D/--repeated (all copies of
  duplicated lines); --repeated-once (one copy each); -U/--unique-only (lines that
  appear exactly once); --dedupe-ignore-case (accepted flag; it has no effect);
  --keep (choices ["first","last"], default "first"); --dedupe-by-key (type int,
  Nth field).
- Transform/emit: --lower; --upper; --prefix/--suffix (metavar="S", default "");
  --limit and --head (type int, --head is an alias); --sample (type int, reservoir);
  --sample-rate (type float, 0..1); -N/--number (f"{index:6d}\t{line}" 1-based);
  -z/--null-terminated (separator "\x00"); --no-trailing-newline; --crlf (separator
  "\r\n"); --output-format (choices ["text","json","csv"], default "text").
- Output json: one json.dumps({"lines": [...], "stats": stats}, indent=2) document
  plus "\n". Output csv: csv.writer with lineterminator = the line separator, header
  row ["line"], one row per line; with dedupe active the count is forced on
  (show_count = bool(--count) or output_format == "csv"), each emitted line prefixed
  f"{count:7d}\t".
- Reporting/safety: -q/--quiet; --no-stats; --stats-file (JSON, prints "Stats saved:
  {path}" or "Error saving stats: {exc}" to stderr); --check;
  --check-only-duplicates; --backup (+ --backup-suffix default ".bak",
  shutil.copy2 before
  in-place modification); --dry-run; --fsync; --preserve-permissions;
  --preserve-mtime; --analyze; --report-file; --verbose; --version
  (f"%(prog)s {VERSION}").
- Tuning: --no-mmap; --mmap-threshold (default MMAP_THRESHOLD_BYTES); --buffer-size
  (default DEFAULT_BUFFER_SIZE); --in-memory-threshold (default
  IN_MEMORY_THRESHOLD_BYTES); --chunk-lines (default DEFAULT_CHUNK_LINES).
- main(argv: list[str] | None = None) -> int:
  - files = _collect_input_files(args.filenames or ["."]): keep "-"; expand
    directories recursively into sorted file lists (missing paths warn "warning:
    path not found: {p}" on stderr).
  - --analyze: FileAnalyzer.print_analysis per file; "-" -> "error: --analyze
    requires file paths, not stdin" and 2; FileNotFoundError -> "error: file not
    found: {filename}" and 2; OSError -> "error reading {filename}: {exc}" and 2;
    otherwise 0.
  - Validation errors (stderr, exit 2): --output with --output-dir; --output with
    more than one input; --output-dir with stdin; --sample-rate outside [0, 1];
    --from-line greater than --to-line.
  - Process each collected file with FileSorter.process_file (output_path =
    --output, or --output-dir/<input name>); exit 1 when --check reports
    check_sorted/check_unique False; print the trailing summary unless --check or
    --check-only-duplicates or -q/--no-stats.
  - Exceptions per file: FileNotFoundError -> "error: {exc}" and 2; OSError or
    ValueError -> "error processing {filename}: {exc}" and 2; KeyboardInterrupt ->
    "\ninterrupted" on stderr and 130.
  - --report-file: payload is the single stats dict, or {"files": [stats...]} for
    multiple inputs, wrapped by save_report as {"timestamp":
    datetime.now(tz=UTC).isoformat(), "statistics": payload} into the given file
    (default name "sort_report.json"), printing "Report saved: {file}".
  - Guard: if __name__ == "__main__": raise SystemExit(main()).

FUNCTIONAL REQUIREMENTS - CHECK AND ANALYZE MODES
- --check / --check-only-duplicates skip all output writing. --check verifies the
  stream is non-decreasing under the sort key (key < previous key -> "not sorted");
  uniqueness is tracked via group keys (adjacent equal group keys -> duplicates).
  --check-only-duplicates additionally prints "duplicate groups: {n}" and
  "duplicate lines: {n}" (counts over all group keys); --check prints
  "sorted"/"not sorted" and, when any dedupe flag is active, "unique"/"duplicates
  present". Returned stats: {"input_file", "check_sorted" (None unless --check),
  "check_unique" (None unless a dedupe flag), "original_lines", "processing_time"}.
- The default summary (print_stats) prints "removed {n} duplicate lines" (or
  "would remove" under --dry-run) when original_lines - final_lines > 0, else "no
  duplicate line"; for check stats it prints "sorted: {v}, unique: {v}".
- FileAnalyzer.analyze_file returns {"file", "size_bytes", "size", "total_lines",
  "unique_lines", "duplicate_lines", "duplicate_percentage", "max_line_length",
  "avg_line_length", "most_common_lines" (Counter.most_common(10))};
  print_analysis renders a "={'=' * 40}"-framed report titled "File Analysis:
  {name}" with Basic Statistics (Size, Total lines, Unique lines, Duplicate lines
  with percentage), Line Length Statistics (Maximum, Average with .1f), and Most
  Common Lines (Top 10) as "  ({count}x) {line}" (lines longer than 50 chars shown
  as first 47 chars plus "...").

PUBLIC INTERFACE
- Constants: IN_MEMORY_THRESHOLD_BYTES = 8 * 1024 * 1024; MMAP_THRESHOLD_BYTES =
  1024 * 1024; DEFAULT_CHUNK_LINES = 100_000; DEFAULT_BUFFER_SIZE = 1 << 16.
- def fsz(size: float) -> str: human size, 1024-based; below 1024 "N B" (int) or
  "N.N B"; then KB/MB/GB/TB/PB/EB/ZB with two decimals; overflow "{size:.2f} YB".
- class _CountingIterator(Iterator[str]) with __slots__ ("_iterator", "count"):
  wraps an iterator counting consumed lines (attribute .count).
- class SortKeyFactory: __init__(self, *, numeric: bool = False, version: bool =
  False, human: bool = False, month: bool = False, ignore_case: bool = False,
  ignore_blanks: bool = False, dictionary: bool = False, by_length: bool = False,
  field: int | None = None, sep: str | None = None, locale_name: str | None = None,
  dedupe_by_key: int | None = None); __call__(self, line: str) -> Any (the sort
  key); group_key(self, line: str) -> Any. Semantics: field/dedupe_by_key select a
  1-based field (split on sep when given else whitespace; missing -> ""); the key
  pipeline normalizes (lstrip when ignore_blanks, lower when ignore_case, strip
  non-[A-Za-z0-9 ] when dictionary) then picks the primary comparator in priority
  version > month > human > numeric > length > locale (locale.strxfrm after
  setlocale(LC_COLLATE); invalid locale raises ValueError f"invalid locale
  {locale_name!r}: {exc}") > plain text; __call__ returns (primary, line) whenever
  any modifier, field or length mode is active, else just the primary. group_key
  returns the normalized extracted field when dedupe_by_key is set, else the raw
  line. Key helpers: _version_key (digits -> (2, int), other runs -> (1, lowered
  text)), _human_key (regex ^\s*([+-]?\d+(?:\.\d+)?)\s*([KMGTPEZY]?)i?[Bb]?\s*,
  case-insensitive; units are powers of 1024, no match -> float("inf")),
  _month_key (first three lowercased chars mapped jan..dec -> 1..12, else 0),
  _numeric_key (leading signed decimal via regex, else 0.0).
- class LineProcessor: __init__(self, *, verbose: bool = False); log(self, message:
  str) -> None (prints "[INFO] {message}" to stderr when verbose); @staticmethod
  get_file_size(path: Path | str) -> int.
- class LineReader(LineProcessor): __init__(self, *, verbose: bool = False,
  use_mmap: bool = True, mmap_threshold: int = MMAP_THRESHOLD_BYTES, buffer_size:
  int = DEFAULT_BUFFER_SIZE); read(self, source: str, encoding: str = "utf-8") ->
  Iterator[str] dispatches "-" to read_stdin else read_file; read_file wraps OSError
  as OSError(f"unable to read {path}"); _read_mmap scans for b"\n" boundaries,
  decodes each slice and rstrips "\r\n" (UnicodeDecodeError logs and drops the
  line); _read_regular iterates a buffered text handle rstripping "\r\n".
- class LineFilter(LineProcessor): __init__(self, *, verbose: bool = False, match:
  str | None = None, invert_match: bool = False, min_length: int | None = None,
  max_length: int | None = None, strip: bool = False, ignore_comments: bool = False,
  comment_prefix: str = "#", normalize_whitespace: bool = False, skip_empty: bool =
  False, reverse_lines: bool = False); apply(self, lines) applies the steps in this
  order: reverse (materializing the sequence), comment drop, strip, whitespace
  collapse, empty skip, length bounds, regex (re.search, honoring invert).
- class LineRangeFilter(LineProcessor): __init__(self, *, start: int | None = None,
  end: int | None = None, verbose: bool = False); apply keeps 1-based inclusive
  indexes.
- class LineSorter(LineProcessor): sort_in_memory(self, lines: list[str], *, key,
  reverse) -> list[str]; create_sorted_chunks(self, lines, *, chunk_size: int,
  reverse: bool, key, encoding: str) -> list[Path] writes each sorted chunk to
  tempfile.gettempdir()/".sort_chunk_{pid}_{index}.tmp" (utf-style encoding,
  newline="\n"), deleting partial files on failure; merge_sorted_files(self,
  temp_files, *, reverse, key, encoding) -> Generator[str] merges all open chunk
  files with heapq.merge(key=key, reverse=reverse); @staticmethod
  cleanup_temp_files(temp_files) unlinks with missing_ok.
- Dedupe: _format_group_line(line, count, show_count) prefixes f"{count:7d}\t" when
  show_count; _emit_group(group, mode, show_count, keep="first") yields per mode
  ("unique": one line (first or last by keep); "unique_only": only singleton
  groups; "repeated": every copy of the group's first line; "repeated_once": one
  line per multi-member group); coalesce(lines, *, group_key, mode, show_count,
  keep="first") groups adjacent equal-key lines; class LineDeduplicator with
  __call__(lines, *, group_key, mode, show_count, keep) (coalesce) and unsorted(
  lines, *, group_key, mode, show_count, keep) (Counter over keys preserving first
  occurrence order, emitting via _emit_group with [line] * count).
- class LineTransformer(LineProcessor): __init__(self, *, verbose: bool = False,
  lower: bool = False, upper: bool = False, prefix: str = "", suffix: str = "",
  number: bool = False); apply applies lower, upper, prefix, suffix and
  f"{index:6d}\t{line}" numbering in that order.
- class LineFormatter(LineProcessor): __init__(self, *, verbose: bool = False,
  output_format: str = "text", null_terminated: bool = False,
  no_trailing_newline: bool = False, crlf: bool = False, stats: Stats | None =
  None); serialize(self, lines) -> Iterator[str] yields text chunks (line +
  separator, bare lines with --no-trailing-newline), one json document, or one csv
  blob; _line_sep is "\x00" (null), "\r\n" (crlf) or "\n".
- class OutputWriter(LineProcessor): __init__(self, *, verbose: bool = False,
  dry_run: bool = False, fsync: bool = False, preserve_permissions: bool = False,
  preserve_mtime: bool = False, encoding: str = "utf-8"); write(self, chunks,
  destination: str, *, source_for_meta: Path | None = None, is_binary_stdout: bool
  = False) -> tuple[int, int]: dry-run counts chunks and encoded bytes (logs "DRY
  RUN: would write {count:,} chunk(s) ({fsz(size)})") and returns (count, size);
  destination "-" writes to sys.stdout (via sys.stdout.buffer with encoded chunks
  when is_binary_stdout) returning (-1, -1); otherwise writes atomically:
  mkstemp(".{name}.", ".tmp", dir=parent), write + count bytes, flush, optional
  fsync, optional chmod/utime copied from source_for_meta, os.replace over the
  destination, tmp unlinked on any failure, returning (-1, byte_count).
- class FileSorter(LineProcessor): __init__(self, *, verbose: bool = False,
  dry_run: bool = False, quiet: bool = False, no_stats: bool = False);
  process_file(self, path: str, output_path: str | None = None, *, args:
  argparse.Namespace) -> Stats runs the whole pipeline (missing input ->
  FileNotFoundError f"input file not found: {path}"; backup via shutil.copy2 to
  name + --backup-suffix before in-place writes); stats keys: input_file,
  output_file, original_lines, original_size_bytes, original_size (fsz),
  final_lines, after_bytes (max(written, 0)), after (fsz or "n/a" when the writer
  returned -1), processing_time, optional backup_file; temp merge files are always
  cleaned up and the merge generator closed. Other methods: _run_check, _build_*
  factories reading the argparse namespace, _write_stats_file, print_stats,
  save_report.
- class FileAnalyzer(LineProcessor): __init__(self, *, verbose: bool = False);
  analyze_file(self, path: Path, encoding: str = "utf-8") -> dict[str, Any];
  print_analysis(self, path: Path, encoding: str = "utf-8") -> None.
- Sampling helpers: _take(lines, n) (first n) and _reservoir_sample(lines, k)
  (standard reservoir algorithm using random.randint(0, i), k <= 0 yields nothing).
- def _collect_input_files(paths: list[str]) -> list[str].
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: os.scandir-based drop-in for Path.glob/rglob with identical
  pattern semantics (*, ?, [...], whole-component **, dotfiles matched, no descent
  into symlinked dirs); NotImplementedError for patterns starting with "/",
  ValueError for an empty non-recursive pattern or "**" inside a component; yields
  nothing when root is not a directory.

ARCHITECTURE & ALGORITHMS
- Everything is a lazy iterator pipeline except the stages that must materialize
  (random shuffle, in-memory sort, unsorted dedupe, --reverse-lines); external sort
  materializes in DEFAULT_CHUNK_LINES-line sorted temp chunks merged lazily with
  heapq.merge so peak memory stays around one chunk.
- Sorting is stable (sorted / heapq.merge); the (primary, line) tuple key makes
  modified sorts total.
- Choice of sort strategy: --random first; else sorting with size >
  --in-memory-threshold and no --from-line triggers the external path; else
  in-memory sorted(); else pass-through.
- Output is atomic (temp file + os.replace in the destination directory), optional
  fsync and metadata preservation; stdout ("-") is never atomic.
- Stdlib plus loguru only. Imports include argparse, contextlib, csv, heapq, io,
  json, locale (as _locale_module), mmap, random, re, shutil, time,
  collections.Counter, collections.abc Callable/Generator/Iterable/Iterator,
  datetime (UTC, datetime), fnmatch.translate, pathlib.Path, typing (Any, TextIO).

EDGE CASES & ERROR HANDLING
- stdin is denoted "-"; --analyze and --output-dir refuse it; encoding errors under
  mmap drop the offending line (logged at verbose); unreadable inputs raise OSError
  ("unable to read {path}") surfaced as exit 2.
- Missing inputs: FileNotFoundError -> "error: {exc}", exit 2; paths that are
  neither file nor directory warn and are skipped during collection.
- Interrupts (KeyboardInterrupt) abort with exit 130 after printing "\ninterrupted"
  to stderr; external-sort temp files are cleaned in a finally block.
- Empty input: zero lines in, zero out; stats still emitted; empty file with mmap
  reader returns immediately.
- Field keys out of range sort/dedupe as "" ; human-sort garbage sorts as +inf;
  month-sort unknowns as 0; numeric-sort non-numbers as 0.0.
- --dry-run performs the full pipeline but writes nothing, reporting the would-be
  chunk count and size.

NON-FUNCTIONAL
- Deterministic output for a given input and flags, except --random/--sample*
  (random module). Sorting itself is stable.
- In-place rewriting never leaves partial files (atomic replace); backups are plain
  copies made before any modification.
- Memory: O(chunk) for external sort, O(unique keys) for unsorted dedupe, O(n) when
  materialization is required; mmap avoids decoding the whole file for line splits.
- Exit codes: 0 success, 1 --check failure, 2 usage/IO errors, 130 interrupt."""

from __future__ import annotations
import argparse
from collections import Counter
from collections.abc import Callable, Generator, Iterable, Iterator
import contextlib
import csv
from datetime import UTC, datetime
from fnmatch import translate
import heapq
import io
import json
import locale as _locale_module
import mmap
import os
from pathlib import Path
import random
import re
import shutil
import sys
import time
from typing import Any, TextIO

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

IN_MEMORY_THRESHOLD_BYTES: int = 8 * 1024 * 1024
MMAP_THRESHOLD_BYTES: int = 1024 * 1024
DEFAULT_CHUNK_LINES: int = 100_000
DEFAULT_BUFFER_SIZE: int = 1 << 16
VERSION: str = "2.0.0"
Stats = dict[str, Any]


def fsz(size: float) -> str:
    size = float(size)
    if size < 1024:
        if size.is_integer():
            return f"{int(size)} B"
        return f"{size:.1f} B"
    for unit in ("KB", "MB", "GB", "TB", "PB", "EB", "ZB"):
        size /= 1024.0
        if size < 1024.0:
            return f"{size:.2f} {unit}"
    return f"{size:.2f} YB"


class _CountingIterator(Iterator[str]):
    __slots__ = ("_iterator", "count")

    def __init__(self, iterator: Iterator[str]) -> None:
        "Initialize the instance state from the supplied arguments."
        self._iterator = iterator
        self.count = 0

    def __iter__(self) -> _CountingIterator:
        "Return an iterator over the object's items."
        return self

    def __next__(self) -> str:
        "Return the next item from the iterator."
        value = next(self._iterator)
        self.count += 1
        return value


_VERSION_TOKEN = re.compile(r"(\d+)")


def _version_key(text: str) -> list[tuple[int, Any]]:
    parts = _VERSION_TOKEN.split(text)
    out: list[tuple[int, Any]] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            out.append((2, int(part)))
        else:
            out.append((1, part.lower()))
    return out


_HUMAN_MULT: dict[str, int] = {
    "": 1,
    "B": 1,
    "K": 1024,
    "M": 1024**2,
    "G": 1024**3,
    "T": 1024**4,
    "P": 1024**5,
    "E": 1024**6,
    "Z": 1024**7,
    "Y": 1024**8,
}
_HUMAN_TOKEN = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*([KMGTPEZY]?)i?[Bb]?\s*$", re.IGNORECASE)


def _human_key(text: str) -> float:
    match = _HUMAN_TOKEN.match(text)
    if not match:
        return float("inf")
    number = float(match.group(1))
    unit = match.group(2).upper()
    return number * _HUMAN_MULT.get(unit, 1)


_MONTHS: dict[str, int] = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


def _month_key(text: str) -> int:
    return _MONTHS.get(text.strip().lower()[:3], 0)


_NUMERIC_PREFIX = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)")


def _numeric_key(text: str) -> float:
    match = _NUMERIC_PREFIX.match(text)
    if match:
        return float(match.group(1))
    return 0.0


class SortKeyFactory:
    def __init__(
        self,
        *,
        numeric: bool = False,
        version: bool = False,
        human: bool = False,
        month: bool = False,
        ignore_case: bool = False,
        ignore_blanks: bool = False,
        dictionary: bool = False,
        by_length: bool = False,
        field: int | None = None,
        sep: str | None = None,
        locale_name: str | None = None,
        dedupe_by_key: int | None = None,
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        self.numeric = numeric
        self.version = version
        self.human = human
        self.month = month
        self.ignore_case = ignore_case
        self.ignore_blanks = ignore_blanks
        self.dictionary = dictionary
        self.by_length = by_length
        self.field = field
        self.sep = sep
        self.dedupe_by_key = dedupe_by_key
        self.locale_name = locale_name
        if locale_name:
            try:
                _locale_module.setlocale(_locale_module.LC_COLLATE, locale_name)
            except _locale_module.Error as exc:
                msg = f"invalid locale {locale_name!r}: {exc}"
                raise ValueError(msg) from exc
        self._effective_field = dedupe_by_key or field
        self._has_modifiers = any((ignore_case, ignore_blanks, dictionary, self._effective_field))

    def _extract(self, line: str) -> str:
        if not self._effective_field:
            return line
        parts = line.split(self.sep) if self.sep else line.split()
        field = self._effective_field
        if 0 < field <= len(parts):
            return parts[field - 1]
        return ""

    def _normalize(self, text: str) -> str:
        if self.ignore_blanks:
            text = text.lstrip()
        if self.ignore_case:
            text = text.lower()
        if self.dictionary:
            text = re.sub(r"[^A-Za-z0-9 ]", "", text)
        return text

    def _primary(self, line: str) -> Any:
        text = self._normalize(self._extract(line))
        if self.version:
            return _version_key(text)
        if self.month:
            return _month_key(text)
        if self.human:
            return _human_key(text)
        if self.numeric:
            return _numeric_key(text)
        if self.by_length:
            return len(text)
        if self.locale_name:
            return _locale_module.strxfrm(text)
        return text

    def __call__(self, line: str) -> Any:
        "Invoke the behavior represented by this object."
        primary = self._primary(line)
        if self._has_modifiers or self.by_length:
            return (primary, line)
        return primary

    def group_key(self, line: str) -> Any:
        "Group key."
        if self.dedupe_by_key:
            return self._normalize(self._extract(line))
        return line


class LineProcessor:
    def __init__(self, *, verbose: bool = False) -> None:
        "Initialize the instance state from the supplied arguments."
        self.verbose = verbose

    def log(self, message: str) -> None:
        if self.verbose:
            print(f"[INFO] {message}", file=sys.stderr)

    @staticmethod
    def get_file_size(path: Path | str) -> int:
        "Return file size."
        return Path(path).stat().st_size


class LineReader(LineProcessor):
    def __init__(
        self,
        *,
        verbose: bool = False,
        use_mmap: bool = True,
        mmap_threshold: int = MMAP_THRESHOLD_BYTES,
        buffer_size: int = DEFAULT_BUFFER_SIZE,
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(verbose=verbose)
        self.use_mmap = use_mmap
        self.mmap_threshold = mmap_threshold
        self.buffer_size = buffer_size

    def _read_mmap(self, path: Path, encoding: str) -> Iterator[str]:
        size = self.get_file_size(path)
        if size == 0:
            return
        self.log(f"Reading {path} ({fsz(size)}) via mmap")
        with path.open("rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
            offset = 0
            length = len(mapped)
            while offset < length:
                newline = mapped.find(b"\n", offset)
                end = length if newline < 0 else newline
                raw = mapped[offset:end]
                offset = length if newline < 0 else newline + 1
                try:
                    yield raw.decode(encoding).rstrip("\r\n")
                except UnicodeDecodeError as exc:
                    self.log(f"Encoding error near offset {offset}: {exc}")

    def _read_regular(self, path: Path, encoding: str) -> Iterator[str]:
        self.log(f"Reading {path} (regular mode)")
        with path.open("r", encoding=encoding, buffering=self.buffer_size) as handle:
            for raw_line in handle:
                yield raw_line.rstrip("\r\n")

    def read_file(self, path: Path, encoding: str = "utf-8") -> Iterator[str]:
        "Read file."
        try:
            if self.use_mmap and self.get_file_size(path) > self.mmap_threshold:
                yield from self._read_mmap(path, encoding)
            else:
                yield from self._read_regular(path, encoding)
        except OSError as exc:
            msg = f"unable to read {path}"
            raise OSError(msg) from exc

    def read_stdin(self, encoding: str = "utf-8") -> Iterator[str]:
        "Read stdin."
        self.log("Reading from stdin")
        for raw_line in sys.stdin:
            yield raw_line.rstrip("\r\n")

    def read(self, source: str, encoding: str = "utf-8") -> Iterator[str]:
        """Yield read from the supplied input."""
        if source == "-":
            yield from self.read_stdin(encoding)
        else:
            yield from self.read_file(Path(source), encoding)


class LineFilter(LineProcessor):
    def __init__(
        self,
        *,
        verbose: bool = False,
        match: str | None = None,
        invert_match: bool = False,
        min_length: int | None = None,
        max_length: int | None = None,
        strip: bool = False,
        ignore_comments: bool = False,
        comment_prefix: str = "#",
        normalize_whitespace: bool = False,
        skip_empty: bool = False,
        reverse_lines: bool = False,
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(verbose=verbose)
        self.regex = re.compile(match) if match else None
        self.invert_match = invert_match
        self.min_length = min_length
        self.max_length = max_length
        self.strip = strip
        self.ignore_comments = ignore_comments
        self.comment_prefix = comment_prefix
        self.normalize_whitespace = normalize_whitespace
        self.skip_empty = skip_empty
        self.reverse_lines = reverse_lines

    def apply(self, lines: Iterable[str]) -> Iterator[str]:
        """Yield apply from the supplied input."""
        if self.reverse_lines:
            lines = reversed(list(lines))
        for line in lines:
            if self.ignore_comments and line.startswith(self.comment_prefix):
                continue
            if self.strip:
                line = line.strip()
            if self.normalize_whitespace:
                line = re.sub(r"\s+", " ", line)
            if self.skip_empty and not line.strip():
                continue
            if self.min_length is not None and len(line) < self.min_length:
                continue
            if self.max_length is not None and len(line) > self.max_length:
                continue
            if self.regex is not None:
                hit = bool(self.regex.search(line))
                if self.invert_match:
                    if hit:
                        continue
                elif not hit:
                    continue
            yield line


class LineRangeFilter(LineProcessor):
    def __init__(self, *, start: int | None = None, end: int | None = None, verbose: bool = False) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(verbose=verbose)
        self.start = start
        self.end = end

    def apply(self, lines: Iterable[str]) -> Iterator[str]:
        """Yield apply from the supplied input."""
        for index, line in enumerate(lines, start=1):
            if self.start is not None and index < self.start:
                continue
            if self.end is not None and index > self.end:
                continue
            yield line


class LineSorter(LineProcessor):
    def sort_in_memory(self, lines: list[str], *, key: Callable[[str], Any], reverse: bool) -> list[str]:
        "Sort in memory."
        self.log(f"Sorting {len(lines):,} lines in memory")
        return sorted(lines, key=key, reverse=reverse)

    def _write_chunk(
        self, chunk: list[str], temp_dir: Path, index: int, *, reverse: bool, key: Callable[[str], Any], encoding: str
    ) -> Path:
        chunk.sort(key=key, reverse=reverse)
        temp_file = temp_dir / f".sort_chunk_{os.getpid()}_{index}.tmp"
        with temp_file.open("w", encoding=encoding, newline="\n") as handle:
            for line in chunk:
                handle.write(line)
                handle.write("\n")
        return temp_file

    def create_sorted_chunks(
        self, lines: Iterable[str], *, chunk_size: int, reverse: bool, key: Callable[[str], Any], encoding: str
    ) -> list[Path]:
        "Create sorted chunks."
        import tempfile

        self.log(f"External sort enabled (chunk size: {chunk_size:,} lines)")
        temp_dir = Path(tempfile.gettempdir())
        temp_files: list[Path] = []
        chunk: list[str] = []
        try:
            for line in lines:
                chunk.append(line)
                if len(chunk) >= chunk_size:
                    temp_files.append(
                        self._write_chunk(chunk, temp_dir, len(temp_files), reverse=reverse, key=key, encoding=encoding)
                    )
                    chunk = []
            if chunk:
                temp_files.append(
                    self._write_chunk(chunk, temp_dir, len(temp_files), reverse=reverse, key=key, encoding=encoding)
                )
        except BaseException:
            self.cleanup_temp_files(temp_files)
            raise
        self.log(f"Wrote {len(temp_files)} sorted chunk(s)")
        return temp_files

    @staticmethod
    def _strip_lines(handle: TextIO) -> Iterator[str]:
        for raw in handle:
            yield raw.rstrip("\n")

    def merge_sorted_files(
        self, temp_files: list[Path], *, reverse: bool, key: Callable[[str], Any], encoding: str
    ) -> Generator[str]:
        """Merge sorted files."""

        handles: list[TextIO] = []
        try:
            for temp_file in temp_files:
                handles.append(temp_file.open("r", encoding=encoding))
            streams = [self._strip_lines(h) for h in handles]
            if streams:
                yield from heapq.merge(*streams, key=key, reverse=reverse)
        finally:
            for handle in handles:
                handle.close()

    @staticmethod
    def cleanup_temp_files(temp_files: Iterable[Path]) -> None:
        for temp_file in temp_files:
            with contextlib.suppress(OSError):
                temp_file.unlink(missing_ok=True)


def _format_group_line(line: str, count: int, show_count: bool) -> str:
    if show_count:
        return f"{count:7d}\t{line}"
    return line


def _emit_group(group: list[str], mode: str, show_count: bool, keep: str = "first") -> Iterator[str]:
    count = len(group)
    if mode == "unique_only":
        if count != 1:
            return
    elif mode in ("repeated", "repeated_once"):
        if count <= 1:
            return
        if mode == "repeated":
            for _ in group:
                yield _format_group_line(group[0], count, show_count)
            return
    line = group[0] if keep == "first" else group[-1]
    yield _format_group_line(line, count, show_count)


def coalesce(
    lines: Iterable[str], *, group_key: Callable[[str], Any], mode: str, show_count: bool, keep: str = "first"
) -> Iterator[str]:
    """Yield coalesce from the supplied input."""
    group: list[str] = []
    prev_key: Any = object()
    for line in lines:
        k = group_key(line)
        if group and k != prev_key:
            yield from _emit_group(group, mode, show_count, keep)
            group = []
        group.append(line)
        prev_key = k
    if group:
        yield from _emit_group(group, mode, show_count, keep)


class LineDeduplicator(LineProcessor):
    def __init__(self, *, verbose: bool = False) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(verbose=verbose)

    def __call__(
        self, lines: Iterable[str], *, group_key: Callable[[str], Any], mode: str, show_count: bool, keep: str
    ) -> Iterator[str]:
        "Invoke the behavior represented by this object."
        yield from coalesce(lines, group_key=group_key, mode=mode, show_count=show_count, keep=keep)

    def unsorted(
        self, lines: Iterable[str], *, group_key: Callable[[str], Any] | None, mode: str, show_count: bool, keep: str
    ) -> Iterator[str]:
        """Yield unsorted from the supplied input."""
        counter: Counter[str] = Counter()
        order: list[str] = []
        for line in lines:
            key = group_key(line) if group_key else line
            if key not in counter:
                order.append(line)
            counter[key] += 1
        for line in order:
            key = group_key(line) if group_key else line
            yield from _emit_group([line] * counter[key], mode, show_count, keep)


class LineTransformer(LineProcessor):
    def __init__(
        self,
        *,
        verbose: bool = False,
        lower: bool = False,
        upper: bool = False,
        prefix: str = "",
        suffix: str = "",
        number: bool = False,
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(verbose=verbose)
        self.lower = lower
        self.upper = upper
        self.prefix = prefix
        self.suffix = suffix
        self.number = number

    def apply(self, lines: Iterable[str]) -> Iterator[str]:
        """Yield apply from the supplied input."""
        for index, line in enumerate(lines, start=1):
            if self.lower:
                line = line.lower()
            if self.upper:
                line = line.upper()
            if self.prefix:
                line = self.prefix + line
            if self.suffix:
                line = line + self.suffix
            if self.number:
                line = f"{index:6d}\t{line}"
            yield line


class LineFormatter(LineProcessor):
    def __init__(
        self,
        *,
        verbose: bool = False,
        output_format: str = "text",
        null_terminated: bool = False,
        no_trailing_newline: bool = False,
        crlf: bool = False,
        stats: Stats | None = None,
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(verbose=verbose)
        self.output_format = output_format
        self.null_terminated = null_terminated
        self.no_trailing_newline = no_trailing_newline
        self.crlf = crlf
        self.stats = stats or {}

    def _line_sep(self) -> str:
        if self.null_terminated:
            return "\x00"
        if self.crlf:
            return "\r\n"
        return "\n"

    def serialize(self, lines: Iterable[str]) -> Iterator[str]:
        """Yield serialize from the supplied input."""
        if self.output_format == "json":
            yield from self._as_json(lines)
            return
        if self.output_format == "csv":
            yield from self._as_csv(lines)
            return
        yield from self._as_text(lines)

    def _as_text(self, lines: Iterable[str]) -> Iterator[str]:
        sep = self._line_sep()
        first = True
        for line in lines:
            if not first and not self.no_trailing_newline:
                pass
            first = False
            if self.no_trailing_newline:
                yield line
            else:
                yield line + sep

    def _as_json(self, lines: Iterable[str]) -> Iterator[str]:
        data = list(lines)
        yield json.dumps({"lines": data, "stats": self.stats}, indent=2)
        yield "\n"

    def _as_csv(self, lines: Iterable[str]) -> Iterator[str]:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator=self._line_sep())
        writer.writerow(["line"])
        for line in lines:
            writer.writerow([line])
        yield buffer.getvalue()


class OutputWriter(LineProcessor):
    def __init__(
        self,
        *,
        verbose: bool = False,
        dry_run: bool = False,
        fsync: bool = False,
        preserve_permissions: bool = False,
        preserve_mtime: bool = False,
        encoding: str = "utf-8",
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(verbose=verbose)
        self.dry_run = dry_run
        self.fsync = fsync
        self.preserve_permissions = preserve_permissions
        self.preserve_mtime = preserve_mtime
        self.encoding = encoding

    def write(
        self,
        chunks: Iterable[str],
        destination: str,
        *,
        source_for_meta: Path | None = None,
        is_binary_stdout: bool = False,
    ) -> tuple[int, int]:
        import tempfile

        if self.dry_run:
            size = 0
            count = 0
            for chunk in chunks:
                count += 1
                size += len(chunk.encode(self.encoding))
            self.log(f"DRY RUN: would write {count:,} chunk(s) ({fsz(size)})")
            return count, size
        if destination == "-":
            if is_binary_stdout:
                buf = sys.stdout.buffer
                for chunk in chunks:
                    buf.write(chunk.encode(self.encoding))
                buf.flush()
            else:
                for chunk in chunks:
                    sys.stdout.write(chunk)
                sys.stdout.flush()
            return -1, -1
        output = Path(destination)
        output.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp", dir=str(output.parent))
        tmp_path = Path(tmp_name)
        byte_count = 0
        try:
            with os.fdopen(fd, "w", encoding=self.encoding, newline="") as handle:
                for chunk in chunks:
                    handle.write(chunk)
                    byte_count += len(chunk.encode(self.encoding))
                handle.flush()
                if self.fsync:
                    os.fsync(handle.fileno())
            if source_for_meta is not None:
                src_stat = source_for_meta.stat()
                if self.preserve_permissions:
                    os.chmod(tmp_path, src_stat.st_mode)
                if self.preserve_mtime:
                    os.utime(tmp_path, (src_stat.st_atime, src_stat.st_mtime))
            os.replace(tmp_path, output)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        return -1, byte_count


class FileSorter(LineProcessor):
    def __init__(
        self, *, verbose: bool = False, dry_run: bool = False, quiet: bool = False, no_stats: bool = False
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(verbose=verbose)
        self.dry_run = dry_run
        self.quiet = quiet
        self.no_stats = no_stats

    @staticmethod
    def _build_range(args: argparse.Namespace, *, verbose: bool) -> LineRangeFilter:
        return LineRangeFilter(start=args.from_line, end=args.to_line, verbose=verbose)

    @staticmethod
    def _build_filter(args: argparse.Namespace, *, verbose: bool) -> LineFilter:
        return LineFilter(
            verbose=verbose,
            match=args.match,
            invert_match=args.invert_match,
            min_length=args.min_length,
            max_length=args.max_length,
            strip=args.strip,
            ignore_comments=args.ignore_comments,
            comment_prefix=args.comment_prefix,
            normalize_whitespace=args.normalize_whitespace,
            skip_empty=args.skip_empty,
            reverse_lines=args.reverse_lines,
        )

    @staticmethod
    def _build_transformer(args: argparse.Namespace, *, verbose: bool) -> LineTransformer:
        return LineTransformer(
            verbose=verbose,
            lower=args.lower,
            upper=args.upper,
            prefix=args.prefix or "",
            suffix=args.suffix or "",
            number=args.number,
        )

    @staticmethod
    def _dedupe_mode(args: argparse.Namespace) -> tuple[str, bool, str]:
        mode = "unique"
        if args.repeated:
            mode = "repeated"
        elif args.repeated_once:
            mode = "repeated_once"
        elif args.unique_only:
            mode = "unique_only"
        show_count = bool(args.count) or (args.output_format == "csv")
        return mode, show_count, args.keep

    @staticmethod
    def _dedupe_requested(args: argparse.Namespace) -> bool:
        return bool(args.unique or args.count or args.repeated or args.repeated_once or args.unique_only)

    def _write_stream(
        self,
        args: argparse.Namespace,
        lines: Iterable[str],
        destination: str,
        *,
        source_for_meta: Path | None,
        stats: Stats,
    ) -> tuple[int, int]:
        formatter = LineFormatter(
            verbose=self.verbose,
            output_format=args.output_format,
            null_terminated=args.null_terminated,
            no_trailing_newline=args.no_trailing_newline,
            crlf=args.crlf,
            stats=stats,
        )
        writer = OutputWriter(
            verbose=self.verbose,
            dry_run=self.dry_run,
            fsync=args.fsync,
            preserve_permissions=args.preserve_permissions,
            preserve_mtime=args.preserve_mtime,
            encoding=args.encoding,
        )
        return writer.write(
            formatter.serialize(lines),
            destination,
            source_for_meta=source_for_meta,
            is_binary_stdout=args.null_terminated,
        )

    def process_file(self, path: str, output_path: str | None = None, *, args: argparse.Namespace) -> Stats:
        "Process file."
        input_path = Path(path) if path != "-" else None
        if input_path is not None and not input_path.exists():
            msg = f"input file not found: {input_path}"
            raise FileNotFoundError(msg)
        output = output_path or ("-" if path == "-" else path)
        original_size = self.get_file_size(input_path) if input_path else 0
        start_time = time.monotonic()
        backup_path: Path | None = None
        if args.backup and not self.dry_run and input_path is not None and output == str(input_path):
            backup_path = input_path.with_name(input_path.name + args.backup_suffix)
            shutil.copy2(input_path, backup_path)
            self.log(f"Backup written: {backup_path}")
        reader = LineReader(
            verbose=self.verbose,
            use_mmap=not args.no_mmap,
            mmap_threshold=args.mmap_threshold,
            buffer_size=args.buffer_size,
        )
        source_iter = reader.read(path, args.encoding)
        counted = _CountingIterator(source_iter)
        range_filter = self._build_range(args, verbose=self.verbose)
        line_filter = self._build_filter(args, verbose=self.verbose)
        pipeline: Iterable[str] = counted
        pipeline = range_filter.apply(pipeline)
        pipeline = line_filter.apply(pipeline)
        key_factory = SortKeyFactory(
            numeric=args.numeric,
            version=args.version_sort,
            human=args.human_numeric,
            month=args.month_sort,
            ignore_case=args.ignore_case_sort or args.case_insensitive,
            ignore_blanks=args.ignore_leading_blanks,
            dictionary=args.dictionary_order,
            by_length=args.sort_by_length,
            field=args.key,
            sep=args.field_separator,
            locale_name=args.locale,
            dedupe_by_key=args.dedupe_by_key,
        )
        if args.check or args.check_only_duplicates:
            return self._run_check(args, pipeline, key_factory, counted, input_path, start_time)
        temp_files: list[Path] = []
        merge_gen: Generator[str] | None = None
        original_lines = 0
        try:
            if args.random:
                materialized = list(pipeline)
                original_lines = counted.count
                self.log(f"Random shuffle of {len(materialized):,} lines")
                random.shuffle(materialized)
                base_lines: Iterable[str] = materialized
            elif args.sort and (original_size > args.in_memory_threshold and args.from_line is None):
                lsorter = LineSorter(verbose=self.verbose)
                temp_files = lsorter.create_sorted_chunks(
                    pipeline, chunk_size=args.chunk_lines, reverse=args.reverse, key=key_factory, encoding=args.encoding
                )
                original_lines = counted.count
                merge_gen = lsorter.merge_sorted_files(
                    temp_files, reverse=args.reverse, key=key_factory, encoding=args.encoding
                )
                base_lines = merge_gen
            elif args.sort:
                materialized = list(pipeline)
                original_lines = counted.count
                base_lines = sorted(materialized, key=key_factory, reverse=args.reverse)
            else:
                materialized = list(pipeline)
                original_lines = counted.count
                base_lines = materialized
            if self._dedupe_requested(args):
                mode, show_count, keep = self._dedupe_mode(args)
                group_key = key_factory.group_key
                dedupe = LineDeduplicator(verbose=self.verbose)
                if args.sort or args.random:
                    final_iter: Iterable[str] = dedupe(
                        base_lines, group_key=group_key, mode=mode, show_count=show_count, keep=keep
                    )
                else:
                    final_iter = dedupe.unsorted(
                        base_lines, group_key=group_key, mode=mode, show_count=show_count, keep=keep
                    )
            else:
                final_iter = iter(base_lines)
            if args.sample is not None:
                final_iter = _reservoir_sample(final_iter, args.sample)
            if args.sample_rate is not None:
                rate = args.sample_rate
                final_iter = (ln for ln in final_iter if random.random() < rate)
            limit = args.limit if args.limit is not None else args.head
            if limit is not None:
                final_iter = _take(final_iter, limit)
            transformer = self._build_transformer(args, verbose=self.verbose)
            final_iter = transformer.apply(final_iter)
            final_counter = _CountingIterator(iter(final_iter))
            final_iter = final_counter
            stats: Stats = {
                "input_file": path,
                "output_file": output,
                "original_lines": original_lines,
                "original_size_bytes": original_size,
                "original_size": fsz(original_size),
            }
            _, written_bytes = self._write_stream(args, final_iter, output, source_for_meta=input_path, stats=stats)
        finally:
            if merge_gen is not None:
                with contextlib.suppress(Exception):
                    merge_gen.close()
            if temp_files:
                LineSorter.cleanup_temp_files(temp_files)
        elapsed = time.monotonic() - start_time

        stats.update({
            "final_lines": final_counter.count,
            "after_bytes": max(written_bytes, 0),
            "after": fsz(written_bytes) if written_bytes >= 0 else "n/a",
            "processing_time": elapsed,
        })

        if args.stats_file:
            self._write_stats_file(stats, args.stats_file)
        if backup_path is not None:
            stats["backup_file"] = str(backup_path)
        return stats

    def _run_check(
        self,
        args: argparse.Namespace,
        pipeline: Iterable[str],
        key_factory: SortKeyFactory,
        counted: _CountingIterator,
        input_path: Path | None,
        start_time: float,
    ) -> Stats:
        check_unique = bool(args.unique or args.unique_only or args.count or args.repeated or args.repeated_once)
        group_key = key_factory.group_key
        sorted_ok = True
        unique_ok = True
        if args.check_only_duplicates:
            counter: Counter[str] = Counter()
            prev_key: Any = None
            prev_gk: str | None = None
            first = True
            for line in pipeline:
                if args.check:
                    k = key_factory(line)
                    if not first and k < prev_key:
                        sorted_ok = False
                    prev_key = k
                gk = group_key(line)
                if not first and gk == prev_gk:
                    unique_ok = False
                prev_gk = gk
                counter[gk] += 1
                first = False
            dup_groups = sum(1 for v in counter.values() if v > 1)
            dup_lines = sum(v for v in counter.values() if v > 1)
            print(f"duplicate groups: {dup_groups}")
            print(f"duplicate lines: {dup_lines}")
            if args.check:
                print("sorted" if sorted_ok else "not sorted")
        else:
            prev_key = None
            prev_gk = None
            first = True
            for line in pipeline:
                if args.check:
                    k = key_factory(line)
                    if not first and k < prev_key:
                        sorted_ok = False
                    prev_key = k
                if check_unique:
                    gk = group_key(line)
                    if not first and gk == prev_gk:
                        unique_ok = False
                    prev_gk = gk
                first = False
            print("sorted" if sorted_ok else "not sorted")
            if check_unique:
                print("unique" if unique_ok else "duplicates present")
        elapsed = time.monotonic() - start_time
        return {
            "input_file": str(input_path) if input_path else "-",
            "check_sorted": sorted_ok if args.check else None,
            "check_unique": unique_ok if check_unique else None,
            "original_lines": counted.count,
            "processing_time": elapsed,
        }

    """
    def process_file(
        self,
        path: str,
        output_path: str | None = None,
        *,
        args: argparse.Namespace,
    ) -> Stats:
        input_path = Path(path) if path != "-" else None
        if input_path is not None and not input_path.exists():
            raise FileNotFoundError(f"input file not found: {input_path}")
        output = output_path or ("-" if path == "-" else path)
        original_size = self.get_file_size(input_path) if input_path else 0
        start_time = time.monotonic()
        backup_path: Path | None = None
        if args.backup and not self.dry_run and input_path is not None and output == str(input_path):
            backup_path = input_path.with_name(input_path.name + args.backup_suffix)
            shutil.copy2(input_path, backup_path)
            self.log(f"Backup written: {backup_path}")
        reader = LineReader(
            verbose=self.verbose,
            use_mmap=not args.no_mmap,
            mmap_threshold=args.mmap_threshold,
            buffer_size=args.buffer_size,
        )
        source_iter = reader.read(path, args.encoding)
        counted = _CountingIterator(source_iter)
        range_filter = self._build_range(args, verbose=self.verbose)
        line_filter = self._build_filter(args, verbose=self.verbose)
        pipeline: Iterable[str] = counted
        pipeline = range_filter.apply(pipeline)
        pipeline = line_filter.apply(pipeline)
        key_factory = SortKeyFactory(
            numeric=args.numeric,
            version=args.version_sort,
            human=args.human_numeric,
            month=args.month_sort,
            ignore_case=args.ignore_case_sort or args.case_insensitive,
            ignore_blanks=args.ignore_leading_blanks,
            dictionary=args.dictionary_order,
            by_length=args.sort_by_length,
            field=args.key,
            sep=args.field_separator,
            locale_name=args.locale,
            dedupe_by_key=args.dedupe_by_key,
        )
        if args.check or args.check_only_duplicates:
            return self._run_check(args, pipeline, key_factory, counted, input_path, start_time)
        if args.random:
            lines = list(pipeline)
            original_lines = counted.count
            self.log(f"Random shuffle of {len(lines):,} lines")
            random.shuffle(lines)
        elif args.sort:
            if original_size <= args.in_memory_threshold or args.from_line is not None:
                lines = list(pipeline)
                original_lines = counted.count
                lines = sorted(lines, key=key_factory, reverse=args.reverse)
            else:
                lines = list(pipeline)
                original_lines = counted.count
                lines = sorted(lines, key=key_factory, reverse=args.reverse)
        else:
            lines = list(pipeline)
            original_lines = counted.count
        if self._dedupe_requested(args):
            mode, show_count, keep = self._dedupe_mode(args)
            group_key = key_factory.group_key
            if args.sort or args.random:
                dedupe = LineDeduplicator(verbose=self.verbose)
                final_iter = dedupe(
                    lines,
                    group_key=group_key,
                    mode=mode,
                    show_count=show_count,
                    keep=keep,
                )
            else:
                dedupe = LineDeduplicator(verbose=self.verbose)
                final_iter = dedupe.unsorted(
                    lines,
                    group_key=group_key,
                    mode=mode,
                    show_count=show_count,
                    keep=keep,
                )
        else:
            final_iter = iter(lines)
        if args.sample is not None and args.sample < len(lines):
            final_iter = _reservoir_sample(final_iter, args.sample)
        if args.sample_rate is not None:
            final_iter = (line for line in final_iter if random.random() < args.sample_rate)
        limit = args.limit if args.limit is not None else args.head
        if limit is not None:
            final_iter = _take(final_iter, limit)
        transformer = self._build_transformer(args, verbose=self.verbose)
        final_iter = transformer.apply(final_iter)
        stats: Stats = {
            "input_file": path,
            "output_file": output,
            "original_lines": original_lines,
            "original_size_bytes": original_size,
            "original_size": fsz(original_size),
        }
        if args.check_only_duplicates:
            stats["duplicates_only"] = True
            return stats
        _, written_bytes = self._write_stream(
            args,
            final_iter,
            output,
            source_for_meta=input_path,
            stats=stats,
        )
        elapsed = time.monotonic() - start_time
        stats.update({
            "final_lines": -1,
            "after_bytes": written_bytes if written_bytes >= 0 else 0,
            "after": fsz(written_bytes) if written_bytes >= 0 else "n/a",
            "processing_time": elapsed,
        })
        if args.stats_file:
            self._write_stats_file(stats, args.stats_file)
        if backup_path is not None:
            stats["backup_file"] = str(backup_path)
        return stats
    def _run_check(
        self,
        args: argparse.Namespace,
        pipeline: Iterable[str],
        key_factory: SortKeyFactory,
        counted: _CountingIterator,
        input_path: Path | None,
        start_time: float,
    ) -> Stats:
        sorted_ok = True
        unique_ok = True
        prev_key: Any = object()
        prev_line: str | None = None
        seen: set[str] = set()
        check_unique = bool(args.unique or args.unique_only or args.count or args.repeated or args.repeated_once)
        group_key = key_factory.group_key
        for line in pipeline:
            if args.check:
                k = key_factory(line)
                if prev_line is not None and k < prev_key:
                    sorted_ok = False
            if check_unique:
                if group_key(line) in seen and args.check_only_duplicates:
                    continue
                seen.add(group_key(line))
            prev_key = key_factory(line)
            prev_line = line
        if args.check_only_duplicates:
            from collections import Counter
            counter = Counter()
            for line in pipeline:
                counter[group_key(line)] += 1
            duplicates = sum(1 for v in counter.values() if v > 1)
            print(f"duplicate groups: {duplicates}")
        else:
            print("sorted" if sorted_ok else "not sorted")
            if check_unique:
                print("unique" if unique_ok else "duplicates present")
        elapsed = time.monotonic() - start_time
        return {
            "input_file": str(input_path) if input_path else "-",
            "check_sorted": sorted_ok,
            "check_unique": unique_ok,
            "original_lines": counted.count,
            "processing_time": elapsed,
        }
        """

    def _write_stats_file(self, stats: Stats, path: str) -> None:
        try:
            with Path(path).open("w", encoding="utf-8") as handle:
                json.dump(stats, handle, indent=2)
            print(f"Stats saved: {path}", file=sys.stderr)
        except OSError as exc:
            print(f"Error saving stats: {exc}", file=sys.stderr)

    def print_stats(self, stats: Stats) -> None:
        "Print stats."
        if self.quiet or self.no_stats:
            return
        if "check_sorted" in stats:
            print(f"sorted: {stats['check_sorted']}, unique: {stats['check_unique']}")
            return
        dup = stats.get("original_lines", 0) - stats.get("final_lines", 0)
        if dup > 0:
            prefix = "would remove" if self.dry_run else "removed"
            print(f"{prefix} {dup} duplicate lines")
        else:
            print("no duplicate line")

    def save_report(self, stats: Stats, report_file: str | None = None) -> None:
        "Save report."
        if report_file is None:
            report_file = "sort_report.json"
        report = {"timestamp": datetime.now(tz=UTC).isoformat(), "statistics": stats}
        try:
            with Path(report_file).open("w", encoding="utf-8") as handle:
                json.dump(report, handle, indent=2)
            print(f"Report saved: {report_file}")
        except OSError as exc:
            print(f"Error saving report: {exc}", file=sys.stderr)


def _take(lines: Iterable[str], n: int) -> Iterator[str]:
    for i, line in enumerate(lines):
        if i >= n:
            return
        yield line


def _reservoir_sample(lines: Iterable[str], k: int) -> Iterator[str]:
    if k <= 0:
        return
    reservoir: list[str] = []
    for i, line in enumerate(lines):
        if i < k:
            reservoir.append(line)
        else:
            j = random.randint(0, i)
            if j < k:
                reservoir[j] = line
    yield from reservoir


class FileAnalyzer(LineProcessor):
    def __init__(self, *, verbose: bool = False) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(verbose=verbose)
        self.reader = LineReader(verbose=verbose)

    def analyze_file(self, path: Path, encoding: str = "utf-8") -> dict[str, Any]:
        """Analyze file."""
        size = self.get_file_size(path)
        counter: Counter[str] = Counter()
        total = 0
        total_length = 0
        max_length = 0
        for line in self.reader.read_file(path, encoding):
            counter[line] += 1
            total += 1
            length = len(line)
            total_length += length
            max_length = max(max_length, length)
        duplicates = total - len(counter)
        return {
            "file": str(path),
            "size_bytes": size,
            "size": fsz(size),
            "total_lines": total,
            "unique_lines": len(counter),
            "duplicate_lines": duplicates,
            "duplicate_percentage": (duplicates / total * 100) if total else 0.0,
            "max_line_length": max_length,
            "avg_line_length": (total_length / total) if total else 0.0,
            "most_common_lines": counter.most_common(10),
        }

    def print_analysis(self, path: Path, encoding: str = "utf-8") -> None:
        "Print analysis."
        a = self.analyze_file(path, encoding)
        print(f"\n{'=' * 40}")
        print(f"File Analysis: {path.name}")
        print(f"{'=' * 40}")
        print("\nBasic Statistics:")
        print(f"  Size: {a['size']}")
        print(f"  Total lines: {a['total_lines']:,}")
        print(f"  Unique lines: {a['unique_lines']:,}")
        print(f"  Duplicate lines: {a['duplicate_lines']:,} ({a['duplicate_percentage']:.1f}%)")
        print("\nLine Length Statistics:")
        print(f"  Maximum: {a['max_line_length']} characters")
        print(f"  Average: {a['avg_line_length']:.1f} characters")
        if a["most_common_lines"]:
            print("\nMost Common Lines (Top 10):")
            for line, count in a["most_common_lines"]:
                display = line[:47] + "..." if len(line) > 50 else line
                print(f"  ({count}x) {display}")
        print(f"{'=' * 40}\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Sort and deduplicate lines in a file with sort(1)/uniq(1) semantics; uses mmap and external merge sort for large files."
    )
    parser.add_argument(
        "filenames",
        nargs="*",
        metavar="FILE",
        help="Input file(s) or director(y/ies) (default: current directory, recursive); use '-' for stdin",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="FILE",
        help="Output filename (default: overwrite each input; '-' for stdout)",
    )
    parser.add_argument("--output-dir", default=None, metavar="DIR", help="Write one output file per input inside DIR")
    parser.add_argument("--encoding", "-e", default="utf-8", help="File encoding (default: utf-8)")
    parser.add_argument("--from-line", type=int, default=None, metavar="X", help="Start processing at line X (1-based)")
    parser.add_argument(
        "--to-line", type=int, default=None, metavar="Y", help="Stop processing at line Y (1-based, inclusive)"
    )
    parser.add_argument(
        "-s", "--sort", action=argparse.BooleanOptionalAction, default=True, help="Sort lines (default: enabled)"
    )
    parser.add_argument(
        "-u",
        "--unique",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Coalesce duplicate lines (default: enabled)",
    )
    parser.add_argument("-r", "--reverse", action="store_true", default=False, help="Reverse the sort order")
    parser.add_argument(
        "-i",
        "--case-insensitive",
        action="store_true",
        default=False,
        help="Case-insensitive sort (legacy alias for -f)",
    )
    parser.add_argument("-n", "--numeric", action="store_true", default=False, help="Compare lines as numbers")
    parser.add_argument(
        "-V", "--version-sort", action="store_true", default=False, help="Natural/version-aware sort (v2.9 < v2.10)"
    )
    parser.add_argument("-R", "--random", action="store_true", default=False, help="Shuffle lines instead of sorting")
    parser.add_argument(
        "-f",
        "--ignore-case-sort",
        action="store_true",
        default=False,
        help="Ignore case for sorting (does not affect dedupe)",
    )
    parser.add_argument(
        "-b",
        "--ignore-leading-blanks",
        action="store_true",
        default=False,
        help="Trim leading whitespace before comparing",
    )
    parser.add_argument(
        "-d", "--dictionary-order", action="store_true", default=False, help="Compare only [A-Za-z0-9 ]"
    )
    parser.add_argument("--human-numeric", action="store_true", default=False, help="Sort 1K < 2M < 1G < 2.5G etc.")
    parser.add_argument(
        "-M", "--month-sort", action="store_true", default=False, help="Sort by month abbreviation Jan..Dec"
    )
    parser.add_argument("-K", "--key", type=int, default=None, metavar="N", help="Sort by the Nth field (see -t)")
    parser.add_argument(
        "-t", "--field-separator", default=None, metavar="SEP", help="Field separator for -K (default: whitespace)"
    )
    parser.add_argument("--locale", default=None, metavar="NAME", help="Locale-aware collation (locale.strxfrm)")
    parser.add_argument(
        "--sort-by-length", action="store_true", default=False, help="Sort by line length (shortest first)"
    )
    parser.add_argument(
        "-c", "--count", action="store_true", default=False, help="Prefix each line with its occurrence count"
    )
    parser.add_argument(
        "-D", "--repeated", action="store_true", default=False, help="Show only duplicated lines (all copies)"
    )
    parser.add_argument(
        "--repeated-once", action="store_true", default=False, help="Show only duplicated lines (one copy each)"
    )
    parser.add_argument(
        "-U", "--unique-only", action="store_true", default=False, help="Show only lines that appear exactly once"
    )
    parser.add_argument(
        "--dedupe-ignore-case", action="store_true", default=False, help="Case-insensitive dedupe (ABC == abc)"
    )
    parser.add_argument(
        "--keep", choices=["first", "last"], default="first", help="Keep first or last occurrence of each line"
    )
    parser.add_argument(
        "--dedupe-by-key", type=int, default=None, metavar="N", help="Dedupe by the Nth field (needs -t)"
    )
    parser.add_argument("-m", "--match", default=None, metavar="REGEX", help="Keep only lines matching REGEX")
    parser.add_argument(
        "-v", "--invert-match", action="store_true", default=False, help="Invert --match (drop matching lines)"
    )
    parser.add_argument("--min-length", type=int, default=None, metavar="N", help="Discard lines shorter than N")
    parser.add_argument("--max-length", type=int, default=None, metavar="N", help="Discard lines longer than N")
    parser.add_argument("--strip", action="store_true", default=False, help="str.strip() each line")
    parser.add_argument("--ignore-comments", action="store_true", default=False, help="Drop comment lines")
    parser.add_argument(
        "--comment-prefix", default="#", metavar="S", help="Comment prefix used by --ignore-comments (default '#')"
    )
    parser.add_argument(
        "--normalize-whitespace", action="store_true", default=False, help="Collapse runs of whitespace to one space"
    )
    parser.add_argument("--skip-empty", action="store_true", default=False, help="Skip blank lines")
    parser.add_argument("--lower", action="store_true", default=False, help="Lowercase output")
    parser.add_argument("--upper", action="store_true", default=False, help="Uppercase output")
    parser.add_argument("--prefix", default="", metavar="S", help="Prepend S to every output line")
    parser.add_argument("--suffix", default="", metavar="S", help="Append S to every output line")
    parser.add_argument(
        "--reverse-lines", action="store_true", default=False, help="Reverse line order without sorting"
    )
    parser.add_argument("--limit", type=int, default=None, metavar="N", help="Emit at most N output lines")
    parser.add_argument("--head", type=int, default=None, metavar="N", help="Alias for --limit")
    parser.add_argument("--sample", type=int, default=None, metavar="N", help="Reservoir-sample N lines")
    parser.add_argument(
        "--sample-rate", type=float, default=None, metavar="P", help="Keep each line with probability P (0..1)"
    )
    parser.add_argument(
        "-N", "--number", action="store_true", default=False, help="Prefix each line with its 1-based index"
    )
    parser.add_argument(
        "-z", "--null-terminated", action="store_true", default=False, help="Separate lines with NUL instead of newline"
    )
    parser.add_argument("--no-trailing-newline", action="store_true", default=False, help="Omit the final newline")
    parser.add_argument("--crlf", action="store_true", default=False, help="Emit CRLF line endings")
    parser.add_argument(
        "--output-format",
        choices=["text", "json", "csv"],
        default="text",
        help="Structured output format (default: text)",
    )
    parser.add_argument("-q", "--quiet", action="store_true", default=False, help="Suppress the trailing summary")
    parser.add_argument("--no-stats", action="store_true", default=False, help="Skip the trailing summary")
    parser.add_argument("--stats-file", default=None, metavar="FILE", help="Write stats as JSON to FILE")
    parser.add_argument(
        "--check", action="store_true", default=False, help="Exit non-zero if input is not sorted/unique"
    )
    parser.add_argument(
        "--check-only-duplicates", action="store_true", default=False, help="Report duplicates without writing output"
    )
    parser.add_argument(
        "--backup", action="store_true", default=False, help="Write a backup copy before modifying a file in place"
    )
    parser.add_argument(
        "--backup-suffix", default=".bak", metavar="SUFFIX", help="Suffix used for backup files (default: .bak)"
    )
    parser.add_argument(
        "--dry-run", action="store_true", default=False, help="Process everything but do not write any output"
    )
    parser.add_argument(
        "--fsync", action="store_true", default=False, help="fsync() the output file before the atomic rename"
    )
    parser.add_argument(
        "--preserve-permissions", action="store_true", default=False, help="Copy the input file mode onto the output"
    )
    parser.add_argument(
        "--preserve-mtime", action="store_true", default=False, help="Copy the input file mtime onto the output"
    )
    parser.add_argument(
        "--analyze", action="store_true", default=False, help="Print a per-file analysis report and exit"
    )
    parser.add_argument("--report-file", default=None, metavar="FILE", help="Write a JSON summary report to FILE")
    parser.add_argument("--no-mmap", action="store_true", default=False, help="Disable mmap; always use buffered reads")
    parser.add_argument(
        "--mmap-threshold",
        type=int,
        default=MMAP_THRESHOLD_BYTES,
        metavar="BYTES",
        help=f"Files larger than BYTES use mmap (default: {MMAP_THRESHOLD_BYTES})",
    )
    parser.add_argument(
        "--buffer-size",
        type=int,
        default=DEFAULT_BUFFER_SIZE,
        metavar="BYTES",
        help=f"Read buffer size (default: {DEFAULT_BUFFER_SIZE})",
    )
    parser.add_argument(
        "--in-memory-threshold",
        type=int,
        default=IN_MEMORY_THRESHOLD_BYTES,
        metavar="BYTES",
        help=f"Inputs larger than BYTES use external sort (default: {IN_MEMORY_THRESHOLD_BYTES})",
    )
    parser.add_argument(
        "--chunk-lines",
        type=int,
        default=DEFAULT_CHUNK_LINES,
        metavar="N",
        help=f"Lines per external-sort chunk (default: {DEFAULT_CHUNK_LINES})",
    )
    parser.add_argument("--verbose", action="store_true", default=False, help="Emit progress diagnostics to stderr")
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {VERSION}", help="show program's version number and exit"
    )
    return parser


def _collect_input_files(paths: list[str]) -> list[str]:
    """Expand directories recursively into individual files; keep '-' for stdin."""
    out: list[str] = []
    for p in paths:
        if p == "-":
            out.append(p)
            continue
        path = Path(p)
        if path.is_dir():
            out.extend(sorted(str(f) for f in _scandir_glob(path, "*", recursive=True) if f.is_file()))
        elif path.is_file():
            out.append(p)
        else:
            print(f"warning: path not found: {p}", file=sys.stderr)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    files = _collect_input_files(args.filenames or ["."])
    if args.analyze:
        analyzer = FileAnalyzer(verbose=args.verbose)
        for filename in files:
            if filename == "-":
                print("error: --analyze requires file paths, not stdin", file=sys.stderr)
                return 2
            try:
                analyzer.print_analysis(Path(filename), args.encoding)
            except FileNotFoundError:
                print(f"error: file not found: {filename}", file=sys.stderr)
                return 2
            except OSError as exc:
                print(f"error reading {filename}: {exc}", file=sys.stderr)
                return 2
        return 0
    if args.output and args.output_dir:
        print("error: --output and --output-dir are mutually exclusive", file=sys.stderr)
        return 2
    if args.output and len(files) > 1:
        print("error: --output cannot be used with multiple input files", file=sys.stderr)
        return 2
    if args.output_dir and "-" in files:
        print("error: --output-dir cannot be used with stdin", file=sys.stderr)
        return 2
    if args.sample_rate is not None and not 0.0 <= args.sample_rate <= 1.0:
        print("error: --sample-rate must be between 0 and 1", file=sys.stderr)
        return 2
    if args.from_line is not None and args.to_line is not None and args.from_line > args.to_line:
        print("error: --from-line must be <= --to-line", file=sys.stderr)
        return 2
    sorter = FileSorter(verbose=args.verbose, dry_run=args.dry_run, quiet=args.quiet, no_stats=args.no_stats)
    exit_code = 0
    all_stats: list[Stats] = []
    for filename in args.filenames:
        try:
            output_path: str | None = args.output
            if args.output_dir:
                out_dir = Path(args.output_dir)
                out_dir.mkdir(parents=True, exist_ok=True)
                output_path = str(out_dir / Path(filename).name)
            stats = sorter.process_file(filename, output_path, args=args)
            all_stats.append(stats)
            if args.check:
                if stats.get("check_sorted") is False:
                    exit_code = max(exit_code, 1)
                if stats.get("check_unique") is False:
                    exit_code = max(exit_code, 1)
            elif not args.check_only_duplicates:
                sorter.print_stats(stats)
            """
            stats = sorter.process_file(filename, output_path, args=args)
            all_stats.append(stats)
            if args.check or args.check_only_duplicates:
                # `_run_check` records the verdict in the stats dict.
                if stats.get("check_sorted") is False:
                    exit_code = max(exit_code, 1)
                if stats.get("check_unique") is False:
                    exit_code = max(exit_code, 1)
            else:
                sorter.print_stats(stats)
                """
        except FileNotFoundError as exc:
            print(f"error: {exc}", file=sys.stderr)
            exit_code = 2
        except (OSError, ValueError) as exc:
            print(f"error processing {filename}: {exc}", file=sys.stderr)
            exit_code = 2
        except KeyboardInterrupt:
            print("\ninterrupted", file=sys.stderr)
            return 130
    if args.report_file and all_stats:
        payload = all_stats[0] if len(all_stats) == 1 else {"files": all_stats}
        sorter.save_report(payload, args.report_file)
    return exit_code


if __name__ == "__main__":
    import contextlib

    with contextlib.suppress(SystemExit):
        raise SystemExit(main())
