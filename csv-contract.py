#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: csv-contract.py, a CLI that learns a JSON "contract" (schema,
types, formats, ranges, null rates) from a known-good CSV export and later checks recurring CSV
files against it, reporting drift findings at breaking/warning/info severities.

PURPOSE & SCOPE
- Single-file CLI, prog "csv-contract", description "Catch silent changes in recurring CSV
  exports by learning a contract from a known-good file."; -v/--version prints
  "csv-contract 1.0.0" (VERSION = "1.0.0").
- Two subcommands (required choice): init (learn/refresh a contract) and check (verify files).
- Stdlib core (argparse, csv, dataclasses, datetime, decimal, hashlib, json, re, pathlib,
  collections.Counter, typing) plus third-party charset_normalizer, imported inside
  detect_encoding when called. Python 3.11+; Termux env-python shebang first line.

FUNCTIONAL REQUIREMENTS - SUBCOMMAND init
- Arguments: file (positional, reference CSV); --contract/-c (required, output JSON path);
  -s/--sample (int, default 5000 = DEFAULT_SAMPLE, max rows sampled for stats);
  -u/--update (flag, deliberately update an existing contract); -a/--accept (nargs="*",
  default [], column names accepted as intentional changes - parsed into a lowercased set but
  currently not applied to the output); -f/--force (flag, overwrite an existing contract).
- Missing input file prints "error: file not found: {path}" to stderr and returns 2.
- When the contract path already exists: without --update or --force print "error: {path}
  already exists. Use --update to revise deliberately, or --force to overwrite." to stderr and
  return 2. With --update (or --force) the contract is simply rebuilt from the file and
  overwritten (the previously stored contract is loaded but not merged).
- Writes the contract JSON with json.dumps(..., indent=2) plus a trailing newline, creating
  parent directories. Success messages on stdout: "Wrote {contract_path}  ({rows:,} rows,
  {columns} columns, encoding={enc}, delimiter={delim!r})" for a fresh contract (two spaces
  after the path) or "Updated contract {contract_path} from {file} ({rows:,} rows, {columns}
  columns)" for --update. Returns 0.

FUNCTIONAL REQUIREMENTS - SUBCOMMAND check
- Arguments: files (nargs="*", default ["."], CSV files, glob patterns or directories,
  directories scanned recursively for *.csv); --contract/-c (required); -S/--sample (int,
  default 5000); -j/--json (machine-readable output); -F/--fail-on (choices breaking, warning,
  never; default breaking).
- Missing contract prints "error: contract not found: {path}" to stderr and returns 2; no
  matching files prints "error: no input files matched" and returns 2. File arguments are
  de-duplicated by resolved path; non-file arguments are treated as directories when they exist
  as such, else as glob patterns evaluated from the current directory.
- Text output per file: "=== {path} ===" header when more than one file; "OK {chr(0x2014)} no
  drift detected" (em dash) when there are no findings; otherwise one line per finding, sorted
  by descending severity, formatted "{SEVERITY:<width}}  {message}" where SEVERITY is the
  uppercased severity and width the longest severity string; a blank line between files.
- --json output: a list of {"file", "findings": [{"severity", "message", "column"}, ...]}
  objects - the bare object when there is exactly one file - printed as indent=2 JSON.
- Exit codes: 0 when nothing reaches the threshold; with --fail-on never always 0; with
  --fail-on warning: 1 when the worst severity is exactly warning, 2 when any breaking finding;
  with --fail-on breaking (default): 2 when any breaking finding, else 0.

FUNCTIONAL REQUIREMENTS - CONTRACT CONTENT (build_contract)
- Reading a CSV (collect_column_values_streaming): read the first 65536 bytes (HEADER_PROBE_
  BYTES) to detect encoding via charset_normalizer (from_bytes(...).best()) with fallbacks
  utf-8-sig, utf-8, latin-1, cp1252 (first that decodes; else utf-8); detect the dialect from
  the decoded head; detect header presence; hash the whole file with sha256; then stream the
  file once with csv.reader (text mode, newline=""), counting every row but storing at most
  `sample` values per column. A header row yields stripped header names; without a header the
  names are column_{i} and the first row counts as data. Short rows are padded with "" to the
  header width; long rows truncated.
- Dialect detection: csv.Sniffer().sniff(head, delimiters=",;\t|"); on csv.Error a hand-rolled
  scorer over the first 50 non-empty lines picks the delimiter whose per-line field count
  (delimiter occurrences + 1) is most stable, scored stability * modal field count (ties keep
  the earlier candidate, default ","). Both paths produce a dialect with quotechar '"',
  doublequote True, escapechar None, skipinitialspace False, lineterminator "\n", quoting
  QUOTE_MINIMAL. Header detection is csv.Sniffer().has_header with a True fallback.
- Per column (position order): canonical name = header stripped and lowercased, or
  column_{position} when blank; type via infer_column_type; nullable = null rate > 0;
  null_rate rounded to 6 decimals; distinct_sample = distinct/total rounded to 4; max_length =
  longest non-null raw value; range (min/max as floats) for numeric columns; sample_values =
  first 5 non-null raw values; header_seen = the raw header. Contract-level fields: version,
  source_file (str(path)), encoding, delimiter, has_header, row_count (total rows), file_hash
  (sha256 hex), created = UTC now formatted "%Y-%m-%dT%H:%M:%SZ".
- ColumnContract dataclass fields (exact): column: str; position: int; type: str; nullable:
  bool; null_rate: float; format: dict | None = None; range: dict | None = None;
  distinct_sample: float = 0.0; date_format: str | None = None; header_seen: str = "";
  max_length: int = 0; sample_values: list[str] = field(default_factory=list).
- Contract dataclass fields: version, source_file, encoding, delimiter, has_header, row_count,
  file_hash, columns: list[ColumnContract], created: str = ""; to_dict() emits exactly the keys
  version, source_file, encoding, delimiter, has_header, row_count, file_hash, created and
  columns (via dataclasses.asdict); from_dict(cls, d) reconstructs with per-field defaults
  (version VERSION, source_file "", encoding "utf-8", delimiter ",", has_header True,
  row_count 0, file_hash "", created "").

FUNCTIONAL REQUIREMENTS - TYPE INFERENCE
- is_null: a stripped value equal to "" or one of null, none, na, n/a, #n/a, nan
  (case-insensitive).
- Booleans: every non-null value (stripped, lowercased) in {true, 1, yes, y, t} or {false, 0,
  no, n, f} -> type "boolean".
- Separator detection (detect_decimal_separators): over stripped values with a leading sign and
  parenthesized negatives removed, count dot/comma presence and which separator appears last;
  when the dot dominates as last separator (more than the comma and at least half the values)
  the result is (".", "," if any comma else None), symmetrically for commas; dots only ->
  (".", None); commas only -> (",", None); else (None, None).
- Sign convention: collect "parens" (parenthesized negatives), "leading" (leading -), or
  "leading_plus"; a single convention records that name, multiple record "mixed"; stored in the
  column format dict as sign_position.
- normalize_number: strip, parenthesized -> negative, drop a leading + or -, remove the
  thousands separator, replace a non-dot decimal separator with ".", restore a leading "-".
- Integers: every non-null value must normalize to a Decimal with integral value; values with a
  leading zero (length > 1, not all zeros) are rejected as integers (zip-code/ID protection)
  unless they contain the decimal separator; a column that passes try_integer but contains any
  leading-zero value falls through to decimal.
- Decimals: every non-null value must normalize to a parseable Decimal -> type "decimal".
- Dates: DATE_FORMATS tried in order, requiring 100% of non-null values to parse with the same
  format; "%T" or "%H" in the winning format -> "datetime", else "date"; the format is stored
  as date_format. DATE_FORMATS order: %Y-%m-%d, %Y/%m/%d, %Y.%m.%d, %d-%b-%Y, %d/%b/%Y,
  %d %b %Y, %b %d, %Y, %d-%m-%Y, %d/%m/%Y, %d.%m.%Y, %m-%d-%Y, %m/%d/%Y, %m.%d.%Y,
  %Y-%m-%dT%H:%M:%S, %Y-%m-%d %H:%M:%S, %Y-%m-%dT%H:%M:%S%z, %Y-%m-%d %H:%M:%S%z,
  %Y-%m-%dT%H:%M:%SZ.
- All-null columns are typed "string". Numeric columns carry a format dict with decimal_sep,
  thousands and sign_position when detected; nothing else does.

FUNCTIONAL REQUIREMENTS - DRIFT CHECK (check_file)
- Row count: relative delta vs the contract; |delta| > 20% is a warning, > 5% an info, message
  "row count {old:,} {chr(0x2192)} {new:,} ({delta:+.1%})" (rightwards arrow), only when the
  contract row count is positive.
- Column set: contract columns absent by name are breaking "column \"{header_seen}\" removed" -
  unless the header at the same position is a name not in the contract, which reports breaking
  'column "{old}" renamed to "{new}"'; columns present now but not in the contract are info
  'new column "{header}" (position {pos})'.
- Per surviving column (matched by canonical name, else by position when not already claimed):
  - was non-nullable and now has nulls -> breaking 'column "{h}" was non-nullable, now
    null_rate={rate:.2%}'; null rate up more than 10 percentage points -> warning 'column
    "{h}" null_rate {old:.2%} {chr(0x2192)} {new:.2%}'.
  - type change: integer<->decimal is a warning, anything else breaking; message 'column "{h}"
    type {old} {chr(0x2192)} {new}'.
  - date format replaced by a different one -> breaking 'column "{h}" format changed
    {example_old} ({label_old}) {chr(0x2192)} {example_new} ({label_new})' where example dates
    render date(2026, 10, 3) through the format and labels map %Y-%m-%d* to ISO, %d* to DY,
    %m* to MDY, anything containing %b to Mon, else the raw format; losing a date format (no
    new one, new type not date/datetime) -> breaking 'column "{h}" lost date format {fmt}'.
  - decimal separator change (both present) -> breaking 'column "{h}" decimal separator
    {old!r} {chr(0x2192)} {new!r}'; sign convention change (both present, new not "mixed") ->
    breaking 'column "{h}" sign convention {old} {chr(0x2192)} {new}'.
  - numeric range: when the contract recorded a range and the new type is numeric, count
    sampled values outside [min, max] after normalization; more than 0.1% -> warning 'column
    "{h}" range [{lo}, {hi}] violated on {pct:.1%} of sampled rows'.
  - max string length growing beyond 1.5x the recorded max AND more than +20 chars -> info
    'column "{h}" max length {old} {chr(0x2192)} {new}'.
- Finding is a dataclass (severity: str, message: str, column: str | None = None) whose
  to_dict() emits {"severity", "message", "column"}; SEVERITY_ORDER = {"info": 0, "warning":
  1, "breaking": 2}.

PUBLIC INTERFACE
- Top-level functions (exact signatures):
  - _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]
  - detect_encoding(raw: bytes) -> str; detect_dialect(sample_text: str) -> csv.Dialect;
    has_header(sample_text: str, dialect: csv.Dialect) -> bool
  - is_null(value: str) -> bool; strip_thousands(s: str, thousands: str | None) -> str;
    try_boolean(values: list[str]) -> bool
  - detect_decimal_separators(values: list[str]) -> tuple[str | None, str | None]
  - normalize_number(s: str, decimal_sep: str | None, thousands: str | None) -> str
  - try_integer(values: list[str], decimal_sep: str | None, thousands: str | None) -> bool;
    try_decimal(values: list[str], decimal_sep: str | None, thousands: str | None) -> bool
  - try_date_format(values: list[str]) -> str | None
  - infer_column_type(values: list[str]) -> tuple[str, dict[str, Any]]
  - compute_range(values: list[str], col_type: str, fmt: dict | None) -> dict | None;
    max_string_length(values: list[str]) -> int; distinct_ratio(values: list[str]) -> float
  - file_sha256(path: Path, limit: int | None = None) -> str
  - open_csv(path: Path, encoding: str | None = None, dialect: csv.Dialect | None = None) ->
    tuple[TextIO, csv.Dialect, str, bool]
  - iter_rows(path: Path, sample: int | None = None, encoding: str | None = None, dialect:
    csv.Dialect | None = None) -> tuple[list[str], Iterator[list[str]], str, csv.Dialect, bool,
    int]
  - collect_column_values(path: Path, sample: int | None = DEFAULT_SAMPLE) -> tuple[list[str],
    list[list[str]], str, str, bool, int, str]
  - collect_column_values_streaming(path: Path, sample: int | None = DEFAULT_SAMPLE) ->
    tuple[list[str], list[list[str]], str, str, bool, int, str]
  - build_contract(path: Path, sample: int = DEFAULT_SAMPLE) -> Contract
  - check_file(path: Path, contract: Contract, sample: int = DEFAULT_SAMPLE) -> list[Finding]
  - _fmt_label(fmt: str) -> str; _example_date(fmt: str) -> str
  - cmd_init(args: argparse.Namespace) -> int; cmd_check(args: argparse.Namespace) -> int
  - main(argv: Sequence[str] | None = None) -> int
- Constants: VERSION = "1.0.0"; DEFAULT_SAMPLE = 5000; HEADER_PROBE_BYTES = 65536;
  MIN_ROWS_FOR_STATS = 1; DATE_FORMATS (ordered list above); BOOLEAN_TRUE = {true, 1, yes, y,
  t}; BOOLEAN_FALSE = {false, 0, no, n, f}; BOOLEAN_SET = their union; SEVERITY_ORDER.
- __main__ guard: raise SystemExit(main()).

EDGE CASES & ERROR HANDLING
- Missing files, an existing contract without --update/--force, a missing contract, and no
  matching inputs are all stderr errors with exit code 2; invalid JSON in the contract
  propagates as an exception.
- Empty CSV: no header and no rows yields empty headers, zero columns, zero rows.
- Headerless files get synthetic column_N names and the first row is data; ragged rows are
  padded/truncated to the header width.
- Ambiguous dialects and header detection fall back deterministically ("," delimiter, header
  assumed present).
- Leading-zero numerics stay strings/integers rather than being silently reformatted; European
  and Anglo decimal conventions are distinguished by column-wide consistency.
- The row-count comparison is skipped for zero-row contracts; range violations only warn when
  they exceed 0.1% of sampled non-null values.

NON-FUNCTIONAL
- Streaming design: one pass per file, at most `sample` values retained per column, full-file
  sha256 computed in 1 MiB chunks; the legacy collect_column_values helper (built on iter_rows)
  exists alongside the streaming path used by init/check.
- Determinism: findings sorted by descending severity; identical inputs produce identical
  contracts except the created timestamp.
- Contract JSON is human-readable (indent=2) and round-trips through Contract.from_dict.
- Exit codes: 0 ok, 1 warnings reached --fail-on warning threshold, 2 breaking findings or
  usage errors."""

from __future__ import annotations
import argparse
from collections import Counter
import csv
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from fnmatch import translate
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Iterator, Sequence, TextIO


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


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VERSION: str = "1.0.0"
DEFAULT_SAMPLE: int = 5000
HEADER_PROBE_BYTES: int = 65536
MIN_ROWS_FOR_STATS: int = 1

# Ordered date formats to try (most specific / unambiguous first).
# Require 100% of non-null values to parse with the *same* format.
# ISO
# 13-Oct-2026
# DMY
# MDY
DATE_FORMATS: list[str] = [
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%d-%b-%Y",
    "%d/%b/%Y",
    "%d %b %Y",
    "%b %d, %Y",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d.%m.%Y",
    "%m-%d-%Y",
    "%m/%d/%Y",
    "%m.%d.%Y",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%d %H:%M:%S%z",
    "%Y-%m-%dT%H:%M:%SZ",
]

BOOLEAN_TRUE: set[str] = {"true", "1", "yes", "y", "t"}
BOOLEAN_FALSE: set[str] = {"false", "0", "no", "n", "f"}
BOOLEAN_SET = BOOLEAN_TRUE | BOOLEAN_FALSE

SEVERITY_ORDER: dict[str, int] = {"info": 0, "warning": 1, "breaking": 2}

# ---------------------------------------------------------------------------
# Optional charset detection
# ---------------------------------------------------------------------------


def detect_encoding(raw: bytes) -> str:
    import charset_normalizer

    try:
        result = charset_normalizer.from_bytes(raw).best()
        if result is not None:
            enc = result.encoding
            return enc
    except Exception:
        pass
    # Fallbacks
    for enc in ("utf-8-sig", "utf-8", "latin-1", "cp1252"):
        try:
            raw.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue
    return "utf-8"


# ---------------------------------------------------------------------------
# Dialect / delimiter detection
# ---------------------------------------------------------------------------


def detect_dialect(sample_text: str) -> csv.Dialect:
    """Detect delimiter/quote using csv.Sniffer with a stable fallback."""
    try:
        dialect = csv.Sniffer().sniff(sample_text, delimiters=",;\t|")
        # Sanity: prefer delimiter that yields consistent field counts
        return dialect
    except csv.Error:
        pass

    # Hand-rolled: choose delimiter with most stable field-count across lines
    candidates = [",", ";", "\t", "|"]
    lines = [ln for ln in sample_text.splitlines() if ln.strip()][:50]
    if not lines:

        class Default(csv.Dialect):
            delimiter = ","
            quotechar = '"'
            escapechar = None
            doublequote = True
            skipinitialspace = False
            lineterminator = "\n"
            quoting = csv.QUOTE_MINIMAL

        return Default()

    best_delim = ","
    best_score = -1.0
    for delim in candidates:
        counts: list[int] = []
        for ln in lines:
            # rough split (ignore quoted content complexity for scoring)
            counts.append(ln.count(delim) + 1)
        if not counts:
            continue
        mode = Counter(counts).most_common(1)[0][0]
        stability = sum(1 for c in counts if c == mode) / len(counts)
        score = stability * mode  # prefer stable + more fields
        if score > best_score:
            best_score = score
            best_delim = delim

    class Detected(csv.Dialect):
        delimiter = best_delim
        quotechar = '"'
        escapechar = None
        doublequote = True
        skipinitialspace = False
        lineterminator = "\n"
        quoting = csv.QUOTE_MINIMAL

    return Detected()


def has_header(sample_text: str, dialect: csv.Dialect) -> bool:
    try:
        return csv.Sniffer().has_header(sample_text)
    except csv.Error:
        # Heuristic: first row has more non-numeric-looking fields
        return True


# ---------------------------------------------------------------------------
# Type inference helpers
# ---------------------------------------------------------------------------


def is_null(value: str) -> bool:
    v = value.strip()
    return v == "" or v.lower() in {"null", "none", "na", "n/a", "#n/a", "nan"}


def strip_thousands(s: str, thousands: str | None) -> str:
    if thousands and thousands in s:
        return s.replace(thousands, "")
    return s


def try_boolean(values: list[str]) -> bool:
    """True only if every non-null value is in a consistent boolean set."""
    if not values:
        return False
    lowered = [v.strip().lower() for v in values]
    return all(v in BOOLEAN_SET for v in lowered)


def detect_decimal_separators(values: list[str]) -> tuple[str | None, str | None]:
    """
    Infer decimal and thousands separators by consistency across the column.
    Returns (decimal_sep, thousands_sep).
    """
    # Candidates: European (1.234,56) vs Anglo (1,234.56)
    has_dot = 0
    has_comma = 0
    last_is_dot = 0
    last_is_comma = 0
    for v in values:
        s = v.strip().lstrip("+-").strip()
        if not s:
            continue
        # parentheses negatives
        if s.startswith("(") and s.endswith(")"):
            s = s[1:-1]
        if "." in s:
            has_dot += 1
            if s.rfind(".") > s.rfind(","):
                last_is_dot += 1
        if "," in s:
            has_comma += 1
            if s.rfind(",") > s.rfind("."):
                last_is_comma += 1

    n = len(values) or 1
    # If one dominates as the last separator, treat it as decimal
    if last_is_dot > last_is_comma and last_is_dot >= max(1, n * 0.5):
        return (".", "," if has_comma else None)
    if last_is_comma > last_is_dot and last_is_comma >= max(1, n * 0.5):
        return (",", "." if has_dot else None)
    # Only dots or only commas
    if has_dot and not has_comma:
        # could be thousands or decimal; prefer decimal if any non-integer-looking
        return (".", None)
    if has_comma and not has_dot:
        return (",", None)
    return (None, None)


def normalize_number(s: str, decimal_sep: str | None, thousands: str | None) -> str:
    s = s.strip()
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    if s.startswith("+"):
        s = s[1:]
    elif s.startswith("-"):
        neg = True
        s = s[1:]
    if thousands:
        s = s.replace(thousands, "")
    if decimal_sep and decimal_sep != ".":
        s = s.replace(decimal_sep, ".")
    if neg:
        s = "-" + s
    return s


def try_integer(values: list[str], decimal_sep: str | None, thousands: str | None) -> bool:
    """Integer only if no leading zeros (except '0') and pure integer after strip."""
    for v in values:
        raw = v.strip()
        if is_null(raw):
            continue
        # Leading-zero protection: keep as string (zip codes, IDs)
        cleaned = raw.lstrip("+-").strip()
        if cleaned.startswith("(") and cleaned.endswith(")"):
            cleaned = cleaned[1:-1]
        if len(cleaned) > 1 and cleaned.startswith("0") and cleaned.replace("0", "") != "":
            # has leading zero and is not all zeros → not integer
            if not (decimal_sep and decimal_sep in cleaned):
                return False
        try:
            norm = normalize_number(raw, decimal_sep, thousands)
            d = Decimal(norm)
            if d != d.to_integral_value():
                return False
        except (InvalidOperation, ValueError):
            return False
    return True


def try_decimal(values: list[str], decimal_sep: str | None, thousands: str | None) -> bool:
    for v in values:
        raw = v.strip()
        if is_null(raw):
            continue
        try:
            norm = normalize_number(raw, decimal_sep, thousands)
            Decimal(norm)
        except (InvalidOperation, ValueError):
            return False
    return True


def try_date_format(values: list[str]) -> str | None:
    """Return the single format that parses 100% of non-null values, else None."""
    non_null = [v.strip() for v in values if not is_null(v)]
    if not non_null:
        return None
    for fmt in DATE_FORMATS:
        ok = True
        for v in non_null:
            try:
                datetime.strptime(v, fmt)
            except ValueError:
                ok = False
                break
        if ok:
            return fmt
    return None


def infer_column_type(values: list[str]) -> tuple[str, dict[str, Any]]:
    """
    Returns (type, extra_info).
    type ∈ integer|decimal|date|datetime|boolean|string|mixed
    """
    non_null = [v for v in values if not is_null(v)]
    extra: dict[str, Any] = {}

    if not non_null:
        return "string", extra  # all null → treat as string

    # Boolean
    if try_boolean(non_null):
        return "boolean", extra

    decimal_sep, thousands = detect_decimal_separators(non_null)
    extra_fmt: dict[str, Any] = {}
    if decimal_sep:
        extra_fmt["decimal_sep"] = decimal_sep
    if thousands:
        extra_fmt["thousands"] = thousands

    # Detect sign convention
    signs = set()
    for v in non_null:
        s = v.strip()
        if s.startswith("(") and s.endswith(")"):
            signs.add("parens")
        elif s.startswith("-"):
            signs.add("leading")
        elif s.startswith("+"):
            signs.add("leading_plus")
    if signs:
        extra_fmt["sign_position"] = min(signs) if len(signs) == 1 else "mixed"

    # Integer (before decimal)
    if try_integer(non_null, decimal_sep, thousands):
        # Reject pure leading-zero columns
        leading_zero = False
        for v in non_null:
            c = v.strip().lstrip("+-")
            c = c.removeprefix("(")
            if len(c) > 1 and c[0] == "0" and c.isdigit():
                leading_zero = True
                break
        if not leading_zero:
            if extra_fmt:
                extra["format"] = extra_fmt
            return "integer", extra

    # Decimal
    if try_decimal(non_null, decimal_sep, thousands):
        if extra_fmt:
            extra["format"] = extra_fmt
        return "decimal", extra

    # Date / datetime
    fmt = try_date_format(non_null)
    if fmt:
        extra["date_format"] = fmt
        if "T" in fmt or "%H" in fmt:
            return "datetime", extra
        return "date", extra

    # Mixed: try to record format distribution for honesty
    return "string", extra


def compute_range(values: list[str], col_type: str, fmt: dict | None) -> dict | None:
    if col_type not in ("integer", "decimal"):
        return None
    decimal_sep = (fmt or {}).get("decimal_sep")
    thousands = (fmt or {}).get("thousands")
    nums: list[Decimal] = []
    for v in values:
        if is_null(v):
            continue
        try:
            norm = normalize_number(v, decimal_sep, thousands)
            nums.append(Decimal(norm))
        except Exception:
            continue
    if not nums:
        return None
    return {"min": float(min(nums)), "max": float(max(nums))}


def max_string_length(values: list[str]) -> int:
    return max((len(v) for v in values if not is_null(v)), default=0)


def distinct_ratio(values: list[str]) -> float:
    non_null = [v for v in values if not is_null(v)]
    if not non_null:
        return 0.0
    return len(set(non_null)) / len(non_null)


# ---------------------------------------------------------------------------
# Contract model
# ---------------------------------------------------------------------------


@dataclass
class ColumnContract:
    column: str  # normalized / canonical name (lower stripped)
    position: int
    type: str
    nullable: bool
    null_rate: float
    format: dict | None = None
    range: dict | None = None
    distinct_sample: float = 0.0
    date_format: str | None = None
    header_seen: str = ""
    max_length: int = 0
    sample_values: list[str] = field(default_factory=list)  # small sample for debug


@dataclass
class Contract:
    version: str
    source_file: str
    encoding: str
    delimiter: str
    has_header: bool
    row_count: int
    file_hash: str
    columns: list[ColumnContract]
    created: str = ""

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "source_file": self.source_file,
            "encoding": self.encoding,
            "delimiter": self.delimiter,
            "has_header": self.has_header,
            "row_count": self.row_count,
            "file_hash": self.file_hash,
            "created": self.created,
            "columns": [asdict(c) for c in self.columns],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Contract":
        cols = [ColumnContract(**c) for c in d["columns"]]
        return cls(
            version=d.get("version", VERSION),
            source_file=d.get("source_file", ""),
            encoding=d.get("encoding", "utf-8"),
            delimiter=d.get("delimiter", ","),
            has_header=d.get("has_header", True),
            row_count=d.get("row_count", 0),
            file_hash=d.get("file_hash", ""),
            columns=cols,
            created=d.get("created", ""),
        )


# ---------------------------------------------------------------------------
# File reading (streaming)
# ---------------------------------------------------------------------------


def file_sha256(path: Path, limit: int | None = None) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        if limit:
            h.update(f.read(limit))
        else:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


def open_csv(
    path: Path, encoding: str | None = None, dialect: csv.Dialect | None = None
) -> tuple[TextIO, csv.Dialect, str, bool]:
    """Open and return (text_io, dialect, encoding, has_header)."""
    raw_head = path.read_bytes()[:HEADER_PROBE_BYTES]
    enc = encoding or detect_encoding(raw_head)
    # Re-open with proper encoding
    text_head = raw_head.decode(enc, errors="replace")
    dia = dialect or detect_dialect(text_head)
    header = has_header(text_head, dia)

    fh = path.open("r", encoding=enc, newline="")
    return fh, dia, enc, header


def iter_rows(
    path: Path, sample: int | None = None, encoding: str | None = None, dialect: csv.Dialect | None = None
) -> tuple[list[str], Iterator[list[str]], str, csv.Dialect, bool, int]:
    """
    Returns (headers, row_iterator, encoding, dialect, has_header, total_rows_approx).
    If sample is set, only that many data rows are yielded (still counts all if possible).
    """
    fh, dia, enc, header_present = open_csv(path, encoding, dialect)
    reader = csv.reader(fh, dialect=dia)

    try:
        first = next(reader)
    except StopIteration:
        fh.close()
        return [], iter([]), enc, dia, False, 0

    if header_present:
        headers = [h.strip() for h in first]
        data_iter = reader
    else:
        headers = [f"column_{i}" for i in range(len(first))]

        def _chain():
            yield first
            yield from reader

        data_iter = _chain()

    row_count = 0

    def limited() -> Iterator[list[str]]:
        nonlocal row_count
        for i, row in enumerate(data_iter):
            row_count += 1
            if sample is not None and i >= sample:
                # continue counting without yielding
                for _ in data_iter:
                    row_count += 1
                break
            yield row
        fh.close()

    return headers, limited(), enc, dia, header_present, 0  # count filled by consumer


def collect_column_values(
    path: Path, sample: int | None = DEFAULT_SAMPLE
) -> tuple[list[str], list[list[str]], str, str, bool, int, str]:
    """
    Read up to `sample` rows and return:
      headers, columns_as_lists, encoding, delimiter, has_header, total_row_count, file_hash
    """
    headers, row_iter, enc, dia, has_hdr, _ = iter_rows(path, sample=None)
    # We need both sample values and full row count → stream once
    ncols = len(headers)
    col_values: list[list[str]] = [[] for _ in range(ncols)]
    total = 0
    for row in row_iter:
        total += 1
        # pad / trim
        if len(row) < ncols:
            row = row + [""] * (ncols - len(row))
        elif len(row) > ncols:
            row = row[:ncols]
        if sample is None or total <= sample:
            for i, cell in enumerate(row):
                col_values[i].append(cell)
        # else just counting

    # If sample limited the stored values but we counted all:
    # re-open only if we need more? No — we already streamed fully above
    # because sample=None on iter_rows. Wait: we passed sample=None so we
    # read everything into memory for large files. Fix: two-pass or limit storage.

    # Better approach: single pass, store only up to sample, always count.
    return headers, col_values, enc, dia.delimiter, has_hdr, total, file_sha256(path)


def collect_column_values_streaming(
    path: Path, sample: int | None = DEFAULT_SAMPLE
) -> tuple[list[str], list[list[str]], str, str, bool, int, str]:
    """Single-pass: store at most `sample` values per column, count all rows."""
    raw_head = path.read_bytes()[:HEADER_PROBE_BYTES]
    enc = detect_encoding(raw_head)
    text_head = raw_head.decode(enc, errors="replace")
    dia = detect_dialect(text_head)
    header_present = has_header(text_head, dia)

    headers: list[str] = []
    col_values: list[list[str]] = []
    total = 0
    file_hash = file_sha256(path)

    with path.open("r", encoding=enc, newline="") as fh:
        reader = csv.reader(fh, dialect=dia)
        try:
            first = next(reader)
        except StopIteration:
            return [], [], enc, dia.delimiter, False, 0, file_hash

        if header_present:
            headers = [h.strip() for h in first]
        else:
            headers = [f"column_{i}" for i in range(len(first))]
            # treat first as data
            col_values = [[] for _ in headers]
            for i, cell in enumerate(first):
                if sample is None or len(col_values[i]) < sample:
                    col_values[i].append(cell)
            total = 1

        if not col_values:
            col_values = [[] for _ in headers]

        for row in reader:
            total += 1
            if len(row) < len(headers):
                row = row + [""] * (len(headers) - len(row))
            for i, cell in enumerate(row[: len(headers)]):
                if sample is None or len(col_values[i]) < (sample or 10**9):
                    col_values[i].append(cell)

    return headers, col_values, enc, dia.delimiter, header_present, total, file_hash


# ---------------------------------------------------------------------------
# Init
# ---------------------------------------------------------------------------


def build_contract(path: Path, sample: int = DEFAULT_SAMPLE) -> Contract:

    headers, col_vals, enc, delim, has_hdr, row_count, fhash = collect_column_values_streaming(path, sample=sample)

    columns: list[ColumnContract] = []
    for pos, (header, values) in enumerate(zip(headers, col_vals)):
        non_null = [v for v in values if not is_null(v)]
        null_rate = 1.0 - (len(non_null) / len(values)) if values else 1.0
        col_type, extra = infer_column_type(values)
        fmt = extra.get("format")
        date_fmt = extra.get("date_format")
        rng = compute_range(values, col_type, fmt)
        max_len = max_string_length(values)
        dist = distinct_ratio(values)

        # canonical name: lower, strip
        canon = header.strip().lower() if header.strip() else f"column_{pos}"

        columns.append(
            ColumnContract(
                column=canon,
                position=pos,
                type=col_type,
                nullable=null_rate > 0.0,
                null_rate=round(null_rate, 6),
                format=fmt,
                range=rng,
                distinct_sample=round(dist, 4),
                date_format=date_fmt,
                header_seen=header,
                max_length=max_len,
                sample_values=non_null[:5],
            )
        )

    return Contract(
        version=VERSION,
        source_file=str(path),
        encoding=enc,
        delimiter=delim,
        has_header=has_hdr,
        row_count=row_count,
        file_hash=fhash,
        columns=columns,
        created=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


# ---------------------------------------------------------------------------
# Check / drift classification
# ---------------------------------------------------------------------------


@dataclass
class Finding:
    severity: str  # breaking | warning | info
    message: str
    column: str | None = None

    def to_dict(self) -> dict:
        return {"severity": self.severity, "message": self.message, "column": self.column}


def check_file(path: Path, contract: Contract, sample: int = DEFAULT_SAMPLE) -> list[Finding]:
    findings: list[Finding] = []

    headers, col_vals, _enc, _delim, _has_hdr, row_count, _fhash = collect_column_values_streaming(path, sample=sample)

    # Row count
    if contract.row_count > 0:
        delta = (row_count - contract.row_count) / contract.row_count
        if abs(delta) > 0.20:
            findings.append(Finding("warning", f"row count {contract.row_count:,} → {row_count:,} ({delta:+.1%})"))
        elif abs(delta) > 0.05:
            findings.append(Finding("info", f"row count {contract.row_count:,} → {row_count:,} ({delta:+.1%})"))

    # Build lookup: position → contract col, and name → contract col
    by_pos = {c.position: c for c in contract.columns}
    by_name = {c.column: c for c in contract.columns}
    seen_names = {h.strip().lower() if h.strip() else f"column_{i}": i for i, h in enumerate(headers)}

    contract_names = {c.column for c in contract.columns}
    current_names = set(seen_names.keys())

    # Removed columns
    for c in contract.columns:
        if c.column not in current_names:
            # maybe renamed? check if position still exists with different name
            if c.position < len(headers):
                new_name = headers[c.position].strip().lower() or f"column_{c.position}"
                if new_name not in contract_names:
                    findings.append(
                        Finding(
                            "breaking", f'column "{c.header_seen}" renamed to "{headers[c.position]}"', column=c.column
                        )
                    )
                    continue
            findings.append(Finding("breaking", f'column "{c.header_seen}" removed', column=c.column))

    # New columns
    for name, pos in seen_names.items():
        if name not in contract_names:
            findings.append(Finding("info", f'new column "{headers[pos]}" (position {pos})', column=name))

    # Per-column checks for columns that still exist by name or position
    matched_positions: set[int] = set()

    for c in contract.columns:
        # Prefer match by name
        if c.column in seen_names:
            pos = seen_names[c.column]
            matched_positions.add(pos)
            values = col_vals[pos] if pos < len(col_vals) else []
            header_now = headers[pos]
        elif c.position < len(headers) and c.position not in matched_positions:
            # fallback positional (already reported rename above)
            pos = c.position
            values = col_vals[pos] if pos < len(col_vals) else []
            header_now = headers[pos]
        else:
            continue

        non_null = [v for v in values if not is_null(v)]
        null_rate = 1.0 - (len(non_null) / len(values)) if values else 1.0

        # Nullability / null rate
        if not c.nullable and null_rate > 0.0:
            findings.append(
                Finding(
                    "breaking",
                    f'column "{c.header_seen}" was non-nullable, now null_rate={null_rate:.2%}',
                    column=c.column,
                )
            )
        else:
            delta_pp = (null_rate - c.null_rate) * 100
            if delta_pp > 10:
                findings.append(
                    Finding(
                        "warning",
                        f'column "{c.header_seen}" null_rate {c.null_rate:.2%} → {null_rate:.2%}',
                        column=c.column,
                    )
                )

        # Type inference on current data
        new_type, extra = infer_column_type(values)
        new_fmt = extra.get("format")
        new_date_fmt = extra.get("date_format")

        if new_type != c.type and not (c.type in ("integer", "decimal") and new_type in ("integer", "decimal")):
            # integer↔decimal is softer
            if {c.type, new_type} <= {"integer", "decimal"}:
                findings.append(
                    Finding("warning", f'column "{c.header_seen}" type {c.type} → {new_type}', column=c.column)
                )
            else:
                findings.append(
                    Finding("breaking", f'column "{c.header_seen}" type {c.type} → {new_type}', column=c.column)
                )

        # Date format change
        if c.date_format and new_date_fmt and c.date_format != new_date_fmt:
            findings.append(
                Finding(
                    "breaking",
                    f'column "{c.header_seen}" format changed '
                    f"{_example_date(c.date_format)} ({_fmt_label(c.date_format)}) → "
                    f"{_example_date(new_date_fmt)} ({_fmt_label(new_date_fmt)})",
                    column=c.column,
                )
            )
        elif c.date_format and not new_date_fmt and new_type not in ("date", "datetime"):
            findings.append(
                Finding("breaking", f'column "{c.header_seen}" lost date format {c.date_format}', column=c.column)
            )

        # Decimal separator / sign convention
        old_fmt = c.format or {}
        new_fmt = new_fmt or {}
        if old_fmt.get("decimal_sep") and new_fmt.get("decimal_sep"):
            if old_fmt["decimal_sep"] != new_fmt["decimal_sep"]:
                findings.append(
                    Finding(
                        "breaking",
                        f'column "{c.header_seen}" decimal separator '
                        f"{old_fmt['decimal_sep']!r} → {new_fmt['decimal_sep']!r}",
                        column=c.column,
                    )
                )
        if old_fmt.get("sign_position") and new_fmt.get("sign_position"):
            if old_fmt["sign_position"] != new_fmt["sign_position"] and new_fmt["sign_position"] != "mixed":
                findings.append(
                    Finding(
                        "breaking",
                        f'column "{c.header_seen}" sign convention '
                        f"{old_fmt['sign_position']} → {new_fmt['sign_position']}",
                        column=c.column,
                    )
                )

        # Range violations
        if c.range and new_type in ("integer", "decimal"):
            rng = compute_range(values, new_type, new_fmt)
            if rng:
                lo, hi = c.range["min"], c.range["max"]
                # count violations on sample
                decimal_sep = (new_fmt or {}).get("decimal_sep")
                thousands = (new_fmt or {}).get("thousands")
                violations = 0
                for v in non_null:
                    try:
                        n = float(Decimal(normalize_number(v, decimal_sep, thousands)))
                        if n < lo or n > hi:
                            violations += 1
                    except Exception:
                        pass
                if non_null and violations / len(non_null) > 0.001:
                    findings.append(
                        Finding(
                            "warning",
                            f'column "{c.header_seen}" range [{lo}, {hi}] violated on '
                            f"{violations / len(non_null):.1%} of sampled rows",
                            column=c.column,
                        )
                    )

        # Max length
        new_max = max_string_length(values)
        if c.max_length and new_max > c.max_length * 1.5 and new_max > c.max_length + 20:
            findings.append(
                Finding("info", f'column "{c.header_seen}" max length {c.max_length} → {new_max}', column=c.column)
            )

    return findings


def _fmt_label(fmt: str) -> str:
    if fmt.startswith("%Y-%m-%d"):
        return "ISO"
    if fmt.startswith("%d"):
        return "DMY"
    if fmt.startswith("%m"):
        return "MDY"
    if "%b" in fmt:
        return "Mon"
    return fmt


def _example_date(fmt: str) -> str:
    try:
        return date(2026, 10, 3).strftime(fmt)
    except Exception:
        return fmt


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def cmd_init(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.is_file():
        print(f"error: file not found: {path}", file=sys.stderr)
        return 2

    contract_path = Path(args.contract)

    if args.update and contract_path.is_file():
        # Load existing, rebuild, optionally accept renames
        old = Contract.from_dict(json.loads(contract_path.read_text(encoding="utf-8")))
        new = build_contract(path, sample=args.sample)
        if args.accept:
            # Map accepted new names onto old column identities where possible
            accept_set = {a.strip().lower() for a in args.accept}
            # Simple: just write the new contract (user reviewed the diff)
            pass
        contract_path.write_text(json.dumps(new.to_dict(), indent=2) + "\n", encoding="utf-8")
        print(f"Updated contract {contract_path} from {path} ({new.row_count:,} rows, {len(new.columns)} columns)")
        return 0

    if contract_path.exists() and not args.force:
        print(
            f"error: {contract_path} already exists. Use --update to revise deliberately, or --force to overwrite.",
            file=sys.stderr,
        )
        return 2

    contract = build_contract(path, sample=args.sample)
    contract_path.parent.mkdir(parents=True, exist_ok=True)
    contract_path.write_text(json.dumps(contract.to_dict(), indent=2) + "\n", encoding="utf-8")
    print(
        f"Wrote {contract_path}  ({contract.row_count:,} rows, {len(contract.columns)} columns, "
        f"encoding={contract.encoding}, delimiter={contract.delimiter!r})"
    )
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    contract_path = Path(args.contract)
    if not contract_path.is_file():
        print(f"error: contract not found: {contract_path}", file=sys.stderr)
        return 2

    contract = Contract.from_dict(json.loads(contract_path.read_text(encoding="utf-8")))
    files = []
    seen_paths = set()
    for pattern in args.files:
        p = Path(pattern)
        if p.is_file():
            candidates = [p]
        elif p.is_dir():
            candidates = sorted(_scandir_glob(p, "*.csv", recursive=True))
        else:
            # glob
            candidates = sorted(_scandir_glob(Path(), pattern))
        for cand in candidates:
            key = cand.resolve()
            if key not in seen_paths:
                seen_paths.add(key)
                files.append(cand)

    if not files:
        print("error: no input files matched", file=sys.stderr)
        return 2

    fail_on = args.fail_on  # breaking | warning | never
    max_sev = 0
    all_results: list[dict] = []

    for fpath in files:
        findings = check_file(fpath, contract, sample=args.sample)
        for f in findings:
            max_sev = max(max_sev, SEVERITY_ORDER.get(f.severity, 0))

        if args.json:
            all_results.append({"file": str(fpath), "findings": [f.to_dict() for f in findings]})
        else:
            if len(files) > 1:
                print(f"=== {fpath} ===")
            if not findings:
                print("OK — no drift detected")
            else:
                width = max(len(f.severity) for f in findings)
                for f in sorted(findings, key=lambda x: -SEVERITY_ORDER.get(x.severity, 0)):
                    print(f"{f.severity.upper():<{width}}  {f.message}")
            if len(files) > 1:
                print()

    if args.json:
        print(json.dumps(all_results if len(all_results) > 1 else all_results[0], indent=2))

    if fail_on == "never":
        return 0
    if fail_on == "warning" and max_sev >= SEVERITY_ORDER["warning"]:
        return 1 if max_sev < SEVERITY_ORDER["breaking"] else 2
    if fail_on == "breaking" and max_sev >= SEVERITY_ORDER["breaking"]:
        return 2
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="csv-contract",
        description="Catch silent changes in recurring CSV exports by learning a contract from a known-good file.",
    )
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", help="Learn a contract from a known-good CSV")
    p_init.add_argument("file", help="Path to the reference CSV")
    p_init.add_argument("--contract", "-c", required=True, help="Output contract JSON path")
    p_init.add_argument(
        "-s",
        "--sample",
        type=int,
        default=DEFAULT_SAMPLE,
        help=f"Max rows to sample for stats (default {DEFAULT_SAMPLE})",
    )
    p_init.add_argument("-u", "--update", action="store_true", help="Deliberately update an existing contract")
    p_init.add_argument("-a", "--accept", nargs="*", default=[], help="Column names accepted as intentional changes")
    p_init.add_argument("-f", "--force", action="store_true", help="Overwrite existing contract without --update")
    p_init.set_defaults(func=cmd_init)

    # check
    p_check = sub.add_parser("check", help="Check CSV(s) against a contract")
    p_check.add_argument(
        "files",
        nargs="*",
        default=["."],
        help="CSV file(s), glob patterns or directories (default: current directory, recursive)",
    )
    p_check.add_argument("--contract", "-c", required=True, help="Contract JSON path")
    p_check.add_argument("-S", "--sample", type=int, default=DEFAULT_SAMPLE, help="Max rows to sample")
    p_check.add_argument("-j", "--json", action="store_true", help="Machine-readable JSON output")
    p_check.add_argument(
        "-F",
        "--fail-on",
        choices=("breaking", "warning", "never"),
        default="breaking",
        help="Exit non-zero on this severity or higher (default: breaking)",
    )
    p_check.set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
