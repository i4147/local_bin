#!/data/data/com.termux/files/usr/bin/env python
"""Find and triage SQLite databases without modifying the source tree.

Python 3.11+, standard library only.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

SQLITE_MAGIC: bytes = b"SQLite format 3\x00"
COUNT_LIMIT: int = 5_000_000
SAMPLE_LIMIT: int = 50_000
COUNT_TIMEOUT_SECONDS: float = 0.35
DB_SUFFIXES: set[str] = {".db", ".sqlite", ".sqlite3", ".db3"}
BACKUP_SUFFIXES: set[str] = {".bak", ".copy", ".backup", ".old"}
SIDECAR_SUFFIXES: tuple[str, str, str] = ("-wal", "-shm", "-journal")


def sniff_format(path: Path) -> str:
    """Return a short description of a file's apparent format."""
    try:
        with path.open("rb") as f:
            header = f.read(64)
    except OSError as exc:
        return f"unreadable: {exc}"

    if not header:
        return "empty"
    if header.startswith(SQLITE_MAGIC):
        return "SQLite"
    if header.startswith(b"PK\x03\x04") or header.startswith(b"PK\x05\x06"):
        return "Zip"
    if header.startswith(b"\x7fELF"):
        return "ELF"
    if header.startswith(b"\x1f\x8b"):
        return "gzip"
    if header.startswith(b"\xfd7zXZ\x00"):
        return "xz"
    if header.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7-Zip"
    if header.startswith(b"Rar!\x1a\x07"):
        return "RAR"
    if b"\x00" not in header and all(byte in (9, 10, 13) or 32 <= byte < 127 for byte in header):
        return "text"
    return "unknown"


def is_database_candidate(path: Path) -> bool:
    """Recognize common SQLite names, including names with backup suffixes."""
    name = path.name.lower()
    if name.endswith(("-wal", "-shm", "-journal")):
        return False

    suffix = path.suffix.lower()
    if suffix in DB_SUFFIXES:
        return True

    return any(
        name.endswith(db_suffix + backup_suffix) for db_suffix in DB_SUFFIXES for backup_suffix in BACKUP_SUFFIXES
    )


def is_sidecar(path: Path) -> bool:
    return path.name.lower().endswith(SIDECAR_SUFFIXES)


def sibling_sidecar(database: Path, suffix: str) -> Path:
    return Path(str(database) + suffix)


def file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def read_only_connection(path: Path, *, immutable: bool = True) -> sqlite3.Connection:
    """Open a database read-only, with a URI-escaped absolute path."""
    absolute = path.resolve()
    uri = f"file:{quote(absolute.as_posix(), safe='/')}?mode=ro"
    if immutable:
        uri += "&immutable=1"
    return sqlite3.connect(uri, uri=True, timeout=0.25)


def quote_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def normalize_schema(sql: str | None) -> str:
    if not sql:
        return ""
    return re.sub(r"\s+", " ", sql.strip()).casefold()


def duration_seconds(value: str) -> float:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd])\s*", value.lower())
    if not match:
        raise argparse.ArgumentTypeError("duration must look like 30d, 12h, 15m, or 30s")
    amount = float(match.group(1))
    multiplier = {"s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]
    return amount * multiplier


def modified_ago(timestamp: float) -> str:
    seconds = max(0, time.time() - timestamp)
    if seconds < 60:
        return "now"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    if seconds < 30 * 86400:
        return f"{int(seconds // 86400)}d ago"
    return f"{int(seconds // (30 * 86400))}mo ago"


def human_size(size: int) -> str:
    if size < 1000:
        return f"{size}B"
    value = float(size)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1000
        if value < 1000 or unit == "TB":
            return f"{value:.1f}{unit}"
    return f"{size}B"


def dbstat_row_estimates(conn: sqlite3.Connection) -> dict[str, int] | None:
    """Estimate table row counts using dbstat, when the build supports it."""
    try:
        rows = conn.execute(
            """
            SELECT name, SUM(ncell)
            FROM dbstat
            WHERE pagetype = 'leaf'
            GROUP BY name
            """
        ).fetchall()
    except sqlite3.DatabaseError:
        return None
    return {str(name): int(count or 0) for name, count in rows}


def count_rows(
    conn: sqlite3.Connection,
    table: str,
    *,
    estimate: int | None,
    fast: bool,
) -> tuple[int | None, str]:
    """Count rows with a time limit; use a bounded sample as a fallback."""
    if fast:
        if estimate is not None:
            return estimate, "dbstat estimate"
        return None, "count skipped (--fast; dbstat unavailable)"

    if estimate is not None and estimate >= COUNT_LIMIT:
        return estimate, "dbstat estimate; count skipped (large table)"

    quoted = quote_identifier(table)
    deadline = time.monotonic() + COUNT_TIMEOUT_SECONDS
    conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 10_000)
    try:
        count = int(conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
        return count, "exact"
    except sqlite3.DatabaseError as exc:
        # Some virtual tables and damaged databases do not support COUNT(*).
        message = str(exc).lower()
        if "interrupt" not in message:
            return None, f"count unavailable: {exc}"
    finally:
        conn.set_progress_handler(None, 0)

    # The full count exceeded its time budget. Do a bounded scan rather than
    # reporting an invented partial COUNT(*).
    try:
        rows = conn.execute(f"SELECT 1 FROM {quoted} LIMIT {SAMPLE_LIMIT + 1}")
        count = 0
        for _ in rows:
            count += 1
        if count > SAMPLE_LIMIT:
            return SAMPLE_LIMIT, f">={SAMPLE_LIMIT} (sampled)"
        return count, "exact (bounded fallback)"
    except sqlite3.DatabaseError as exc:
        return None, f"count unavailable: {exc}"


def get_timestamps(conn: sqlite3.Connection, table: str, columns: list[str]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for column in columns:
        quoted_table = quote_identifier(table)
        quoted_column = quote_identifier(column)
        try:
            row = conn.execute(f"SELECT MIN({quoted_column}), MAX({quoted_column}) FROM {quoted_table}").fetchone()
            result[column] = {"first": row[0], "last": row[1]}
        except sqlite3.DatabaseError as exc:
            result[column] = {"error": str(exc)}
    return result


def inspect_database(
    path: Path,
    *,
    fast: bool = False,
    integrity_check: bool = False,
    copy_wal: bool = False,
) -> dict[str, Any]:
    stat = path.stat()
    result: dict[str, Any] = {
        "path": str(path),
        "size": stat.st_size,
        "modified": stat.st_mtime,
        "format": sniff_format(path),
        "status": "unknown",
        "notes": [],
        "tables": [],
        "schema_hash": None,
        "row_counts": {},
    }

    if stat.st_size == 0:
        result.update(status="empty", notes=["empty"])
        return result

    if result["format"] != "SQLite":
        result.update(status="not_sqlite", notes=[f"not SQLite ({result['format']})"])
        return result

    wal_path = sibling_sidecar(path, "-wal")
    live_wal = wal_path.exists() and file_size(wal_path) > 0
    if live_wal and not copy_wal:
        result.update(
            status="sqlite_wal",
            notes=["SQLite header valid; WAL present; skipped (use --copy-wal to inspect a copy)"],
        )
        return result

    temp_context: tempfile.TemporaryDirectory[str] | None = None
    open_path = path
    immutable = True

    if live_wal and copy_wal:
        # Copy into the system temporary directory only. Never copy back or
        # modify the original database or its sidecars.
        temp_context = tempfile.TemporaryDirectory(prefix="sqlite-scout-")
        temp_dir = Path(temp_context.name)
        open_path = temp_dir / path.name
        try:
            shutil.copy2(path, open_path)
            for suffix in SIDECAR_SUFFIXES:
                source_sidecar = sibling_sidecar(path, suffix)
                if source_sidecar.exists():
                    shutil.copy2(source_sidecar, sibling_sidecar(open_path, suffix))
            immutable = False
            result["notes"].append("inspected temporary copy including WAL")
        except OSError as exc:
            temp_context.cleanup()
            result.update(status="error", notes=[f"could not copy WAL files: {exc}"])
            return result

    conn: sqlite3.Connection | None = None
    try:
        conn = read_only_connection(open_path, immutable=immutable)
        conn.row_factory = sqlite3.Row

        pragmas: dict[str, Any] = {}
        for name in (
            "user_version",
            "application_id",
            "page_size",
            "journal_mode",
            "encoding",
            "freelist_count",
        ):
            try:
                pragmas[name] = conn.execute(f"PRAGMA {name}").fetchone()[0]
            except sqlite3.DatabaseError as exc:
                pragmas[name] = f"unavailable: {exc}"
        result["pragmas"] = pragmas

        if integrity_check:
            try:
                result["integrity_check"] = conn.execute("PRAGMA integrity_check(1)").fetchone()[0]
            except sqlite3.DatabaseError as exc:
                result["integrity_check"] = f"error: {exc}"

        schema_rows = conn.execute(
            """
            SELECT type, name, tbl_name, sql
            FROM sqlite_master
            WHERE name NOT LIKE 'sqlite_%'
            ORDER BY type, name
            """
        ).fetchall()
        canonical = "\n".join(
            f"{row['type']}|{row['name']}|{row['tbl_name']}|{normalize_schema(row['sql'])}" for row in schema_rows
        )
        result["schema_hash"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        result["schema"] = [
            {
                "type": row["type"],
                "name": row["name"],
                "table": row["tbl_name"],
                "sql": row["sql"],
            }
            for row in schema_rows
        ]

        estimates = dbstat_row_estimates(conn)
        result["dbstat_available"] = estimates is not None

        table_rows = conn.execute(
            """
            SELECT name, sql
            FROM sqlite_master
            WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
            ORDER BY name
            """
        ).fetchall()

        for row in table_rows:
            name = str(row["name"])
            create_sql = row["sql"] or ""
            is_virtual = create_sql.lstrip().upper().startswith("CREATE VIRTUAL TABLE")
            table_result: dict[str, Any] = {
                "name": name,
                "virtual": is_virtual,
                "rows": None,
                "row_count_kind": None,
                "timestamps": {},
            }

            estimate = estimates.get(name) if estimates is not None else None
            if is_virtual:
                table_result["row_count_kind"] = "virtual table; count skipped"
            else:
                count, kind = count_rows(conn, name, estimate=estimate, fast=fast)
                table_result["rows"] = count
                table_result["row_count_kind"] = kind
                result["row_counts"][name] = count

            try:
                columns = [
                    str(info[1]) for info in conn.execute(f"PRAGMA table_info({quote_identifier(name)})").fetchall()
                ]
                timestamp_columns = [column for column in columns if column.lower() in {"created_at", "updated_at"}]
                if timestamp_columns and not is_virtual:
                    table_result["timestamps"] = get_timestamps(conn, name, timestamp_columns)
            except sqlite3.DatabaseError as exc:
                table_result["columns_error"] = str(exc)

            result["tables"].append(table_result)

        result["status"] = "valid"
        if not result["tables"]:
            result["notes"].append("no user tables")
    except sqlite3.DatabaseError as exc:
        message = str(exc)
        lower_message = message.lower()
        if "not a database" in lower_message:
            note = "not a readable SQLite database (possibly encrypted/SQLCipher)"
            result["status"] = "unreadable"
        else:
            note = f"SQLite error: {message}"
            result["status"] = "corrupt"
        result["notes"].append(note)
    except OSError as exc:
        result["status"] = "error"
        result["notes"].append(f"could not inspect: {exc}")
    finally:
        if conn is not None:
            conn.close()
        if temp_context is not None:
            temp_context.cleanup()

    return result


def find_databases(root: Path, since_seconds: float | None = None) -> list[Path]:
    """Walk a directory without following directory symlinks; dedupe hardlinks."""
    candidates: list[Path] = []
    seen: set[tuple[int, int]] = set()
    cutoff = time.time() - since_seconds if since_seconds is not None else None

    paths = (
        [root]
        if root.is_file()
        else (
            Path(directory) / filename
            for directory, _, filenames in os.walk(root, followlinks=False)
            for filename in filenames
        )
    )

    for path in paths:
        try:
            if not path.is_file():
                continue
            if cutoff is not None and path.stat().st_mtime < cutoff:
                continue

            # Report a WAL-only artifact when there is no corresponding database.
            if path.name.lower().endswith("-wal"):
                base = Path(str(path)[:-4])
                if base.exists():
                    continue
                stat = path.stat()
                inode = (stat.st_dev, stat.st_ino)
                if inode not in seen:
                    seen.add(inode)
                    candidates.append(path)
                continue

            if is_sidecar(path) or not is_database_candidate(path):
                continue

            stat = path.stat()
            inode = (stat.st_dev, stat.st_ino)
            if inode in seen:
                continue
            seen.add(inode)
            candidates.append(path)
        except OSError:
            continue

    return candidates


def wal_only_result(path: Path) -> dict[str, Any]:
    stat = path.stat()
    return {
        "path": str(path),
        "size": stat.st_size,
        "modified": stat.st_mtime,
        "format": "WAL",
        "status": "wal_only",
        "notes": ["WAL file without a matching database"],
        "tables": [],
        "row_counts": {},
        "schema_hash": None,
    }


def display_path(path: str, root: Path) -> str:
    try:
        return Path(path).relative_to(root).as_posix()
    except ValueError:
        return Path(path).as_posix()


def row_summary(item: dict[str, Any]) -> str:
    tables = item.get("tables", [])
    if not tables:
        return "–"
    counts = [table.get("rows") for table in tables if table.get("rows") is not None]
    if not counts:
        return "–"
    total = sum(counts)
    if any("sampled" in str(t.get("row_count_kind", "")) for t in tables):
        return f"≥{total:,}"
    if any("estimate" in str(t.get("row_count_kind", "")) for t in tables):
        return f"~{total:,}"
    return f"{total:,}"


def table_count(item: dict[str, Any]) -> str:
    return str(len(item.get("tables", [])))


def notes_for(item: dict[str, Any]) -> str:
    notes = list(item.get("notes", []))
    if item.get("status") == "empty":
        return "empty"
    return "; ".join(notes) if notes else ""


def render_table(items: list[dict[str, Any]], root: Path) -> str:
    headings = ["path", "size", "table", "rows", "modified", "notes"]
    rows = [
        [
            display_path(item["path"], root),
            human_size(item["size"]),
            table_count(item),
            row_summary(item),
            modified_ago(item["modified"]),
            notes_for(item),
        ]
        for item in items
    ]

    widths = [max(len(headings[i]), *(len(row[i]) for row in rows)) for i in range(len(headings))]

    def line(values: list[str]) -> str:
        return "│ " + " │ ".join(value.ljust(widths[i]) for i, value in enumerate(values)) + " │"

    border = "├" + "┼".join("─" * (width + 2) for width in widths) + "┤"
    top = "┌" + "┬".join("─" * (width + 2) for width in widths) + "┐"
    bottom = "└" + "┴".join("─" * (width + 2) for width in widths) + "┘"
    return "\n".join([top, line(headings), border, *(line(row) for row in rows), bottom])


def duplicate_groups(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for item in items:
        if item.get("status") != "valid" or not item.get("schema_hash"):
            continue
        if any(value is None for value in item.get("row_counts", {}).values()):
            continue
        key = (
            item["schema_hash"],
            tuple(sorted(item.get("row_counts", {}).items())),
        )
        groups.setdefault(key, []).append(item)
    return [group for group in groups.values() if len(group) > 1]


def write_csv(items: list[dict[str, Any]], root: Path, destination: str) -> None:
    stream = sys.stdout if destination == "-" else open(destination, "w", newline="", encoding="utf-8")
    try:
        writer = csv.DictWriter(
            stream,
            fieldnames=[
                "path",
                "size",
                "modified",
                "status",
                "format",
                "table_count",
                "row_total",
                "notes",
                "pragmas",
                "schema_hash",
            ],
        )
        writer.writeheader()
        for item in items:
            writer.writerow({
                "path": display_path(item["path"], root),
                "size": item["size"],
                "modified": modified_ago(item["modified"]),
                "status": item["status"],
                "format": item.get("format"),
                "table_count": len(item.get("tables", [])),
                "row_total": row_summary(item),
                "notes": "; ".join(item.get("notes", [])),
                "pragmas": json.dumps(item.get("pragmas", {}), sort_keys=True),
                "schema_hash": item.get("schema_hash"),
            })
    finally:
        if stream is not sys.stdout:
            stream.close()


def explain_database(path: Path, *, fast: bool, integrity_check: bool, copy_wal: bool) -> int:
    if not path.is_file():
        print(f"sqlite-scout: not a file: {path}", file=sys.stderr)
        return 2

    item = inspect_database(path, fast=fast, integrity_check=integrity_check, copy_wal=copy_wal)
    print(json.dumps(item, indent=2, default=str))
    return 0 if item["status"] == "valid" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sqlite-scout",
        description="Find and triage stray SQLite databases without modifying them.",
    )
    parser.add_argument("path", nargs="?", default=".", help="directory to scan (default: .)")
    parser.add_argument(
        "--since",
        type=duration_seconds,
        metavar="DURATION",
        help="only include files modified within a duration, e.g. 30d",
    )
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--csv", metavar="FILE", help="write CSV to FILE, or - for stdout")
    parser.add_argument("--dupes-only", action="store_true", help="show only duplicate groups")
    parser.add_argument(
        "--explain",
        nargs="?",
        const="",
        metavar="DB",
        help="show full database details as JSON; optionally provide a database path",
    )
    parser.add_argument(
        "--find-tables",
        metavar="NAMES",
        help="only show databases containing any comma-separated table names",
    )
    parser.add_argument("--copy-wal", action="store_true", help="inspect a temporary copy when a WAL exists")
    parser.add_argument("--fast", action="store_true", help="use dbstat estimates instead of full row counts")
    parser.add_argument("--integrity-check", action="store_true", help="run PRAGMA integrity_check(1)")
    args = parser.parse_args(argv)

    if args.explain is not None:
        explain_path = Path(args.explain or args.path).expanduser()
        if args.explain == "" and args.path == ".":
            parser.error("--explain needs a database path")
        return explain_database(
            explain_path,
            fast=args.fast,
            integrity_check=args.integrity_check,
            copy_wal=args.copy_wal,
        )

    root = Path(args.path).expanduser()
    if not root.exists():
        print(f"sqlite-scout: path does not exist: {root}", file=sys.stderr)
        return 2

    root = root.resolve()
    candidates = find_databases(root, args.since)
    items: list[dict[str, Any]] = []

    for path in candidates:
        try:
            if path.name.lower().endswith("-wal"):
                item = wal_only_result(path)
            else:
                item = inspect_database(
                    path,
                    fast=args.fast,
                    integrity_check=args.integrity_check,
                    copy_wal=args.copy_wal,
                )
            items.append(item)
        except OSError as exc:
            items.append({
                "path": str(path),
                "size": file_size(path),
                "modified": time.time(),
                "format": "unknown",
                "status": "error",
                "notes": [str(exc)],
                "tables": [],
                "row_counts": {},
            })

    if args.find_tables:
        wanted = {name.strip().casefold() for name in args.find_tables.split(",") if name.strip()}
        items = [item for item in items if wanted & {table["name"].casefold() for table in item.get("tables", [])}]

    items.sort(key=lambda item: (-item["size"], item["path"]))

    if args.dupes_only:
        groups = duplicate_groups(items)
        duplicate_items = {item["path"] for group in groups for item in group}
        items = [item for item in items if item["path"] in duplicate_items]

    if args.json:
        print(json.dumps(items, indent=2, default=str))
        return 0

    if args.csv:
        write_csv(items, root, args.csv)
        return 0

    valid = sum(item["status"] == "valid" for item in items)
    wal_only = sum(item["status"] == "wal_only" for item in items)
    empty = sum(item["status"] == "empty" for item in items)
    not_sqlite = sum(item["status"] in {"not_sqlite", "unreadable", "corrupt"} for item in items)
    print(
        f"FOUND {len(items)} files ({valid} valid SQLite, {wal_only} WAL-only, {empty} empty, {not_sqlite} not-SQLite)"
    )

    if items:
        print(render_table(items, root))

    groups = duplicate_groups(items)
    if groups and not args.dupes_only:
        print("\nDUPLICATES:")
        for group in groups:
            paths = [display_path(item["path"], root) for item in group]
            count = len(group[0].get("tables", []))
            print(f"  {' ≈ '.join(paths)} ({count}/{count} tables, same schema + row counts)")

    if args.find_tables and not items:
        print("No matching databases found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
