#!/data/data/com.termux/files/usr/bin/env python

"""db-query: run named SQL shortcuts or ad-hoc SQL with bound parameters.

Core dependency: sqlglot
Optional: duckdb for file queries; SQLAlchemy plus a driver for server databases.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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


PARAM_RE = re.compile(
    r"^\s*--\s*param:\s*([A-Za-z_]\w*)\s+([A-Za-z_]\w*)"
    r"(?:\s*=\s*(.*?))?\s*$",
    re.IGNORECASE,
)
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
    for path in sorted(directory.rglob("*.sql")):
        query = parse_query_file(path)
        if query.name in queries:
            raise ValueError(f"Duplicate query name {query.name!r}: {path}")
        queries[query.name] = query
    return queries


def coerce_value(value: str, type_name: str) -> Any:
    import decimal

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
        raise ValueError(f"Expected a boolean, got {value!r}")
    if kind in {"date"}:
        return dt.date.fromisoformat(value)
    if kind in {"datetime", "timestamp"}:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return normalize_datetime(parsed)
    return value


def normalize_datetime(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)


def evaluate_default(default: str, type_name: str) -> Any:
    """Evaluate common literal defaults and the sample previous-month expression."""
    import decimal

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
        r"date_trunc\s*\(\s*'month'\s*,\s*current_date\s*"
        r"(?:-\s*interval\s*'(\d+)\s+months?')?\s*\)",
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
        raise ValueError(
            f"Unsupported default {default!r} for type {type_name!r}; "
            "use a literal or provide the parameter explicitly."
        ) from None


def parse_assignments(items: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"Expected NAME=VALUE, got {item!r}")
        name, value = item.split("=", 1)
        if not re.fullmatch(r"[A-Za-z_]\w*", name):
            raise ValueError(f"Invalid parameter name {name!r}")
        result[name] = value
    return result


def resolve_params(query: QuerySpec, assignments: dict[str, str], sql: str) -> dict[str, Any]:
    used = named_parameters(sql)
    unknown = set(assignments) - (set(query.params) | used)
    if unknown:
        raise ValueError(f"Unknown parameter(s): {', '.join(sorted(unknown))}")

    values: dict[str, Any] = {}
    for name in used:
        spec = query.params.get(name)
        if name in assignments:
            value = assignments[name]
            values[name] = coerce_value(value, spec.type if spec else "string")
        elif spec and spec.default is not None:
            values[name] = evaluate_default(spec.default, spec.type)
        else:
            raise ValueError(f"Missing required parameter: {name}")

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
        elif state == "dollar":
            if sql.startswith(dollar_tag, i):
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
        raise RuntimeError("sqlglot is required. Install it with: pip install sqlglot")

    try:
        trees = sqlglot.parse(sql, read=dialect or None)
        trees = [tree for tree in trees if tree is not None]
        if len(trees) != 1:
            raise ValueError("A query file must contain exactly one SQL statement.")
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
                raise ValueError(f"Refusing {type(node).__name__} statement without --write.")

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
    raise ValueError("Expected a sqlite:///... URL")


def duckdb_path(url: str) -> str:
    if url in {"duckdb://", "duckdb:///:memory:"}:
        return ":memory:"
    if url.startswith("duckdb:///"):
        return url[len("duckdb:///") :]
    raise ValueError("Expected a duckdb:///... URL")


class Database:
    def __init__(self, url: str | None, timeout: float | None = None) -> None:
        self.url = url
        self.timeout = timeout
        self.kind = "duckdb" if not url else url.split(":", 1)[0].lower()
        self.connection: Any = None
        self.transaction: Any = None
        self._timer: threading.Timer | None = None

    def __enter__(self) -> "Database":
        import sqlite3
        import time

        if self.kind == "sqlite":
            self.connection = sqlite3.connect(sqlite_path(self.url or ""), timeout=self.timeout or 5)
            if self.timeout:
                deadline = time.monotonic() + self.timeout
                self.connection.set_progress_handler(lambda: 1 if time.monotonic() >= deadline else 0, 1000)
        elif self.kind == "duckdb":
            try:
                import duckdb
            except ImportError:
                raise RuntimeError(
                    "DuckDB is required for file queries. Install it with: "
                    "pip install 'db-query[files]' (or pip install duckdb)"
                ) from None
            path = duckdb_path(self.url) if self.url else ":memory:"
            self.connection = duckdb.connect(path)
            if self.timeout:
                self._timer = threading.Timer(self.timeout, self.connection.interrupt)
                self._timer.daemon = True
                self._timer.start()
        else:
            try:
                from sqlalchemy import create_engine
            except ImportError:
                raise RuntimeError(
                    "SQLAlchemy is required for server databases. Install it with: "
                    "pip install 'db-query[pg]' (or pip install sqlalchemy and a driver)"
                ) from None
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

        from sqlalchemy import text

        result = self.connection.execute(text(sql), bind_params)
        columns = list(result.keys())
        if max_rows:
            rows = result.fetchmany(max_rows)
        else:
            rows = result.fetchall()
        return columns, [tuple(row) for row in rows]


# ---------- Result formatting ----------


def display_value(value: Any, tz: dt.tzinfo | None = None) -> str:
    import decimal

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
    import decimal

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
    import unicodedata

    return sum(
        0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1 for ch in text
    )


def render_table(
    columns: list[str],
    rows: list[tuple[Any, ...]],
    spec: QuerySpec,
    tz: dt.tzinfo | None = None,
) -> str:
    import decimal
    import sys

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
    output_format: str,
    columns: list[str],
    rows: list[tuple[Any, ...]],
    spec: QuerySpec,
    tz: dt.tzinfo | None = None,
) -> str:
    import csv
    import json

    if output_format == "json":
        return json.dumps(
            [{columns[i]: json_value(row[i], tz) for i in range(len(columns))} for row in rows],
            ensure_ascii=False,
            indent=2,
        )
    if output_format == "csv":
        from io import StringIO

        stream = StringIO()
        writer = csv.writer(stream)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([display_value(value, tz) if value is not None else "" for value in row])
        return stream.getvalue().rstrip("\n")
    if output_format == "markdown":
        labels = [spec.columns.get(c, {}).get("label", c) for c in columns]
        lines = [
            "| " + " | ".join(labels) + " |",
            "| " + " | ".join("---" for _ in columns) + " |",
        ]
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
        raise FileExistsError("db-query.toml or queries/monthly-churn.sql already exists.")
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
        import os

        name = match.group(1)
        if name not in os.environ:
            raise ValueError(f"Environment variable {name} is not set")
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
        raise ValueError("Timezone must be UTC or an offset such as +02:00")
    sign = 1 if match.group(1) == "+" else -1
    return dt.timezone(sign * dt.timedelta(hours=int(match.group(2)), minutes=int(match.group(3))))


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="db-query",
        description="Run named SQL shortcuts or ad-hoc SQL.",
    )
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
    import json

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
                raise ValueError(f"{mode} requires a query name or SQL file path")
            target, extra_args = args.arguments[0], args.arguments[1:]
            values = parse_assignments(extra_args + args.sets)
            file_path = Path(target)
            if file_path.is_file():
                spec = parse_query_file(file_path)
            elif target in queries:
                spec = queries[target]
            else:
                raise ValueError(f"Query or SQL file not found: {target}")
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
            else "mysql"
            if url and url.startswith("mysql")
            else "sqlite"
            if url and url.startswith("sqlite")
            else "duckdb"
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
                cols, rows = db.run(explain_sql, params, max_rows=100)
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
