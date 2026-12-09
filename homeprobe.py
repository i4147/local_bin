#!/data/data/com.termux/files/usr/bin/env python

"""Homeprobe: a small, concurrent health checker for homelab services."""

from __future__ import annotations

import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any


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
    import re

    if value is None:
        if default is not None:
            return default
        raise ValueError("duration is required")
    if isinstance(value, (int, float)):
        if value < 0:
            raise ValueError("duration cannot be negative")
        return float(value)
    if not isinstance(value, str):
        raise ValueError(f"invalid duration: {value!r}")

    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)?\s*", value)
    if not match:
        raise ValueError(f"invalid duration: {value!r}")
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
        raise ValueError(f"missing required field {key!r}")
    return value


def _check_timeout(check: dict[str, Any]) -> float:
    return parse_duration(check.get("timeout"), default=5.0)


def _expect(check: dict[str, Any]) -> dict[str, Any]:
    value = check.get("expect", {})
    if not isinstance(value, dict):
        raise ValueError("'expect' must be a table")
    return value


def _run_tcp(check: dict[str, Any]) -> Result:
    import socket
    import time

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
    import socket
    import ssl
    import time

    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname
    if not host:
        raise ValueError("HTTPS URL has no hostname")
    port = parsed.port or 443

    context = ssl.create_default_context()
    if insecure:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

    with socket.create_connection((host, port), timeout=timeout) as raw:
        with context.wrap_socket(raw, server_hostname=sni or host) as conn:
            cert = conn.getpeercert()
            if not cert:
                raise ssl.SSLError("peer did not provide a certificate")
            not_after = ssl.cert_time_to_seconds(cert["notAfter"])

    return (not_after - time.time()) / 86400


def _http_request(
    url: str,
    timeout: float,
    headers: dict[str, str],
    insecure: bool,
) -> tuple[int, bytes, float]:
    import ssl
    import time

    context = ssl.create_default_context()
    if insecure:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

    request = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=context),
        urllib.request.HTTPHandler(),
    )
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
    import os
    import re

    if raw_headers is None:
        return {}
    if not isinstance(raw_headers, dict):
        raise ValueError("'headers' must be a table")

    result: dict[str, str] = {}
    for key, raw_value in raw_headers.items():
        value = str(raw_value)
        # Secret values must be provided as ${ENV:VARIABLE_NAME}.
        match = re.fullmatch(r"\$\{ENV:([A-Za-z_][A-Za-z0-9_]*)\}", value)
        if match:
            env_name = match.group(1)
            if env_name not in os.environ:
                raise ValueError(f"environment variable {env_name!r} is not set")
            value = os.environ[env_name]
        elif re.search(r"\$\{ENV:", value):
            raise ValueError(f"invalid environment reference in header {key!r}")
        result[str(key)] = value
    return result


def _run_http(check: dict[str, Any], insecure: bool, sni: str | None) -> Result:
    import re
    import socket
    import ssl
    import time

    name = str(_required(check, "name"))
    url = str(_required(check, "url"))
    timeout = _check_timeout(check)
    expect = _expect(check)
    tls_cfg = check.get("tls", {})
    if not isinstance(tls_cfg, dict):
        raise ValueError("'tls' must be a table")

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("'url' must be an absolute http:// or https:// URL")

    headers = _resolve_headers(check.get("headers"))
    retries = int(check.get("retries", 3))
    if retries < 1 or retries > 10:
        raise ValueError("'retries' must be between 1 and 10")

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
            raise ValueError(f"invalid expect.stdout_matches regex: {exc}") from exc

    max_ms = expect.get("max_ms")
    if max_ms is not None and request_latency_ms is not None:
        if request_latency_ms > float(max_ms):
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
    from pathlib import Path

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
    import re
    import subprocess
    import time

    name = str(_required(check, "name"))
    command = str(_required(check, "command"))
    timeout = _check_timeout(check)
    expect = _expect(check)
    started = time.monotonic()

    try:
        completed = subprocess.run(
            command,
            shell=True,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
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
            raise ValueError(f"invalid expect.stdout_matches regex: {exc}") from exc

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
    import re
    import subprocess
    import time

    name = str(_required(check, "name"))
    host = str(_required(check, "host"))
    count = int(check.get("count", 3))
    if count < 1 or count > 20:
        raise ValueError("'count' must be between 1 and 20")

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
    loss_match = re.search(r"(\d+(?:\.\d+)?)%\s*packet loss", output, re.I)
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
            raise ValueError("each [[check]] entry must be a table")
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
        raise ValueError(f"unsupported check kind {kind!r}")
    except (KeyError, TypeError, ValueError, OSError) as exc:
        return _config_error(check if isinstance(check, dict) else {}, index, exc)


async def _run_one(check: dict[str, Any], index: int, insecure: bool, sni: str | None, now: float) -> Result:
    import asyncio

    try:
        return await asyncio.to_thread(_run_check, check, index, insecure, sni, now)
    except Exception as exc:
        # A broken check should not prevent the rest of the dashboard running.
        return _config_error(check if isinstance(check, dict) else {}, index, exc)


async def run_checks(
    checks: list[dict[str, Any]],
    *,
    insecure: bool,
    sni: str | None,
    deadline: float,
) -> list[Result]:
    import asyncio
    import time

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
    import argparse
    import asyncio
    import datetime as dt
    import json
    import tomllib
    from dataclasses import asdict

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
