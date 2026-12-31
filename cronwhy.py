#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: cronwhy.py, a cron expression explainer with next-run estimates.

PURPOSE & SCOPE
- Implement cronwhy.py, a single-file Python 3.11+ CLI that parses standard 5-field cron
  expressions, explains them in plain English, estimates upcoming run times in a given
  timezone, flags potential DST edge cases, and can analyze a whole crontab file for
  overlapping schedules. Optional JSON output. Third-party dep: loguru (configured but not used
  for user-facing output); zoneinfo from the stdlib.

MODULE CONSTANTS
- MONTH_NAMES: dict mapping the 3-letter lowercase names jan..dec to 1..12; DOW_NAMES: sun..sat
  to 0..6; FIELD_RANGES: {"minute": (0, 59), "hour": (0, 23), "day_of_month": (1, 31),
  "month": (1, 12), "day_of_week": (0, 6)}.
- Module-level loguru setup: logger.remove(); logger.add(sys.stderr,
  level=os.environ.get("LOGURU_LEVEL", "INFO"), format="<green>{time:HH:mm:ss}</green> |
  <level>{level: <8}</level> | <level>{message}</level>").
- normalize_dow(value: int) -> int: 7 -> 0, else unchanged.

PARSING
- parse_token(field_name: str, token: str) -> int: strip and lowercase; month field accepts
  MONTH_NAMES; day_of_week accepts DOW_NAMES and the literal "7" as 0; plain digits are
  int() (day_of_week normalized via normalize_dow); anything else raises ValueError(
  f"Unsupported token '{token}' in field '{field_name}'").
- parse_field(field_name: str, text: str) -> set[int]: "*" -> full range. Otherwise split on
  "," skipping empty parts. Step syntax "base/step": step must parse as int > 0 (ValueError
  f"Bad step value '{part}' in field '{field_name}'" / f"Step must be > 0 in field
  '{field_name}'"); base "*" -> lo..hi; "a-b" -> parsed endpoints; single value -> value..hi;
  add range(start, end+1, step) members clamped to lo..hi. Range "a-b": endpoints parsed via
  parse_token, swapped when start > end, all values added. Single token added directly.
  Finally every value must satisfy lo <= v <= hi else ValueError(f"Value {value} out of range
  for {field_name}").
- @dataclass CronSpec with fields minute/hour/day_of_month/month/day_of_week: set[int] and
  raw: str; properties month_wildcard (== set(range(1, 13))), dom_wildcard (== set(range(1,
  32))), dow_wildcard (== set(range(7))).
- parse_cron(expr: str) -> CronSpec: strip; empty or leading "#" -> ValueError("Empty
  expression"); whitespace split must yield exactly 5 fields else ValueError(f"Expected 5 cron
  fields, got {len(parts)}: '{expr}'"); build CronSpec with parse_field per field in order
  minute, hour, day_of_month, month, day_of_week.

MATCHING & SCHEDULING SEMANTICS
- matches(spec: CronSpec, dt: datetime) -> bool: month must match; day_match = dt.day in
  spec.day_of_month; dow_match = dt.weekday() in spec.day_of_week; when BOTH day_of_month and
  day_of_week are restricted, the day test is day_match OR dow_match (Vixie-style OR); when
  either field is a wildcard the day test passes unconditionally. Final result: minute in
  spec.minute and hour in spec.hour and the day test and month match. (Weekday is Python's
  Monday=0 convention; cron's sunday=0 maps through DOW_NAMES.)
- iter_next_runs(spec, tz: ZoneInfo, after: datetime | None = None, count: int = 5,
  max_steps: int = 1_000_000) -> list[datetime]: after defaults to datetime.now(tz) and is
  converted with astimezone(tz); candidate = after with second=0, microsecond=0, advanced by
  one minute when it is still <= after; scan minute by minute up to max_steps total steps,
  collecting matches until count is reached; return the list.
- is_dst_quirky(dt: datetime, tz: ZoneInfo) -> bool: local = dt.replace(tzinfo=tz);
  round_trip = local.astimezone(tz); True when round_trip without tzinfo differs from dt;
  any Exception -> False.
- dump_cron_file(path: str) -> list[str]: read utf-8; strip each line; skip blanks and "#"
  comments; skip lines containing "=" that do not look like a cron entry (six whitespace-
  separated tokens); strip trailing inline comments via line.split("#", 1)[0].strip();
  collect non-empty results.
- detect_overlaps(specs: Sequence[CronSpec], tz, horizon_days: int = 30) -> list[dict]: for
  each spec collect up to 200 next runs within horizon_days*24*60 steps from now; for every
  pair (i, j), i < j, with intersecting run sets append {"spec_a": specs[i].raw, "spec_b":
  specs[j].raw, "shared_runs": sorted run strings formatted "%Y-%m-%d %H:%M %Z"}.

PLAIN-ENGLISH EXPLANATIONS
- humanize_list(values, names=None): "never" when empty; else ", ".join of names.get(v, str(v))
  when names given, else of str(v).
- field_summary(field_name, values: set[int], *, names=None, use_wildcard=False) -> str with
  these exact outputs: minute: "every minute" (wildcard or all 60 values), f"at minute {v}"
  (single), f"at minutes {list}" (multiple); hour: "every hour", f"at hour {v}", f"at hours
  {list}"; month: "every month", f"in months {list}" (names=MONTH_NAMES); day_of_month:
  "every day of the month", f"on day {v} of the month", f"on days {list} of the month";
  day_of_week: "every day of the week", f"on {names-list}" (single or multiple, names Sun..Sat
  mapped 0..6); fallback: "every possible value" / f"at values {list}".
- explain_spec(spec) -> str: f"Runs {minute_desc}, {hour_desc}, {dom_desc}, {month_desc},
  {dow_desc}. {dom_dow_note}" where the note is: both restricted -> "Because both
  day-of-month and day-of-week are restricted, this job runs when either field matches.";
  both wildcard -> "Day-of-month and day-of-week are both unrestricted."; dom wildcard ->
  "Day-of-month is unrestricted; day-of-week is the active filter."; dow wildcard ->
  "Day-of-week is unrestricted; day-of-month is the active filter.".

CLI SURFACE (exact argparse; description "Explain cron expressions in plain English and
estimate next runs.")
- positional expression: nargs="?", default=None, help "A single cron expression like
  '*/5 * * * *'".
- -f/--file: default None, help "Crontab file to parse instead of one expression".
- -t/--tz: default "UTC", help "Timezone to evaluate scheduling in, e.g. Europe/London".
- -n/--next: type=int, default=5, help "How many future run times to show".
- -o/--overlaps: store_true, default=False, help "Detect duplicate/overlapping schedules in a
  crontab file".
- -d/--dst-warnings: store_true, default=False, help "Call out times near DST transitions".
- -j/--json: store_true, default=False, help "Emit JSON output".
- --horizon-days: type=int, default=30, help "Horizon used for overlap detection (days)".

MAIN FLOW (main() -> int; parses sys.argv)
- Invalid timezone (ZoneInfo construction failure): print f"Invalid timezone '{args.tz}':
  {exc}" to stderr, return 2.
- With --file: dump entries; empty -> stderr "No cron entries found in file.", return 1;
  parse each line with parse_cron (parse errors propagate uncaught).
  - --overlaps: JSON mode prints json.dumps({"entries": [s.raw ...], "overlaps": overlaps},
    indent=2); text mode prints "Loaded {n} cron entries from {file}", then "No
    duplicate/overlapping schedules found in the next horizon." or "Duplicate/overlapping
    schedules found:" followed by "  - {spec_a} overlaps {spec_b} at: {', '.join(shared_runs)}"
    per item. Return 0.
  - --dst-warnings (file, no overlaps): per spec print "[{idx}] {raw}", "    " +
    explanation, then for each of its next runs "    DST warning: {run} may be skipped or
    repeated due to DST transition." when is_dst_quirky, then "    Next runs:" and
    "      - {run}" per run (format "%Y-%m-%d %H:%M %Z"). Return 0.
  - Plain file mode: JSON prints a list of {"expression", "explanation", "next_runs"} dicts
    (indent=2); text prints the same per-spec blocks as above without DST lines. Return 0.
- Without --file: missing expression -> parser.error("You must supply a cron expression or
  --file") (exit code 2). parse_cron ValueError -> stderr f"Invalid cron expression: {exc}",
  return 2.
  - JSON mode prints {"expression", "timezone", "explanation", "next_runs",
    "dst_warnings": [{"time", "warning": "Potential DST edge case"} for quirky runs]}
    (json.dumps indent=2).
  - Text mode prints "Expression: {raw}", "Timezone: {tz}", "Explanation: {explain_spec}",
    "Next runs:", then "  (no future matches found in the search window)" when empty, else
    one "  - {run}" per run, with the suffix "  [DST warning: may skip or repeat]" appended
    when --dst-warnings and is_dst_quirky. Return 0.
- Entry point: "if __name__ == '__main__': raise SystemExit(main())".

PUBLIC INTERFACE (exact signatures)
- normalize_dow(value: int) -> int; humanize_list(values: Sequence[int], names: dict | None =
  None) -> str; field_summary(field_name: str, values: set[int], *, names: dict | None =
  None, use_wildcard: bool = False) -> str; parse_token(field_name: str, token: str) -> int;
  parse_field(field_name: str, text: str) -> set[int]; parse_cron(expr: str) -> CronSpec;
  matches(spec: CronSpec, dt: datetime) -> bool; explain_spec(spec: CronSpec) -> str;
  iter_next_runs(spec: CronSpec, tz: ZoneInfo, after: datetime | None = None, count: int = 5,
  max_steps: int = 1000000) -> list[datetime]; is_dst_quirky(dt: datetime, tz: ZoneInfo) ->
  bool; dump_cron_file(path: str) -> list[str]; detect_overlaps(specs: Sequence[CronSpec],
  tz: ZoneInfo, horizon_days: int = 30) -> list[dict]; build_parser() ->
  argparse.ArgumentParser; main() -> int.

EDGE CASES & NON-FUNCTIONAL
- Minute-by-minute scanning is bounded by max_steps (default 1_000_000) so impossible specs
  terminate with a possibly short list; overlapping detection is O(n^2) over specs with a
  shared-time set intersection; DST quirks are detected by naive wall-clock round-trip;
  crontab variable assignments and inline comments are ignored; all output goes to stdout,
  errors to stderr; exit codes 0 (success), 1 (no entries found in file), 2 (bad timezone,
  bad expression, or missing expression/usage error)."""

from __future__ import annotations
import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import os
import re
import sys
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Sequence


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

MONTH_NAMES: dict[str, int] = {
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
DOW_NAMES: dict[str, int] = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}
FIELD_RANGES: dict[str, tuple[Any, ...]] = {
    "minute": (0, 59),
    "hour": (0, 23),
    "day_of_month": (1, 31),
    "month": (1, 12),
    "day_of_week": (0, 6),
}


def normalize_dow(value: int) -> int:
    "Normalize dow."
    if value == 7:
        return 0
    return value


def humanize_list(values: Sequence[int], names: dict | None = None) -> str:
    if not values:
        return "never"
    if names:
        text = [names.get(v, str(v)) for v in values]
        return ", ".join(text)
    return ", ".join(str(v) for v in values)


def field_summary(field_name: str, values: set[int], *, names: dict | None = None, use_wildcard: bool = False) -> str:
    ordered = sorted(values)
    if field_name == "minute":
        if use_wildcard:
            return "every minute"
        if ordered == list(range(60)):
            return "every minute"
        if len(ordered) == 1:
            return f"at minute {ordered[0]}"
        return f"at minutes {humanize_list(ordered)}"
    if field_name == "hour":
        if use_wildcard:
            return "every hour"
        if ordered == list(range(24)):
            return "every hour"
        if len(ordered) == 1:
            return f"at hour {ordered[0]}"
        return f"at hours {humanize_list(ordered)}"
    if field_name == "month":
        if use_wildcard:
            return "every month"
        if ordered == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]:
            return "every month"
        return f"in months {humanize_list(ordered, names=names)}"
    if field_name == "day_of_month":
        if use_wildcard:
            return "every day of the month"
        if len(ordered) == 1:
            return f"on day {ordered[0]} of the month"
        return f"on days {humanize_list(ordered)} of the month"
    if field_name == "day_of_week":
        if use_wildcard:
            return "every day of the week"
        if len(ordered) == 1:
            return f"on {humanize_list(ordered, names=names)}"
        return f"on {humanize_list(ordered, names=names)}"
    if use_wildcard:
        return "every possible value"
    return f"at values {humanize_list(ordered)}"


def parse_token(field_name: str, token: str) -> int:
    "Parse token."
    token = token.strip().lower()
    if field_name == "month" and token in MONTH_NAMES:
        return MONTH_NAMES[token]
    if field_name == "day_of_week" and token in DOW_NAMES:
        return DOW_NAMES[token]
    if field_name == "day_of_week" and token == "7":
        return 0
    if token.isdigit():
        value = int(token)
        if field_name == "day_of_week":
            return normalize_dow(value)
        return value
    msg = f"Unsupported token '{token}' in field '{field_name}'"
    raise ValueError(msg)


def parse_field(field_name: str, text: str) -> set[int]:
    "Parse field."
    lo, hi = FIELD_RANGES[field_name]
    values: set[int] = set()
    if text == "*":
        return set(range(lo, hi + 1))
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "/" in part:
            base, step_text = part.split("/", 1)
            try:
                step = int(step_text)
            except ValueError as exc:
                msg = f"Bad step value '{part}' in field '{field_name}'"
                raise ValueError(msg) from exc
            if step <= 0:
                msg = f"Step must be > 0 in field '{field_name}'"
                raise ValueError(msg)
            if base == "*":
                start, end = lo, hi
            elif "-" in base:
                start_text, end_text = base.split("-", 1)
                start = parse_token(field_name, start_text)
                end = parse_token(field_name, end_text)
            else:
                start = parse_token(field_name, base)
                end = hi
            for v in range(start, end + 1, step):
                if lo <= v <= hi:
                    values.add(v)
            continue
        if "-" in part:
            start_text, end_text = part.split("-", 1)
            start = parse_token(field_name, start_text)
            end = parse_token(field_name, end_text)
            if start > end:
                start, end = end, start
            values.update(range(start, end + 1))
            continue
        value = parse_token(field_name, part)
        values.add(value)
    for value in values:
        if not (lo <= value <= hi):
            msg = f"Value {value} out of range for {field_name}"
            raise ValueError(msg)
    return values


@dataclass
class CronSpec:
    "Store minute, hour, day_of_month, month, day_of_week and related state."

    minute: set[int]
    hour: set[int]
    day_of_month: set[int]
    month: set[int]
    day_of_week: set[int]
    raw: str

    @property
    def month_wildcard(self) -> bool:
        """Return the month wildcard."""
        return self.month == set(range(1, 13))

    @property
    def dom_wildcard(self) -> bool:
        """Return the dom wildcard."""
        return self.day_of_month == set(range(1, 32))

    @property
    def dow_wildcard(self) -> bool:
        """Return the dow wildcard."""
        return self.day_of_week == set(range(7))


def parse_cron(expr: str) -> CronSpec:
    "Parse cron."
    expr = expr.strip()
    if not expr or expr.startswith("#"):
        msg = "Empty expression"
        raise ValueError(msg)
    parts = expr.split()
    if len(parts) != 5:
        msg = f"Expected 5 cron fields, got {len(parts)}: '{expr}'"
        raise ValueError(msg)
    minute, hour, dom, month, dow = parts
    spec = CronSpec(
        minute=parse_field("minute", minute),
        hour=parse_field("hour", hour),
        day_of_month=parse_field("day_of_month", dom),
        month=parse_field("month", month),
        day_of_week=parse_field("day_of_week", dow),
        raw=expr,
    )
    return spec


def matches(spec: CronSpec, dt: datetime) -> bool:
    """Return whether matches."""
    month_ok = dt.month in spec.month
    if not month_ok:
        return False
    day_match = dt.day in spec.day_of_month
    dow_match = dt.weekday() in spec.day_of_week
    if not spec.dom_wildcard and not spec.dow_wildcard:
        dom_or_dow = day_match or dow_match
    elif (spec.dom_wildcard and spec.dow_wildcard) or spec.dom_wildcard or spec.dow_wildcard:
        dom_or_dow = True
    else:
        dom_or_dow = True
    return dt.minute in spec.minute and dt.hour in spec.hour and dom_or_dow and month_ok


def explain_spec(spec: CronSpec) -> str:
    "Explain spec."
    minute_desc = field_summary("minute", spec.minute, use_wildcard=(spec.minute == set(range(60))))
    hour_desc = field_summary("hour", spec.hour, use_wildcard=(spec.hour == set(range(24))))
    dom_desc = field_summary("day_of_month", spec.day_of_month, use_wildcard=spec.dom_wildcard)
    month_desc = field_summary("month", spec.month, names=MONTH_NAMES, use_wildcard=spec.month_wildcard)
    dow_desc = field_summary(
        "day_of_week",
        spec.day_of_week,
        names={0: "Sun", 1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat"},
        use_wildcard=spec.dow_wildcard,
    )
    if not spec.dom_wildcard and not spec.dow_wildcard:
        dom_dow_note = (
            "Because both day-of-month and day-of-week are restricted, this job runs when either field matches."
        )
    elif spec.dom_wildcard and spec.dow_wildcard:
        dom_dow_note = "Day-of-month and day-of-week are both unrestricted."
    elif spec.dom_wildcard:
        dom_dow_note = "Day-of-month is unrestricted; day-of-week is the active filter."
    elif spec.dow_wildcard:
        dom_dow_note = "Day-of-week is unrestricted; day-of-month is the active filter."
    else:
        dom_dow_note = "Cron semantics apply."
    return f"Runs {minute_desc}, {hour_desc}, {dom_desc}, {month_desc}, {dow_desc}. {dom_dow_note}"


def iter_next_runs(
    spec: CronSpec, tz: ZoneInfo, after: datetime | None = None, count: int = 5, max_steps: int = 1_000_000
) -> list[datetime]:
    "Yield next runs from the supplied input."
    if after is None:
        after = datetime.now(tz)
    after = after.astimezone(tz)
    candidate = after.replace(second=0, microsecond=0)
    if candidate <= after:
        candidate += timedelta(minutes=1)
    results: list[datetime] = []
    steps = 0
    while steps < max_steps and len(results) < count:
        if matches(spec, candidate):
            results.append(candidate)
        candidate += timedelta(minutes=1)
        steps += 1
    return results


def is_dst_quirky(dt: datetime, tz: ZoneInfo) -> bool:
    "Return whether dst quirky."
    try:
        local = dt.replace(tzinfo=tz)
        round_trip = local.astimezone(tz)
        return round_trip.replace(tzinfo=None) != dt
    except Exception:
        return False


def dump_cron_file(path: str) -> list[str]:
    """Dump cron file."""
    entries: list[str] = []
    with open(path, "r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line and not re.match(r"^\\s*\\S+\\s+\\S+\\s+\\S+\\s+\\S+\\s+\\S+\\s+\\S+", line):
                continue
            line = line.split("#", 1)[0].strip()
            if line:
                entries.append(line)
    return entries


def detect_overlaps(specs: Sequence[CronSpec], tz: ZoneInfo, horizon_days: int = 30) -> list[dict]:
    "Detect overlaps."
    now = datetime.now(tz)
    horizon_minutes = horizon_days * 24 * 60
    results: list[dict] = []
    occurrences_by_spec: list[set[datetime]] = []
    for spec in specs:
        times = set()
        for dt in iter_next_runs(spec, tz, after=now, count=200, max_steps=horizon_minutes):
            times.add(dt)
        occurrences_by_spec.append(times)
    for i in range(len(specs)):
        for j in range(i + 1, len(specs)):
            match_times = occurrences_by_spec[i] & occurrences_by_spec[j]
            if match_times:
                results.append({
                    "spec_a": specs[i].raw,
                    "spec_b": specs[j].raw,
                    "shared_runs": sorted(dt.strftime("%Y-%m-%d %H:%M %Z") for dt in match_times),
                })
    return results


def build_parser() -> argparse.ArgumentParser:
    """Build parser."""
    parser = argparse.ArgumentParser(description="Explain cron expressions in plain English and estimate next runs.")
    parser.add_argument("expression", nargs="?", default=None, help="A single cron expression like '*/5 * * * *'")
    parser.add_argument("-f", "--file", default=None, help="Crontab file to parse instead of one expression")
    parser.add_argument("-t", "--tz", default="UTC", help="Timezone to evaluate scheduling in, e.g. Europe/London")
    parser.add_argument("-n", "--next", type=int, default=5, help="How many future run times to show")
    parser.add_argument(
        "-o",
        "--overlaps",
        action="store_true",
        default=False,
        help="Detect duplicate/overlapping schedules in a crontab file",
    )
    parser.add_argument(
        "-d", "--dst-warnings", action="store_true", default=False, help="Call out times near DST transitions"
    )
    parser.add_argument("-j", "--json", action="store_true", default=False, help="Emit JSON output")
    parser.add_argument("--horizon-days", type=int, default=30, help="Horizon used for overlap detection (days)")
    return parser


def main() -> int:
    "Run the command-line interface."
    parser = build_parser()
    args = parser.parse_args()
    try:
        tz = ZoneInfo(args.tz)
    except Exception as exc:
        print(f"Invalid timezone '{args.tz}': {exc}", file=sys.stderr)
        return 2
    if args.file:
        lines = dump_cron_file(args.file)
        if not lines:
            print("No cron entries found in file.", file=sys.stderr)
            return 1
        specs = [parse_cron(line) for line in lines]
        if args.overlaps:
            overlaps = detect_overlaps(specs, tz, horizon_days=args.horizon_days)
            if args.json:
                print(json.dumps({"entries": [s.raw for s in specs], "overlaps": overlaps}, indent=2))
            else:
                print(f"Loaded {len(specs)} cron entries from {args.file}")
                if not overlaps:
                    print("No duplicate/overlapping schedules found in the next horizon.")
                else:
                    print("Duplicate/overlapping schedules found:")
                    for item in overlaps:
                        print(f"  - {item['spec_a']} overlaps {item['spec_b']} at: {', '.join(item['shared_runs'])}")
            return 0
        if args.dst_warnings:
            now = datetime.now(tz)
            for idx, spec in enumerate(specs, 1):
                print(f"[{idx}] {spec.raw}")
                print("    " + explain_spec(spec))
                runs = iter_next_runs(spec, tz, after=now, count=args.next)
                for run in runs:
                    if is_dst_quirky(run, tz):
                        print(
                            f"    DST warning: {run.strftime('%Y-%m-%d %H:%M %Z')} may be skipped or repeated due to DST transition."
                        )
                print("    Next runs:")
                for run in runs:
                    print(f"      - {run.strftime('%Y-%m-%d %H:%M %Z')}")
            return 0
        if args.json:
            payload = [
                {
                    "expression": s.raw,
                    "explanation": explain_spec(s),
                    "next_runs": [
                        dt.strftime("%Y-%m-%d %H:%M %Z")
                        for dt in iter_next_runs(s, tz, after=datetime.now(tz), count=args.next)
                    ],
                }
                for s in specs
            ]
            print(json.dumps(payload, indent=2))
        else:
            for idx, spec in enumerate(specs, 1):
                print(f"[{idx}] {spec.raw}")
                print("    " + explain_spec(spec))
                print("    Next runs:")
                for dt in iter_next_runs(spec, tz, after=datetime.now(tz), count=args.next):
                    print(f"      - {dt.strftime('%Y-%m-%d %H:%M %Z')}")
        return 0
    if not args.expression:
        parser.error("You must supply a cron expression or --file")
    try:
        spec = parse_cron(args.expression)
    except ValueError as exc:
        print(f"Invalid cron expression: {exc}", file=sys.stderr)
        return 2
    now = datetime.now(tz)
    next_runs = iter_next_runs(spec, tz, after=now, count=args.next)
    if args.json:
        payload = {
            "expression": spec.raw,
            "timezone": args.tz,
            "explanation": explain_spec(spec),
            "next_runs": [dt.strftime("%Y-%m-%d %H:%M %Z") for dt in next_runs],
            "dst_warnings": [
                {"time": dt.strftime("%Y-%m-%d %H:%M %Z"), "warning": "Potential DST edge case"}
                for dt in next_runs
                if is_dst_quirky(dt, tz)
            ],
        }
        print(json.dumps(payload, indent=2))
    else:
        print(f"Expression: {spec.raw}")
        print(f"Timezone: {args.tz}")
        print("Explanation: " + explain_spec(spec))
        print("Next runs:")
        if not next_runs:
            print("  (no future matches found in the search window)")
        else:
            for dt in next_runs:
                if args.dst_warnings and is_dst_quirky(dt, tz):
                    print(f"  - {dt.strftime('%Y-%m-%d %H:%M %Z')}  [DST warning: may skip or repeat]")
                else:
                    print(f"  - {dt.strftime('%Y-%m-%d %H:%M %Z')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
