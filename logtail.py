#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: logtail.py implements "logtail", a CLI that filters and
optionally follows structured log files (JSON objects or logfmt key=value lines) with a
predicate language (--where), time-window filtering (--since), field deduplication, output
rate limiting, rotation/truncation handling, and JSON Lines or colorized text output.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI in a Linux/Termux bin repo; first line is the Termux env-python
  shebang (hash-bang followed by /data/data/com.termux/files/usr/bin/env python); begins with
  "from __future__ import annotations".
- Stdlib only: argparse, ast, collections.OrderedDict, contextlib, dataclasses, datetime,
  json, os, pathlib.Path, re, shlex, sys, time, typing (Any, BinaryIO). No third-party
  dependencies.

FUNCTIONAL REQUIREMENTS
- CLI (build_parser, prog "logtail", description "Filter structured logs from files,
  optionally following rotation.", epilog "Example: logtail --follow api.log worker.log
  --where 'level=ERROR and duration_ms>500' --dedupe message --rate 20/s --since 10m
  --json"): -f/--follow (store_true, help "follow files by name, retry missing files, and
  handle rotation"); positional files (nargs="*", metavar FILE, help "log files to read
  (default: current directory, recursive)"); -w/--where (metavar EXPR, help "predicate,
  e.g. 'level=ERROR and duration_ms>500'"); -d/--dedupe (metavar FIELD, help "suppress
  repeated values of this field (falls back to the full line)"); -r/--rate (type=parse_rate,
  metavar N/UNIT, help "maximum output rate, e.g. 20/s, 100/m, or 1000/h"); -s/--since
  (type=parse_duration, metavar DURATION, help "emit records with timestamps within this
  lookback, e.g. 10m or 2h"); -j/--json (store_true, dest json_output, help "write JSON
  Lines containing source and parsed record").
- File selection (collect_log_files): no arguments means a recursive walk of "." ; the exact
  argument list ["-"] (or a "-" among arguments) is passed through as a literal path entry;
  directories are walked with os.walk (hidden dot-directories skipped, names sorted) keeping
  files whose lowercased name ends with one of LOG_EXTENSIONS = (".log", ".out", ".err");
  plain files pass through; missing paths print "warning: path not found: {item}" to stderr;
  duplicates collapse on os.path.realpath. An empty result triggers parser.error("no log
  files found").
- Record parsing (parse_record): a line stripped of whitespace that starts with "{" is
  json.loads-ed and returned when it yields a dict; otherwise the line is shlex.split (plain
  split on ValueError) and every token containing "=" contributes key=value (split on the
  first "="); a non-empty result is returned; anything else yields {"message": <original
  unstripped line>}.
- Predicate language (--where): tokens are the keywords and/or/not (word-bounded,
  case-insensitive), operators ==, !=, >=, <=, =, >, <, parentheses, single- or
  double-quoted strings with backslash escapes, optional-sign decimal numbers (int or float
  by the presence of "."), and identifiers matching [A-Za-z_][A-Za-z0-9_.-]*. Grammar (no
  operator precedence beyond or < and < not): or-expression of and-expressions of
  optionally-negated comparisons; a comparison is a value optionally followed by an operator
  and a second value (bare value -> truthiness test); a value is a parenthesized expression,
  a string literal (decoded with ast.literal_eval), a number, an identifier, or the
  case-insensitive literals true/false/null/none; any other token raises
  PredicateSyntaxError ("expected a value, got {token!r}", "unexpected token: {value!r}",
  "unexpected end of expression", "the --where expression is empty", "unexpected character
  at position {n}: {char!r}", "missing closing parenthesis", "invalid string literal:
  {token!r}"). Parse failures make main call parser.error("invalid --where expression:
  {exc}").
- Predicate evaluation: identifiers are field references resolved through dotted paths on
  the record (missing -> a sentinel); on the right-hand side of a comparison a missing
  identifier falls back to its own text as a string literal (so level=ERROR works);
  comparisons coerce a numeric-looking string when the other side is an int/float
  (non-bool); a missing field on either side fails the comparison; ordering comparisons that
  raise TypeError are false; "=" and "==" are equality; and/or/not short-circuit; truthiness
  fails for missing fields.
- Time filtering (--since): parse_duration accepts "10s", "5m", "2h", "1d" (case-insensitive
  number+unit with optional whitespace; anything else raises ArgumentTypeError "duration
  must look like 10s, 5m, 2h, or 1d"); units are s=1, m=60, h=3600, d=86400 seconds. The
  cutoff is now(UTC) minus the duration. A record's timestamp is the first present of the
  fields @timestamp, timestamp, time, datetime, ts (dotted lookup): numbers are epoch
  seconds, or milliseconds when the absolute value exceeds 100000000000 (converted to a UTC
  datetime); strings go through datetime.fromisoformat (naive values assumed UTC, then
  normalized to UTC); unparsable or absent timestamps (and any --since filter) drop the
  line. parse_rate accepts "20/s", "100/m", "1000/h" (ArgumentTypeError "rate must look
  like 20/s, 100/m, or 1000/h"; non-positive amounts raise "rate must be greater than
  zero") and returns events per second.
- Deduplication (--dedupe FIELD): a bounded OrderedDict (capacity 100000, LRU eviction) of
  json.dumps(field value, sort_keys=True, ensure_ascii=False, default=str) keys; a missing
  field falls back to the raw line; repeats are suppressed and refreshed.
- Rate limiting (--rate): a shared token bucket with capacity max(1, rate) tokens, refilled
  continuously at the given rate (time.monotonic based); each emitted line acquires one
  token, sleeping when empty, permitting an initial burst of one second of rate.
- Emission (emit_line): applies cutoff, predicate, dedupe and rate in that order. --json
  prints {"source": path, "record": record} via json.dumps(..., ensure_ascii=False,
  default=str) with flush. Text output prints the raw line, prefixed "{path}: " when more
  than one file is being read (show_source); color (only when not --json, stdout is a tty
  and NO_COLOR is unset) wraps the text in an ANSI escape based on the uppercased
  level/severity field: ERROR -> red (escape [31m), FATAL and CRITICAL -> bold red ([1;31m),
  WARN and WARNING -> yellow ([33m), INFO -> green ([32m), DEBUG -> cyan ([36m), TRACE ->
  bright black ([90m), each closed with the reset escape [0m (escapes are the ESC character
  chr(27) followed by the bracket sequences above).
- One-shot mode (default): each file is opened in binary unbuffered mode from the start and
  read in 64 KiB chunks; bytes are split on newline (a trailing carriage return is dropped),
  keeping an incomplete tail as a partial buffer; EOF is detected by comparing the file size
  from fstat with the tell() offset; a final unterminated partial line is still emitted;
  unreadable files print "logtail: cannot open {path}: {exc}" (and read errors
  "logtail: read failed for {path}: {exc}") to stderr and are marked finished. Exit code is
  1 when any input path did not exist, else 0; BrokenPipeError exits 0.
- Follow mode (-f): files are initially opened from the end only when no --since cutoff is
  active (a cutoff requires reading existing content); the poll loop (0.2 s sleep) reopens
  missing files by name (retry), reads new bytes, detects truncation (current size below the
  read offset -> seek to 0 and drop the partial line) and rotation (path (st_dev, st_ino)
  identity differs from the open descriptor and no lines were read -> emit the final partial
  line, close, reopen the new file from the start). Ctrl-C (KeyboardInterrupt) exits 0.
- __main__ guard: raise SystemExit(main()).

PUBLIC INTERFACE
- _TOKEN_RE: the verbose, case-insensitive tokenizer regex described above.
- class PredicateSyntaxError(ValueError); @dataclass(frozen=True) Token(kind: str, value:
  str); _MISSING sentinel object.
- def tokenize(expression: str) -> list[Token].
- class PredicateParser: __init__(self, expression: str) -> None; parse(self) -> Any
  (returns nested tuples ("or"|"and"|"not"|("compare", op, left, right)|("truthy", left)|
  ("expression", node)|("literal", value)|("field", name))); _peek(self, kind: str | None =
  None, value: str | None = None) -> bool; _take(self) -> Token; _parse_or; _parse_and;
  _parse_not; _parse_comparison; _parse_value (all -> Any).
- def lookup_field(record: dict[str, Any], name: str) -> Any; eval_value(node: Any, record:
  dict[str, Any], *, rhs: bool = False) -> Any; comparable_pair(left: Any, right: Any) ->
  tuple[Any, Any] | None; eval_predicate(node: Any, record: dict[str, Any]) -> bool.
- def parse_record(line: str) -> dict[str, Any]; parse_duration(value: str) -> timedelta;
  parse_rate(value: str) -> float; parse_timestamp(record: dict[str, Any]) -> datetime |
  None; _TIMESTAMP_FIELDS: tuple[str, ...].
- class Deduplicator: __init__(self, field: str, capacity: int = 100_000) -> None;
  is_duplicate(self, record: dict[str, Any], raw_line: str) -> bool.
- class TokenBucket: __init__(self, rate_per_second: float) -> None; acquire(self) -> None.
- def identity_from_stat(stat_result: os.stat_result) -> tuple[int, int]; @dataclass
  FileState(path: str, handle: BinaryIO | None = None, identity: tuple[int, int] | None =
  None, partial: bytes = b"", finished: bool = False); open_file(state: FileState, *,
  from_end: bool) -> bool; close_file(state: FileState) -> None; read_available(state:
  FileState, chunk_size: int = 64 * 1024) -> list[str]; emit_line(path: str, line: str, *,
  predicate: Any, cutoff: datetime | None, deduplicator: Deduplicator | None, bucket:
  TokenBucket | None, json_output: bool, color: bool, show_source: bool) -> None;
  process_file_once(state: FileState, *, predicate: Any, cutoff: datetime | None,
  deduplicator: Deduplicator | None, bucket: TokenBucket | None, json_output: bool, color:
  bool, show_source: bool) -> None; follow_files(states: list[FileState], *,
  initial_from_end: bool, predicate: Any, cutoff: datetime | None, deduplicator:
  Deduplicator | None, bucket: TokenBucket | None, json_output: bool, color: bool,
  show_source: bool, poll_interval: float = 0.2) -> None.
- build_parser() -> argparse.ArgumentParser; LOG_EXTENSIONS = (".log", ".out", ".err");
  collect_log_files(raw) -> list[str]; main(argv: list[str] | None = None) -> int.

ARCHITECTURE & ALGORITHMS
- The predicate is parsed once into a tuple-based AST and evaluated per record; no eval() of
  user input (string literals go through ast.literal_eval only).
- Following is poll-based (never inotify), path-identity based ((st_dev, st_ino)) so
  rename-rotation is detected without reading the replacement twice, with explicit
  truncation recovery.
- All file I/O is binary with manual newline splitting and a per-file partial buffer, so
  partial UTF-8 sequences survive chunk boundaries (decode uses errors="replace").
- Output is flushed per line, making the tool pipe-friendly.

EDGE CASES & ERROR HANDLING
- Missing/unreadable files never abort the run: warnings go to stderr, one-shot mode exits 1
  when a file was missing, follow mode keeps retrying by name.
- Non-JSON, non-logfmt lines become {"message": line} so predicates and JSON output still
  work.
- Malformed --where, --since and --rate values are argparse errors (exit 2 via
  parser.error); NO_COLOR disables color; color is off when piping or with --json.
- Timestamps that cannot be parsed drop the record only when a --since cutoff is active.
- A duplicate-evicting dedupe and a sleeping token bucket bound memory and output volume on
  busy logs.

NON-FUNCTIONAL
- Streaming: constant memory per file (64 KiB chunks, bounded dedupe set); no file is fully
  loaded.
- Deterministic parsing; output ordering follows file read order and poll iteration order.
- Line-buffered, flush-per-line stdout; progress/error messages on stderr only."""

from __future__ import annotations
import argparse
import ast
from collections import OrderedDict
import contextlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time
from typing import Any, BinaryIO


# ---------------------------------------------------------------------------
# Predicate parser: field=value and duration_ms>500 and (level=ERROR or ...)
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r"""
    \s*
    (?:
        (?P<keyword>and|or|not)\b
      | (?P<op>==|!=|>=|<=|=|>|<)
      | (?P<lpar>\()
      | (?P<rpar>\))
      | (?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')
      | (?P<number>-?(?:\d+(?:\.\d*)?|\.\d+))
      | (?P<ident>[A-Za-z_][A-Za-z0-9_.-]*)
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)


class PredicateSyntaxError(ValueError):
    """Raised when a --where expression cannot be parsed."""


@dataclass(frozen=True)
class Token:
    kind: str
    value: str


def tokenize(expression: str) -> list[Token]:
    tokens: list[Token] = []
    position = 0

    while position < len(expression):
        match = _TOKEN_RE.match(expression, position)
        if not match:
            if expression[position:].strip() == "":
                break
            msg = f"unexpected character at position {position}: {expression[position]!r}"
            raise PredicateSyntaxError(msg)

        kind = match.lastgroup
        assert kind is not None
        tokens.append(Token(kind, match.group(kind)))
        position = match.end()

    return tokens


class PredicateParser:
    def __init__(self, expression: str) -> None:
        self.tokens = tokenize(expression)
        self.position = 0

    def parse(self) -> Any:
        if not self.tokens:
            msg = "the --where expression is empty"
            raise PredicateSyntaxError(msg)

        result = self._parse_or()
        if self.position != len(self.tokens):
            token = self.tokens[self.position]
            msg = f"unexpected token: {token.value!r}"
            raise PredicateSyntaxError(msg)
        return result

    def _peek(self, kind: str | None = None, value: str | None = None) -> bool:
        if self.position >= len(self.tokens):
            return False
        token = self.tokens[self.position]
        return (kind is None or token.kind == kind) and (value is None or token.value.lower() == value.lower())

    def _take(self) -> Token:
        if self.position >= len(self.tokens):
            msg = "unexpected end of expression"
            raise PredicateSyntaxError(msg)
        token = self.tokens[self.position]
        self.position += 1
        return token

    def _parse_or(self) -> Any:
        node = self._parse_and()
        while self._peek("keyword", "or"):
            self._take()
            node = ("or", node, self._parse_and())
        return node

    def _parse_and(self) -> Any:
        node = self._parse_not()
        while self._peek("keyword", "and"):
            self._take()
            node = ("and", node, self._parse_not())
        return node

    def _parse_not(self) -> Any:
        if self._peek("keyword", "not"):
            self._take()
            return ("not", self._parse_not())
        return self._parse_comparison()

    def _parse_comparison(self) -> Any:
        left = self._parse_value()
        if self._peek("op"):
            operator = self._take().value
            right = self._parse_value()
            return ("compare", operator, left, right)
        return ("truthy", left)

    def _parse_value(self) -> Any:
        if self._peek("lpar"):
            self._take()
            node = self._parse_or()
            if not self._peek("rpar"):
                msg = "missing closing parenthesis"
                raise PredicateSyntaxError(msg)
            self._take()
            return ("expression", node)

        token = self._take()

        if token.kind == "string":
            try:
                return ("literal", ast.literal_eval(token.value))
            except (SyntaxError, ValueError) as exc:
                msg = f"invalid string literal: {token.value!r}"
                raise PredicateSyntaxError(msg) from exc

        if token.kind == "number":
            value: int | float
            value = float(token.value) if "." in token.value else int(token.value)
            return ("literal", value)

        if token.kind == "ident":
            lowered = token.value.lower()
            if lowered == "true":
                return ("literal", True)
            if lowered == "false":
                return ("literal", False)
            if lowered in ("null", "none"):
                return ("literal", None)
            return ("field", token.value)

        msg = f"expected a value, got {token.value!r}"
        raise PredicateSyntaxError(msg)


_MISSING = object()


def lookup_field(record: dict[str, Any], name: str) -> Any:
    """Look up a top-level or dotted field."""
    value: Any = record
    for part in name.split("."):
        if not isinstance(value, dict) or part not in value:
            return _MISSING
        value = value[part]
    return value


def eval_value(node: Any, record: dict[str, Any], *, rhs: bool = False) -> Any:
    kind = node[0]

    if kind == "literal":
        return node[1]
    if kind == "field":
        value = lookup_field(record, node[1])
        # Bare identifiers on the right-hand side are string literals when
        # they aren't fields, allowing expressions such as level=ERROR.
        if value is _MISSING and rhs:
            return node[1]
        return value
    if kind == "expression":
        return eval_predicate(node[1], record)

    msg = f"unexpected predicate node: {kind}"
    raise ValueError(msg)


def comparable_pair(left: Any, right: Any) -> tuple[Any, Any] | None:
    if left is _MISSING or right is _MISSING:
        return None

    # Permit numeric comparisons when a structured log stores numbers as
    # strings, e.g. duration_ms="501".
    if isinstance(left, (int, float)) and not isinstance(left, bool):
        if isinstance(right, str):
            with contextlib.suppress(ValueError):
                right = float(right) if "." in right else int(right)
    elif isinstance(right, (int, float)) and not isinstance(right, bool) and isinstance(left, str):
        with contextlib.suppress(ValueError):
            left = float(left) if "." in left else int(left)

    return left, right


def eval_predicate(node: Any, record: dict[str, Any]) -> bool:
    kind = node[0]

    if kind == "or":
        return eval_predicate(node[1], record) or eval_predicate(node[2], record)
    if kind == "and":
        return eval_predicate(node[1], record) and eval_predicate(node[2], record)
    if kind == "not":
        return not eval_predicate(node[1], record)
    if kind == "truthy":
        value = eval_value(node[1], record)
        return value is not _MISSING and bool(value)
    if kind == "compare":
        operator, left_node, right_node = node[1:]
        left = eval_value(left_node, record)
        right = eval_value(right_node, record, rhs=True)
        pair = comparable_pair(left, right)
        if pair is None:
            return False
        left, right = pair

        try:
            if operator in ("=", "=="):
                return left == right
            if operator == "!=":
                return left != right
            if operator == ">":
                return left > right
            if operator == ">=":
                return left >= right
            if operator == "<":
                return left < right
            if operator == "<=":
                return left <= right
        except TypeError:
            return False

    msg = f"unexpected predicate node: {kind}"
    raise ValueError(msg)


# ---------------------------------------------------------------------------
# Log parsing and filtering helpers
# ---------------------------------------------------------------------------


def parse_record(line: str) -> dict[str, Any]:
    """Parse a JSON object or a simple logfmt line."""
    stripped = line.strip()

    if stripped.startswith("{"):
        try:
            value = json.loads(stripped)
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            pass

    record: dict[str, Any] = {}
    try:
        parts = shlex.split(stripped)
    except ValueError:
        parts = stripped.split()

    for part in parts:
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        if key:
            record[key] = value

    if record:
        return record
    return {"message": line}


def parse_duration(value: str) -> timedelta:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd])\s*", value, re.IGNORECASE)
    if not match:
        msg = "duration must look like 10s, 5m, 2h, or 1d"
        raise argparse.ArgumentTypeError(msg)

    amount = float(match.group(1))
    unit = match.group(2).lower()
    seconds = amount * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    return timedelta(seconds=seconds)


def parse_rate(value: str) -> float:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*/\s*([smh])\s*", value, re.IGNORECASE)
    if not match:
        msg = "rate must look like 20/s, 100/m, or 1000/h"
        raise argparse.ArgumentTypeError(msg)

    amount = float(match.group(1))
    if amount <= 0:
        msg = "rate must be greater than zero"
        raise argparse.ArgumentTypeError(msg)

    unit = match.group(2).lower()
    period = {"s": 1, "m": 60, "h": 3600}[unit]
    return amount / period


_TIMESTAMP_FIELDS: tuple[str, ...] = ("@timestamp", "timestamp", "time", "datetime", "ts")


def parse_timestamp(record: dict[str, Any]) -> datetime | None:
    value: Any = None
    for field in _TIMESTAMP_FIELDS:
        value = lookup_field(record, field)
        if value is not _MISSING:
            break

    if value is None or value is _MISSING:
        return None

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Treat large numeric values as milliseconds since the epoch.
        seconds = float(value)
        if abs(seconds) > 100_000_000_000:
            seconds /= 1000
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None

    if not isinstance(value, str):
        return None

    try:
        parsed = datetime.fromisoformat(value.strip())
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


class Deduplicator:
    """Bounded set of recently observed values."""

    def __init__(self, field: str, capacity: int = 100_000) -> None:
        self.field = field
        self.capacity = capacity
        self.seen: OrderedDict[str, None] = OrderedDict()

    def is_duplicate(self, record: dict[str, Any], raw_line: str) -> bool:
        value = lookup_field(record, self.field)
        if value is _MISSING:
            value = raw_line
        key = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)

        if key in self.seen:
            self.seen.move_to_end(key)
            return True

        self.seen[key] = None
        if len(self.seen) > self.capacity:
            self.seen.popitem(last=False)
        return False


class TokenBucket:
    """Shared token bucket; permits a burst equal to one second of rate."""

    def __init__(self, rate_per_second: float) -> None:
        self.rate = rate_per_second
        self.capacity = max(1.0, rate_per_second)
        self.tokens = self.capacity
        self.updated = time.monotonic()

    def acquire(self) -> None:
        while True:
            now = time.monotonic()
            elapsed = now - self.updated
            self.updated = now
            self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)

            if self.tokens >= 1:
                self.tokens -= 1
                return

            time.sleep((1 - self.tokens) / self.rate)


# ---------------------------------------------------------------------------
# File following
# ---------------------------------------------------------------------------


def identity_from_stat(stat_result: os.stat_result) -> tuple[int, int]:
    return stat_result.st_dev, stat_result.st_ino


@dataclass
class FileState:
    path: str
    handle: BinaryIO | None = None
    identity: tuple[int, int] | None = None
    partial: bytes = b""
    finished: bool = False


def open_file(state: FileState, *, from_end: bool) -> bool:
    try:
        handle = open(state.path, "rb", buffering=0)
        stat_result = os.fstat(handle.fileno())
    except OSError as exc:
        print(f"logtail: cannot open {state.path}: {exc}", file=sys.stderr)
        return False

    state.handle = handle
    state.identity = identity_from_stat(stat_result)
    state.partial = b""

    if from_end:
        handle.seek(0, os.SEEK_END)

    return True


def close_file(state: FileState) -> None:
    if state.handle is not None:
        with contextlib.suppress(OSError):
            state.handle.close()
    state.handle = None
    state.identity = None


def read_available(state: FileState, chunk_size: int = 64 * 1024) -> list[str]:
    """Read available bytes, returning complete decoded lines."""
    if state.handle is None:
        return []

    try:
        data = state.handle.read(chunk_size)
    except OSError as exc:
        print(f"logtail: read failed for {state.path}: {exc}", file=sys.stderr)
        return []

    if not data:
        return []

    combined = state.partial + data
    chunks = combined.split(b"\n")
    state.partial = chunks.pop()

    lines: list[str] = []
    for chunk in chunks:
        if chunk.endswith(b"\r"):
            chunk = chunk[:-1]
        lines.append(chunk.decode("utf-8", errors="replace"))
    return lines


def emit_line(
    path: str,
    line: str,
    *,
    predicate: Any,
    cutoff: datetime | None,
    deduplicator: Deduplicator | None,
    bucket: TokenBucket | None,
    json_output: bool,
    color: bool,
    show_source: bool,
) -> None:
    record = parse_record(line)

    if cutoff is not None:
        timestamp = parse_timestamp(record)
        if timestamp is None or timestamp < cutoff:
            return

    if predicate is not None and not eval_predicate(predicate, record):
        return

    if deduplicator is not None and deduplicator.is_duplicate(record, line):
        return

    if bucket is not None:
        bucket.acquire()

    if json_output:
        output = {"source": path, "record": record}
        print(json.dumps(output, ensure_ascii=False, default=str), flush=True)
        return

    prefix = f"{path}: " if show_source else ""
    text = prefix + line

    if color:
        level = lookup_field(record, "level")
        if level is _MISSING:
            level = lookup_field(record, "severity")
        level_text = str(level).upper() if level is not _MISSING else ""

        color_code = {
            "ERROR": "\033[31m",
            "FATAL": "\033[1;31m",
            "CRITICAL": "\033[1;31m",
            "WARN": "\033[33m",
            "WARNING": "\033[33m",
            "INFO": "\033[32m",
            "DEBUG": "\033[36m",
            "TRACE": "\033[90m",
        }.get(level_text)

        if color_code:
            text = f"{color_code}{text}\033[0m"

    print(text, flush=True)


def process_file_once(
    state: FileState,
    *,
    predicate: Any,
    cutoff: datetime | None,
    deduplicator: Deduplicator | None,
    bucket: TokenBucket | None,
    json_output: bool,
    color: bool,
    show_source: bool,
) -> None:
    """Read a file from its beginning to EOF, then close it."""
    if not open_file(state, from_end=False):
        state.finished = True
        return

    assert state.handle is not None
    while True:
        lines = read_available(state)
        for line in lines:
            emit_line(
                state.path,
                line,
                predicate=predicate,
                cutoff=cutoff,
                deduplicator=deduplicator,
                bucket=bucket,
                json_output=json_output,
                color=color,
                show_source=show_source,
            )
        if state.handle.readable() and state.handle.peek if False else False:
            # Kept intentionally empty: unbuffered reads below determine EOF.
            pass
        try:
            if os.fstat(state.handle.fileno()).st_size <= state.handle.tell():
                break
        except OSError:
            break

    if state.partial:
        line = state.partial.decode("utf-8", errors="replace")
        emit_line(
            state.path,
            line,
            predicate=predicate,
            cutoff=cutoff,
            deduplicator=deduplicator,
            bucket=bucket,
            json_output=json_output,
            color=color,
            show_source=show_source,
        )

    close_file(state)
    state.finished = True


def follow_files(
    states: list[FileState],
    *,
    initial_from_end: bool,
    predicate: Any,
    cutoff: datetime | None,
    deduplicator: Deduplicator | None,
    bucket: TokenBucket | None,
    json_output: bool,
    color: bool,
    show_source: bool,
    poll_interval: float = 0.2,
) -> None:
    """Follow paths by name, reopening after rotation and truncation."""
    for state in states:
        # --since requires reading existing contents to find recent records.
        open_file(state, from_end=initial_from_end and cutoff is None)

    while True:
        for state in states:
            if state.handle is None:
                open_file(state, from_end=False)
                continue

            lines = read_available(state)
            for line in lines:
                emit_line(
                    state.path,
                    line,
                    predicate=predicate,
                    cutoff=cutoff,
                    deduplicator=deduplicator,
                    bucket=bucket,
                    json_output=json_output,
                    color=color,
                    show_source=show_source,
                )

            try:
                current_offset = state.handle.tell()
                current_stat = os.fstat(state.handle.fileno())
                path_stat = os.stat(state.path)
            except FileNotFoundError:
                continue
            except OSError:
                continue

            # Truncation of the currently-open file: discard a partial line
            # from before truncation and start reading the new file contents.
            if current_stat.st_size < current_offset:
                try:
                    state.handle.seek(0)
                    state.partial = b""
                except OSError:
                    close_file(state)
                continue

            path_identity = identity_from_stat(path_stat)
            if path_identity != state.identity and not lines:
                # The old descriptor has reached EOF; reopen the path now
                # pointing at the rotated replacement.
                if state.partial:
                    final_line = state.partial.decode("utf-8", errors="replace")
                    emit_line(
                        state.path,
                        final_line,
                        predicate=predicate,
                        cutoff=cutoff,
                        deduplicator=deduplicator,
                        bucket=bucket,
                        json_output=json_output,
                        color=color,
                        show_source=show_source,
                    )
                close_file(state)
                open_file(state, from_end=False)

        time.sleep(poll_interval)


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="logtail",
        description="Filter structured logs from files, optionally following rotation.",
        epilog=(
            "Example: logtail --follow api.log worker.log "
            "--where 'level=ERROR and duration_ms>500' "
            "--dedupe message --rate 20/s --since 10m --json"
        ),
    )
    parser.add_argument(
        "-f", "--follow", action="store_true", help="follow files by name, retry missing files, and handle rotation"
    )
    parser.add_argument(
        "files", nargs="*", metavar="FILE", help="log files to read (default: current directory, recursive)"
    )
    parser.add_argument("-w", "--where", metavar="EXPR", help="predicate, e.g. 'level=ERROR and duration_ms>500'")
    parser.add_argument(
        "-d", "--dedupe", metavar="FIELD", help="suppress repeated values of this field (falls back to the full line)"
    )
    parser.add_argument(
        "-r", "--rate", type=parse_rate, metavar="N/UNIT", help="maximum output rate, e.g. 20/s, 100/m, or 1000/h"
    )
    parser.add_argument(
        "-s",
        "--since",
        type=parse_duration,
        metavar="DURATION",
        help="emit records with timestamps within this lookback, e.g. 10m or 2h",
    )
    parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        dest="json_output",
        help="write JSON Lines containing source and parsed record",
    )
    return parser


LOG_EXTENSIONS = (".log", ".out", ".err")


def collect_log_files(raw):
    """Expand path arguments; empty means a recursive walk of the current directory."""
    if raw and raw == ["-"]:
        return ["-"]
    sources = []
    seen = set()
    for item in raw or ["."]:
        if item == "-":
            sources.append("-")
            continue
        if os.path.isdir(item):
            candidates = []
            for root, dirs, names in os.walk(item):
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                for name in sorted(names):
                    if name.lower().endswith(LOG_EXTENSIONS):
                        candidates.append(os.path.join(root, name))
        elif os.path.isfile(item):
            candidates = [item]
        else:
            print(f"warning: path not found: {item}", file=sys.stderr)
            continue
        for candidate in candidates:
            key = os.path.realpath(candidate)
            if key not in seen:
                seen.add(key)
                sources.append(candidate)
    return sources


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.files = collect_log_files(args.files)
    if not args.files:
        parser.error("no log files found")

    try:
        predicate = PredicateParser(args.where).parse() if args.where else None
    except PredicateSyntaxError as exc:
        parser.error(f"invalid --where expression: {exc}")

    cutoff = datetime.now(timezone.utc) - args.since if args.since is not None else None
    deduplicator = Deduplicator(args.dedupe) if args.dedupe else None
    bucket = TokenBucket(args.rate) if args.rate is not None else None
    color = not args.json_output and sys.stdout.isatty() and "NO_COLOR" not in os.environ
    show_source = len(args.files) > 1

    states = [FileState(str(Path(path))) for path in args.files]

    if args.follow:
        try:
            follow_files(
                states,
                initial_from_end=True,
                predicate=predicate,
                cutoff=cutoff,
                deduplicator=deduplicator,
                bucket=bucket,
                json_output=args.json_output,
                color=color,
                show_source=show_source,
            )
        except KeyboardInterrupt:
            return 0
    else:
        missing = False
        for state in states:
            try:
                process_file_once(
                    state,
                    predicate=predicate,
                    cutoff=cutoff,
                    deduplicator=deduplicator,
                    bucket=bucket,
                    json_output=args.json_output,
                    color=color,
                    show_source=show_source,
                )
                if state.handle is None and not os.path.exists(state.path):
                    missing = True
            except BrokenPipeError:
                return 0
        return 1 if missing else 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
