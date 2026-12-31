#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: cron_explain.py, a crontab parser, explainer, and DST-aware
next-run simulator CLI.

PURPOSE & SCOPE
- Implement "cron-explain": parse cron expressions or crontab/cron.d files, produce a
  human-readable explanation of each schedule, simulate the next N fire times in a target
  timezone (including DST gap handling), optionally flag duplicate commands, and emit text or
  JSON. Fully type-annotated, self-contained, Python 3.12+ (uses datetime.UTC).
- Shebang (first line above the docstring): the Termux env path
  /data/data/com.termux/files/usr/bin/env followed by "python".
- Third-party dep: loguru. At import time call logger.remove() then
  logger.add(sys.stderr, level=os.environ.get("LOGURU_LEVEL", "INFO"), format=...) with the
  exact format "<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}
  </level>". No log records are emitted during normal operation.
- Stdlib: argparse, contextlib, dataclasses, datetime (UTC, datetime, timedelta), json, os,
  pathlib.Path, sys, zoneinfo (ZoneInfo, ZoneInfoNotFoundError).

PUBLIC INTERFACE (exact top-level names)
- MACRO_MAP: dict mapping "@yearly" and "@annually" to "0 0 1 1 *", "@monthly" to "0 0 1 * *",
  "@weekly" to "0 0 * * 0", "@daily" and "@midnight" to "0 0 * * *", "@hourly" to "0 * * * *".
- MONTH_NAMES: {"jan":1 ... "dec":12}; DOW_NAMES: {"sun":0 ... "sat":6}.
- @dataclasses.dataclass(frozen=True) CronSpec with fields minutes: set[int], hours: set[int],
  days_of_month: set[int], months: set[int], days_of_week: set[int], dom_restricted: bool,
  dow_restricted: bool, raw_expression: str, user: str = "root", command: str = "",
  source_file: str = "stdin", line_number: int = 1, macro_name: str | None = None.
- @dataclasses.dataclass(frozen=True) RunInstance: at: datetime, kind: str, note: str | None =
  None (kind is "normal" or "shifted").
- @dataclasses.dataclass(frozen=True) CronAnalysis: source: str, line: int, user: str,
  schedule: str, explanation: str, runs: list[RunInstance], warnings: list[str].
- def parse_field(field: str, min_val: int, max_val: int, name_map: dict[str, int] | None=None)
  -> set[int]: parse one cron field (see PARSING SEMANTICS).
- def resolve_token(token: str, min_val: int, max_val: int, name_map: dict[str, int] | None)
  -> int: resolve a single token to a number.
- def parse_cron_line(line: str, source_file: str='stdin', line_number: int=1)
  -> CronSpec | None: parse one crontab line; None for blank lines, comments, and "VAR=..."
  assignments (unless the line starts with "@").
- def explain_cron(spec: CronSpec) -> str; def explain_field_vals(vals: set[int], min_v: int,
  max_v: int, label: str) -> str; def set_to_str(vals: set[int]) -> str.
- def matches_spec(dt: datetime, spec: CronSpec) -> bool.
- def compute_next_runs(spec: CronSpec, tz: ZoneInfo, start_after: datetime, n: int=5)
  -> tuple[list[RunInstance], list[str]].
- def analyze_overlaps(specs: list[CronSpec], default_duration_minutes: int=30) -> list[str].
- def discover_sources(file_path: str | None) -> list[tuple[str, int, str]].
- def build_parser() -> argparse.ArgumentParser; def main(argv: list[str] | None=None) -> None.

PARSING SEMANTICS
- parse_field: "*" -> full range min..max inclusive. Otherwise split on ","; each part may carry
  "/step" (non-integer step -> ValueError f"Invalid step value '{step_str}' in field '{field}'").
  A part of "*" spans the full range; "a-b" spans a..b, wrapping when a > b (e.g. 5-2 gives
  [5..max] then [min..2] concatenated); a bare token is one value. The step selects by POSITION
  in the sub-range: keep elements whose enumerate index i satisfies i % step == 0.
- resolve_token: try the lowercased token in name_map; else int(token) must satisfy
  min_val <= val <= max_val, except dow 7 maps to 0 (only when min 0/max 6). Errors: out of
  range -> ValueError f"Value {val} out of range [{min_val}, {max_val}]"; if a name_map is
  present, ANY ValueError (bad int or out of range) is re-raised as f"Invalid token '{token}'"
  chained from the original; without a name_map the original ValueError propagates.
- parse_cron_line: strip; skip blank/comment/assignment lines. "@reboot [cmd]" returns a CronSpec
  with minutes={0}, hours={0}, days_of_month={1}, months={1}, days_of_week=0..6, both restricted
  flags False, raw_expression="@reboot", macro_name="@reboot". Other known macros are expanded
  via MACRO_MAP (keeping any trailing command text); unknown macro -> ValueError
  f"Unknown cron macro: {macro}". Then split(None, 5): fewer than 5 fields -> ValueError
  f"Malformed cron line (less than 5 fields): '{line}'". Field order: minute 0-59, hour 0-23,
  day-of-month 1-31, month 1-12 (names via MONTH_NAMES), day-of-week 0-6 (names via DOW_NAMES);
  tokens[5] (rest of line) is the command; user is always "root". dom_restricted /
  dow_restricted are True when the respective field is not "*". A dow value of 7 is normalized
  to 0. raw_expression is the five fields joined by single spaces.

EXPLANATION & SIMULATION
- set_to_str: sorted values collapsed into "a-b" runs (or single values) joined by ","; empty
  set -> "none". explain_field_vals returns f"every {label}" when the set covers the whole
  min..max range, else set_to_str.
- explain_cron: "@reboot" -> "Runs once at startup / system boot." Otherwise join with ", ":
  f"Minutes: {explain_field_vals(minutes,0,59,'minute')}", f"Hours:
  {explain_field_vals(hours,0,23,'hour')}", a day clause, f"Months: {set_to_str(months)}". Day
  clause: both restricted -> f"Days of month {dom} OR days of week {dow}" (Vixie OR semantics);
  only dom -> f"Days of month: {dom}"; only dow -> f"Days of week: {dow}"; neither -> "Every
  day".
- matches_spec: minute, hour and month must match; day-of-week uses cron numbering
  cron_dow = (dt.weekday() + 1) % 7; day-of-month matches dt.day. When both dom and dow are
  restricted the day matches if EITHER matches; otherwise the restricted one (or always) rules.
- compute_next_runs: naive start_after is treated as UTC; convert to tz; start at the next whole
  minute; iterate minute by minute up to n runs or a 730-day horizon. For each wall-clock
  minute, build candidate = datetime(y,m,d,h,min, tzinfo=tz), round-trip
  candidate.astimezone(UTC).astimezone(tz); if the round trip shifts the wall time the minute
  is a DST gap: append RunInstance(kind="shifted", note="DST gap (spring forward); Vixie cron
  runs once during catch-up") regardless of schedule match. Otherwise append
  RunInstance(kind="normal") only when matches_spec holds. After the loop, if any run note
  contains "fall back", append the warning "Ambiguous time encountered due to DST fall back."
- analyze_overlaps: for each pair, equal non-empty commands yield the warning
  f"Potential overlap: duplicate command '{cmd}' in lines {i} and {j}" (line numbers of the two
  specs). The duration parameter is accepted but does not affect output.
- discover_sources: with a file path, raise FileNotFoundError(f"File not found: {path}") if
  missing; if the path contains "cron.d" and (st_mode & 0o777) != 0o644, print to stderr
  f"Warning: {file_path} has permissions {oct(mode)}, expected 0644"; read UTF-8 lines as
  (path, 1-based index, line). Without a path, read sys.stdin as ("stdin", index, line).

CLI SURFACE
- parser description "Advanced Crontab Explainer & DST Simulator". Positional expression
  (nargs="?", default None, help "Cron expression string (e.g., '*/5 9-17 * * MON-FRI')").
  -f/--file (default None, "Path to crontab or cron.d file"); -t/--tz (default "UTC", "Target
  timezone (e.g., America/Toronto, Europe/London)"); -n/--next (int, default 5, "Number of next
  runs to compute"); -d/--dst-warnings (store_true, "Enable strict DST gap/fold analysis");
  -o/--overlaps (store_true, "Check for overlapping job executions"); -m/--min-duration
  (default "30m", "Assumed job duration for overlap analysis"); -j/--json (dest="json",
  store_true, "Output results in JSON format"). -d and -m are accepted for compatibility and do
  not change behavior.
- main(argv=None): ZoneInfo(args.tz) failure -> stderr f"Error: Timezone '{args.tz}' not
  found." and exit 2. Input: the positional expression as ("cli", 1, expression) if given, else
  discover_sources(args.file); any read exception -> stderr f"Error reading sources: {e}" and
  exit 1. Parse each line; a parse failure prints f"Parser error in {source}:{n}: {e}" to
  stderr and continues. Build one CronAnalysis per spec using
  compute_next_runs(spec, tz, datetime.now(tz), n=args.next).
- Text output per analysis: f"=== Source: {source}:{line} ({user}) ===", f"Schedule:
  {schedule}" (three spaces after the colon), f"Explain:    {explanation}" (four spaces),
  "Next Runs:", then per run f"  - {at.isoformat()} ({kind})[{note}]" with " [{note}]" only
  when a note exists, then f"Warnings:   {', '.join(warnings)}" when warnings exist, then a
  blank line.
- JSON output (-j): print json.dumps of a list of objects with keys "source", "line", "user",
  "schedule", "explanation", "runs" (each {"at": isoformat, "kind", "note"}), "warnings",
  using indent=2.
- Overlap warnings (from -o) only influence the exit status; they are never printed.
- Exit codes: 0 normal; 1 source read error; 2 unknown timezone; 3 when any DST warning or
  overlap warning was produced. The __main__ guard runs raise SystemExit(main()).

EDGE CASES & NON-FUNCTIONAL
- Blank lines, "#" comments, and "NAME=VALUE" lines are skipped silently; "@..." lines with an
  "=" are still parsed as macros.
- Files are read as UTF-8; stdin is read line by line.
- Deterministic simulation bounded by a 730-day horizon so unsatisfiable specs terminate.
- Missing loguru is a hard ImportError at startup (no fallback)."""

from __future__ import annotations
import argparse
import contextlib
import dataclasses
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from loguru import logger


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)


@dataclasses.dataclass(frozen=True)
class CronSpec:
    minutes: set[int]
    hours: set[int]
    days_of_month: set[int]
    months: set[int]
    days_of_week: set[int]
    dom_restricted: bool
    dow_restricted: bool
    raw_expression: str
    user: str = "root"
    command: str = ""
    source_file: str = "stdin"
    line_number: int = 1
    macro_name: str | None = None


@dataclasses.dataclass(frozen=True)
class RunInstance:
    at: datetime
    kind: str
    note: str | None = None


@dataclasses.dataclass(frozen=True)
class CronAnalysis:
    source: str
    line: int
    user: str
    schedule: str
    explanation: str
    runs: list[RunInstance]
    warnings: list[str]


MACRO_MAP: dict[str, str] = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}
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


def parse_field(field: str, min_val: int, max_val: int, name_map: dict[str, int] | None = None) -> set[int]:
    """Parses a single cron field with ranges, steps, and lists."""
    results: set[int] = set()
    if field == "*":
        return set(range(min_val, max_val + 1))
    parts = field.split(",")
    for part in parts:
        step = 1
        if "/" in part:
            part, step_str = part.split("/", 1)
            try:
                step = int(step_str)
            except ValueError as e:
                msg = f"Invalid step value '{step_str}' in field '{field}'"
                raise ValueError(msg) from e
        if part == "*":
            sub_range = range(min_val, max_val + 1)
        elif "-" in part:
            start_str, end_str = part.split("-", 1)
            start = resolve_token(start_str, min_val, max_val, name_map)
            end = resolve_token(end_str, min_val, max_val, name_map)
            if start > end:
                sub_range = list(range(start, max_val + 1)) + list(range(min_val, end + 1))
            else:
                sub_range = range(start, end + 1)
        else:
            val = resolve_token(part, min_val, max_val, name_map)
            sub_range = [val]
        for i, val in enumerate(sub_range):
            if i % step == 0:
                results.add(val)
    return results


def resolve_token(token: str, min_val: int, max_val: int, name_map: dict[str, int] | None) -> int:
    "Resolve token."
    token_lower = token.lower()
    if name_map and token_lower in name_map:
        return name_map[token_lower]
    try:
        val = int(token)
        if not (min_val <= val <= max_val):
            if max_val == 6 and min_val == 0 and val == 7:
                return 0
            msg = f"Value {val} out of range [{min_val}, {max_val}]"
            raise ValueError(msg)
        return val
    except ValueError as e:
        if name_map:
            msg = f"Invalid token '{token}'"
            raise ValueError(msg) from e
        raise


def parse_cron_line(line: str, source_file: str = "stdin", line_number: int = 1) -> CronSpec | None:
    "Parse cron line."
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if "=" in line and not line.startswith("@"):
        return None
    macro_name = None
    if line.startswith("@"):
        parts = line.split(None, 1)
        macro = parts[0].lower()
        if macro == "@reboot":
            cmd = parts[1] if len(parts) > 1 else ""
            return CronSpec(
                minutes={0},
                hours={0},
                days_of_month={1},
                months={1},
                days_of_week=set(range(7)),
                dom_restricted=False,
                dow_restricted=False,
                raw_expression=macro,
                user="root",
                command=cmd,
                source_file=source_file,
                line_number=line_number,
                macro_name="@reboot",
            )
        if macro in MACRO_MAP:
            line = MACRO_MAP[macro] + (" " + parts[1] if len(parts) > 1 else "")
            macro_name = macro
        else:
            msg = f"Unknown cron macro: {macro}"
            raise ValueError(msg)
    tokens = line.split(None, 5)
    if len(tokens) < 5:
        msg = f"Malformed cron line (less than 5 fields): '{line}'"
        raise ValueError(msg)
    min_s, hour_s, dom_s, mon_s, dow_s = tokens[:5]
    command = tokens[5] if len(tokens) > 5 else ""
    user = "root"
    if len(tokens) == 6:
        pass
    minutes = parse_field(min_s, 0, 59)
    hours = parse_field(hour_s, 0, 23)
    dom_restricted = dom_s != "*"
    days_of_month = parse_field(dom_s, 1, 31)
    months = parse_field(mon_s, 1, 12, MONTH_NAMES)
    dow_restricted = dow_s != "*"
    days_of_week = parse_field(dow_s, 0, 6, DOW_NAMES)
    if 7 in days_of_week:
        days_of_week.remove(7)
        days_of_week.add(0)
    raw = f"{min_s} {hour_s} {dom_s} {mon_s} {dow_s}"
    return CronSpec(
        minutes=minutes,
        hours=hours,
        days_of_month=days_of_month,
        months=months,
        days_of_week=days_of_week,
        dom_restricted=dom_restricted,
        dow_restricted=dow_restricted,
        raw_expression=raw,
        user=user,
        command=command,
        source_file=source_file,
        line_number=line_number,
        macro_name=macro_name,
    )


def explain_cron(spec: CronSpec) -> str:
    "Explain cron."
    if spec.macro_name == "@reboot":
        return "Runs once at startup / system boot."
    parts = []
    parts.append(f"Minutes: {explain_field_vals(spec.minutes, 0, 59, 'minute')}")
    parts.append(f"Hours: {explain_field_vals(spec.hours, 0, 23, 'hour')}")
    if spec.dom_restricted and spec.dow_restricted:
        parts.append(f"Days of month {set_to_str(spec.days_of_month)} OR days of week {set_to_str(spec.days_of_week)}")
    elif spec.dom_restricted:
        parts.append(f"Days of month: {set_to_str(spec.days_of_month)}")
    elif spec.dow_restricted:
        parts.append(f"Days of week: {set_to_str(spec.days_of_week)}")
    else:
        parts.append("Every day")
    parts.append(f"Months: {set_to_str(spec.months)}")
    return ", ".join(parts)


def explain_field_vals(vals: set[int], min_v: int, max_v: int, label: str) -> str:
    "Explain field vals."
    if len(vals) == (max_v - min_v + 1):
        return f"every {label}"
    return set_to_str(vals)


def set_to_str(vals: set[int]) -> str:
    "Set to str."
    sorted_v = sorted(vals)
    if not sorted_v:
        return "none"
    ranges = []
    start = prev = sorted_v[0]
    for v in sorted_v[1:]:
        if v == prev + 1:
            prev = v
        else:
            ranges.append(f"{start}-{prev}" if start != prev else str(start))
            start = prev = v
    ranges.append(f"{start}-{prev}" if start != prev else str(start))
    return ",".join(ranges)


def matches_spec(dt: datetime, spec: CronSpec) -> bool:
    if dt.minute not in spec.minutes:
        return False
    if dt.hour not in spec.hours:
        return False
    if dt.month not in spec.months:
        return False
    dom_match = dt.day in spec.days_of_month
    dow_match = dt.weekday() in spec.days_of_week
    cron_dow = (dt.weekday() + 1) % 7
    dow_match = cron_dow in spec.days_of_week
    if spec.dom_restricted and spec.dow_restricted:
        return dom_match or dow_match
    elif spec.dom_restricted:
        return dom_match
    elif spec.dow_restricted:
        return dow_match
    return True


def compute_next_runs(
    spec: CronSpec, tz: ZoneInfo, start_after: datetime, n: int = 5
) -> tuple[list[RunInstance], list[str]]:
    "Compute next runs."
    runs: list[RunInstance] = []
    warnings: list[str] = []
    if start_after.tzinfo is None:
        start_after = start_after.replace(tzinfo=UTC)
    local_start = start_after.astimezone(tz)
    current = local_start.replace(second=0, microsecond=0) + timedelta(minutes=1)
    horizon = current + timedelta(days=730)
    checked_days: set[str] = set()
    while len(runs) < n and current < horizon:
        naive_dt = current.replace(tzinfo=None)
        with contextlib.suppress(Exception):
            (naive_dt.replace(tzinfo=tz, fold=0) if hasattr(datetime, "fold") else naive_dt.replace(tzinfo=tz))
        try:
            candidate = datetime(naive_dt.year, naive_dt.month, naive_dt.day, naive_dt.hour, naive_dt.minute, tzinfo=tz)
            rt = candidate.astimezone(UTC).astimezone(tz).replace(tzinfo=None)
            is_gap = rt != naive_dt
        except Exception:
            is_gap = True
            candidate = None
        day_str = current.strftime("%Y-%m-%d")
        if day_str not in checked_days:
            checked_days.add(day_str)
        if candidate and not is_gap:
            if matches_spec(candidate, spec):
                runs.append(RunInstance(at=candidate, kind="normal"))
        elif is_gap and candidate:
            runs.append(
                RunInstance(
                    at=candidate, kind="shifted", note="DST gap (spring forward); Vixie cron runs once during catch-up"
                )
            )
        current += timedelta(minutes=1)
    for run in runs:
        run.at.strftime("%Y-%m-%d")
    if any("fall back" in (r.note or "") for r in runs):
        warnings.append("Ambiguous time encountered due to DST fall back.")
    return runs, warnings


def analyze_overlaps(specs: list[CronSpec], default_duration_minutes: int = 30) -> list[str]:
    """Analyze overlaps."""
    warnings = []
    if len(specs) < 2:
        return warnings
    for i in range(len(specs)):
        for j in range(i + 1, len(specs)):
            if specs[i].command and specs[i].command == specs[j].command:
                warnings.append(
                    f"Potential overlap: duplicate command '{specs[i].command}' in lines {specs[i].line_number} and {specs[j].line_number}"
                )
    return warnings


def discover_sources(file_path: str | None) -> list[tuple[str, int, str]]:
    "Discover sources."
    lines = []
    if file_path:
        if not Path(file_path).exists():
            msg = f"File not found: {file_path}"
            raise FileNotFoundError(msg)
        if "cron.d" in file_path:
            stat = os.stat(file_path)
            mode = stat.st_mode & 0o777
            if mode != 0o644:
                print(f"Warning: {file_path} has permissions {oct(mode)}, expected 0644", file=sys.stderr)
        with open(file_path, "r", encoding="utf-8") as f:
            for idx, line in enumerate(f, 1):
                lines.append((file_path, idx, line))
    else:
        for idx, line in enumerate(sys.stdin, 1):
            lines.append(("stdin", idx, line))
    return lines


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(description="Advanced Crontab Explainer & DST Simulator")
    parser.add_argument(
        "expression", nargs="?", default=None, help="Cron expression string (e.g., '*/5 9-17 * * MON-FRI')"
    )
    parser.add_argument("-f", "--file", default=None, help="Path to crontab or cron.d file")
    parser.add_argument("-t", "--tz", default="UTC", help="Target timezone (e.g., America/Toronto, Europe/London)")
    parser.add_argument("-n", "--next", type=int, default=5, help="Number of next runs to compute")
    parser.add_argument("-d", "--dst-warnings", action="store_true", help="Enable strict DST gap/fold analysis")
    parser.add_argument("-o", "--overlaps", action="store_true", help="Check for overlapping job executions")
    parser.add_argument("-m", "--min-duration", default="30m", help="Assumed job duration for overlap analysis")
    parser.add_argument("-j", "--json", dest="json", action="store_true", help="Output results in JSON format")
    return parser


def main(argv: list[str] | None = None) -> None:
    "Run the command-line interface."
    args = build_parser().parse_args(argv)
    try:
        tz_info = ZoneInfo(args.tz)
    except ZoneInfoNotFoundError:
        print(f"Error: Timezone '{args.tz}' not found.", file=sys.stderr)
        sys.exit(2)
    raw_lines = []
    if args.expression:
        raw_lines.append(("cli", 1, args.expression))
    else:
        try:
            raw_lines = discover_sources(args.file)
        except Exception as e:
            print(f"Error reading sources: {e}", file=sys.stderr)
            sys.exit(1)
    specs: list[CronSpec] = []
    for source, line_num, text in raw_lines:
        try:
            spec = parse_cron_line(text, source_file=source, line_number=line_num)
            if spec:
                specs.append(spec)
        except Exception as e:
            print(f"Parser error in {source}:{line_num}: {e}", file=sys.stderr)
    all_analyses = []
    has_warnings = False
    for spec in specs:
        explanation = explain_cron(spec)
        runs, warnings = compute_next_runs(spec, tz_info, datetime.now(tz_info), n=args.next)
        if warnings:
            has_warnings = True
        all_analyses.append(
            CronAnalysis(
                source=spec.source_file,
                line=spec.line_number,
                user=spec.user,
                schedule=spec.raw_expression,
                explanation=explanation,
                runs=runs,
                warnings=warnings,
            )
        )
    if args.overlaps:
        overlap_warns = analyze_overlaps(specs)
        if overlap_warns:
            has_warnings = True
    if args.json:
        output_data = []
        for a in all_analyses:
            output_data.append({
                "source": a.source,
                "line": a.line,
                "user": a.user,
                "schedule": a.schedule,
                "explanation": a.explanation,
                "runs": [{"at": r.at.isoformat(), "kind": r.kind, "note": r.note} for r in a.runs],
                "warnings": a.warnings,
            })
        print(json.dumps(output_data, indent=2))
    else:
        for a in all_analyses:
            print(f"=== Source: {a.source}:{a.line} ({a.user}) ===")
            print(f"Schedule:   {a.schedule}")
            print(f"Explain:    {a.explanation}")
            print("Next Runs:")
            for r in a.runs:
                note_str = f" [{r.note}]" if r.note else ""
                print(f"  - {r.at.isoformat()} ({r.kind}){note_str}")
            if a.warnings:
                print(f"Warnings:   {', '.join(a.warnings)}")
            print()
    if has_warnings:
        sys.exit(3)
    sys.exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
