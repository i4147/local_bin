#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: homeprobe.py -- "homeprobe", a concurrent homelab
health checker driven by a TOML config of [[check]] tables (tcp, http, cron, command,
ping, udp) that runs all checks under a global deadline and reports text, JSON or
Prometheus metrics with a status-derived exit code; single-file tool for Linux/Termux
(shebang '#!/data/data/com.termux/files/usr/bin/env python'), Python 3.11+ (tomllib,
asyncio), standard library only.

PURPOSE & SCOPE
- Read a TOML config (default homeprobe.toml) containing an array of [[check]]
  tables; execute every check concurrently (asyncio wrapper over thread-executed
  blocking probes); never let one broken check abort the dashboard.
- Statuses: ok, warn, fail, unknown, config_error. Exit codes: 2 when any fail or
  config_error, 1 when any warn or unknown, else 0.

FUNCTIONAL REQUIREMENTS
- Exact argparse surface (main, description "One dashboard for the services you
  run."): -c/--config (default "homeprobe.toml", "TOML config file"); -j/--json
  (store_true, "emit JSON"); -f/--format (choices text|prometheus, default None;
  --json implies json, plain default is text); -d/--deadline (float, default 30.0,
  "global deadline in seconds (default: 30)"); -i/--insecure (store_true, disable
  TLS certificate verification (unsafe)); -s/--sni (override TLS SNI name for HTTPS
  checks). A non-positive deadline is parser.error("--deadline must be greater than
  zero").
- Config loading: open binary + tomllib.load; OSError or TOMLDecodeError prints
  "homeprobe: cannot read {config}: {exc}" to stderr and exits 2; config["check"]
  must be a list ("homeprobe: top-level 'check' must be an array of tables", exit 2).
- Execution model: asyncio.run(run_checks(...)) -- one asyncio task per check, each
  running the blocking probe via asyncio.to_thread; asyncio.wait with the global
  deadline; unfinished tasks are cancelled and produce a fail Result with detail
  f"global deadline exceeded ({deadline:g}s); result unavailable" and error "global
  deadline exceeded"; any unexpected exception becomes a fail Result named
  "unknown". Results are sorted back into config order.
- Check kinds (kind field, case-insensitive; every check needs a non-empty name,
  validated first so config errors are consistent; a check that is not a table,
  misses required fields, or has invalid values yields a config_error Result with
  detail "CONFIG ERROR: {exc}"):
  - tcp: required name, host, port (int); optional timeout (default 5 s).
    socket.create_connection((host, port), timeout); ok with connect latency and
    detail "{host}:{port} accepting"; OSError/ValueError -> fail with the error.
  - http: required name, url (absolute http/ or https:// URL with hostname); tables
    expect and tls; headers table; retries int 1-10 (default 3). GET via a custom
    opener (HTTPSHandler with the SSL context; insecure disables verification),
    HTTPError responses count as responses (never retried); body capped at 256 KiB;
    transport errors (URLError, TimeoutError, socket.timeout, OSError) retried with
    backoff min(0.2 * 2**attempt, 1.0); exhausted -> fail "request failed after
    {retries} attempt(s): {reason}". Expectations: expect.status (single or list)
    -> "expected status {codes}, got {code}"; expect.body_contains -> "body does not
    contain {x!r}"; expect.stdout_matches (regex over the decoded body) -> "body
    does not match {x!r}" (invalid regex -> config error "invalid
    expect.stdout_matches regex: {exc}"); expect.max_ms -> warning "slow response
    ({ms:.0f} ms > {max} ms)". Status >= 400 adds "HTTP {code}". For https, a
    separate TLS handshake (see _tls_expiry) yields remaining days: expired ->
    "certificate expired {-days:.1f} days ago"; within tls.warn_days (default 21) ->
    "certificate expires in {days:.1f} days" (warn); detail gains "cert {days:.0f}d";
    handshake failures add "TLS certificate check failed: {exc}". Problems starting
    with "expected status", "body does not", "HTTP ", "TLS certificate", or
    "certificate expired" are hard (fail); others are warnings. Detail joins status
    code, cert days, "{KB:.1f} KB", optional "INSECURE TLS verification disabled"
    with " " + chr(0xB7) + " " separators, then " " + chr(0x2014) + " " plus the
    problem list when present.
  - cron: required name, success_file, max_age. Missing heartbeat file -> warn
    "heartbeat file missing: {file}"; other OSError -> fail; age = max(0, now -
    mtime); stale (age > max_age) -> warn f"last success {age_hours:.1f}h ago
    (expected {<=} {max_hours:g}h)" with {<=} being chr(0x2264) and error
    "heartbeat is stale"; fresh -> ok f"last success {age_hours:.1f}h ago (max
    {max_hours:g}h)".
  - command: required name, command; runs via subprocess.run(shell=True, text=True,
    captured, timeout, check=False). Timeout -> fail "command timed out after
    {timeout:g}s" (error "timeout"); OSError -> fail. Non-zero exit adds "exit code
    {rc}"; expect.stdout_matches regex over stdout -> "stdout does not match {x!r}";
    expect.max_ms -> "slow command ({ms:.0f} ms > {max} ms)". Non-zero exit or a
    stdout mismatch is fail; other problems warn. Detail is stdout[:200] or
    stderr[:200] or f"exit {rc}", plus problems appended after " " + chr(0x2014)
    + " ".
  - ping: required name, host; count int 1-20 (default 3, else "'count' must be
    between 1 and 20"). Runs ["ping", "-c", "{count}", "-W", "2", host] with
    timeout max(4, count * 2 + 2). Missing ping binary -> config_error "ping
    executable not found"; timeout -> fail "ping timed out". Loss parsed from
    r"(\d+(?:\.\d+)?)%\s*packet loss" (case-insensitive); RTT from
    r"=\s*([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+)\s*ms" (avg = group 2, jitter = group
    3 - group 1). Non-zero exit or no loss figure -> fail with the last output line
    (or "host unreachable"). Detail "{host}, {loss:g}% loss" plus ", avg {avg:g}
    ms, jitter {jitter:g} ms" (jitter floored at 0); ok when loss == 0 else warn.
  - udp: always an unknown Result: "UDP cannot be reliably probed; use a handshake
    file or TCP fallback".
  - any other kind -> config error f"unsupported check kind {kind!r}".
- Text output: header "SERVICE", "KIND", "STATUS" columns sized to content, latency
  right-aligned width 8 ("LATENCY" header), then "DETAIL"; rows print
  "{name}  {kind}  {STATUS}  {latency}  {detail}" with latency "{ms:.0f} ms" or
  chr(0x2014); summary line "SUMMARY {ok}/{n} ok {sep} {fail} fail {sep} {warn}
  warn {sep} {unknown} unknown {sep} {config_error} config error {sep} exit {code}"
  where {sep} is " " + chr(0xB7) + " "; with --insecure an extra line "WARNING:
  --insecure disables TLS certificate verification.".
- JSON output: json.dumps(indent=2) of {"version": 1, "generated_at": current UTC
  datetime isoformat, "summary": {"total": n, "exit_code": code, "counts": {ok,
  warn, fail, unknown, config_error}}, "checks": [asdict(result), ...]}.
- Prometheus output: HELP/TYPE headers for gauges homeprobe_check_status (0=ok,
  1=warn, 2=fail, 3=unknown, 4=config_error), homeprobe_check_latency_seconds,
  homeprobe_tls_days_remaining; per result "homeprobe_check_status{name=...,kind=...
  } {value}", latency seconds as "{v:.6f}" when present, tls days as "{v:.3f}"; label
  values escape backslash, double quote and newline.

PUBLIC INTERFACE
- @dataclass Result(name: str, kind: str, status: str, latency_ms: float | None,
  detail: str, error: str | None = None, tls_days_remaining: float | None = None).
- _STATUS_ORDER: dict[str, int] = {"ok": 0, "warn": 1, "unknown": 2, "fail": 3,
  "config_error": 4} (module-level status ranking).
- parse_duration(value: Any, *, default: float | None = None) -> float: accepts
  numbers (seconds; negative -> ValueError "duration cannot be negative"), or
  strings matching \s*(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)?\s* (unit default s;
  multipliers ms 0.001, s 1, m 60, h 3600, d 86400); None uses default or raises
  "duration is required"; anything else raises f"invalid duration: {value!r}".
- _config_error(check: dict, index: int, exc: Exception) -> Result (name defaults to
  f"check-{index + 1}", kind to "unknown"); _required(check, key) -> Any (raises
  f"missing required field {key!r}" for None or ""); _check_timeout(check) -> float
  (timeout field, default 5.0); _expect(check) -> dict ("'expect' must be a table").
- _run_tcp(check) -> Result; _tls_expiry(url: str, timeout: float, insecure: bool,
  sni: str | None = None) -> float: urlsplit the URL, host required ("HTTPS URL has
  no hostname"), port or 443; default SSL context (verification disabled when
  insecure); raw socket + context.wrap_socket(server_hostname=sni or host); missing
  peer certificate raises ssl.SSLError "peer did not provide a certificate"; return
  (ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) / 86400.
- _http_request(url, timeout, headers: dict[str, str], insecure) -> tuple[int, bytes,
  float]: opener with HTTPSHandler(context) + HTTPHandler; HTTPError becomes the
  response; read at most 256 * 1024 + 1 bytes, return the first 256 * 1024 and the
  time-to-first-byte in ms.
- _resolve_headers(raw_headers) -> dict[str, str]: values matching
  ${ENV:([A-Za-z_][A-Za-z0-9_]*)} are replaced from os.environ (unset ->
  f"environment variable {name!r} is not set"); a value merely containing "${ENV:"
  raises f"invalid environment reference in header {key!r}".
- _run_http(check, insecure: bool, sni: str | None) -> Result; _run_cron(check, now:
  float) -> Result; _run_command(check) -> Result; _run_ping(check) -> Result;
  _run_check(check, index, insecure, sni, now) -> Result (dispatch + config-error
  wrapping of KeyError, TypeError, ValueError, OSError).
- async _run_one(check, index, insecure, sni, now) -> Result (asyncio.to_thread plus
  exception guard); async run_checks(checks: list[dict], *, insecure: bool, sni:
  str | None, deadline: float) -> list[Result] as described above.
- _exit_code(results) -> int; _format_text(results, insecure: bool) -> str;
  _prometheus(results) -> str.
- main(argv: list[str] | None = None) -> int as described above.
- Guard "if __name__ == '__main__': raise SystemExit(main())".

ARCHITECTURE & ALGORITHMS
- Hybrid concurrency: asyncio event loop scheduling one thread per check via
  to_thread, so blocking socket/subprocess probes stay responsive under one deadline.
- Duration handling is centralized in parse_duration and reused for timeouts and
  max_age.
- Lazy imports inside functions: ssl, subprocess, asyncio, tomllib; module level
  stays stdlib-light (argparse, dataclasses, datetime, json, os, pathlib, re,
  socket, sys, time, typing, urllib).
- Header secrets are only accepted via ${ENV:NAME} references -- never literals.
- Latency semantics: http reports time-to-first-byte as latency; command and ping
  report total wall time; tcp reports connect time.

EDGE CASES & ERROR HANDLING
- Broken checks (missing fields, bad tables, invalid regexes, unsupported kinds)
  produce config_error results, never abort the run.
- HTTP status responses are never retried; only transport errors are.
- Ping output without a parseable loss percentage is a fail (last output line as
  detail); missing ping binary is a config_error, not a fail.
- The global deadline converts stragglers into explicit failures.
- File-read errors, bad TOML and non-array check tables exit 2 before probing.

NON-FUNCTIONAL
- Deterministic ordering: results keep config order regardless of completion.
- Bounded resource use: 256 KiB body cap, ping count capped at 20 with a computed
  subprocess timeout, one retry backoff curve capped at 1 s.
- Config values may embed secrets only through environment references; the text
  report warns loudly when --insecure is active."""

from __future__ import annotations
import argparse
from dataclasses import asdict, dataclass
import datetime as dt
import json
import os
from pathlib import Path
import re
import socket
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request


@dataclass
class Result:
    name: str
    kind: str
    status: str
    latency_ms: float | None
    detail: str
    error: str | None = None
    tls_days_remaining: float | None = None


_STATUS_ORDER: dict[str, int] = {"ok": 0, "warn": 1, "unknown": 2, "fail": 3, "config_error": 4}


def parse_duration(value: Any, *, default: float | None = None) -> float:
    """Parse durations such as 2s, 26h, 500ms, or a numeric number of seconds."""

    if value is None:
        if default is not None:
            return default
        msg = "duration is required"
        raise ValueError(msg)
    if isinstance(value, (int, float)):
        if value < 0:
            msg = "duration cannot be negative"
            raise ValueError(msg)
        return float(value)
    if not isinstance(value, str):
        msg = f"invalid duration: {value!r}"
        raise ValueError(msg)

    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)?\s*", value)
    if not match:
        msg = f"invalid duration: {value!r}"
        raise ValueError(msg)
    amount = float(match.group(1))
    unit = match.group(2) or "s"
    return amount * {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


def _config_error(check: dict[str, Any], index: int, exc: Exception) -> Result:
    name = str(check.get("name") or f"check-{index + 1}")
    kind = str(check.get("kind") or "unknown")
    return Result(name, kind, "config_error", None, f"CONFIG ERROR: {exc}", str(exc))


def _required(check: dict[str, Any], key: str) -> Any:
    value = check.get(key)
    if value is None or value == "":
        msg = f"missing required field {key!r}"
        raise ValueError(msg)
    return value


def _check_timeout(check: dict[str, Any]) -> float:
    return parse_duration(check.get("timeout"), default=5.0)


def _expect(check: dict[str, Any]) -> dict[str, Any]:
    value = check.get("expect", {})
    if not isinstance(value, dict):
        msg = "'expect' must be a table"
        raise ValueError(msg)
    return value


def _run_tcp(check: dict[str, Any]) -> Result:

    name = str(_required(check, "name"))
    host = str(_required(check, "host"))
    port = int(_required(check, "port"))
    timeout = _check_timeout(check)
    start = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            elapsed = (time.monotonic() - start) * 1000
        return Result(name, "tcp", "ok", elapsed, f"{host}:{port} accepting")
    except (OSError, ValueError) as exc:
        elapsed = (time.monotonic() - start) * 1000
        return Result(name, "tcp", "fail", elapsed, str(exc), str(exc))


def _tls_expiry(url: str, timeout: float, insecure: bool, sni: str | None = None) -> float:
    """Return days until the peer leaf certificate expires.

    The default SSL context verifies the chain during the handshake. Python's
    standard library does not expose the full verified chain on all supported
    Python versions, so this checks chain validity via the handshake and reads
    the leaf certificate's expiry.
    """

    import ssl

    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname
    if not host:
        msg = "HTTPS URL has no hostname"
        raise ValueError(msg)
    port = parsed.port or 443

    context = ssl.create_default_context()
    if insecure:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

    with socket.create_connection((host, port), timeout=timeout) as raw:
        with context.wrap_socket(raw, server_hostname=sni or host) as conn:
            cert = conn.getpeercert()
            if not cert:
                msg = "peer did not provide a certificate"
                raise ssl.SSLError(msg)
            not_after = ssl.cert_time_to_seconds(cert["notAfter"])

    return (not_after - time.time()) / 86400


def _http_request(url: str, timeout: float, headers: dict[str, str], insecure: bool) -> tuple[int, bytes, float]:

    import ssl

    context = ssl.create_default_context()
    if insecure:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

    request = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), urllib.request.HTTPHandler())
    started = time.monotonic()
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        # HTTP status responses are not transport failures and are not retried.
        response = exc

    with response:
        ttfb_ms = (time.monotonic() - started) * 1000
        body = response.read(256 * 1024 + 1)
        return int(response.status), body[: 256 * 1024], ttfb_ms


def _resolve_headers(raw_headers: Any) -> dict[str, str]:

    if raw_headers is None:
        return {}
    if not isinstance(raw_headers, dict):
        msg = "'headers' must be a table"
        raise ValueError(msg)

    result: dict[str, str] = {}
    for key, raw_value in raw_headers.items():
        value = str(raw_value)
        # Secret values must be provided as ${ENV:VARIABLE_NAME}.
        match = re.fullmatch(r"\$\{ENV:([A-Za-z_][A-Za-z0-9_]*)\}", value)
        if match:
            env_name = match.group(1)
            if env_name not in os.environ:
                msg = f"environment variable {env_name!r} is not set"
                raise ValueError(msg)
            value = os.environ[env_name]
        elif re.search(r"\$\{ENV:", value):
            msg = f"invalid environment reference in header {key!r}"
            raise ValueError(msg)
        result[str(key)] = value
    return result


def _run_http(check: dict[str, Any], insecure: bool, sni: str | None) -> Result:

    import ssl

    name = str(_required(check, "name"))
    url = str(_required(check, "url"))
    timeout = _check_timeout(check)
    expect = _expect(check)
    tls_cfg = check.get("tls", {})
    if not isinstance(tls_cfg, dict):
        msg = "'tls' must be a table"
        raise ValueError(msg)

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        msg = "'url' must be an absolute http:// or https:// URL"
        raise ValueError(msg)

    headers = _resolve_headers(check.get("headers"))
    retries = int(check.get("retries", 3))
    if retries < 1 or retries > 10:
        msg = "'retries' must be between 1 and 10"
        raise ValueError(msg)

    start = time.monotonic()
    last_error: str | None = None
    status_code: int | None = None
    body = b""
    request_latency_ms: float | None = None

    for attempt in range(retries):
        try:
            status_code, body, request_latency_ms = _http_request(url, timeout, headers, insecure)
            last_error = None
            break
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            last_error = str(reason)
            if attempt + 1 < retries:
                time.sleep(min(0.2 * (2**attempt), 1.0))

    total_ms = (time.monotonic() - start) * 1000
    if last_error is not None or status_code is None:
        return Result(
            name, "http", "fail", total_ms, f"request failed after {retries} attempt(s): {last_error}", last_error
        )

    details = [str(status_code)]
    status = "ok"
    problems: list[str] = []

    expected_status = expect.get("status")
    if expected_status is not None:
        expected_codes = expected_status if isinstance(expected_status, list) else [expected_status]
        if status_code not in expected_codes:
            problems.append(f"expected status {expected_codes}, got {status_code}")

    body_contains = expect.get("body_contains")
    if body_contains is not None and str(body_contains) not in body.decode("utf-8", "replace"):
        problems.append(f"body does not contain {body_contains!r}")

    stdout_matches = expect.get("stdout_matches")
    if stdout_matches is not None:
        try:
            if not re.search(str(stdout_matches), body.decode("utf-8", "replace")):
                problems.append(f"body does not match {stdout_matches!r}")
        except re.error as exc:
            msg = f"invalid expect.stdout_matches regex: {exc}"
            raise ValueError(msg) from exc

    max_ms = expect.get("max_ms")
    if max_ms is not None and request_latency_ms is not None and request_latency_ms > float(max_ms):
        status = "warn"
        problems.append(f"slow response ({request_latency_ms:.0f} ms > {max_ms} ms)")

    if status_code >= 400:
        problems.append(f"HTTP {status_code}")

    tls_days: float | None = None
    if parsed.scheme == "https":
        try:
            tls_days = _tls_expiry(url, timeout, insecure, sni=sni)
            warn_days = float(tls_cfg.get("warn_days", 21))
            if tls_days <= 0:
                problems.append(f"certificate expired {-tls_days:.1f} days ago")
            elif tls_days <= warn_days:
                status = "warn" if status != "fail" else status
                problems.append(f"certificate expires in {tls_days:.1f} days")
            details.append(f"cert {tls_days:.0f}d")
        except (OSError, ssl.SSLError, ValueError, KeyError) as exc:
            problems.append(f"TLS certificate check failed: {exc}")

    if problems:
        # Unexpected HTTP status/body and TLS errors are failures; latency and
        # near-expiry certificates are warnings.
        hard_problem = any(
            item.startswith(("expected status", "body does not", "HTTP ", "TLS certificate", "certificate expired"))
            for item in problems
        )
        status = "fail" if hard_problem else "warn"

    details.append(f"{len(body) / 1024:.1f} KB")
    if insecure:
        details.append("INSECURE TLS verification disabled")
    detail = " · ".join(details)
    if problems:
        detail += " — " + "; ".join(problems)

    return Result(name, "http", status, request_latency_ms, detail, "; ".join(problems) if problems else None, tls_days)


def _run_cron(check: dict[str, Any], now: float) -> Result:

    name = str(_required(check, "name"))
    success_file = Path(str(_required(check, "success_file")))
    max_age = parse_duration(_required(check, "max_age"))
    try:
        mtime = success_file.stat().st_mtime
    except FileNotFoundError:
        return Result(name, "cron", "warn", None, f"heartbeat file missing: {success_file}", "heartbeat file missing")
    except OSError as exc:
        return Result(name, "cron", "fail", None, str(exc), str(exc))

    age = max(0.0, now - mtime)
    age_hours = age / 3600
    max_hours = max_age / 3600
    if age > max_age:
        return Result(
            name,
            "cron",
            "warn",
            None,
            f"last success {age_hours:.1f}h ago (expected ≤ {max_hours:g}h)",
            "heartbeat is stale",
        )
    return Result(name, "cron", "ok", None, f"last success {age_hours:.1f}h ago (max {max_hours:g}h)")


def _run_command(check: dict[str, Any]) -> Result:

    import subprocess

    name = str(_required(check, "name"))
    command = str(_required(check, "command"))
    timeout = _check_timeout(check)
    expect = _expect(check)
    started = time.monotonic()

    try:
        completed = subprocess.run(
            command, shell=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        elapsed = (time.monotonic() - started) * 1000
        return Result(name, "command", "fail", elapsed, f"command timed out after {timeout:g}s", "timeout")
    except OSError as exc:
        elapsed = (time.monotonic() - started) * 1000
        return Result(name, "command", "fail", elapsed, str(exc), str(exc))

    elapsed = (time.monotonic() - started) * 1000
    stdout = completed.stdout.strip()
    stderr = completed.stderr.strip()
    problems: list[str] = []

    if completed.returncode != 0:
        problems.append(f"exit code {completed.returncode}")

    pattern = expect.get("stdout_matches")
    if pattern is not None:
        try:
            if not re.search(str(pattern), stdout):
                problems.append(f"stdout does not match {pattern!r}")
        except re.error as exc:
            msg = f"invalid expect.stdout_matches regex: {exc}"
            raise ValueError(msg) from exc

    max_ms = expect.get("max_ms")
    if max_ms is not None and elapsed > float(max_ms):
        problems.append(f"slow command ({elapsed:.0f} ms > {max_ms} ms)")

    status = (
        "fail"
        if completed.returncode != 0
        or (pattern is not None and any(p.startswith("stdout does not match") for p in problems))
        else ("warn" if problems else "ok")
    )
    detail = stdout[:200] or stderr[:200] or f"exit {completed.returncode}"
    if problems:
        detail += " — " + "; ".join(problems)
    return Result(name, "command", status, elapsed, detail, "; ".join(problems) if problems else None)


def _run_ping(check: dict[str, Any]) -> Result:

    import subprocess

    name = str(_required(check, "name"))
    host = str(_required(check, "host"))
    count = int(check.get("count", 3))
    if count < 1 or count > 20:
        msg = "'count' must be between 1 and 20"
        raise ValueError(msg)

    # Linux and macOS both support -c. -W units differ, but these bounds keep
    # the subprocess from hanging indefinitely on either platform.
    command = ["ping", "-c", str(count), "-W", "2", host]
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=max(4, count * 2 + 2),
            check=False,
        )
    except FileNotFoundError:
        elapsed = (time.monotonic() - started) * 1000
        return Result(name, "ping", "config_error", elapsed, "ping executable not found", "ping executable not found")
    except subprocess.TimeoutExpired:
        elapsed = (time.monotonic() - started) * 1000
        return Result(name, "ping", "fail", elapsed, "ping timed out", "timeout")

    elapsed = (time.monotonic() - started) * 1000
    output = completed.stdout
    loss_match = re.search(r"(\d+(?:\.\d+)?)%\s*packet loss", output, re.IGNORECASE)
    rtt_match = re.search(r"=\s*([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+)\s*ms", output)
    if completed.returncode != 0 or not loss_match:
        detail = output.strip().splitlines()[-1] if output.strip() else "host unreachable"
        return Result(name, "ping", "fail", elapsed, detail, detail)

    loss = float(loss_match.group(1))
    jitter = None
    avg = None
    if rtt_match:
        avg = float(rtt_match.group(2))
        jitter = float(rtt_match.group(3)) - float(rtt_match.group(1))

    detail = f"{host}, {loss:g}% loss"
    if avg is not None:
        detail += f", avg {avg:g} ms, jitter {max(0.0, jitter or 0.0):g} ms"
    return Result(name, "ping", "ok" if loss == 0 else "warn", elapsed, detail)


def _run_check(check: dict[str, Any], index: int, insecure: bool, sni: str | None, now: float) -> Result:
    try:
        if not isinstance(check, dict):
            msg = "each [[check]] entry must be a table"
            raise ValueError(msg)
        kind = str(_required(check, "kind")).lower()
        # Validate name early for consistent per-check config errors.
        _required(check, "name")
        if kind == "tcp":
            return _run_tcp(check)
        if kind == "http":
            return _run_http(check, insecure, sni)
        if kind == "cron":
            return _run_cron(check, now)
        if kind == "command":
            return _run_command(check)
        if kind == "ping":
            return _run_ping(check)
        if kind == "udp":
            name = str(check["name"])
            return Result(
                name, "udp", "unknown", None, "UDP cannot be reliably probed; use a handshake file or TCP fallback"
            )
        msg = f"unsupported check kind {kind!r}"
        raise ValueError(msg)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        return _config_error(check if isinstance(check, dict) else {}, index, exc)


async def _run_one(check: dict[str, Any], index: int, insecure: bool, sni: str | None, now: float) -> Result:

    import asyncio

    try:
        return await asyncio.to_thread(_run_check, check, index, insecure, sni, now)
    except Exception as exc:
        # A broken check should not prevent the rest of the dashboard running.
        return _config_error(check if isinstance(check, dict) else {}, index, exc)


async def run_checks(checks: list[dict[str, Any]], *, insecure: bool, sni: str | None, deadline: float) -> list[Result]:

    import asyncio

    now = time.time()
    tasks = [asyncio.create_task(_run_one(check, i, insecure, sni, now)) for i, check in enumerate(checks)]
    done, pending = await asyncio.wait(tasks, timeout=deadline)

    results: list[Result] = []
    for task in done:
        try:
            results.append(task.result())
        except Exception as exc:
            results.append(Result("unknown", "unknown", "fail", None, str(exc), str(exc)))

    for task in pending:
        task.cancel()
        check = checks[tasks.index(task)]
        results.append(
            Result(
                str(check.get("name") or "unknown"),
                str(check.get("kind") or "unknown"),
                "fail",
                None,
                f"global deadline exceeded ({deadline:g}s); result unavailable",
                "global deadline exceeded",
            )
        )

    # Keep display order the same as the config.
    positions = {str(c.get("name") or f"check-{i + 1}"): i for i, c in enumerate(checks)}
    results.sort(key=lambda result: positions.get(result.name, len(positions)))
    return results


def _exit_code(results: list[Result]) -> int:
    if any(result.status in {"fail", "config_error"} for result in results):
        return 2
    if any(result.status in {"warn", "unknown"} for result in results):
        return 1
    return 0


def _format_text(results: list[Result], insecure: bool) -> str:
    name_width = max([len("SERVICE"), *(len(r.name) for r in results)])
    kind_width = max([len("KIND"), *(len(r.kind) for r in results)])
    status_width = max([len("STATUS"), *(len(r.status.upper()) for r in results)])
    lines = [f"{'SERVICE':<{name_width}}  {'KIND':<{kind_width}}  {'STATUS':<{status_width}}  {'LATENCY':>8}  DETAIL"]
    for result in results:
        latency = f"{result.latency_ms:.0f} ms" if result.latency_ms is not None else "—"
        lines.append(
            f"{result.name:<{name_width}}  {result.kind:<{kind_width}}  "
            f"{result.status.upper():<{status_width}}  {latency:>8}  {result.detail}"
        )

    counts = {
        status: sum(r.status == status for r in results) for status in ("ok", "warn", "fail", "unknown", "config_error")
    }
    lines.append(
        f"SUMMARY {counts['ok']}/{len(results)} ok · {counts['fail']} fail · "
        f"{counts['warn']} warn · {counts['unknown']} unknown · "
        f"{counts['config_error']} config error · exit {_exit_code(results)}"
    )
    if insecure:
        lines.append("WARNING: --insecure disables TLS certificate verification.")
    return "\n".join(lines)


def _prometheus(results: list[Result]) -> str:
    status_value = {"ok": 0, "warn": 1, "fail": 2, "unknown": 3, "config_error": 4}
    lines = [
        "# HELP homeprobe_check_status Check status (0=ok, 1=warn, 2=fail, 3=unknown, 4=config_error).",
        "# TYPE homeprobe_check_status gauge",
        "# HELP homeprobe_check_latency_seconds Check latency in seconds.",
        "# TYPE homeprobe_check_latency_seconds gauge",
        "# HELP homeprobe_tls_days_remaining Days until the HTTPS certificate expires.",
        "# TYPE homeprobe_tls_days_remaining gauge",
    ]

    def label(value: str) -> str:
        return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

    for result in results:
        labels = f'name="{label(result.name)}",kind="{label(result.kind)}"'
        lines.append(f"homeprobe_check_status{{{labels}}} {status_value[result.status]}")
        if result.latency_ms is not None:
            lines.append(f"homeprobe_check_latency_seconds{{{labels}}} {result.latency_ms / 1000:.6f}")
        if result.tls_days_remaining is not None:
            lines.append(f"homeprobe_tls_days_remaining{{{labels}}} {result.tls_days_remaining:.3f}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:

    import asyncio
    import tomllib

    parser = argparse.ArgumentParser(description="One dashboard for the services you run.")
    parser.add_argument("-c", "--config", default="homeprobe.toml", help="TOML config file")
    parser.add_argument("-j", "--json", action="store_true", help="emit JSON")
    parser.add_argument("-f", "--format", choices=("text", "prometheus"), default=None)
    parser.add_argument("-d", "--deadline", type=float, default=30.0, help="global deadline in seconds (default: 30)")
    parser.add_argument("-i", "--insecure", action="store_true", help="disable TLS certificate verification (unsafe)")
    parser.add_argument("-s", "--sni", help="override TLS SNI name for HTTPS checks")
    args = parser.parse_args(argv)

    if args.deadline <= 0:
        parser.error("--deadline must be greater than zero")

    try:
        with open(args.config, "rb") as config_file:
            config = tomllib.load(config_file)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        print(f"homeprobe: cannot read {args.config}: {exc}", file=sys.stderr)
        return 2

    checks = config.get("check", [])
    if not isinstance(checks, list):
        print("homeprobe: top-level 'check' must be an array of tables", file=sys.stderr)
        return 2

    results = asyncio.run(run_checks(checks, insecure=args.insecure, sni=args.sni, deadline=args.deadline))

    output_format = args.format or ("json" if args.json else "text")
    if output_format == "json":
        print(
            json.dumps(
                {
                    "version": 1,
                    "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "summary": {
                        "total": len(results),
                        "exit_code": _exit_code(results),
                        "counts": {
                            status: sum(r.status == status for r in results)
                            for status in ("ok", "warn", "fail", "unknown", "config_error")
                        },
                    },
                    "checks": [asdict(result) for result in results],
                },
                indent=2,
            )
        )
    elif output_format == "prometheus":
        print(_prometheus(results))
    else:
        print(_format_text(results, args.insecure))

    return _exit_code(results)


if __name__ == "__main__":
    raise SystemExit(main())
