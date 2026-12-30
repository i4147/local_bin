#!/data/data/com.termux/files/usr/bin/env python

"""
Explain cron schedules, calculate timezone-aware runs, and inspect
cron files.

Python 3.11+.
Uses only the standard library.

Examples:
    python cron_explain.py '*/5 9-17 * * MON-FRI' --tz America/Toronto
    --next 5 python cron_explain.py --file /etc/cron.d/backup
    --dst-warnings --json python cron_explain.py '0 2 * * *' --tz
    Europe/London --explain-missed --window 2026-03-25:2026-04-05

"""

from __future__ import annotations
import argparse
from dataclasses import dataclass, field
import datetime as dt
from fnmatch import translate
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import sys
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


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


UTC = dt.timezone.utc

MONTHS: dict[str, int] = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}
WEEKDAYS: dict[str, int] = {"SUN": 0, "MON": 1, "TUE": 2, "WED": 3, "THU": 4, "FRI": 5, "SAT": 6}
MACROS: dict[str, str] = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}


@dataclass
class CronField:
    values: set[int]
    wildcard: bool


@dataclass
class CronSpec:
    schedule: str
    fields: list[CronField] = field(default_factory=list)
    user: str | None = None
    command: str = ""
    source: str = "<command line>"
    line: int | None = None
    timezone: str | None = None
    unsupported: list[str] = field(default_factory=list)
    duration: dt.timedelta | None = None

    @property
    def is_reboot(self) -> bool:
        return self.schedule.strip().lower() == "@reboot"


@dataclass
class Run:
    at: dt.datetime
    kind: str
    note: str | None = None

    def as_dict(self) -> dict:
        item = {"at": self.at.isoformat(), "kind": self.kind}
        if self.note:
            item["note"] = self.note
        return item


def _number(text: str, names: dict[str, int]) -> int:
    text = text.upper()
    if text in names:
        return names[text]
    return int(text)


def _parse_field(
    text: str, low: int, high: int, names: dict[str, int] | None = None, sunday: bool = False
) -> CronField:
    names = names or {}
    text = text.upper()
    wildcard = text.startswith("*")
    values: set[int] = set()

    for item in text.split(","):
        if not item:
            msg = f"empty item in cron field {text!r}"
            raise ValueError(msg)
        base, slash, step_text = item.partition("/")
        step = int(step_text) if slash else 1
        if step <= 0:
            msg = f"step must be positive in {text!r}"
            raise ValueError(msg)

        if base == "*":
            start, end = low, high
        elif "-" in base:
            left, right = base.split("-", 1)
            start, end = _number(left, names), _number(right, names)
            if start > end:
                msg = f"descending range in {text!r}"
                raise ValueError(msg)
        else:
            start = end = _number(base, names)

        if start < low or end > high:
            # Accept Sunday=7, then normalize it to Sunday=0.
            if sunday and start == end == 7:
                values.add(0)
                continue
            msg = f"{text!r} is outside {low}..{high}"
            raise ValueError(msg)
        values.update(range(start, end + 1, step))

    if sunday and 7 in values:
        values.remove(7)
        values.add(0)
    return CronField(values, wildcard)


def parse_schedule(
    expression: str,
    *,
    source: str = "<command line>",
    line: int | None = None,
    user: str | None = None,
    command: str = "",
    timezone: str | None = None,
) -> CronSpec:
    expression = expression.strip()
    lowered = expression.lower()
    if lowered in MACROS:
        expression = MACROS[lowered]
    elif lowered == "@reboot":
        return CronSpec("@reboot", user=user, command=command, source=source, line=line, timezone=timezone)

    parts = expression.split()
    if len(parts) != 5:
        msg = "expected a five-field cron expression (or supported @macro)"
        raise ValueError(msg)

    fields = [
        _parse_field(parts[0], 0, 59),
        _parse_field(parts[1], 0, 23),
        _parse_field(parts[2], 1, 31),
        _parse_field(parts[3], 1, 12, MONTHS),
        _parse_field(parts[4], 0, 7, WEEKDAYS, sunday=True),
    ]
    return CronSpec(expression, fields, user, command, source, line, timezone)


def _cron_dow(date: dt.date) -> int:
    # datetime: Monday=0; cron: Sunday=0.
    return (date.weekday() + 1) % 7


def _date_matches(spec: CronSpec, date: dt.date) -> bool:
    _minute, _hour, dom, month, dow = spec.fields
    if date.month not in month.values:
        return False

    dom_match = date.day in dom.values
    dow_match = _cron_dow(date) in dow.values

    # Cron's day-of-month/day-of-week rule: if both are restricted, either
    # matching field is sufficient. If one is a wildcard, use the other.
    if dom.wildcard and dow.wildcard:
        day_match = True
    elif dom.wildcard:
        day_match = dow_match
    elif dow.wildcard:
        day_match = dom_match
    else:
        day_match = dom_match or dow_match
    return day_match


def _valid_instants(wall: dt.datetime, zone: ZoneInfo) -> list[dt.datetime]:
    """Return distinct valid instants for a naive local wall time."""
    instants: dict[dt.datetime, dt.datetime] = {}
    for fold in (0, 1):
        attached = wall.replace(tzinfo=zone, fold=fold)
        utc_time = attached.astimezone(UTC)
        round_trip = utc_time.astimezone(zone)
        if round_trip.replace(tzinfo=None) == wall:
            instants[utc_time] = round_trip
    return [instants[key] for key in sorted(instants)]


def _resolve_wall_time(wall: dt.datetime, zone: ZoneInfo) -> list[Run]:
    instants = _valid_instants(wall, zone)
    if len(instants) == 1:
        return [Run(instants[0], "normal")]
    if len(instants) == 2:
        return [
            Run(instants[0], "duplicated", "Ambiguous local time; first occurrence."),
            Run(instants[1], "duplicated", "Ambiguous local time; second occurrence."),
        ]

    # A nonexistent wall time in a DST gap. Find the first valid wall minute
    # after it. Cron implementations differ; the note deliberately identifies
    # Vixie-style catch-up behavior rather than claiming universal behavior.
    for offset in range(1, 181):
        shifted_wall = wall + dt.timedelta(minutes=offset)
        shifted = _valid_instants(shifted_wall, zone)
        if shifted:
            return [
                Run(
                    shifted[0],
                    "shifted",
                    "DST gap: this wall time does not exist. Vixie cron commonly "
                    "runs the job once after the clock jump; systemd OnCalendar "
                    "does not use this catch-up rule. Daemon behavior can vary.",
                )
            ]
    return []


def calculate_runs(
    spec: CronSpec,
    zone: ZoneInfo,
    *,
    count: int = 5,
    after: dt.datetime | None = None,
    start_date: dt.date | None = None,
    end_date: dt.date | None = None,
) -> list[Run]:
    if spec.is_reboot:
        return []
    if after is not None:
        if after.tzinfo is None:
            msg = "--after must include a timezone or UTC offset"
            raise ValueError(msg)
        after_utc = after.astimezone(UTC)
        local_start = after_utc.astimezone(zone).date()
    else:
        after_utc = None
        local_start = start_date or dt.datetime.now(zone).date()

    first_date = start_date or local_start
    last_date = end_date or (first_date + dt.timedelta(days=366 * 5))
    if last_date < first_date:
        msg = "window end date is before its start date"
        raise ValueError(msg)

    runs: list[Run] = []
    minute_field, hour_field, *_ = spec.fields
    for day_offset in range((last_date - first_date).days + 1):
        date = first_date + dt.timedelta(days=day_offset)
        if not _date_matches(spec, date):
            continue
        for hour in sorted(hour_field.values):
            for minute in sorted(minute_field.values):
                wall = dt.datetime.combine(date, dt.time(hour, minute))
                for run in _resolve_wall_time(wall, zone):
                    if after_utc is not None and run.at.astimezone(UTC) <= after_utc:
                        continue
                    runs.append(run)
                    if end_date is None and len(runs) >= count:
                        return runs
    return runs if end_date is not None else runs[:count]


def describe_field(label: str, field_value: CronField, names: dict[int, str] | None = None) -> str:
    values = sorted(field_value.values)
    names = names or {}

    def show(n: int) -> str:
        return names.get(n, str(n))

    if field_value.wildcard and len(values) > 1:
        if label == "minute" and values == list(range(60)):
            return "every minute"
        if label == "hour" and values == list(range(24)):
            return "every hour"
        if label == "day of month" and values == list(range(1, 32)):
            return "every day"
        if label == "month" and values == list(range(1, 13)):
            return "every month"
        if label == "day of week" and values == list(range(7)):
            return "every day of the week"
        if len(values) > 1 and all(b - a == values[1] - values[0] for a, b in itertools.pairwise(values)):
            step = values[1] - values[0]
            if step > 1:
                return f"every {step} {label}s"
    if len(values) == 1:
        return show(values[0])
    return ", ".join(show(value) for value in values)


def explain(spec: CronSpec) -> str:
    if spec.is_reboot:
        return "At system startup (@reboot; no calendar next-runs)"
    minute, hour, dom, month, dow = spec.fields
    minute_text = describe_field("minute", minute)
    hour_text = describe_field("hour", hour)
    if minute.wildcard and hour.wildcard:
        parts = ["every minute"]
    elif minute.wildcard:
        parts = [f"every minute during hour {hour_text}"]
    elif hour.wildcard:
        parts = [f"at minute {minute_text} of every hour"]
    elif len(minute.values) == 1 and len(hour.values) == 1:
        parts = [f"at {next(iter(hour.values)):02d}:{next(iter(minute.values)):02d}"]
    else:
        parts = [f"at minute(s) {minute_text} during hour(s) {hour_text}"]

    if not dom.wildcard:
        parts.append(f"on day(s) {describe_field('day of month', dom)}")
    if not month.wildcard:
        parts.append(f"in {describe_field('month', month, {v: k.title() for k, v in MONTHS.items()})}")
    if not dow.wildcard:
        day_names = {0: "Sun", 1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat"}
        parts.append(f"on {describe_field('day of week', dow, day_names)}")

    if not dom.wildcard and not dow.wildcard:
        parts.append("(day-of-month OR day-of-week)")
    return ", ".join(parts)


def parse_duration(text: str) -> dt.timedelta:

    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(s|sec|m|min|h|hr|d)?\s*", text, re.IGNORECASE)
    if not match:
        msg = f"invalid duration {text!r}; use e.g. 40m, 1h, or 90s"
        raise ValueError(msg)
    amount = float(match.group(1))
    unit = (match.group(2) or "m").lower()
    factor = {"s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600, "hr": 3600, "d": 86400}[unit]
    return dt.timedelta(seconds=amount * factor)


def _parse_cron_line(raw: str, source: str, line_number: int, env: dict[str, str]) -> CronSpec | None:

    text = raw.strip()
    if not text or text.startswith("#"):
        return None

    # Environment assignments may include CRON_TZ and MAILTO.
    assignment = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", text)
    if assignment:
        key, value = assignment.groups()
        env[key] = value.strip().strip("\"'")
        return None

    try:
        tokens = shlex.split(text, comments=False, posix=True)
    except ValueError:
        tokens = text.split()
    if not tokens:
        return None

    schedule_token_count = 1 if tokens[0].startswith("@") else 5
    if len(tokens) < schedule_token_count:
        return None
    schedule = " ".join(tokens[:schedule_token_count])
    rest = tokens[schedule_token_count:]

    # /etc/crontab and /etc/cron.d entries have a user between schedule and
    # command. For ordinary user crontabs, the command starts immediately.
    system_file = source == "/etc/crontab" or "/etc/cron.d/" in source
    user = None
    if system_file and rest:
        user, rest = rest[0], rest[1:]
    command = " ".join(rest)

    spec = parse_schedule(
        schedule, source=source, line=line_number, user=user, command=command, timezone=env.get("CRON_TZ")
    )
    if "%" in command:
        spec.unsupported.append("Command contains '%'; cron treats unescaped percent signs specially.")
    if env.get("MAILTO"):
        spec.unsupported.append(f"MAILTO is set to {env['MAILTO']!r}; mail delivery is not analyzed.")
    if env.get("CRON_TZ"):
        spec.unsupported.append(f"CRON_TZ={env['CRON_TZ']} overrides the requested timezone.")
    duration_match = re.search(r"(?:^|\s)#\s*duration=(\S+)", command)
    if duration_match:
        spec.duration = parse_duration(duration_match.group(1))
    return spec


def parse_cron_file(path: Path) -> tuple[list[CronSpec], list[str]]:

    specs: list[CronSpec] = []
    warnings: list[str] = []
    source = str(path)
    try:
        stat = path.stat()
        if path.parent == Path("/etc/cron.d"):
            if stat.st_mode & 0o777 != 0o644:
                warnings.append(f"{source}: permissions are {stat.st_mode & 0o777:04o}; expected 0644.")
            if stat.st_uid != 0:
                warnings.append(f"{source}: owner is not root.")
            if "." in path.name:
                warnings.append(f"{source}: /etc/cron.d filenames must not contain a dot.")
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [], [f"{source}: cannot read file: {exc}"]

    env: dict[str, str] = {}
    if path.name.endswith((".yml", ".yaml")) and ".github/workflows" in source:
        for index, raw in enumerate(content.splitlines(), 1):
            match = re.search(r"\bcron\s*:\s*['\"]([^'\"]+)['\"]", raw)
            if match:
                try:
                    specs.append(parse_schedule(match.group(1), source=source, line=index))
                except ValueError as exc:
                    warnings.append(f"{source}:{index}: invalid schedule: {exc}")
        return specs, warnings

    for index, raw in enumerate(content.splitlines(), 1):
        try:
            spec = _parse_cron_line(raw, source, index, env)
            if spec:
                specs.append(spec)
        except (ValueError, IndexError) as exc:
            warnings.append(f"{source}:{index}: invalid entry: {exc}")
    if content and not content.endswith("\n"):
        warnings.append(f"{source}: missing trailing newline.")
    return specs, warnings


def discover_sources() -> tuple[list[Path], list[str]]:

    import subprocess
    import tempfile

    paths: list[Path] = []
    warnings: list[str] = []
    for candidate in [Path("/etc/crontab"), *sorted(_scandir_glob(Path("/etc/cron.d"), "*"))]:
        if candidate.is_file():
            paths.append(candidate)

    try:
        result = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=5, check=False)
        if result.returncode == 0 and result.stdout.strip():
            handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".cron", delete=False)
            handle.write(result.stdout)
            handle.close()
            paths.append(Path(handle.name))
        elif result.returncode not in (0, 1):
            warnings.append(f"crontab -l failed: {result.stderr.strip()}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        warnings.append(f"Could not run crontab -l: {exc}")

    workflow_dir = Path(".github/workflows")
    if workflow_dir.is_dir():
        paths.extend(sorted(_scandir_glob(workflow_dir, "*.y*ml")))
    return paths, warnings


def _idempotency_warning(command: str) -> bool:

    return bool(
        re.search(r">>|(?:^|\s)rm(?:\s|$)|(?:^|\s)mail(?:\s|$)|\bPOST\b|curl\s+.*-X\s+POST", command, re.IGNORECASE)
    )


def _spec_result(spec: CronSpec, zone: ZoneInfo, count: int, start: dt.date | None, end: dt.date | None) -> dict:
    runs = calculate_runs(spec, zone, count=count, start_date=start, end_date=end)
    warnings = list(spec.unsupported)
    for run in runs:
        if run.kind == "duplicated":
            day = run.at.date().isoformat()
            message = f"Runs twice during the repeated local time on {day}."
            if message not in warnings:
                warnings.append(message)
            if _idempotency_warning(spec.command):
                heuristic = (
                    "Possible non-idempotent command detected (heuristic: redirection, rm, mail, or POST-like command)."
                )
                if heuristic not in warnings:
                    warnings.append(heuristic)
        elif run.kind == "shifted":
            message = f"Scheduled wall time falls in a DST gap near {run.at.date().isoformat()}."
            if message not in warnings:
                warnings.append(message)
    return {
        "source": spec.source,
        "line": spec.line,
        "user": spec.user,
        "schedule": spec.schedule,
        "description": explain(spec),
        "timezone": spec.timezone or zone.key,
        "runs": [run.as_dict() for run in runs],
        "warnings": warnings,
    }


def find_overlaps(
    specs: list[CronSpec], zone: ZoneInfo, start: dt.date, days: int, minimum: dt.timedelta
) -> list[dict]:
    """Find overlaps only where both entries declare '# duration=...'.

    Put a duration marker in a command, e.g.:
      0 * * * * backup # duration=40m
    """
    dated: list[tuple[CronSpec, dt.datetime, dt.datetime]] = []
    end = start + dt.timedelta(days=days)
    for spec in specs:
        if spec.duration is None:
            continue
        for run in calculate_runs(spec, zone, start_date=start, end_date=end):
            begin = run.at.astimezone(UTC)
            dated.append((spec, begin, begin + spec.duration))

    results = []
    for i, (left, left_start, left_end) in enumerate(dated):
        for right, right_start, right_end in dated[i + 1 :]:
            if left is right:
                continue
            overlap = min(left_end, right_end) - max(left_start, right_start)
            if overlap >= minimum and overlap > dt.timedelta(0):
                results.append({
                    "first": f"{left.source}:{left.line}",
                    "second": f"{right.source}:{right.line}",
                    "overlap_start": max(left_start, right_start).isoformat(),
                    "overlap_duration_seconds": int(overlap.total_seconds()),
                })
    return results


def _parse_window(text: str) -> tuple[dt.date, dt.date]:
    try:
        left, right = text.split(":", 1)
        return dt.date.fromisoformat(left), dt.date.fromisoformat(right)
    except (ValueError, TypeError) as exc:
        msg = "window must be YYYY-MM-DD:YYYY-MM-DD"
        raise ValueError(msg) from exc


def main(argv: list[str] | None = None) -> int:

    parser = argparse.ArgumentParser(
        prog="cron-explain", description="Explain cron expressions and calculate timezone-aware runs."
    )
    parser.add_argument("expression", nargs="*", help="five-field cron expression or @macro")
    parser.add_argument("-f", "--file", action="append", type=Path, help="cron file to inspect (repeatable)")
    parser.add_argument("-t", "--tz", default="UTC", help="IANA timezone (default: UTC)")
    parser.add_argument("-n", "--next", type=int, default=5, dest="count", help="number of upcoming runs")
    parser.add_argument("-a", "--after", help="calculate runs after an ISO datetime")
    parser.add_argument("-w", "--window", help="inclusive date window: YYYY-MM-DD:YYYY-MM-DD")
    parser.add_argument(
        "-e", "--explain-missed", action="store_true", help="include scheduled wall times that fall into DST gaps"
    )
    parser.add_argument("-d", "--dst-warnings", action="store_true", help="include DST findings")
    parser.add_argument("-o", "--overlaps", action="store_true", help="check overlapping declared-duration jobs")
    parser.add_argument("-m", "--min-duration", default="0s", help="minimum overlap to report (default: 0s)")
    parser.add_argument("-j", "--json", action="store_true", help="emit JSON")
    args = parser.parse_args(argv)

    try:
        zone = ZoneInfo(args.tz)
        window = _parse_window(args.window) if args.window else (None, None)
        minimum = parse_duration(args.min_duration)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        print(f"cron-explain: {exc}", file=sys.stderr)
        return 2

    specs: list[CronSpec] = []
    warnings: list[str] = []
    if args.expression:
        expression = " ".join(args.expression)
        try:
            specs.append(parse_schedule(expression))
        except ValueError as exc:
            print(f"cron-explain: {exc}", file=sys.stderr)
            return 2

    paths = args.file or []
    if not args.expression and not paths:
        paths, discovery_warnings = discover_sources()
        warnings.extend(discovery_warnings)

    for path in paths:
        parsed, file_warnings = parse_cron_file(path)
        specs.extend(parsed)
        warnings.extend(file_warnings)

    if not specs:
        message = "No cron entries found."
        if args.json:
            print(json.dumps({"entries": [], "warnings": warnings + [message]}, indent=2))
        else:
            print(message)
        return 3 if warnings else 0

    after = None
    if args.after:
        try:
            after = dt.datetime.fromisoformat(args.after)
            if after.tzinfo is None:
                msg = "--after requires a timezone or UTC offset"
                raise ValueError(msg)
        except ValueError as exc:
            print(f"cron-explain: invalid --after value: {exc}", file=sys.stderr)
            return 2

    start, end = window
    entries = [_spec_result(spec, zone, args.count, start, end) for spec in specs]

    # --explain-missed requests a date-window scan; shifted runs are explicitly
    # present in the entry output. Without a window, the normal next-run horizon applies.
    if args.dst_warnings:
        for entry in entries:
            for run in entry["runs"]:
                if run["kind"] in ("shifted", "duplicated"):
                    note = run.get("note", run["kind"])
                    if note not in entry["warnings"]:
                        entry["warnings"].append(note)

    overlap_results = []
    if args.overlaps:
        overlap_start = start or dt.datetime.now(zone).date()
        overlap_results = find_overlaps(
            specs, zone, overlap_start, max(1, ((end - start).days + 1) if start and end else 30), minimum
        )
        if any(spec.duration is None for spec in specs):
            warnings.append("Overlap analysis skips entries without a '# duration=...'-marked command.")

    all_warnings = warnings + [
        f"{entry['source']}{':' + str(entry['line']) if entry['line'] else ''}: {warning}"
        for entry in entries
        for warning in entry["warnings"]
    ]

    if args.json:
        print(
            json.dumps(
                {
                    "timezone": args.tz,
                    "entries": entries,
                    "overlaps": overlap_results if args.overlaps else None,
                    "warnings": all_warnings,
                },
                indent=2,
            )
        )
    else:
        for entry in entries:
            location = entry["source"]
            if entry["line"] is not None:
                location += f":{entry['line']}"
            print(f"{location}  {entry['schedule']}")
            print(f"  {entry['description']} ({entry['timezone']})")
            if entry["user"]:
                print(f"  user: {entry['user']}")
            for run in entry["runs"]:
                suffix = f" — {run['note']}" if run.get("note") else ""
                print(f"  {run['at']} [{run['kind']}]{suffix}")
            for warning in entry["warnings"]:
                print(f"  warning: {warning}")
        if args.overlaps:
            if overlap_results:
                for overlap in overlap_results:
                    print(
                        f"overlap: {overlap['first']} + {overlap['second']} "
                        f"for {overlap['overlap_duration_seconds']}s "
                        f"from {overlap['overlap_start']}"
                    )
            else:
                print("No qualifying overlaps found.")
        for warning in warnings:
            print(f"warning: {warning}")

    return 3 if all_warnings else 0


if __name__ == "__main__":
    raise SystemExit(main())
