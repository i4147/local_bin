#!/data/data/com.termux/files/usr/bin/env python

"""
Extract a time window from timestamped log files without modifying
them.

"""

from __future__ import annotations
import argparse
from collections import Counter, deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import itertools
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable, Iterable
import warnings
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


READ_BUFFER: int = 4 * 1024 * 1024
SAMPLE_LINES: int = 200
UTC = timezone.utc

# Timestamp patterns are anchored at the start of a line so that timestamps
# embedded in messages or stack frames aren't mistaken for record starts.


@dataclass(frozen=True)
class Pattern:
    name: str
    regex: re.Pattern[bytes] | None
    parse: Callable[[bytes, timezone | ZoneInfo, int], datetime | None]
    specificity: int


def _as_datetime(value: str, tz: timezone | ZoneInfo) -> datetime | None:
    value = value.strip()
    if value.endswith(("Z", "z")):
        value = value[:-1] + "+00:00"
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        return None
    return result.replace(tzinfo=tz) if result.tzinfo is None else result


def _parse_iso(match: re.Match[bytes], tz: timezone | ZoneInfo, _: int) -> datetime | None:
    return _as_datetime(match.group(1).decode("ascii", "replace"), tz)


def _parse_clf(match: re.Match[bytes], tz: timezone | ZoneInfo, _: int) -> datetime | None:
    text = match.group(1).decode("ascii", "replace")
    try:
        return datetime.strptime(text, "%d/%b/%Y:%H:%M:%S %z")
    except ValueError:
        return None


def _parse_syslog(match: re.Match[bytes], tz: timezone | ZoneInfo, year: int) -> datetime | None:
    text = match.group(1).decode("ascii", "replace")
    try:
        parsed = datetime.strptime(f"{year} {text}", "%Y %b %d %H:%M:%S")
        return parsed.replace(tzinfo=tz)
    except ValueError:
        return None


def _parse_epoch(match: re.Match[bytes], tz: timezone | ZoneInfo, _: int) -> datetime | None:
    try:
        value = float(match.group(1))
        magnitude = abs(value)
        divisor = 1 if magnitude < 1e11 else 1e3 if magnitude < 1e14 else 1e6 if magnitude < 1e17 else 1e9
        return datetime.fromtimestamp(value / divisor, UTC)
    except (ValueError, OverflowError, OSError):
        return None


def _find_json_timestamp(obj: object) -> object | None:
    keys = {"ts", "time", "timestamp", "@timestamp", "t", "datetime"}
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key.lower() in keys:
                return value
        for value in obj.values():
            found = _find_json_timestamp(value)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = _find_json_timestamp(value)
            if found is not None:
                return found
    return None


def _parse_json(line: bytes, tz: timezone | ZoneInfo, _: int) -> datetime | None:

    try:
        obj = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return None
    value = _find_json_timestamp(obj)
    if isinstance(value, (int, float)):
        try:
            magnitude = abs(value)
            divisor = 1 if magnitude < 1e11 else 1e3 if magnitude < 1e14 else 1e6 if magnitude < 1e17 else 1e9
            return datetime.fromtimestamp(value / divisor, UTC)
        except (ValueError, OverflowError, OSError):
            return None
    if isinstance(value, str):
        result = _as_datetime(value, tz)
        if result is not None:
            return result
        # Some JSON formats store a numeric epoch as a string.
        try:
            fake_match = re.match(rb"^([+-]?\d+(?:\.\d+)?)", value.encode())
            return _parse_epoch(fake_match, tz, 0) if fake_match else None
        except (ValueError, AttributeError):
            return None
    return None


def _parse_python(match: re.Match[bytes], tz: timezone | ZoneInfo, _: int) -> datetime | None:
    text = match.group(1).decode("ascii", "replace").replace(",", ".")
    return _as_datetime(text, tz)


def _parser(regex: bytes, fn: Callable, name: str, specificity: int) -> Pattern:
    return Pattern(
        name, re.compile(regex), lambda line, tz, year: fn(PATTERN.regex.match(line), tz, year), specificity
    )  # replaced below


# Define parser objects explicitly to keep each parser bound to its own regex.
def _make_pattern(name: str, regex: bytes, parser: Callable, specificity: int) -> Pattern:
    compiled = re.compile(regex)
    return Pattern(name, compiled, lambda line, tz, year: parser(compiled.match(line), tz, year), specificity)


PATTERNS: list[Pattern] = [
    _make_pattern("RFC 5424", rb"^<\d{1,3}>\d+\s+([0-9T:.,+\-Z]+)", _parse_iso, 110),
    _make_pattern("Common Log Format", rb"^\d{1,2}/[A-Za-z]{3}/\d{4}:\d\d:\d\d:\d\d\s+[+-]\d{4}", _parse_clf, 100),
    _make_pattern(
        "Go/Rust timestamp", rb"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{7,}(?:Z|[+-]\d\d:\d\d))", _parse_iso, 95
    ),
    _make_pattern(
        "ISO-8601 with offset", rb"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|z|[+-]\d\d:\d\d))", _parse_iso, 90
    ),
    _make_pattern("ISO-8601 naive", rb"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:[.,]\d+)?)", _parse_iso, 80),
    _make_pattern("Windows/IIS timestamp", rb"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+\s+[+-]\d\d:\d\d)", _parse_iso, 85),
    _make_pattern(
        "Python logging", rb"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[.,]\d+)\s+-\s+[^ ]+\s+-\s+\w+\s+-", _parse_python, 84
    ),
    _make_pattern("RFC 3164 / syslog", rb"^([A-Z][a-z]{2}\s+\d{1,2}\s+\d\d:\d\d:\d\d)(?:\s|$)", _parse_syslog, 70),
    _make_pattern("Bare epoch", rb"^([+-]?\d{10,19}(?:\.\d+)?)\s*(?:$|\s)", _parse_epoch, 60),
    Pattern("JSON timestamp", None, _parse_json, 75),
]


def parse_with(pattern: Pattern, line: bytes, tz: timezone | ZoneInfo, year: int) -> datetime | None:
    if pattern.regex is not None and not pattern.regex.match(line):
        return None
    try:
        return pattern.parse(line, tz, year)
    except (ValueError, OverflowError, OSError, UnicodeDecodeError):
        return None


def detect_format(
    path: Path, tz: timezone | ZoneInfo, year: int
) -> tuple[Pattern, list[bytes], list[tuple[Pattern, int]]]:
    sample: list[bytes] = []
    with path.open("rb", buffering=READ_BUFFER) as stream:
        for _ in range(SAMPLE_LINES):
            line = stream.readline()
            if not line:
                break
            if line.strip():
                sample.append(line.rstrip(b"\r\n"))

    if not sample:
        msg = f"{path}: file is empty or has no non-empty sample lines"
        raise ValueError(msg)

    scores: list[tuple[Pattern, int]] = []
    for pattern in PATTERNS:
        count = sum(parse_with(pattern, line, tz, year) is not None for line in sample)
        scores.append((pattern, count))

    best, count = max(scores, key=lambda item: (item[1], item[0].specificity))
    if count == 0:
        msg = f"{path}: no supported timestamp format found in the first {len(sample)} non-empty lines"
        raise ValueError(msg)
    return best, sample, sorted(scores, key=lambda item: (item[1], item[0].specificity), reverse=True)


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def parse_boundary(
    text: str,
    *,
    pattern: Pattern,
    tz: timezone | ZoneInfo,
    year: int,
    reference: datetime | None = None,
    default_date: date | None = None,
) -> datetime:
    """Parse an ISO timestamp, a time of day, or a signed relative duration."""

    relative = re.fullmatch(r"([+-])(\d+(?:\.\d+)?)([smhd])", text.strip(), re.IGNORECASE)
    if relative:
        amount = float(relative.group(2))
        unit = relative.group(3).lower()
        seconds = amount * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
        base = reference or datetime.now(tz)
        return _to_utc(base + timedelta(seconds=seconds if relative.group(1) == "+" else -seconds))

    result = _as_datetime(text, tz)
    if result is None:
        for fmt in ("%H:%M:%S.%f", "%H:%M:%S", "%H:%M"):
            try:
                clock = datetime.strptime(text, fmt).time()
                result = datetime.combine(default_date or date.today(), clock, tzinfo=tz)
                break
            except ValueError:
                continue
    if result is None:
        # Try the detected parser for formats such as syslog or CLF.
        result = parse_with(pattern, text.encode(), tz, year)
    if result is None:
        msg = f"cannot parse time boundary: {text!r}"
        raise ValueError(msg)
    return _to_utc(result)


@dataclass
class Record:
    path: str
    line_number: int
    timestamp: datetime
    raw: bytes
    sequence: int


def _format_timestamp(value: datetime) -> str:
    return _to_utc(value).isoformat().replace("+00:00", "Z")


def _sorted_seek_offset(path: Path, pattern: Pattern, lower: datetime, tz: timezone | ZoneInfo, year: int) -> int:
    """Binary-search a sampled-sorted file for the first record at/after lower."""
    size = path.stat().st_size
    lo, hi = 0, size
    result = size

    with path.open("rb", buffering=READ_BUFFER) as stream:
        while lo < hi:
            mid = (lo + hi) // 2
            stream.seek(mid)
            if mid:
                stream.readline()  # Discard the partial line at the probe position.
            start = stream.tell()
            line = stream.readline()
            if not line:
                hi = mid
                continue

            timestamp = parse_with(pattern, line.rstrip(b"\r\n"), tz, year)
            # If the probe landed on a continuation, look ahead a little for a record start.
            while timestamp is None and line and stream.tell() < min(size, start + READ_BUFFER):
                start = stream.tell()
                line = stream.readline()
                timestamp = parse_with(pattern, line.rstrip(b"\r\n"), tz, year)

            if timestamp is None or _to_utc(timestamp) >= lower:
                result = min(result, start)
                hi = mid
            else:
                lo = max(stream.tell(), mid + 1)

        # Refine from the converged location to the first qualifying record.
        stream.seek(max(0, min(lo, result)))
        if stream.tell():
            stream.readline()
        while True:
            start = stream.tell()
            line = stream.readline()
            if not line:
                return size
            timestamp = parse_with(pattern, line.rstrip(b"\r\n"), tz, year)
            if timestamp is not None and _to_utc(timestamp) >= lower:
                return start


def _iter_records(
    stream: Iterable[Any], path: str, pattern: Pattern, tz: timezone | ZoneInfo, year: int, start_line: int = 1
):
    current: Record | None = None
    line_number = start_line
    sequence = 0
    previous_ts: datetime | None = None
    current_year = year

    for line in stream:
        content = line.rstrip(b"\r\n")
        timestamp = parse_with(pattern, content, tz, current_year)

        # RFC 3164 has no year. Adjust across a Dec/Jan rollover.
        if pattern.name == "RFC 3164 / syslog" and timestamp is not None and previous_ts is not None:
            delta = (timestamp - previous_ts).days
            if delta < -180:
                current_year += 1
                timestamp = parse_with(pattern, content, tz, current_year)
            elif delta > 180:
                current_year -= 1
                timestamp = parse_with(pattern, content, tz, current_year)

        if timestamp is not None:
            if current is not None:
                yield current
            sequence += 1
            current = Record(path, line_number, timestamp, line, sequence)
            previous_ts = timestamp
        elif current is not None:
            current.raw += line

        line_number += 1

    if current is not None:
        yield current


def _scan_file(
    path: Path,
    pattern: Pattern,
    tz: timezone | ZoneInfo,
    year: int,
    lower: datetime | None,
    upper: datetime | None,
    context: int,
    grep: re.Pattern[bytes] | None,
    *,
    sorted_sample: bool,
) -> tuple[list[Record], Counter, datetime | None, datetime | None, int]:
    # The binary-search shortcut is only safe when we don't need preceding
    # context. With context requested, scan from the beginning to preserve it.
    start_offset = 0
    if lower is not None and context == 0 and sorted_sample:
        start_offset = _sorted_seek_offset(path, pattern, lower, tz, year)

    prior: deque[Record] = deque(maxlen=context)
    selected: list[Record] = []
    histogram: Counter = Counter()
    earliest: datetime | None = None
    latest: datetime | None = None
    stragglers = 0

    with path.open("rb", buffering=READ_BUFFER) as stream:
        if start_offset:
            stream.seek(start_offset)
            line_number = 1
            # Estimate the physical line number for reporting after seeking.
            # This is intentionally only done on the fast path.
            with path.open("rb", buffering=READ_BUFFER) as counter_stream:
                remaining = start_offset
                while remaining:
                    chunk = counter_stream.read(min(READ_BUFFER, remaining))
                    if not chunk:
                        break
                    line_number += chunk.count(b"\n")
                    remaining -= len(chunk)
        else:
            line_number = 1

        pending_after = 0
        for record in _iter_records(stream, str(path), pattern, tz, year, line_number):
            ts = _to_utc(record.timestamp)
            earliest = ts if earliest is None or ts < earliest else earliest
            latest = ts if latest is None or ts > latest else latest

            in_window = (lower is None or ts >= lower) and (upper is None or ts <= upper)
            matches_grep = grep is None or grep.search(record.raw) is not None
            matched = in_window and matches_grep

            if matched:
                histogram[ts.replace(second=0, microsecond=0)] += 1
                for item in prior:
                    selected.append(item)
                selected.append(record)
                pending_after = max(pending_after, context)
            elif pending_after:
                selected.append(record)
                pending_after -= 1

            prior.append(record)

            # A sorted file can stop once it has passed the inclusive upper bound.
            if sorted_sample and upper is not None and ts > upper:
                break

    return selected, histogram, earliest, latest, stragglers


def _make_tz(value: str | None) -> timezone | ZoneInfo:

    if not value:
        return UTC
    try:
        return ZoneInfo(value)
    except ZoneInfoNotFoundError as exc:
        msg = f"unknown timezone: {value}"
        raise argparse.ArgumentTypeError(msg) from exc


def _print_stats(histogram: Counter) -> None:
    if not histogram:
        print("No matching records.", file=sys.stderr)
        return
    maximum = max(histogram.values())
    scale = max(1, (maximum + 59) // 60)
    print("Records per minute:", file=sys.stderr)
    for minute in sorted(histogram):
        count = histogram[minute]
        bar = "#" * max(1, count // scale)
        print(f"{minute:%Y-%m-%d %H:%M}  {bar} {count}", file=sys.stderr)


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

    import concurrent.futures

    parser = argparse.ArgumentParser(prog="logslice", description="Cut a time window out of timestamped log files.")
    parser.add_argument("files", nargs="*", help="log files to read (default: current directory, recursive)")
    parser.add_argument("-s", "--since", help="inclusive start time (ISO, time-of-day, or relative duration)")
    parser.add_argument("-u", "--until", help="inclusive end time (ISO, time-of-day, or relative duration)")
    parser.add_argument("-d", "--date", help="date to use with time-of-day boundaries (YYYY-MM-DD)")
    parser.add_argument(
        "-a", "--assume-year", type=int, default=datetime.now().year, help="year for RFC 3164 syslog timestamps"
    )
    parser.add_argument("-t", "--tz", help="timezone for timestamps without an offset (default: UTC)")
    parser.add_argument("-c", "--context", type=int, default=0, help="include N neighboring records around matches")
    parser.add_argument("-f", "--format", choices=("text", "json"), default="text", help="output format")
    parser.add_argument("-g", "--grep", help="additional regular expression filter")
    parser.add_argument("-S", "--stats", action="store_true", help="print a per-minute histogram to stderr")
    parser.add_argument("-e", "--explain-formats", action="store_true", help="show detection results and exit")
    parser.add_argument(
        "-n", "--no-sort", action="store_true", help="keep file/record scan order instead of sorting by timestamp"
    )
    args = parser.parse_args(argv)
    args.files = collect_log_files(args.files)
    if not args.files:
        parser.error("no log files found")

    if args.context < 0:
        parser.error("--context must be zero or greater")

    try:
        tz = _make_tz(args.tz)
        assumed_date = date.fromisoformat(args.date) if args.date else date.today()
        grep = re.compile(args.grep.encode()) if args.grep else None
        paths = [Path(name) for name in args.files]
        for path in paths:
            if not path.is_file():
                msg = f"not a readable file: {path}"
                raise ValueError(msg)

        # With no --tz, naive values are interpreted as UTC rather than local time.
        # Warn because that choice can affect the requested window.
        if args.tz is None:
            warnings.warn(
                "naive timestamps are interpreted as UTC; use --tz to choose another timezone", RuntimeWarning
            )

        detections = []
        for path in paths:
            pattern, sample, scores = detect_format(path, tz, args.assume_year)
            matches = scores[0][1]
            sorted_sample = True
            sample_timestamps = [parse_with(pattern, line, tz, args.assume_year) for line in sample]
            valid = [ts for ts in sample_timestamps if ts is not None]
            for first, second in itertools.pairwise(valid):
                if _to_utc(second) < _to_utc(first):
                    sorted_sample = False
                    break
            detections.append((path, pattern, sample, scores, sorted_sample, matches))

        if args.explain_formats:
            for path, pattern, sample, scores, sorted_sample, matches in detections:
                print(
                    f"{path}: detected: {pattern.name} "
                    f"({matches}/{len(sample)} sample lines); "
                    f"sample sorted: {'yes' if sorted_sample else 'no'}",
                    file=sys.stderr,
                )
                for candidate, count in scores:
                    if count:
                        print(f"  {candidate.name}: {count}/{len(sample)}", file=sys.stderr)
            return 0

        lower = None
        upper = None
        if args.since:
            lower = parse_boundary(
                args.since, pattern=detections[0][1], tz=tz, year=args.assume_year, default_date=assumed_date
            )
        if args.until:
            upper = parse_boundary(
                args.until,
                pattern=detections[0][1],
                tz=tz,
                year=args.assume_year,
                reference=lower,
                default_date=assumed_date,
            )
        if lower is not None and upper is not None and upper < lower:
            msg = "--until is earlier than --since"
            raise ValueError(msg)

        for path, pattern, sample, _scores, _sorted, matches in detections:
            print(f"{path}: detected: {pattern.name} ({matches}/{len(sample)} sample lines)", file=sys.stderr)

        # File-level parallelism; results are combined deterministically afterward.
        futures = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(32, len(detections) or 1)) as executor:
            for order, (path, pattern, _sample, _scores, sorted_sample, _matches) in enumerate(detections):
                futures.append((
                    order,
                    executor.submit(
                        _scan_file,
                        path,
                        pattern,
                        tz,
                        args.assume_year,
                        lower,
                        upper,
                        args.context,
                        grep,
                        sorted_sample=sorted_sample,
                    ),
                ))

            results = [(order, future.result()) for order, future in futures]

        output_records: list[tuple[int, Record]] = []
        histogram: Counter = Counter()
        ranges = []
        for order, (records, counts, earliest, latest, _stragglers) in results:
            histogram.update(counts)
            output_records.extend((order, record) for record in records)
            if earliest is not None and latest is not None:
                ranges.append((order, earliest, latest))

        if not args.no_sort:
            output_records.sort(key=lambda item: (_to_utc(item[1].timestamp), item[0], item[1].line_number))

        # Warn when distinct files have overlapping timestamp ranges.
        for i, (order_a, low_a, high_a) in enumerate(ranges):
            for order_b, low_b, high_b in ranges[i + 1 :]:
                if max(low_a, low_b) <= min(high_a, high_b):
                    print(
                        f"warning: selected files {detections[order_a][0]} and "
                        f"{detections[order_b][0]} have overlapping timestamp ranges",
                        file=sys.stderr,
                    )

        if args.format == "text":
            for _, record in output_records:
                sys.stdout.buffer.write(record.raw)
                if record.raw and not record.raw.endswith(b"\n"):
                    sys.stdout.buffer.write(b"\n")
        else:
            for _, record in output_records:
                obj = {
                    "file": record.path,
                    "line": record.line_number,
                    "ts": _format_timestamp(record.timestamp),
                    "raw": record.raw.decode("utf-8", "replace").rstrip("\r\n"),
                }
                print(json.dumps(obj, ensure_ascii=False))

        if args.stats:
            _print_stats(histogram)
        return 0

    except (OSError, ValueError, argparse.ArgumentTypeError, re.error) as exc:
        print(f"logslice: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
