#!/data/data/com.termux/files/usr/bin/env python
"""
api-to-csv: stream paginated JSON API records to CSV or Parquet.

Core dependency: python -m pip install httpx jsonpath-ng

Optional dependencies: python -m pip install PyYAML # YAML config
files python -m pip install pyarrow # Parquet output

Example:
    export API_TOKEN=... python api_to_csv.py
    https://api.example.com/v1/orders \\ --path 'data.results[*]'
    --paginate link-header \\ --token-env API_TOKEN --out orders.csv
    Config files use the same option names with underscores or
    hyphens, e.g.: url: https://api.example.com/v1/orders path:
    data.results[*] paginate: link-header token_env: API_TOKEN out:
    orders.csv

"""

from __future__ import annotations
import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import itertools
import json
import logging
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Iterable, TextIO

import httpx
import pyarrow as pa
import pyarrow.parquet as pq


LOG = logging.getLogger("api-to-csv")


class ExportError(Exception):
    """An expected error that should be reported without a traceback."""


def parse_jsonpath(expression: str, document: Any) -> list[Any]:
    """Evaluate JSONPath, using jsonpath-ng when installed and a small fallback otherwise."""
    from jsonpath_ng.ext import parse

    expression = expression.strip()
    if not expression:
        msg = "JSONPath expressions cannot be empty"
        raise ExportError(msg)

    try:
        return [match.value for match in parse(expression).find(document)]
    except ImportError:
        pass
    except Exception as exc:
        # Distinguish invalid expressions from a valid expression with no matches.
        msg = f"Invalid JSONPath {expression!r}: {exc}"
        raise ExportError(msg) from exc

    # Fallback supports paths such as data.results[*], $.meta.next_cursor,
    # and bracketed quoted keys such as $['data']['results'][*].
    expr = expression.removeprefix("$").removeprefix(".")
    tokens: list[str | int | None] = []
    i = 0
    while i < len(expr):
        if expr[i] == ".":
            i += 1
            continue
        if expr.startswith("[*]", i):
            tokens.append(None)
            i += 3
            continue
        if expr[i] == "[":
            end = expr.find("]", i + 1)
            if end < 0:
                msg = f"Unsupported JSONPath expression: {expression!r}"
                raise ExportError(msg)
            raw = expr[i + 1 : end].strip()
            if raw in ("*", ""):
                tokens.append(None)
            elif raw.isdigit():
                tokens.append(int(raw))
            elif len(raw) >= 2 and raw[0] in "'\"" and raw[-1] == raw[0]:
                tokens.append(raw[1:-1])
            else:
                msg = f"Unsupported JSONPath expression: {expression!r}"
                raise ExportError(msg)
            i = end + 1
            continue
        match = re.match(r"[A-Za-z_][A-Za-z0-9_-]*", expr[i:])
        if not match:
            msg = f"jsonpath-ng is required for this JSONPath expression: {expression!r}"
            raise ExportError(msg)
        tokens.append(match.group(0))
        i += len(match.group(0))

    values = [document]
    for token in tokens:
        next_values: list[Any] = []
        for value in values:
            if token is None:
                if isinstance(value, list):
                    next_values.extend(value)
            elif isinstance(token, int):
                if isinstance(value, list) and token < len(value):
                    next_values.append(value[token])
            elif isinstance(value, dict) and token in value:
                next_values.append(value[token])
        values = next_values
    return values


def first_jsonpath(expression: str, document: Any) -> Any:
    matches = parse_jsonpath(expression, document)
    return matches[0] if matches else None


def flatten_record(record: Any, separator: str, explode: bool) -> list[dict[str, Any]]:
    """Flatten objects; in explode mode, expand arrays into Cartesian row combinations."""
    if not isinstance(record, dict):
        record = {"value": record}

    def walk(value: Any, prefix: str) -> list[dict[str, Any]]:
        if isinstance(value, dict):
            if not value:
                return [{prefix: {}}] if prefix else [{}]
            pieces = [walk(v, f"{prefix}{separator}{k}" if prefix else str(k)) for k, v in value.items()]
            return merge_products(pieces)

        if isinstance(value, list):
            if not explode:
                return [{prefix: value}]
            if not value:
                return [{prefix: None}]
            return merge_products([walk(item, prefix) for item in value])

        return [{prefix: value}] if prefix else [{"value": value}]

    def merge_products(pieces: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
        if not pieces:
            return [{}]
        combined: list[dict[str, Any]] = []
        for choices in itertools.product(*pieces):
            merged: dict[str, Any] = {}
            for choice in choices:
                merged.update(choice)
            combined.append(merged)
        return combined

    return walk(record, "")


def json_cell(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def csv_value(value: Any, excel_safe: bool, max_cell_bytes: int) -> str:
    if value is None:
        text = ""
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (dict, list)):
        text = json_cell(value)
    else:
        text = str(value)

    if len(text.encode("utf-8")) > max_cell_bytes:
        msg = f"A cell is larger than --max-cell-bytes ({max_cell_bytes}); raise the limit or reduce the selected data."
        raise ExportError(msg)

    # Prefix long digit-like values with an apostrophe to discourage Excel's
    # scientific-notation conversion. CSV quoting alone does not prevent it.
    if excel_safe and re.fullmatch(r"[+-]?\d{12,}", text):
        text = "'" + text
    return text


def link_header_next(header: str | None, current_url: str) -> str | None:
    from urllib.parse import urljoin

    if not header:
        return None

    # Split on commas that are outside angle brackets and quoted strings.
    parts: list[str] = []
    start = 0
    in_angle = False
    in_quote = False
    escaped = False
    for index, char in enumerate(header):
        if escaped:
            escaped = False
        elif char == "\\" and in_quote:
            escaped = True
        elif char == '"' and not in_angle:
            in_quote = not in_quote
        elif char == "<" and not in_quote:
            in_angle = True
        elif char == ">" and not in_quote:
            in_angle = False
        elif char == "," and not in_angle and not in_quote:
            parts.append(header[start:index].strip())
            start = index + 1
    parts.append(header[start:].strip())

    for part in parts:
        match = re.match(r"\s*<([^>]*)>\s*(.*)", part)
        if not match:
            continue
        target, parameters = match.groups()
        rel = re.search(r"""(?:^|;)\s*rel\s*=\s*(?:"([^"]*)"|'([^']*)'|([^;\s]+))""", parameters, re.IGNORECASE)
        if rel:
            rel_value = next((value for value in rel.groups() if value is not None), "")
            if "next" in rel_value.lower().split():
                return urljoin(current_url, target)
    return None


def retry_delay(value: str | None) -> float | None:
    from email.utils import parsedate_to_datetime

    if not value:
        return None
    try:
        return max(0.0, float(value.strip()))
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


@dataclass
class Page:
    response: httpx.Response
    document: Any
    request_url: str


@dataclass
class RequestState:
    url: str
    params: dict[str, Any]


class RateLimiter:
    def __init__(self, rate: float) -> None:
        self.interval = 1.0 / rate if rate > 0 else 0.0
        self.last_request: float | None = None

    async def wait(self) -> None:
        import asyncio

        if not self.interval:
            return
        now = time.monotonic()
        if self.last_request is not None:
            delay = self.interval - (now - self.last_request)
            if delay > 0:
                await asyncio.sleep(delay)
        self.last_request = time.monotonic()


class APIExporter:
    RETRY_STATUSES = {429, 500, 502, 503, 504}

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.pages_fetched = 0
        self.retries = 0
        self.limiter = RateLimiter(args.rate)
        self.headers = self._headers(args.header)

        if args.token_env:
            token = os.environ.get(args.token_env)
            if not token:
                msg = f"Environment variable {args.token_env!r} is not set"
                raise ExportError(msg)
            header_name = args.token_header
            if not any(key.lower() == header_name.lower() for key in self.headers):
                self.headers[header_name] = f"{args.token_prefix}{token}"

    @staticmethod
    def _headers(items: list[str]) -> dict[str, str]:
        result: dict[str, str] = {}
        for item in items:
            if ":" not in item:
                msg = f"Invalid --header {item!r}; expected 'Name: value'"
                raise ExportError(msg)
            key, value = item.split(":", 1)
            if not key.strip():
                msg = f"Invalid --header {item!r}; header name is empty"
                raise ExportError(msg)
            result[key.strip()] = value.strip()
        return result

    async def fetch(self, client: httpx.AsyncClient, state: RequestState) -> Page:
        import asyncio

        attempts = 0
        while True:
            await self.limiter.wait()
            try:
                async with client.stream("GET", state.url, params=state.params, headers=self.headers) as response:
                    if response.status_code in self.RETRY_STATUSES:
                        if attempts >= self.args.retries:
                            response.raise_for_status()
                        delay = retry_delay(response.headers.get("Retry-After"))
                        if delay is None:
                            delay = min(self.args.retry_backoff * (2**attempts), 60.0)
                        attempts += 1
                        self.retries += 1
                        LOG.warning("HTTP %s; retrying in %.2fs", response.status_code, delay)
                        await asyncio.sleep(delay)
                        continue

                    response.raise_for_status()
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > self.args.max_page_bytes:
                            msg = f"Response page exceeds --max-page-bytes ({self.args.max_page_bytes})"
                            raise ExportError(msg)
                    try:
                        document = json.loads(body)
                    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                        msg = f"Response was not valid JSON: {exc}"
                        raise ExportError(msg) from exc
                    return Page(response, document, str(response.url))
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempts >= self.args.retries:
                    msg = f"Request failed after {attempts} retries: {exc}"
                    raise ExportError(msg) from exc
                delay = min(self.args.retry_backoff * (2**attempts), 60.0)
                attempts += 1
                self.retries += 1
                LOG.warning("Request error; retrying in %.2fs: %s", delay, exc)
                await asyncio.sleep(delay)

    def selected_records(self, page: Page) -> list[Any]:
        selected = parse_jsonpath(self.args.path, page.document)
        if not selected:
            return []
        # The path normally selects the array itself (e.g. data.results[*]).
        if len(selected) == 1 and isinstance(selected[0], list):
            selected = selected[0]
        if not all(isinstance(item, dict) for item in selected):
            msg = f"--path {self.args.path!r} must select an array of objects"
            raise ExportError(msg)
        return selected

    def next_state(self, page: Page, state: RequestState, page_number: int, record_count: int) -> RequestState | None:
        from urllib.parse import urljoin

        mode = self.args.paginate
        params = dict(state.params)

        if mode == "none":
            return None
        if mode == "link-header":
            url = link_header_next(page.response.headers.get("Link"), page.request_url)
            return RequestState(url, {}) if url else None
        if mode == "next-url-field":
            value = first_jsonpath(self.args.next_url_field, page.document)
            return RequestState(urljoin(page.request_url, str(value)), {}) if value else None
        if mode == "cursor-field":
            value = first_jsonpath(self.args.cursor_field, page.document)
            if value is None or value == "":
                return None
            params[self.args.cursor_param] = value
            return RequestState(state.url, params)
        if mode == "page-param":
            params[self.args.page_param] = page_number + 1
            return RequestState(state.url, params)
        if mode == "offset-param":
            try:
                current_offset = int(params.get(self.args.offset_param, self.args.offset_start))
            except (TypeError, ValueError):
                current_offset = self.args.offset_start
            params[self.args.offset_param] = current_offset + (
                self.args.offset_step or record_count or self.args.page_size
            )
            return RequestState(state.url, params)
        msg = f"Unknown pagination mode: {mode}"
        raise ExportError(msg)

    async def pages(self, client: httpx.AsyncClient) -> Iterable[Page]:
        state = RequestState(self.args.url, dict(self.args.params))
        page_number = 0
        while page_number < self.args.max_pages:
            page = await self.fetch(client, state)
            page_number += 1
            self.pages_fetched += 1
            records = self.selected_records(page)
            next_state = self.next_state(page, state, page_number, len(records))
            yield page
            if next_state is None:
                break
            state = next_state

    async def run(self) -> None:
        started = time.monotonic()
        timeout = httpx.Timeout(self.args.timeout)
        limits = httpx.Limits(max_connections=1, max_keepalive_connections=1)

        async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
            page_iterator = self.pages(client).__aiter__()
            sampled_pages: list[Page] = []
            for _ in range(self.args.infer_from):
                try:
                    sampled_pages.append(await page_iterator.__anext__())
                except StopAsyncIteration:
                    break

            schema: list[str] = []
            for page in sampled_pages:
                for record in self.selected_records(page):
                    for row in flatten_record(record, self.args.flatten, self.args.explode):
                        for key in row:
                            if key not in schema:
                                schema.append(key)

            await self.write_pages(page_iterator, sampled_pages, schema)

        elapsed = time.monotonic() - started
        LOG.warning(
            "Done: %d pages, %d rows, %d retries, %.2fs",
            self.pages_fetched,
            getattr(self, "rows_written", 0),
            self.retries,
            elapsed,
        )

    async def write_pages(self, page_iterator: Any, sampled_pages: list[Page], schema: list[str]) -> None:
        output = Path(self.args.out)
        output.parent.mkdir(parents=True, exist_ok=True)
        parquet = (self.args.format == "parquet") or (
            self.args.format == "auto" and output.suffix.lower() in {".parquet", ".pq"}
        )
        self.rows_written = 0
        extra_fields: set[str] = set()
        sidecar_path = Path(str(output) + ".sidecar.jsonl")
        extra_path = Path(str(output) + ".extra-columns")

        if parquet:
            try:
                pass
            except ImportError as exc:
                msg = "Parquet output requires pyarrow: python -m pip install pyarrow"
                raise ExportError(msg) from exc
            if self.args.excel_safe:
                LOG.warning("--excel-safe applies only to CSV output")
            await self._write_parquet(output, sampled_pages, page_iterator, schema, pa, pq, extra_fields, sidecar_path)
        else:
            await self._write_csv(output, sampled_pages, page_iterator, schema, extra_fields, sidecar_path)

        if extra_fields:
            extra_path.write_text("".join(f"{key}\n" for key in sorted(extra_fields)), encoding="utf-8")
            LOG.warning("New fields appeared after schema inference; see %s", extra_path)

    def rows_from_page(self, page: Page) -> Iterable[dict[str, Any]]:
        for record in self.selected_records(page):
            yield from flatten_record(record, self.args.flatten, self.args.explode)

    def handle_row(
        self, row: dict[str, Any], schema: list[str], extras: set[str], sidecar: TextIO, page_number: int
    ) -> dict[str, Any]:
        new_keys = [key for key in row if key not in schema]
        if new_keys:
            extras.update(new_keys)
            if self.args.on_new_field == "sidecar" and sidecar is not None:
                sidecar.write(
                    json.dumps(
                        {
                            "page": page_number,
                            "row": self.rows_written + 1,
                            "extra": {key: row[key] for key in new_keys},
                        },
                        ensure_ascii=False,
                        default=str,
                    )
                    + "\n"
                )
        return {key: row.get(key) for key in schema}

    @staticmethod
    def open_sidecar(path: Path, mode: str) -> TextIO | None:
        path.parent.mkdir(parents=True, exist_ok=True)
        return path.open(mode, encoding="utf-8") if mode else None

    async def _write_csv(
        self, output: Path, sampled: list[Page], iterator: Any, schema: list[str], extras: set[str], sidecar_path: Path
    ) -> None:
        encoding = "utf-8-sig" if self.args.excel_bom else "utf-8"
        with output.open("w", encoding=encoding, newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=schema, extrasaction="ignore", quoting=csv.QUOTE_MINIMAL)
            writer.writeheader()
            sidecar = self.open_sidecar(sidecar_path, "w" if self.args.on_new_field == "sidecar" else "")
            try:
                page_number = 0
                for page in itertools.chain(sampled, await self.collect_async(iterator)):
                    page_number += 1
                    for row in self.rows_from_page(page):
                        fixed = self.handle_row(row, schema, extras, sidecar, page_number)
                        writer.writerow({
                            key: csv_value(value, self.args.excel_safe, self.args.max_cell_bytes)
                            for key, value in fixed.items()
                        })
                        self.rows_written += 1
            finally:
                if sidecar:
                    sidecar.close()

    async def _write_parquet(
        self,
        output: Path,
        sampled: list[Page],
        iterator: Any,
        schema: list[str],
        pa: Any,
        pq: Any,
        extras: set[str],
        sidecar_path: Path,
    ) -> None:
        sample_rows = [row for page in sampled for row in self.rows_from_page(page)]
        types: dict[str, Any] = {}
        for key in schema:
            values = [row.get(key) for row in sample_rows if row.get(key) is not None]
            types[key] = self.arrow_type(values, pa)

        arrow_schema = pa.schema([pa.field(key, types[key], nullable=True) for key in schema])
        writer = pq.ParquetWriter(output, arrow_schema, compression=self.args.compression)
        sidecar = self.open_sidecar(sidecar_path, "w" if self.args.on_new_field == "sidecar" else "")
        batch: list[dict[str, Any]] = []

        def flush() -> None:
            if not batch:
                return
            columns: dict[str, Any] = {}
            for key in schema:
                values = [self.coerce_arrow(row.get(key), types[key]) for row in batch]
                columns[key] = pa.array(values, type=types[key])
            writer.write_table(pa.table(columns, schema=arrow_schema))
            batch.clear()

        try:
            page_number = 0
            for page in itertools.chain(sampled, await self.collect_async(iterator)):
                page_number += 1
                for row in self.rows_from_page(page):
                    fixed = self.handle_row(row, schema, extras, sidecar, page_number)
                    batch.append(fixed)
                    self.rows_written += 1
                    if len(batch) >= self.args.batch_size:
                        flush()
            flush()
        finally:
            writer.close()
            if sidecar:
                sidecar.close()

    @staticmethod
    def arrow_type(values: list[Any], pa: Any):
        if not values:
            return pa.string()
        if all(isinstance(value, bool) for value in values):
            return pa.bool_()
        if all(isinstance(value, int) and not isinstance(value, bool) for value in values):
            return pa.int64()
        if all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in values):
            return pa.float64()
        return pa.string()

    @staticmethod
    def coerce_arrow(value: Any, arrow_type: Any) -> Any:
        if value is None:
            return None
        type_name = str(arrow_type)
        if type_name == "string":
            return value if isinstance(value, str) else json_cell(value)
        if type_name == "bool":
            if isinstance(value, bool):
                return value
            if isinstance(value, str):
                return value.lower() in {"true", "1", "yes"}
            return bool(value)
        if type_name == "int64":
            return int(value)
        if type_name == "double":
            return float(value)
        return value

    @staticmethod
    async def collect_async(iterator: Any) -> list[Page]:
        """Collect remaining pages for simple ordered output iteration."""
        pages: list[Page] = []
        async for page in iterator:
            pages.append(page)
        return pages


def load_config(path: str | None) -> dict[str, Any]:
    import yaml

    if not path:
        return {}
    try:
        pass
    except ImportError as exc:
        msg = "YAML config requires PyYAML: python -m pip install PyYAML"
        raise ExportError(msg) from exc
    try:
        value = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        msg = f"Cannot read config {path!r}: {exc}"
        raise ExportError(msg) from exc
    if not isinstance(value, dict):
        msg = "The config file must contain a YAML mapping"
        raise ExportError(msg)
    return {str(key).replace("-", "_"): item for key, item in value.items()}


def build_parser(defaults: dict[str, Any]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="api-to-csv", description="Stream a paginated JSON API array to CSV or Parquet."
    )
    parser.add_argument("url", nargs="?", help="Starting API URL")
    parser.add_argument("--config", help="YAML configuration file")
    parser.add_argument("--path", default="data.results[*]", help="JSONPath selecting records")
    parser.add_argument(
        "--paginate",
        choices=["none", "page-param", "offset-param", "cursor-field", "link-header", "next-url-field"],
        default="none",
    )
    parser.add_argument("--max-pages", type=int, default=500)
    parser.add_argument("--infer-from", type=int, default=2, help="Pages to sample for schema")
    parser.add_argument("--flatten", default=".", help="Separator for nested object keys")
    parser.add_argument("--explode", action="store_true", help="Expand arrays into rows")
    parser.add_argument("--out", default="output.csv")
    parser.add_argument("--format", choices=["auto", "csv", "parquet"], default="auto")
    parser.add_argument("--compression", default="zstd")
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--on-new-field", choices=["drop", "sidecar"], default="sidecar")
    parser.add_argument("--rate", type=float, default=0.0, help="Maximum requests per second")
    parser.add_argument("--retries", type=int, default=5)
    parser.add_argument("--retry-backoff", type=float, default=1.0)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--max-page-bytes", type=int, default=50 * 1024 * 1024)
    parser.add_argument("--max-cell-bytes", type=int, default=1_000_000)
    parser.add_argument("--header", action="append", default=[], help="Request header, repeatable")
    parser.add_argument("--token-env", help="Read bearer token from this environment variable")
    parser.add_argument("--token-header", default="Authorization")
    parser.add_argument("--token-prefix", default="Bearer ")
    parser.add_argument("--param", action="append", default=[], help="Query parameter, KEY=VALUE")
    parser.add_argument("--page-param", default="page")
    parser.add_argument("--offset-param", default="offset")
    parser.add_argument("--offset-start", type=int, default=0)
    parser.add_argument("--offset-step", type=int, default=0, help="0 uses page record count")
    parser.add_argument("--page-size", type=int, default=100)
    parser.add_argument("--cursor-field", help="JSONPath to the next cursor")
    parser.add_argument("--cursor-param", default="cursor")
    parser.add_argument("--next-url-field", help="JSONPath to the next page URL")
    parser.add_argument("--excel-safe", action="store_true")
    parser.add_argument("--excel-bom", action="store_true", help="Write UTF-8 BOM for Excel")
    parser.add_argument("--verbose", action="store_true")

    # Config values become argparse defaults, while explicitly supplied CLI
    # flags still take precedence.
    valid = {action.dest for action in parser._actions}
    parser.set_defaults(**{key: value for key, value in defaults.items() if key in valid})
    return parser


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    argv = list(sys.argv[1:] if argv is None else argv)
    pre_parser = argparse.ArgumentParser(add_help=False)
    pre_parser.add_argument("--config")
    known, _ = pre_parser.parse_known_args(argv)
    defaults = load_config(known.config)

    # Accept config headers as a mapping or a list of "Name: value" strings.
    if isinstance(defaults.get("header"), dict):
        defaults["header"] = [f"{key}: {value}" for key, value in defaults["header"].items()]
    elif isinstance(defaults.get("header"), str):
        defaults["header"] = [defaults["header"]]

    parser = build_parser(defaults)
    args = parser.parse_args(argv)
    if not args.url:
        parser.error("provide a URL as the first argument or set url in the config")
    if args.max_pages < 1 or args.infer_from < 1:
        parser.error("--max-pages and --infer-from must be at least 1")
    if args.rate < 0 or args.retries < 0:
        parser.error("--rate and --retries cannot be negative")
    if args.max_page_bytes < 1 or args.max_cell_bytes < 1:
        parser.error("byte limits must be positive")
    if args.paginate == "cursor-field" and not args.cursor_field:
        parser.error("--paginate cursor-field requires --cursor-field")
    if args.paginate == "next-url-field" and not args.next_url_field:
        parser.error("--paginate next-url-field requires --next-url-field")

    args.params = {}
    for item in args.param:
        if "=" not in item:
            parser.error(f"invalid --param {item!r}; expected KEY=VALUE")
        key, value = item.split("=", 1)
        args.params[key] = value
    if args.paginate == "page-param":
        args.params.setdefault(args.page_param, 1)
    elif args.paginate == "offset-param":
        args.params.setdefault(args.offset_param, args.offset_start)
    return args


def main() -> int:
    import asyncio

    try:
        args = parse_args()
        logging.basicConfig(
            level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s: %(message)s"
        )
        asyncio.run(APIExporter(args).run())
        return 0
    except (ExportError, httpx.HTTPError, OSError) as exc:
        print(f"api-to-csv: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
