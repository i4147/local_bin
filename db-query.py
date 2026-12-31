#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: db-query.py, a CLI ("db-query") that runs
named SQL shortcuts (*.sql files with comment-based metadata) or ad-hoc SQL
against sqlite/duckdb/SQLAlchemy server databases with typed bound
parameters, a sqlglot-backed write guard, row caps and table/json/csv/
markdown rendering.

PURPOSE & SCOPE
- Query files live in a directory (default ./queries, configurable via
  db-query.toml [queries] directory); each *.sql file may carry metadata in
  SQL comments: "-- name: X", "-- desc: ...", "-- param: NAME TYPE =
  DEFAULT", "-- col: NAME | label: ... | fmt: ...".
- Hard top-level dependency: sqlalchemy (create_engine, text). Optional:
  sqlglot (write guard + LIMIT injection; module degrades to sqlglot=None).
  duckdb is imported inside the database context manager and is required at
  that point (default engine is in-memory DuckDB).
- Shebang '#!/data/data/com.termux/files/usr/bin/env python'; Python 3.11+.

CLI SURFACE (argparse, prog="db-query", description "Run named SQL
shortcuts or ad-hoc SQL.")
- Positional: command (nargs="?", help "query name, SQL, or
  list/run/explain/init"); arguments (nargs="*", help "NAME=VALUE
  parameters; run accepts a file path").
- -c/--config (default "db-query.toml"); -u/--url ("Database URL
  (overrides config)"); -d/--dialect ("SQL dialect for parsing, e.g.
  postgres, mysql, sqlite, duckdb"); -f/--format (choices table|json|csv|
  markdown, default table); -o/--out ("Write output to a file");
  -s/--set (dest="sets", repeatable, metavar NAME=VALUE); -l/--limit
  (int, default 1000, help "Maximum rows to display; 0 disables the cap");
  -w/--write ("Allow parsed write statements"); -F/--force ("Acknowledge
  that parse failures skip SQL checks"); -t/--timeout (float, "Query
  timeout in seconds"); -T/--tz ("Display timezone: UTC or an offset such
  as +02:00"); -S/--show-url ("Print the configured URL with its password
  masked").
- Exit codes: 0 success; 2 usage/config errors (ValueError,
  FileNotFoundError, FileExistsError, RuntimeError) printed as
  "db-query: error: <exc>" on stderr; 1 any other failure printed as
  "db-query: query failed: <exc>"; no command -> print_help and 2.

FUNCTIONAL REQUIREMENTS
- command "init": create queries/ directory, db-query.toml containing
  '[queries]\ndirectory = "queries"\n\n' plus three comment lines
  ("# Set a server URL using an environment variable, for example:",
  "# [database]", '# url = "${DATABASE_URL}"'), and
  queries/monthly-churn.sql with this exact sample content:
  -- name: monthly-churn
  -- desc: Monthly churn by plan
  -- param: start_date date = date_trunc('month', current_date - interval
  '1 month')
  -- param: plan string = '%'
  -- col: month | label: Month
  -- col: customers | fmt: integer
  select date_trunc('month', cancelled_at) as month,
         count(distinct customer_id) as customers
  from cancellations
  where cancelled_at >= :start_date and plan like :plan
  group by 1 order by 1;
  Refuse with FileExistsError "db-query.toml or
  queries/monthly-churn.sql already exists." when either exists; on
  success print "Created db-query.toml and queries/monthly-churn.sql".
- Config: db-query.toml parsed with tomllib (missing -> {}); query
  directory defaults to "queries", resolved relative to the config file's
  parent when not absolute; database URL from [database] url, overridden
  by -u; ${NAME} placeholders expanded from the environment (unset var ->
  ValueError "Environment variable <name> is not set"). No URL means
  in-memory DuckDB.
- -S/--show-url prints mask_url(url), or "(default: in-memory DuckDB)"
  when no URL, and exits 0 if no command was given.
- command "list": one line per query: "<name><desc><params>" where desc is
  " <emdash> <description>" (emdash = chr(8212), only when a description
  exists) and params is " (name:type[=default], ...)" when any.
- command "run"/"explain": first argument is a SQL file path (when it is
  an existing file) or a query name; remaining arguments plus -s are
  NAME=VALUE parameters; missing target -> ValueError "Query or SQL file
  not found: <target>"; empty arguments -> ValueError "<mode> requires a
  query name or SQL file path".
- Any other non-empty command that is not a known query name is treated as
  ad-hoc SQL (QuerySpec named "adhoc"); a known query name runs that
  query.
- Dialect: -d wins; else postgres/mysql/sqlite by URL scheme prefix,
  default duckdb.
- explain mode: print "SQL:", the guarded SQL, a blank line,
  "Parameters:" and json.dumps({name: str(value)}, indent=2); then open
  the database and run "EXPLAIN " + guarded SQL (trailing ";" stripped)
  with max_rows=100, printing each row's values space-joined via
  display_value; return 0.
- Normal mode: when a row cap applies (limit > 0, SQL parsed, no LIMIT in
  the query), first run "SELECT COUNT(*) FROM (<sql without trailing ;>)
  AS _db_query_count" (failure -> stderr warning "Warning: could not
  count total rows: <exc>", total stays None), then fetch limit + 1 rows
  to detect truncation and trim to limit. Output via render_result to
  stdout, or to -o path (output plus trailing newline when non-empty).
  Footer when capped: "Showing <n> of <total> rows (use --limit 0 for no
  cap)." or, when the count failed but truncation was detected, "Showing
  at least <n> rows (use --limit 0 for no cap)."

PUBLIC INTERFACE
- @dataclass ParamSpec: name: str, type: str = "string", default:
  str | None = None.
- @dataclass QuerySpec: name: str, sql: str, path: Path | None = None,
  description: str = "", params: dict[str, ParamSpec] = field(
  default_factory=dict), columns: dict[str, dict[str, str]] = field(
  default_factory=dict).
- @dataclass GuardResult: sql: str, parsed: bool, has_limit: bool.
- PARAM_RE = re.compile(r"^\s*--\s*param:\s*([A-Za-z_]\w*)\s+([A-Za-z_]
  \w*)(?:\s*=\s*(.*?))?\s*$", re.IGNORECASE); COL_RE = re.compile(
  r"^\s*--\s*col:\s*([A-Za-z_]\w*)(.*)$", re.IGNORECASE).
- WRITE_NODE_NAMES = {"Insert","Update","Delete","Drop","Create","Alter",
  "TruncateTable","Grant","Revoke","Merge","Command"}.
- parse_query_file(path) -> QuerySpec: name defaults to file stem; scans
  lines starting with "--" for the metadata comments; -- col: metadata is
  the remainder split on "|", each "key: value" pair stored with the key
  lowercased and both sides stripped.
- discover_queries(directory) -> dict[name, QuerySpec]: sorted recursive
  *.sql discovery; duplicate names -> ValueError "Duplicate query name
  <name!r>: <path>"; missing directory -> {}.
- coerce_value(value: str, type_name: str) -> Any: str/string/text ->
  passthrough; int/integer -> int; float/real/double -> float;
  decimal/numeric -> decimal.Decimal; bool/boolean -> true/1/yes/on and
  false/0/no/off (else ValueError "Expected a boolean, got <value!r>");
  date -> dt.date.fromisoformat; datetime/timestamp ->
  dt.datetime.fromisoformat then normalize_datetime; unknown types
  passthrough.
- normalize_datetime(value) -> datetime: naive values get UTC attached,
  then converted to UTC.
- evaluate_default(default: str, type_name: str) -> Any: quoted literals
  ('...' or "...") are unquoted (doubled quotes unescaped) and coerced;
  "true"/"false" coerced; "null" -> None; the expression
  date_trunc('month', current_date - interval 'N month[s]?') with a date
  type evaluates to the first day of the month N months back; anything
  else is coerced, and failure raises ValueError "Unsupported default
  <default!r> for type <type!r>; use a literal or provide the parameter
  explicitly."
- parse_assignments(items) -> dict[str, str]: NAME=VALUE split on first
  "="; missing "=" -> ValueError "Expected NAME=VALUE, got <item!r>";
  name not matching [A-Za-z_]\w* -> ValueError "Invalid parameter name
  <name!r>".
- resolve_params(query, assignments, sql) -> dict[str, Any]: binds are the
  :names actually used in the SQL; assignments naming neither a declared
  param nor a used bind -> ValueError "Unknown parameter(s): <sorted,
  comma-joined>"; each used bind takes its assignment (coerced by the
  declared type, default type "string"), else its evaluated default, else
  ValueError "Missing required parameter: <name>".
- named_parameters(sql) -> set[str]: single-pass state machine that finds
  :name binds while skipping single/double/backtick-quoted strings (with
  backslash escapes and doubled quotes), [bracket] identifiers, -- and #
  line comments, /* */ block comments, and $tag$ dollar-quoted strings
  (tag regex \$[A-Za-z_0-9]*\$); "::" casts are not binds; identifier
  regex [A-Za-z_]\w*.
- translate_named_binds(sql, prefix="$") -> str: same scanner, rewrites
  each :name bind outside quoted/commented text to prefix + name and
  leaves every other byte of the SQL verbatim.
- guard_sql(sql, dialect, write, force, limit) -> GuardResult: requires
  sqlglot (RuntimeError "sqlglot is required. Install it with: pip
  install sqlglot"); sqlglot.parse(read=dialect or None) must yield
  exactly one statement (ValueError "A query file must contain exactly
  one SQL statement."); parse failure prints a stderr warning ("Warning:
  SQL could not be parsed; safety checks and limit injection were skipped
  (<exc>). Use --force to explicitly acknowledge this.") and returns
  GuardResult(sql, False, False); the force flag is accepted but does not
  change the outcome. Without --write, walking the tree and finding a node
  whose type name is in WRITE_NODE_NAMES raises ValueError "Refusing
  <Node> statement without --write.". has_limit is true when the root is a
  sqlglot Select with a "limit" arg; when limit > 0, the root is a Select
  and it has no LIMIT, return the SQL with trailing ";" stripped and
  "\nLIMIT <n>" appended (parsed True, has_limit False), preserving all
  original formatting.
- sqlite_path(url): "sqlite://" and "sqlite:///:memory:" -> ":memory:";
  "sqlite:////rest" -> "/rest"; "sqlite:///rest" -> "rest"; else
  ValueError "Expected a sqlite:///... URL". duckdb_path analogous for
  duckdb:// (ValueError "Expected a duckdb:///... URL").
- class Database: __init__(url: str | None, timeout: float | None = None)
  sets kind = "duckdb" when url is None else the scheme prefix before ":"
  lowercased; __enter__ imports duckdb, then: sqlite ->
  sqlite3.connect(path, timeout=timeout or 5) and, when timeout is set, a
  progress handler (checked every 1000 vm steps) that returns 1 once
  time.monotonic() passes the deadline; duckdb -> duckdb.connect(path or
  ":memory:") and, when timeout is set, a daemon threading.Timer that
  calls connection.interrupt; anything else -> SQLAlchemy
  create_engine(url, pool_pre_ping=True), a connection with
  execution_options(stream_results=True), an explicit begun transaction,
  and for postgres* URLs with a timeout "SET LOCAL statement_timeout =
  '<int(timeout*1000)>ms'" via exec_driver_sql. __exit__ commits the
  transaction on success, rolls back on exception, cancels the timer,
  closes the connection and disposes the engine. run(sql, params,
  max_rows=0) -> (columns, list[tuple]): only parameters that are binds in
  the SQL are passed; sqlite executes the SQL directly; duckdb executes
  translate_named_binds(sql, "$"); servers execute sqlalchemy text(sql);
  rows fetched with fetchmany(max_rows) when max_rows else fetchall.
- display_value(value, tz=None) -> str: None -> chr(8709) (empty-set
  symbol); datetime -> normalized to UTC (then converted to tz when
  given), isoformat with "+00:00" replaced by "Z"; date/time ->
  isoformat; Decimal/int (non-bool)/float -> thousands-separated
  f"{value:,}"; bytes -> UTF-8 decode with replacement; else str().
- json_value(value, tz=None) -> Any: same datetime/date/time rules;
  Decimal -> str; bytes -> decoded string; other values unchanged (None
  stays None).
- char_width(text) -> int: 0 for combining characters (unicodedata.
  combining), 2 for east_asian_width in {W, F}, else 1.
- render_table(columns, rows, spec, tz=None) -> str: labels from
  spec.columns[col]["label"] or the column name; column widths are the
  max char_width over label and rendered cells; header joined with
  " | ", separator row of dashes joined with "-+-"; a column is
  right-aligned when its "fmt" metadata is integer/number/numeric/decimal
  or any non-bool int/float/Decimal value appears in it; None cells are
  wrapped in ANSI dim codes chr(27)+"[2m" ... chr(27)+"[0m" only when
  sys.stdout.isatty().
- render_result(output_format, columns, rows, spec, tz=None) -> str:
  json -> json.dumps list of {column: json_value} dicts (indent 2,
  ensure_ascii=False); csv -> csv.writer output with header row and
  display_value cells (None -> ""), trailing newline stripped; markdown
  -> label header, "---" separator row, cells with "|" escaped as "\|";
  anything else -> render_table.
- init_project() -> None; load_config(path) -> dict; expand_env(value) ->
  str; mask_url(url) -> str (password replaced with "***", URL otherwise
  reconstructed; unchanged when no password); parse_timezone(value) -> dt.
  timezone.utc for "UTC"/"Z" (case-insensitive), None for empty, fixed
  offsets matching ([+-])HH:?MM, else ValueError "Timezone must be UTC or
  an offset such as +02:00"; make_parser() -> ArgumentParser;
  main(argv=None) -> int.

ARCHITECTURE & ALGORITHMS
- stdlib: argparse, csv, dataclasses, datetime as dt, decimal,
  fnmatch.translate (for the _scandir_glob helper), io.StringIO, json, os,
  pathlib, re, sqlite3, sys, threading, time, unicodedata, tomllib
  (inside load_config).
- _scandir_glob(root, pattern, *, recursive=False) -> Iterator[Path]:
  os.scandir-based drop-in for Path.glob/rglob with identical semantics
  (*, ?, [...], whole-component **, dotfiles matched, ** never descends
  into symlinked directories); absolute patterns raise
  NotImplementedError("Non-relative patterns are unsupported"); used only
  for recursive *.sql discovery.
- The SQL scanner (named_parameters / translate_named_binds) is the
  security-relevant core: identical state machines, one collecting bind
  names, one rewriting; both must treat quoted strings, comments and
  dollar-quoted bodies as opaque.
- Row-cap flow: count query wraps the user SQL (original, un-LIMITed) as a
  subquery aliased _db_query_count; the guarded SQL is fetched with cap+1
  to detect truncation without a second count.

EDGE CASES & ERROR HANDLING
- Missing config file -> empty config; missing query directory -> no
  queries; unparseable SQL -> warning + raw SQL (checks and LIMIT
  injection skipped); write statements without --write -> refusal; wrong
  number of statements in a file -> error; unknown/missing/unknown-type
  parameters -> errors listed above.
- --force exists as an explicit acknowledgment flag for parse failures and
  does not alter guard behavior.
- All user-facing errors funnel through the two except clauses in main
  (exit 2 or 1).

NON-FUNCTIONAL
- Deterministic output ordering (sorted discovery); original query file
  never rewritten (LIMIT is injected into an in-memory copy only).
- Streaming server results (stream_results=True) and fetchmany-based caps
  keep memory bounded.
- Timeouts: sqlite via progress handler, duckdb via interrupt timer,
  postgres via SET LOCAL statement_timeout.
- UTF-8 output; json uses ensure_ascii=False; display of NULL uses an
  empty-set glyph and ANSI dimming only on TTYs."""

from __future__ import annotations
import argparse
import csv
from dataclasses import dataclass, field
import datetime as dt
import decimal
from fnmatch import translate
from io import StringIO
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, Self
import unicodedata

from sqlalchemy import create_engine, text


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


try:
    import sqlglot
    from sqlglot import exp
except ImportError:
    sqlglot = None
    exp = None

# ---------- Query metadata and parameter handling ----------


@dataclass
class ParamSpec:
    name: str
    type: str = "string"
    default: str | None = None


@dataclass
class QuerySpec:
    name: str
    sql: str
    path: Path | None = None
    description: str = ""
    params: dict[str, ParamSpec] = field(default_factory=dict)
    columns: dict[str, dict[str, str]] = field(default_factory=dict)


PARAM_RE = re.compile(r"^\s*--\s*param:\s*([A-Za-z_]\w*)\s+([A-Za-z_]\w*)" r"(?:\s*=\s*(.*?))?\s*$", re.IGNORECASE)
COL_RE = re.compile(r"^\s*--\s*col:\s*([A-Za-z_]\w*)(.*)$", re.IGNORECASE)


def parse_query_file(path: Path) -> QuerySpec:
    text = path.read_text(encoding="utf-8")
    name = path.stem
    description = ""
    params: dict[str, ParamSpec] = {}
    columns: dict[str, dict[str, str]] = {}

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("--"):
            continue
        if stripped.lower().startswith("-- name:"):
            name = stripped.split(":", 1)[1].strip()
        elif stripped.lower().startswith("-- desc:"):
            description = stripped.split(":", 1)[1].strip()
        elif match := PARAM_RE.match(line):
            param_name, param_type, default = match.groups()
            params[param_name] = ParamSpec(param_name, param_type.lower(), default.strip() if default else None)
        elif match := COL_RE.match(line):
            col_name, rest = match.groups()
            metadata: dict[str, str] = {}
            for part in rest.split("|"):
                if ":" in part:
                    key, value = part.split(":", 1)
                    metadata[key.strip().lower()] = value.strip()
            columns[col_name] = metadata

    return QuerySpec(name, text, path, description, params, columns)


def discover_queries(directory: Path) -> dict[str, QuerySpec]:
    queries: dict[str, QuerySpec] = {}
    if not directory.exists():
        return queries
    for path in sorted(_scandir_glob(directory, "*.sql", recursive=True)):
        query = parse_query_file(path)
        if query.name in queries:
            msg = f"Duplicate query name {query.name!r}: {path}"
            raise ValueError(msg)
        queries[query.name] = query
    return queries


def coerce_value(value: str, type_name: str) -> Any:

    kind = type_name.lower()
    if kind in {"str", "string", "text"}:
        return value
    if kind in {"int", "integer"}:
        return int(value)
    if kind in {"float", "real", "double"}:
        return float(value)
    if kind in {"decimal", "numeric"}:
        return decimal.Decimal(value)
    if kind in {"bool", "boolean"}:
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
        msg = f"Expected a boolean, got {value!r}"
        raise ValueError(msg)
    if kind == "date":
        return dt.date.fromisoformat(value)
    if kind in {"datetime", "timestamp"}:
        parsed = dt.datetime.fromisoformat(value)
        return normalize_datetime(parsed)
    return value


def normalize_datetime(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)


def evaluate_default(default: str, type_name: str) -> Any:
    """Evaluate common literal defaults and the sample previous-month expression."""

    raw = default.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {"'", '"'}:
        raw = raw[1:-1].replace("''", "'").replace('\\"', '"')
        return coerce_value(raw, type_name)

    if raw.lower() in {"true", "false"}:
        return coerce_value(raw, type_name)
    if raw.lower() == "null":
        return None

    # Support the example: date_trunc('month', current_date - interval '1 month')
    month_expr = re.fullmatch(
        r"date_trunc\s*\(\s*'month'\s*,\s*current_date\s*" r"(?:-\s*interval\s*'(\d+)\s+months?')?\s*\)",
        raw,
        re.IGNORECASE,
    )
    if month_expr and type_name.lower() == "date":
        months_back = int(month_expr.group(1) or 0)
        today = dt.date.today()
        month_index = today.year * 12 + today.month - 1 - months_back
        return dt.date(month_index // 12, month_index % 12 + 1, 1)

    try:
        return coerce_value(raw, type_name)
    except (ValueError, decimal.InvalidOperation):
        msg = (
            f"Unsupported default {default!r} for type {type_name!r}; "
            "use a literal or provide the parameter explicitly."
        )
        raise ValueError(msg) from None


def parse_assignments(items: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            msg = f"Expected NAME=VALUE, got {item!r}"
            raise ValueError(msg)
        name, value = item.split("=", 1)
        if not re.fullmatch(r"[A-Za-z_]\w*", name):
            msg = f"Invalid parameter name {name!r}"
            raise ValueError(msg)
        result[name] = value
    return result


def resolve_params(query: QuerySpec, assignments: dict[str, str], sql: str) -> dict[str, Any]:
    used = named_parameters(sql)
    unknown = set(assignments) - (set(query.params) | used)
    if unknown:
        msg = f"Unknown parameter(s): {', '.join(sorted(unknown))}"
        raise ValueError(msg)

    values: dict[str, Any] = {}
    for name in used:
        spec = query.params.get(name)
        if name in assignments:
            value = assignments[name]
            values[name] = coerce_value(value, spec.type if spec else "string")
        elif spec and spec.default is not None:
            values[name] = evaluate_default(spec.default, spec.type)
        else:
            msg = f"Missing required parameter: {name}"
            raise ValueError(msg)

    return values


# ---------- Safe named-parameter scanning ----------


def named_parameters(sql: str) -> set[str]:
    """Find :name binds while ignoring strings, quoted identifiers and comments."""
    found: set[str] = set()
    i, n = 0, len(sql)
    state = "normal"
    dollar_tag = ""

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if state == "normal":
            if ch == "'":
                state = "single"
            elif ch == '"':
                state = "double"
            elif ch == "`":
                state = "backtick"
            elif ch == "[":
                state = "bracket"
            elif ch == "-" and nxt == "-":
                state, i = "line_comment", i + 1
            elif ch == "/" and nxt == "*":
                state, i = "block_comment", i + 1
            elif ch == "#":
                state = "line_comment"
            elif ch == "$":
                match = re.match(r"\$[A-Za-z_0-9]*\$", sql[i:])
                if match:
                    dollar_tag = match.group(0)
                    state = "dollar"
                    i += len(dollar_tag) - 1
            elif ch == ":" and nxt != ":" and (i == 0 or sql[i - 1] != ":"):
                match = re.match(r"[A-Za-z_]\w*", sql[i + 1 :])
                if match:
                    found.add(match.group(0))
                    i += len(match.group(0))
        elif state in {"single", "double", "backtick"}:
            quote = {"single": "'", "double": '"', "backtick": "`"}[state]
            if ch == quote:
                if nxt == quote:
                    i += 1
                else:
                    state = "normal"
            elif ch == "\\":
                i += 1
        elif state == "bracket":
            if ch == "]":
                state = "normal"
        elif state == "line_comment":
            if ch in "\r\n":
                state = "normal"
        elif state == "block_comment":
            if ch == "*" and nxt == "/":
                state, i = "normal", i + 1
        elif state == "dollar" and sql.startswith(dollar_tag, i):
            state = "normal"
            i += len(dollar_tag) - 1
        i += 1
    return found


def translate_named_binds(sql: str, prefix: str = "$") -> str:
    """Translate :name placeholders outside quoted text to another bind prefix."""
    output: list[str] = []
    i, n = 0, len(sql)
    state = "normal"
    dollar_tag = ""

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if state == "normal":
            if ch == "'":
                state = "single"
            elif ch == '"':
                state = "double"
            elif ch == "`":
                state = "backtick"
            elif ch == "[":
                state = "bracket"
            elif ch == "-" and nxt == "-":
                state, i = "line_comment", i + 1
            elif ch == "/" and nxt == "*":
                state, i = "block_comment", i + 1
            elif ch == "#":
                state = "line_comment"
            elif ch == "$":
                match = re.match(r"\$[A-Za-z_0-9]*\$", sql[i:])
                if match:
                    dollar_tag = match.group(0)
                    state = "dollar"
            elif ch == ":" and nxt != ":" and (i == 0 or sql[i - 1] != ":"):
                match = re.match(r"[A-Za-z_]\w*", sql[i + 1 :])
                if match:
                    output.append(prefix + match.group(0))
                    i += len(match.group(0)) + 1
                    continue
        elif state in {"single", "double", "backtick"}:
            quote = {"single": "'", "double": '"', "backtick": "`"}[state]
            if ch == quote:
                if nxt == quote:
                    output.append(ch + nxt)
                    i += 2
                    continue
                state = "normal"
            elif ch == "\\" and nxt:
                output.append(ch + nxt)
                i += 2
                continue
        elif state == "bracket":
            if ch == "]":
                state = "normal"
        elif state == "line_comment":
            if ch in "\r\n":
                state = "normal"
        elif state == "block_comment":
            if ch == "*" and nxt == "/":
                output.append("*/")
                i += 2
                state = "normal"
                continue
        elif state == "dollar" and sql.startswith(dollar_tag, i):
            output.append(dollar_tag)
            i += len(dollar_tag)
            state = "normal"
            continue

        output.append(ch)
        i += 1
    return "".join(output)


# ---------- SQL safety and row limits ----------

WRITE_NODE_NAMES: set[str] = {
    "Insert",
    "Update",
    "Delete",
    "Drop",
    "Create",
    "Alter",
    "TruncateTable",
    "Grant",
    "Revoke",
    "Merge",
    "Command",
}


@dataclass
class GuardResult:
    sql: str
    parsed: bool
    has_limit: bool


def guard_sql(sql: str, dialect: str, write: bool, force: bool, limit: int) -> GuardResult:
    if sqlglot is None:
        msg = "sqlglot is required. Install it with: pip install sqlglot"
        raise RuntimeError(msg)

    try:
        trees = sqlglot.parse(sql, read=dialect or None)
        trees = [tree for tree in trees if tree is not None]
        if len(trees) != 1:
            msg = "A query file must contain exactly one SQL statement."
            raise ValueError(msg)
        tree = trees[0]
    except Exception as exc:
        print(
            f"Warning: SQL could not be parsed; safety checks and limit injection "
            f"were skipped ({exc}). Use --force to explicitly acknowledge this.",
            file=sys.stderr,
        )
        return GuardResult(sql, False, False)

    if not write:
        for node in tree.walk():
            if type(node).__name__ in WRITE_NODE_NAMES:
                msg = f"Refusing {type(node).__name__} statement without --write."
                raise ValueError(msg)

    root = tree
    has_limit = isinstance(root, exp.Select) and root.args.get("limit") is not None
    if limit > 0 and isinstance(root, exp.Select) and not has_limit:
        # Keep the query's original formatting; only trim the terminator so LIMIT
        # can be appended. The source file itself is never rewritten.
        limited = sql.rstrip()
        if limited.endswith(";"):
            limited = limited[:-1].rstrip()
        limited += f"\nLIMIT {limit}"
        return GuardResult(limited, True, False)

    return GuardResult(sql, True, has_limit)


# ---------- Database engines ----------


def sqlite_path(url: str) -> str:
    if url in {"sqlite://", "sqlite:///:memory:"}:
        return ":memory:"
    if url.startswith("sqlite:////"):
        return "/" + url[len("sqlite:////") :]
    if url.startswith("sqlite:///"):
        return url[len("sqlite:///") :]
    msg = "Expected a sqlite:///... URL"
    raise ValueError(msg)


def duckdb_path(url: str) -> str:
    if url in {"duckdb://", "duckdb:///:memory:"}:
        return ":memory:"
    if url.startswith("duckdb:///"):
        return url[len("duckdb:///") :]
    msg = "Expected a duckdb:///... URL"
    raise ValueError(msg)


class Database:
    def __init__(self, url: str | None, timeout: float | None = None) -> None:
        self.url = url
        self.timeout = timeout
        self.kind = "duckdb" if not url else url.split(":", 1)[0].lower()
        self.connection: Any = None
        self.transaction: Any = None
        self._timer: threading.Timer | None = None

    def __enter__(self) -> Self:

        import duckdb

        if self.kind == "sqlite":
            self.connection = sqlite3.connect(sqlite_path(self.url or ""), timeout=self.timeout or 5)
            if self.timeout:
                deadline = time.monotonic() + self.timeout
                self.connection.set_progress_handler(lambda: 1 if time.monotonic() >= deadline else 0, 1000)
        elif self.kind == "duckdb":
            try:
                pass
            except ImportError:
                msg = (
                    "DuckDB is required for file queries. Install it with: "
                    "pip install 'db-query[files]' (or pip install duckdb)"
                )
                raise RuntimeError(msg) from None
            path = duckdb_path(self.url) if self.url else ":memory:"
            self.connection = duckdb.connect(path)
            if self.timeout:
                self._timer = threading.Timer(self.timeout, self.connection.interrupt)
                self._timer.daemon = True
                self._timer.start()
        else:
            try:
                pass
            except ImportError:
                msg = (
                    "SQLAlchemy is required for server databases. Install it with: "
                    "pip install 'db-query[pg]' (or pip install sqlalchemy and a driver)"
                )
                raise RuntimeError(msg) from None
            self.engine = create_engine(self.url, pool_pre_ping=True)
            self.connection = self.engine.connect().execution_options(stream_results=True)
            self.transaction = self.connection.begin()
            if self.timeout and self.kind.startswith("postgres"):
                self.connection.exec_driver_sql(f"SET LOCAL statement_timeout = '{int(self.timeout * 1000)}ms'")
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if self.transaction is not None:
                if exc_type is None:
                    self.transaction.commit()
                else:
                    self.transaction.rollback()
        finally:
            if self._timer:
                self._timer.cancel()
            if self.connection is not None:
                self.connection.close()
            if hasattr(self, "engine"):
                self.engine.dispose()

    def run(self, sql: str, params: dict[str, Any], max_rows: int = 0):
        names = named_parameters(sql)
        bind_params = {key: value for key, value in params.items() if key in names}

        if self.kind == "sqlite":
            cursor = self.connection.execute(sql, bind_params)
            columns = [item[0] for item in cursor.description or []]
            rows = cursor.fetchmany(max_rows) if max_rows else cursor.fetchall()
            cursor.close()
            return columns, [tuple(row) for row in rows]

        if self.kind == "duckdb":
            duck_sql = translate_named_binds(sql, "$")
            cursor = self.connection.execute(duck_sql, bind_params)
            columns = [item[0] for item in cursor.description or []]
            rows = cursor.fetchmany(max_rows) if max_rows else cursor.fetchall()
            return columns, [tuple(row) for row in rows]

        result = self.connection.execute(text(sql), bind_params)
        columns = list(result.keys())
        if max_rows:
            rows = result.fetchmany(max_rows)
        else:
            rows = result.fetchall()
        return columns, [tuple(row) for row in rows]


# ---------- Result formatting ----------


def display_value(value: Any, tz: dt.tzinfo | None = None) -> str:

    if value is None:
        return "∅"
    if isinstance(value, dt.datetime):
        value = normalize_datetime(value)
        if tz is not None:
            value = value.astimezone(tz)
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return f"{value:,}"
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{value:,}"
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def json_value(value: Any, tz: dt.tzinfo | None = None) -> Any:

    if isinstance(value, dt.datetime):
        value = normalize_datetime(value)
        if tz is not None:
            value = value.astimezone(tz)
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def char_width(text: str) -> int:

    return sum(
        0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1 for ch in text
    )


def render_table(columns: list[str], rows: list[tuple[Any, ...]], spec: QuerySpec, tz: dt.tzinfo | None = None) -> str:

    labels = [spec.columns.get(col, {}).get("label", col) for col in columns]
    rendered = [[display_value(v, tz) for v in row] for row in rows]
    widths = [max([char_width(labels[i])] + [char_width(row[i]) for row in rendered]) for i in range(len(columns))]

    def cell(text: str, width: int, right: bool = False) -> str:
        pad = max(0, width - char_width(text))
        return (" " * pad + text) if right else (text + " " * pad)

    numeric = []
    for i, col in enumerate(columns):
        fmt = spec.columns.get(col, {}).get("fmt", "").lower()
        numeric.append(
            fmt in {"integer", "number", "numeric", "decimal"}
            or any(isinstance(row[i], (int, float, decimal.Decimal)) and not isinstance(row[i], bool) for row in rows)
        )

    lines = []
    lines.append(" | ".join(cell(labels[i], widths[i]) for i in range(len(columns))))
    lines.append("-+-".join("-" * width for width in widths))
    for raw, row in zip(rows, rendered):
        cells = []
        for i, text in enumerate(row):
            shown = f"\x1b[2m{text}\x1b[0m" if raw[i] is None and sys.stdout.isatty() else text
            cells.append(cell(shown, widths[i], numeric[i]))
        lines.append(" | ".join(cells))
    return "\n".join(lines)


def render_result(
    output_format: str, columns: list[str], rows: list[tuple[Any, ...]], spec: QuerySpec, tz: dt.tzinfo | None = None
) -> str:

    if output_format == "json":
        return json.dumps(
            [{columns[i]: json_value(row[i], tz) for i in range(len(columns))} for row in rows],
            ensure_ascii=False,
            indent=2,
        )
    if output_format == "csv":
        stream = StringIO()
        writer = csv.writer(stream)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([display_value(value, tz) if value is not None else "" for value in row])
        return stream.getvalue().rstrip("\n")
    if output_format == "markdown":
        labels = [spec.columns.get(c, {}).get("label", c) for c in columns]
        lines = ["| " + " | ".join(labels) + " |", "| " + " | ".join("---" for _ in columns) + " |"]
        for row in rows:
            vals = [display_value(value, tz).replace("|", "\\|") for value in row]
            lines.append("| " + " | ".join(vals) + " |")
        return "\n".join(lines)
    return render_table(columns, rows, spec, tz)


# ---------- Configuration and CLI ----------

SAMPLE_QUERY: str = """-- name: monthly-churn
-- desc: Monthly churn by plan
-- param: start_date date = date_trunc('month', current_date - interval '1 month')
-- param: plan string = '%'
-- col: month | label: Month
-- col: customers | fmt: integer
select date_trunc('month', cancelled_at) as month,
       count(distinct customer_id) as customers
from cancellations
where cancelled_at >= :start_date and plan like :plan
group by 1 order by 1;
"""


def init_project() -> None:
    config = Path("db-query.toml")
    query_dir = Path("queries")
    query_dir.mkdir(parents=True, exist_ok=True)
    sample = query_dir / "monthly-churn.sql"
    if config.exists() or sample.exists():
        msg = "db-query.toml or queries/monthly-churn.sql already exists."
        raise FileExistsError(msg)
    config.write_text(
        '[queries]\ndirectory = "queries"\n\n'
        "# Set a server URL using an environment variable, for example:\n"
        "# [database]\n"
        '# url = "${DATABASE_URL}"\n',
        encoding="utf-8",
    )
    sample.write_text(SAMPLE_QUERY, encoding="utf-8")
    print("Created db-query.toml and queries/monthly-churn.sql")


def load_config(path: Path) -> dict[str, Any]:

    import tomllib

    if not path.exists():
        return {}
    with path.open("rb") as stream:
        return tomllib.load(stream)


def expand_env(value: str) -> str:

    def replace(match: re.Match[str]) -> str:

        name = match.group(1)
        if name not in os.environ:
            msg = f"Environment variable {name} is not set"
            raise ValueError(msg)
        return os.environ[name]

    return re.sub(r"\$\{([A-Za-z_]\w*)\}", replace, value)


def mask_url(url: str) -> str:

    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url)
    if parts.password is None:
        return url
    user = parts.username or ""
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    return urlunsplit((parts.scheme, f"{user}:***@{host}", parts.path, parts.query, parts.fragment))


def parse_timezone(value: str | None) -> dt.tzinfo | None:
    if not value or value.upper() in {"UTC", "Z"}:
        return dt.timezone.utc if value else None
    match = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", value)
    if not match:
        msg = "Timezone must be UTC or an offset such as +02:00"
        raise ValueError(msg)
    sign = 1 if match.group(1) == "+" else -1
    return dt.timezone(sign * dt.timedelta(hours=int(match.group(2)), minutes=int(match.group(3))))


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="db-query", description="Run named SQL shortcuts or ad-hoc SQL.")
    parser.add_argument("command", nargs="?", help="query name, SQL, or list/run/explain/init")
    parser.add_argument("arguments", nargs="*", help="NAME=VALUE parameters; run accepts a file path")
    parser.add_argument("-c", "--config", default="db-query.toml")
    parser.add_argument("-u", "--url", help="Database URL (overrides config)")
    parser.add_argument("-d", "--dialect", help="SQL dialect for parsing, e.g. postgres, mysql, sqlite, duckdb")
    parser.add_argument("-f", "--format", choices=["table", "json", "csv", "markdown"], default="table")
    parser.add_argument("-o", "--out", help="Write output to a file")
    parser.add_argument("-s", "--set", dest="sets", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument("-l", "--limit", type=int, default=1000, help="Maximum rows to display; 0 disables the cap")
    parser.add_argument("-w", "--write", action="store_true", help="Allow parsed write statements")
    parser.add_argument("-F", "--force", action="store_true", help="Acknowledge that parse failures skip SQL checks")
    parser.add_argument("-t", "--timeout", type=float, help="Query timeout in seconds")
    parser.add_argument("-T", "--tz", help="Display timezone: UTC or an offset such as +02:00")
    parser.add_argument(
        "-S", "--show-url", action="store_true", help="Print the configured URL with its password masked"
    )
    return parser


def main(argv: list[str] | None = None) -> int:

    parser = make_parser()
    args = parser.parse_args(argv)
    try:
        command = args.command
        if command == "init":
            init_project()
            return 0

        config = load_config(Path(args.config))
        query_config = config.get("queries", {})
        query_dir = Path(query_config.get("directory", "queries"))
        if not query_dir.is_absolute():
            query_dir = Path(args.config).resolve().parent / query_dir
        queries = discover_queries(query_dir)

        database_config = config.get("database", {})
        raw_url = args.url or database_config.get("url")
        url = expand_env(raw_url) if raw_url else None
        if args.show_url:
            print(mask_url(url) if url else "(default: in-memory DuckDB)")
            if command is None:
                return 0

        if command == "list":
            for query in queries.values():
                params = ", ".join(
                    f"{p.name}:{p.type}" + (f"={p.default}" if p.default else "") for p in query.params.values()
                )
                suffix = f" ({params})" if params else ""
                desc = f" — {query.description}" if query.description else ""
                print(f"{query.name}{desc}{suffix}")
            return 0

        if command is None:
            parser.print_help()
            return 2

        values = parse_assignments(args.arguments + args.sets)
        mode = command
        if mode in {"run", "explain"}:
            if not args.arguments:
                msg = f"{mode} requires a query name or SQL file path"
                raise ValueError(msg)
            target, extra_args = args.arguments[0], args.arguments[1:]
            values = parse_assignments(extra_args + args.sets)
            file_path = Path(target)
            if file_path.is_file():
                spec = parse_query_file(file_path)
            elif target in queries:
                spec = queries[target]
            else:
                msg = f"Query or SQL file not found: {target}"
                raise ValueError(msg)
        elif command in queries:
            spec = queries[command]
        else:
            # Treat an unrecognized command as ad-hoc SQL.
            spec = QuerySpec("adhoc", command)
            values = parse_assignments(args.arguments + args.sets)

        sql = spec.sql
        dialect = args.dialect or (
            "postgres"
            if url and url.startswith("postgres")
            else (
                "mysql"
                if url and url.startswith("mysql")
                else "sqlite"
                if url and url.startswith("sqlite")
                else "duckdb"
            )
        )
        guarded = guard_sql(sql, dialect, args.write, args.force, args.limit)
        params = resolve_params(spec, values, sql)
        tz = parse_timezone(args.tz)

        if mode == "explain":
            print("SQL:")
            print(guarded.sql)
            print("\nParameters:")
            print(json.dumps({k: str(v) for k, v in params.items()}, indent=2))
            with Database(url, args.timeout) as db:
                explain_sql = "EXPLAIN " + guarded.sql.rstrip().rstrip(";")
                _cols, rows = db.run(explain_sql, params, max_rows=100)
            for row in rows:
                print(" ".join(display_value(value, tz) for value in row))
            return 0

        needs_count = args.limit > 0 and guarded.parsed and not guarded.has_limit
        total: int | None = None
        with Database(url, args.timeout) as db:
            if needs_count:
                count_sql = "SELECT COUNT(*) FROM (" + sql.rstrip().rstrip(";") + ") AS _db_query_count"
                try:
                    _, count_rows = db.run(count_sql, params, max_rows=1)
                    total = int(count_rows[0][0]) if count_rows else 0
                except Exception as exc:
                    print(f"Warning: could not count total rows: {exc}", file=sys.stderr)
            # If a cap was injected, fetch at most cap + 1 to detect truncation.
            fetch_cap = args.limit + 1 if needs_count else args.limit
            columns, rows = db.run(guarded.sql, params, max_rows=fetch_cap)

        truncated = needs_count and len(rows) > args.limit
        if truncated:
            rows = rows[: args.limit]

        output = render_result(args.format, columns, rows, spec, tz)
        if args.out:
            Path(args.out).write_text(output + ("\n" if output else ""), encoding="utf-8")
        else:
            print(output)

        if needs_count:
            if total is not None:
                print(f"Showing {len(rows):,} of {total:,} rows (use --limit 0 for no cap).")
            elif truncated:
                print(f"Showing at least {len(rows):,} rows (use --limit 0 for no cap).")
        return 0

    except (ValueError, FileNotFoundError, FileExistsError, RuntimeError) as exc:
        print(f"db-query: error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"db-query: query failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
