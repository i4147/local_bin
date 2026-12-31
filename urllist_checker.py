#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: urllist_checker.py -- "urllist-check", a pycurl-based
batch checker for lists of HTTP(S) URLs that performs ranged GET requests with per-host
throttling, follows redirects hop by hop, captures TLS certificate details, applies
status/content/TLS assertions, and reports table, JSON or CSV output; single-file CLI
for Linux/Termux (shebang '#!/data/data/com.termux/files/usr/bin/env python'),
Python 3.11+.

PURPOSE & SCOPE
- Check user-supplied URLs (no crawling). Inputs may be files of URLs (one per line,
  '#' comments and blank lines ignored), '-' for stdin, or literal URL arguments that
  are not readable files.
- Hard dependency: pycurl. On ImportError print "urllist-check requires pycurl. Install
  it with: python -m pip install pycurl" to stderr and exit with status 3.

FUNCTIONAL REQUIREMENTS
- Exact argparse surface (main, prog="urllist-check", description "Check a list of
  HTTP(S) URLs without crawling."): inputs (nargs="+"); --concurrency (int, default
  20); --per-host (int, default 2); --timeout (float, default 10, seconds);
  --expect (append, default [], metavar PATTERN=STATUS, status may be comma-separated);
  --expect-content (append, default [], metavar PATTERN=TEXT, or JSON to validate
  syntax); --fail-on (append, default [], e.g. status>=500 or tls<14d); --format
  (choices table|json|csv, default table); --follow (store_true, follow redirects and
  report each hop); --max-redirects (int, default 5); --insecure (store_true, disable
  TLS verification but still report cert details); --http2 (store_true, request
  HTTP/2 via CURL_HTTP_VERSION_2TLS when libcurl supports it); --retries (int,
  default 2, connect/timeout errors only).
- Validation via parser.error: "--concurrency and --per-host must be at least 1";
  "--timeout must be greater than zero"; "--max-redirects and --retries must be zero
  or greater". Malformed --expect/--expect-content values error with "{option} expects
  PATTERN=VALUE, got {value!r}". --fail-on conditions must fullmatch
  "status\s*(>=|<=|==|=|>|<)\s*\d{3}" or "tls\s*(>=|<=|==|=|>|<)\s*\d+(?:\.\d+)?d"
  (validated up front and again per result).
- Requests: ranged GET ("Range: 0-1023" via pycurl.RANGE, header
  "Accept-Encoding: identity", user agent "urllist-check/1.0", NOSIGNAL 1,
  FOLLOWLOCATION 0 -- redirects are followed manually). CONNECTTIMEOUT_MS =
  min(timeout, 10)*1000; TIMEOUT_MS = timeout*1000. Body capped at MAX_BODY_BYTES =
  1_000_000 bytes (write callback returns 0 past the cap and sets body_truncated).
  Header callback decodes iso-8859-1, tracks the latest status via
  ^HTTP/\S+\s+(\d{3}) (clearing headers on each new status line) and stores
  casefolded name/value pairs.
- Retries: only pycurl errors in RETRYABLE_CURL_ERRORS = {E_COULDNT_CONNECT,
  E_OPERATION_TIMEDOUT, E_COULDNT_RESOLVE_HOST, E_COULDNT_RESOLVE_PROXY} are retried
  (retries extra attempts), with backoff sleep min(0.25*2**attempt +
  random.uniform(0, 0.15), 1.5). A deliberate body-cap CURLE_WRITE_ERROR is treated as
  success (intentional truncation), not an error. HTTP 429 is never retried.
- Redirect following: when --follow and the status is in REDIRECT_CODES =
  {301, 302, 303, 307, 308} and a Location header exists, resolve the next URL with
  urljoin + normalize_url; a repeated URL sets transport_error "redirect loop
  detected"; exceeding max_redirects sets "maximum redirects exceeded ({n})"; an
  invalid redirect target sets "invalid redirect URL: {exc}". Every hop (status + URL)
  is recorded.
- Assertions: --expect checks membership of the final status in the comma-separated
  set (failure "expected status {expected} for {pattern}; got {status}"); --expect-
  content value "json" validates the body parses as JSON ("expected JSON content for
  {pattern}") else casefolded substring search ("expected content {expected!r} for
  {pattern}"); --fail-on appends "fail-on condition matched: {condition}" when the
  comparison holds. Patterns match by host (casefolded, with :port) or host+path when
  the pattern contains "/", using fnmatch.fnmatchcase.
- Output: table (default) -- header STATUS, URL, REDIRECT CHAIN, TOTAL, TTFB, TLS
  DAYS, BYTES, FAILURE; "-" for missing values; times as "{v:.3f}s"; TLS days
  "{v:.1f}"; redirect chain is hops joined by space + chr(0x2192) (rightwards arrow)
  + space with "{status} {url}" per hop ("?" for None status); failures joined ";
  " (transport_error appended); columns padded with ljust to the max width, separated
  by two spaces, rows rstripped. json -- json.dumps(list, indent=2) of each Result
  via asdict plus a "redirect_chain" string field. csv -- csv.DictWriter over
  CSV_FIELDS with lineterminator "\n" (assertion failures joined " | ").
- Exit codes: 3 when any transport_error; else 2 when any assertion failure contains
  "fail-on condition matched: tls"; else 1 when any assertion failures; else 0.
  Invalid input URLs are reported as results with transport_error "invalid URL: {exc}".
- Display order matches the supplied URL order (sort by index in the raw input list;
  invalid URLs keep their position at the front).

PUBLIC INTERFACE
- Constants: MAX_BODY_BYTES: int = 1_000_000; REDIRECT_CODES: set[int] = {301, 302,
  303, 307, 308}; RETRYABLE_CURL_ERRORS: set[Any] (the four pycurl codes above);
  CSV_FIELDS: list[str] = ["url", "status", "redirect_chain", "total_seconds",
  "ttfb_seconds", "tls_subject", "tls_issuer", "tls_not_after", "tls_days_remaining",
  "content_type", "body_bytes", "body_truncated", "assertion_failures",
  "transport_error", "curl_command"].
- @dataclass Hop(status: int | None, url: str).
- @dataclass Result(url: str, status: int | None = None, redirects: list[Hop] =
  field(default_factory=list), total_seconds: float | None = None, ttfb_seconds:
  float | None = None, tls_subject/issuer/not_after: str | None = None,
  tls_days_remaining: float | None = None, content_type: str | None = None,
  body_bytes: int = 0, body_truncated: bool = False, assertion_failures: list[str] =
  field(default_factory=list), transport_error: str | None = None,
  curl_command: str = "").
- class HostLimiter with __init__(self, limit: int) -> None and acquire(self, host:
  str) -> threading.BoundedSemaphore: per-host BoundedSemaphore(limit) cache guarded
  by a threading.Lock; acquire() blocks on the semaphore; callers release it after
  the hop completes.
- normalize_url(value: str) -> str: strip; reject empty ("empty URL"), non-http(s)
  schemes ("only http:// and https:// URLs are supported"), missing hostname ("URL is
  missing a hostname"), embedded credentials ("URLs containing embedded credentials
  are not supported"); touch parsed.port to trigger malformed-port errors; default
  empty path to "/"; prefix "https://" when no "://" is present.
- read_urls(inputs: list[str]) -> list[str]: "-" reads stdin; each other item tries
  utf-8 file read and falls back to treating the item itself as a literal URL on
  OSError/UnicodeError; blank lines and lines starting "#" are skipped.
- parse_patterns(values: list[str], option: str) -> list[tuple[str, str]]: split on
  the last "=", both sides non-empty, pattern casefolded.
- host_and_path(url: str) -> tuple[str, str] and matches_pattern(pattern: str,
  url: str) -> bool as described above.
- make_curl_command(url: str, timeout: float, follow: bool, max_redirects: int) ->
  str: reproducible command "curl --include --range 0-1023 --max-time {timeout}"
  (plus "--location --max-redirs {n}" when follow) with the URL reduced to
  scheme/netloc/path (query and fragment stripped to avoid leaking secrets),
  shlex.quoted and space-joined.
- _header_value(cert: dict, key: str) -> str | None: case-insensitive lookup.
- _certificate_info(curl: Any) -> tuple[str | None, str | None, str | None,
  float | None]: read pycurl.INFO_CERTINFO (None tuple on AttributeError/pycurl.error
  or empty); take the first certificate's Subject/Issuer/"Expire date" headers; parse
  the expiry with email.utils.parsedate_to_datetime (assume UTC when naive) and
  compute days remaining as (expiry - now).total_seconds()/86400, returning the ISO
  expiry string; on parse failure return the raw expiry string with None days.
- _perform_hop(url: str, *, timeout: float, insecure: bool, http2: bool, limiter:
  HostLimiter, retries: int) -> dict[str, Any]: one throttled, retrying curl request
  as described; returns keys status, headers, body (bytes), body_truncated,
  total_seconds, ttfb_seconds, tls_subject, tls_issuer, tls_not_after,
  tls_days_remaining, error (None on success; "curl error {code}: {message}" or
  "request failed" on exhaustion); timings from TOTAL_TIME and STARTTRANSFER_TIME
  (None on getinfo failure); certificate info via OPT_CERTINFO when available.
- check_one(original_url: str, *, timeout: float, follow: bool, max_redirects: int,
  insecure: bool, http2: bool, retries: int, limiter: HostLimiter) -> tuple[Result,
  bytes]: full hop loop as described; total_seconds falls back to time.monotonic()
  elapsed when curl timing is unavailable; returns the Result and the final body.
- apply_assertions(result: Result, body: bytes, expected_statuses: list[tuple[str,
  str]], expected_content: list[tuple[str, str]], fail_on: list[str]) -> None:
  mutate result.assertion_failures as described; raise ValueError for unsupported
  fail-on conditions ("unsupported --fail-on condition {condition!r}; use
  status>=500 or tls<14d").
- compare(actual: float, operator: str, threshold: float) -> bool: dict dispatch over
  > >= < <= = ==.
- redirect_text(result: Result) -> str; as_json_result(result: Result) ->
  dict[str, Any]; format_table(results: list[Result]) -> str; format_csv(results:
  list[Result]) -> str as described above.
- main() -> int: full CLI orchestration -- validation, URL loading and normalization,
  ThreadPoolExecutor(max_workers=args.concurrency) running check_one workers,
  assertion application per completed future (ValueError -> parser.error), order
  restoration, output rendering, exit-code precedence.
- Guard "if __name__ == '__main__': raise SystemExit(main())".

ARCHITECTURE & ALGORITHMS
- Concurrency: threads (pycurl releases the GIL), global cap via the pool size,
  per-host cap via HostLimiter semaphores keyed on casefolded host (+ ":port").
- Manual redirect loop with a seen-set for cycle detection; per-hop state overwrites
  the shared Result fields so the final hop wins.
- Lazy imports inside functions: urllib.parse, email.utils.parsedate_to_datetime,
  concurrent.futures; module-level imports only pycurl plus stdlib basics.
- TLS reporting is independent of verification (--insecure still reports certs when
  the backend provides INFO_CERTINFO).
- HTTP/2 requested only when both --http2 and CURL_HTTP_VERSION_2TLS exist.

EDGE CASES & ERROR HANDLING
- Invalid URLs (empty, bad scheme, no host, credentials, malformed port) never abort
  the run; they become Result entries with transport_error.
- Redirect targets are re-validated with the same normalize_url rules.
- Header parsing tolerates interim 1xx status lines (headers cleared per status).
- getinfo failures degrade timings to None instead of raising.
- Cap-induced CURLE_WRITE_ERROR is success; only the four retryable transport errors
  are retried, never HTTP statuses.

NON-FUNCTIONAL
- Only the first 1024 bytes are requested (Range), and bodies are capped at 1 MB in
  memory; the printed curl command redacts query strings and userinfo.
- Deterministic output ordering regardless of completion order.
- Exit-code precedence is fixed: transport errors (3) > TLS fail-on (2) > other
  assertion failures (1) > success (0)."""

from __future__ import annotations
import argparse
import csv
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import fnmatch
import io
import json
import random
import re
import shlex
import sys
import threading
import time
from typing import Any


try:
    import pycurl
except ImportError:
    print("urllist-check requires pycurl. Install it with: python -m pip install pycurl", file=sys.stderr)
    raise SystemExit(3)

MAX_BODY_BYTES: int = 1_000_000
REDIRECT_CODES: set[int] = {301, 302, 303, 307, 308}
RETRYABLE_CURL_ERRORS: set[Any] = {
    pycurl.E_COULDNT_CONNECT,
    pycurl.E_OPERATION_TIMEDOUT,
    pycurl.E_COULDNT_RESOLVE_HOST,
    pycurl.E_COULDNT_RESOLVE_PROXY,
}
CSV_FIELDS: list[str] = [
    "url",
    "status",
    "redirect_chain",
    "total_seconds",
    "ttfb_seconds",
    "tls_subject",
    "tls_issuer",
    "tls_not_after",
    "tls_days_remaining",
    "content_type",
    "body_bytes",
    "body_truncated",
    "assertion_failures",
    "transport_error",
    "curl_command",
]


@dataclass
class Hop:
    status: int | None
    url: str


@dataclass
class Result:
    url: str
    status: int | None = None
    redirects: list[Hop] = field(default_factory=list)
    total_seconds: float | None = None
    ttfb_seconds: float | None = None
    tls_subject: str | None = None
    tls_issuer: str | None = None
    tls_not_after: str | None = None
    tls_days_remaining: float | None = None
    content_type: str | None = None
    body_bytes: int = 0
    body_truncated: bool = False
    assertion_failures: list[str] = field(default_factory=list)
    transport_error: str | None = None
    curl_command: str = ""


class HostLimiter:
    """Limit simultaneous requests per host, including redirected-to hosts."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._lock = threading.Lock()
        self._semaphores: dict[str, threading.BoundedSemaphore] = {}

    def acquire(self, host: str) -> threading.BoundedSemaphore:
        with self._lock:
            semaphore = self._semaphores.setdefault(host, threading.BoundedSemaphore(self.limit))
        semaphore.acquire()
        return semaphore


def normalize_url(value: str) -> str:
    from urllib.parse import urljoin, urlsplit, urlunsplit

    value = value.strip()
    if not value:
        msg = "empty URL"
        raise ValueError(msg)
    if "://" not in value:
        value = "https://" + value

    parsed = urlsplit(value)
    if parsed.scheme.casefold() not in {"http", "https"}:
        msg = "only http:// and https:// URLs are supported"
        raise ValueError(msg)
    if not parsed.hostname:
        msg = "URL is missing a hostname"
        raise ValueError(msg)
    if parsed.username or parsed.password:
        msg = "URLs containing embedded credentials are not supported"
        raise ValueError(msg)

    # urlsplit catches some malformed ports only when accessing .port.
    _ = parsed.port
    if not parsed.path:
        parsed = parsed._replace(path="/")
    return urlunsplit(parsed)


def read_urls(inputs: list[str]) -> list[str]:
    """Read URLs from files, stdin, or positional literal arguments."""
    values: list[str] = []

    for item in inputs:
        if item == "-":
            lines = sys.stdin.read().splitlines()
        else:
            try:
                with open(item, "r", encoding="utf-8") as file:
                    lines = file.read().splitlines()
            except (OSError, UnicodeError):
                # A non-file positional argument is treated as a literal URL.
                lines = [item]

        for line in lines:
            value = line.strip()
            if value and not value.startswith("#"):
                values.append(value)

    return values


def parse_patterns(values: list[str], option: str) -> list[tuple[str, str]]:
    parsed: list[tuple[str, str]] = []
    for value in values:
        if "=" not in value:
            msg = f"{option} expects PATTERN=VALUE, got {value!r}"
            raise ValueError(msg)
        pattern, expected = value.rsplit("=", 1)
        if not pattern or not expected:
            msg = f"{option} expects PATTERN=VALUE, got {value!r}"
            raise ValueError(msg)
        parsed.append((pattern.casefold(), expected))
    return parsed


def host_and_path(url: str) -> tuple[str, str]:
    from urllib.parse import urljoin, urlsplit, urlunsplit

    parsed = urlsplit(url)
    host = parsed.hostname.casefold() if parsed.hostname else ""
    if parsed.port:
        host = f"{host}:{parsed.port}"
    return host, parsed.path or "/"


def matches_pattern(pattern: str, url: str) -> bool:
    host, path = host_and_path(url)
    if "/" in pattern:
        return fnmatch.fnmatchcase(f"{host}{path}".casefold(), pattern)
    return fnmatch.fnmatchcase(host.casefold(), pattern)


def make_curl_command(url: str, timeout: float, follow: bool, max_redirects: int) -> str:
    # Avoid copying URL userinfo or query strings (which may contain secrets)
    # into terminal output. The original URL is still checked as supplied.
    from urllib.parse import urljoin, urlsplit, urlunsplit

    parsed = urlsplit(url)
    safe_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path or "/", "", ""))
    parts = ["curl", "--include", "--range", "0-1023", "--max-time", str(timeout)]
    if follow:
        parts.extend(["--location", "--max-redirs", str(max_redirects)])
    parts.append(safe_url)
    return " ".join(shlex.quote(part) for part in parts)


def _header_value(cert: dict[str, Any], key: str) -> str | None:
    for name, value in cert.items():
        if str(name).casefold() == key.casefold():
            return str(value).strip()
    return None


def _certificate_info(curl: Any) -> tuple[str | None, str | None, str | None, float | None]:
    from email.utils import parsedate_to_datetime

    try:
        certificates = curl.getinfo(pycurl.INFO_CERTINFO)
    except (AttributeError, pycurl.error):
        return None, None, None, None

    if not certificates:
        return None, None, None, None

    cert = certificates[0]
    subject = _header_value(cert, "Subject")
    issuer = _header_value(cert, "Issuer")
    expiry = _header_value(cert, "Expire date")
    if not expiry:
        return subject, issuer, None, None

    try:
        expires_at = parsedate_to_datetime(expiry)
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        days_remaining = (expires_at.astimezone(timezone.utc) - now).total_seconds() / 86400
        return subject, issuer, expires_at.isoformat(), days_remaining
    except (TypeError, ValueError, OverflowError):
        return subject, issuer, expiry, None


def _perform_hop(
    url: str, *, timeout: float, insecure: bool, http2: bool, limiter: HostLimiter, retries: int
) -> dict[str, Any]:
    from urllib.parse import urljoin, urlsplit, urlunsplit

    parsed = urlsplit(url)
    host = (parsed.hostname or "").casefold()
    if parsed.port:
        host = f"{host}:{parsed.port}"

    semaphore = limiter.acquire(host)
    try:
        last_error: str | None = None

        for attempt in range(retries + 1):
            body = bytearray()
            headers: dict[str, str] = {}
            response_status: int | None = None
            body_truncated = False
            curl = pycurl.Curl()

            def write_body(chunk: bytes) -> int:
                nonlocal body_truncated
                remaining = MAX_BODY_BYTES - len(body)
                if remaining <= 0:
                    body_truncated = True
                    return 0
                body.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    body_truncated = True
                    return 0
                return len(chunk)

            def write_header(line: bytes) -> int:
                nonlocal response_status
                text = line.decode("iso-8859-1", errors="replace").strip()
                status_match = re.match(r"^HTTP/\S+\s+(\d{3})", text)
                if status_match:
                    response_status = int(status_match.group(1))
                    headers.clear()
                elif ":" in text:
                    name, value = text.split(":", 1)
                    headers[name.strip().casefold()] = value.strip()
                return len(line)

            try:
                curl.setopt(pycurl.URL, url.encode("utf-8"))
                curl.setopt(pycurl.NOSIGNAL, 1)
                curl.setopt(pycurl.FOLLOWLOCATION, 0)
                curl.setopt(pycurl.CONNECTTIMEOUT_MS, int(min(timeout, 10) * 1000))
                curl.setopt(pycurl.TIMEOUT_MS, int(timeout * 1000))
                curl.setopt(pycurl.SSL_VERIFYPEER, 0 if insecure else 1)
                curl.setopt(pycurl.SSL_VERIFYHOST, 0 if insecure else 2)
                curl.setopt(pycurl.RANGE, "0-1023")
                curl.setopt(pycurl.HTTPHEADER, ["Accept-Encoding: identity"])
                curl.setopt(pycurl.USERAGENT, "urllist-check/1.0")
                curl.setopt(pycurl.WRITEFUNCTION, write_body)
                curl.setopt(pycurl.HEADERFUNCTION, write_header)

                if hasattr(pycurl, "OPT_CERTINFO"):
                    curl.setopt(pycurl.OPT_CERTINFO, 1)
                if http2 and hasattr(pycurl, "CURL_HTTP_VERSION_2TLS"):
                    curl.setopt(pycurl.HTTP_VERSION, pycurl.CURL_HTTP_VERSION_2TLS)

                try:
                    curl.perform()
                    curl_code = 0
                    curl_message = ""
                except pycurl.error as exc:
                    curl_code = int(exc.args[0]) if exc.args else -1
                    curl_message = str(exc.args[1]) if len(exc.args) > 1 else str(exc)

                try:
                    response_status = curl.getinfo(pycurl.RESPONSE_CODE) or response_status
                    total_seconds = float(curl.getinfo(pycurl.TOTAL_TIME))
                    ttfb_seconds = float(curl.getinfo(pycurl.STARTTRANSFER_TIME))
                except (AttributeError, pycurl.error, TypeError, ValueError):
                    total_seconds = None
                    ttfb_seconds = None

                cert_subject, cert_issuer, cert_expiry, cert_days = _certificate_info(curl)
                content_type = headers.get("content-type")

                # A deliberate body cap can cause CURLE_WRITE_ERROR; preserve
                # the HTTP result rather than treating that cap as a network error.
                intentional_truncation = body_truncated and curl_code == getattr(pycurl, "E_WRITE_ERROR", -999)
                if curl_code == 0 or intentional_truncation:
                    return {
                        "status": response_status,
                        "headers": headers,
                        "body": bytes(body),
                        "body_truncated": body_truncated,
                        "total_seconds": total_seconds,
                        "ttfb_seconds": ttfb_seconds,
                        "tls_subject": cert_subject,
                        "tls_issuer": cert_issuer,
                        "tls_not_after": cert_expiry,
                        "tls_days_remaining": cert_days,
                        "error": None,
                    }

                last_error = f"curl error {curl_code}: {curl_message}"
                if curl_code not in RETRYABLE_CURL_ERRORS or attempt >= retries:
                    break
            finally:
                curl.close()

            # Only connect/timeout failures reach this point. A 429 is an HTTP
            # response, not a curl error, and is never retried.
            time.sleep(min(0.25 * (2**attempt) + random.uniform(0, 0.15), 1.5))

        return {
            "status": response_status,
            "headers": headers,
            "body": bytes(body),
            "body_truncated": body_truncated,
            "total_seconds": None,
            "ttfb_seconds": None,
            "tls_subject": None,
            "tls_issuer": None,
            "tls_not_after": None,
            "tls_days_remaining": None,
            "error": last_error or "request failed",
        }
    finally:
        semaphore.release()


def check_one(
    original_url: str,
    *,
    timeout: float,
    follow: bool,
    max_redirects: int,
    insecure: bool,
    http2: bool,
    retries: int,
    limiter: HostLimiter,
) -> tuple[Result, bytes]:
    from urllib.parse import urljoin, urlsplit, urlunsplit

    result = Result(url=original_url, curl_command=make_curl_command(original_url, timeout, follow, max_redirects))

    try:
        current_url = normalize_url(original_url)
    except (ValueError, UnicodeError) as exc:
        result.transport_error = f"invalid URL: {exc}"
        return result, b""

    seen: set[str] = set()
    final_body = b""
    started = time.monotonic()

    while True:
        if current_url in seen:
            result.transport_error = "redirect loop detected"
            break
        seen.add(current_url)

        hop = _perform_hop(
            current_url, timeout=timeout, insecure=insecure, http2=http2, limiter=limiter, retries=retries
        )
        result.redirects.append(Hop(status=hop["status"], url=current_url))
        final_body = hop["body"]
        result.status = hop["status"]
        result.total_seconds = hop["total_seconds"]
        result.ttfb_seconds = hop["ttfb_seconds"]
        result.tls_subject = hop["tls_subject"]
        result.tls_issuer = hop["tls_issuer"]
        result.tls_not_after = hop["tls_not_after"]
        result.tls_days_remaining = hop["tls_days_remaining"]
        result.content_type = hop["headers"].get("content-type")
        result.body_bytes = len(final_body)
        result.body_truncated = hop["body_truncated"]

        if hop["error"]:
            result.transport_error = hop["error"]
            break

        status = result.status
        location = hop["headers"].get("location")
        if not follow or status not in REDIRECT_CODES or not location:
            break

        if len(result.redirects) > max_redirects:
            result.transport_error = f"maximum redirects exceeded ({max_redirects})"
            break

        try:
            current_url = normalize_url(urljoin(current_url, location))
        except (ValueError, UnicodeError) as exc:
            result.transport_error = f"invalid redirect URL: {exc}"
            break

    if result.total_seconds is None:
        result.total_seconds = time.monotonic() - started
    return result, final_body


def apply_assertions(
    result: Result,
    body: bytes,
    expected_statuses: list[tuple[str, str]],
    expected_content: list[tuple[str, str]],
    fail_on: list[str],
) -> None:
    for pattern, expected in expected_statuses:
        if not matches_pattern(pattern, result.url):
            continue
        allowed = {item.strip() for item in expected.split(",")}
        if result.status is None or str(result.status) not in allowed:
            result.assertion_failures.append(f"expected status {expected} for {pattern}; got {result.status}")

    for pattern, expected in expected_content:
        if not matches_pattern(pattern, result.url):
            continue
        if expected.casefold() == "json":
            try:
                json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                result.assertion_failures.append(f"expected JSON content for {pattern}")
        elif expected.casefold() not in body.decode("utf-8", errors="replace").casefold():
            result.assertion_failures.append(f"expected content {expected!r} for {pattern}")

    for condition in fail_on:
        condition = condition.strip().casefold()
        status_match = re.fullmatch(r"status\s*(>=|<=|==|=|>|<)\s*(\d{3})", condition)
        tls_match = re.fullmatch(r"tls\s*(>=|<=|==|=|>|<)\s*(\d+(?:\.\d+)?)d", condition)

        if status_match and result.status is not None:
            operator, raw_threshold = status_match.groups()
            threshold = int(raw_threshold)
            if compare(result.status, operator, threshold):
                result.assertion_failures.append(f"fail-on condition matched: {condition}")
        elif tls_match and result.tls_days_remaining is not None:
            operator, raw_threshold = tls_match.groups()
            if compare(result.tls_days_remaining, operator, float(raw_threshold)):
                result.assertion_failures.append(f"fail-on condition matched: {condition}")
        elif not status_match and not tls_match:
            msg = f"unsupported --fail-on condition {condition!r}; use status>=500 or tls<14d"
            raise ValueError(msg)


def compare(actual: float, operator: str, threshold: float) -> bool:
    return {
        ">": actual > threshold,
        ">=": actual >= threshold,
        "<": actual < threshold,
        "<=": actual <= threshold,
        "=": actual == threshold,
        "==": actual == threshold,
    }[operator]


def redirect_text(result: Result) -> str:
    return " → ".join(f"{hop.status if hop.status is not None else '?'} {hop.url}" for hop in result.redirects)


def as_json_result(result: Result) -> dict[str, Any]:
    data = asdict(result)
    data["redirect_chain"] = redirect_text(result)
    return data


def format_table(results: list[Result]) -> str:
    rows: list[list[str]] = [["STATUS", "URL", "REDIRECT CHAIN", "TOTAL", "TTFB", "TLS DAYS", "BYTES", "FAILURE"]]
    for result in results:
        failures = list(result.assertion_failures)
        if result.transport_error:
            failures.append(result.transport_error)
        rows.append([
            str(result.status if result.status is not None else "-"),
            result.url,
            redirect_text(result),
            f"{result.total_seconds:.3f}s" if result.total_seconds is not None else "-",
            f"{result.ttfb_seconds:.3f}s" if result.ttfb_seconds is not None else "-",
            f"{result.tls_days_remaining:.1f}" if result.tls_days_remaining is not None else "-",
            str(result.body_bytes),
            "; ".join(failures),
        ])

    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(value.ljust(widths[i]) for i, value in enumerate(row)).rstrip() for row in rows)


def format_csv(results: list[Result]) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, lineterminator="\n")
    writer.writeheader()
    for result in results:
        writer.writerow({
            "url": result.url,
            "status": result.status,
            "redirect_chain": redirect_text(result),
            "total_seconds": result.total_seconds,
            "ttfb_seconds": result.ttfb_seconds,
            "tls_subject": result.tls_subject,
            "tls_issuer": result.tls_issuer,
            "tls_not_after": result.tls_not_after,
            "tls_days_remaining": result.tls_days_remaining,
            "content_type": result.content_type,
            "body_bytes": result.body_bytes,
            "body_truncated": result.body_truncated,
            "assertion_failures": " | ".join(result.assertion_failures),
            "transport_error": result.transport_error or "",
            "curl_command": result.curl_command,
        })
    return output.getvalue()


def main() -> int:
    import concurrent.futures

    parser = argparse.ArgumentParser(prog="urllist-check", description="Check a list of HTTP(S) URLs without crawling.")
    parser.add_argument("inputs", nargs="+", help="URL list file(s), literal URLs, or '-' for stdin.")
    parser.add_argument("--concurrency", type=int, default=20, help="Maximum concurrent requests (default: 20).")
    parser.add_argument("--per-host", type=int, default=2, help="Maximum simultaneous requests per host (default: 2).")
    parser.add_argument("--timeout", type=float, default=10, help="Per-request timeout in seconds (default: 10).")
    parser.add_argument(
        "--expect",
        action="append",
        default=[],
        metavar="PATTERN=STATUS",
        help="Expected status; repeatable. Status may be comma-separated.",
    )
    parser.add_argument(
        "--expect-content",
        action="append",
        default=[],
        metavar="PATTERN=TEXT",
        help="Expected body text, or JSON to validate JSON syntax; repeatable.",
    )
    parser.add_argument(
        "--fail-on", action="append", default=[], help="Failure condition such as status>=500 or tls<14d; repeatable."
    )
    parser.add_argument("--format", choices=("table", "json", "csv"), default="table")
    parser.add_argument("--follow", action="store_true", help="Follow redirects and report each hop.")
    parser.add_argument("--max-redirects", type=int, default=5)
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable TLS verification but still report certificate details when available.",
    )
    parser.add_argument("--http2", action="store_true", help="Request HTTP/2 when supported by the installed libcurl.")
    parser.add_argument("--retries", type=int, default=2, help="Retries for connect/timeout errors only (default: 2).")
    args = parser.parse_args()

    if args.concurrency < 1 or args.per_host < 1:
        parser.error("--concurrency and --per-host must be at least 1")
    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero")
    if args.max_redirects < 0 or args.retries < 0:
        parser.error("--max-redirects and --retries must be zero or greater")

    try:
        expected_statuses = parse_patterns(args.expect, "--expect")
        expected_content = parse_patterns(args.expect_content, "--expect-content")
        # Validate conditions even if no requests match them.
        for condition in args.fail_on:
            condition = condition.strip().casefold()
            if not (
                re.fullmatch(r"status\s*(>=|<=|==|=|>|<)\s*\d{3}", condition)
                or re.fullmatch(r"tls\s*(>=|<=|==|=|>|<)\s*\d+(?:\.\d+)?d", condition)
            ):
                msg = f"unsupported --fail-on condition {condition!r}"
                raise ValueError(msg)
        raw_urls = read_urls(args.inputs)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    urls: list[str] = []
    invalid: list[Result] = []
    for raw_url in raw_urls:
        try:
            urls.append(normalize_url(raw_url))
        except (ValueError, UnicodeError) as exc:
            invalid.append(Result(url=raw_url, transport_error=f"invalid URL: {exc}", curl_command=""))

    limiter = HostLimiter(args.per_host)

    def worker(url: str) -> tuple[Result, bytes]:
        return check_one(
            url,
            timeout=args.timeout,
            follow=args.follow,
            max_redirects=args.max_redirects,
            insecure=args.insecure,
            http2=args.http2,
            retries=args.retries,
            limiter=limiter,
        )

    results: list[Result] = list(invalid)
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as executor:
        futures = [executor.submit(worker, url) for url in urls]
        for future in concurrent.futures.as_completed(futures):
            result, body = future.result()
            try:
                apply_assertions(result, body, expected_statuses, expected_content, args.fail_on)
            except ValueError as exc:
                parser.error(str(exc))
            results.append(result)

    # Keep the display order aligned with the supplied list.
    order = {url: index for index, url in enumerate(raw_urls)}
    results.sort(key=lambda result: order.get(result.url, len(order)))

    if args.format == "json":
        print(json.dumps([as_json_result(result) for result in results], indent=2))
    elif args.format == "csv":
        print(format_csv(results), end="")
    else:
        print(format_table(results))

    # Exit-code precedence: transport errors, then TLS warnings, then assertions.
    if any(result.transport_error for result in results):
        return 3
    if any("fail-on condition matched: tls" in failure for result in results for failure in result.assertion_failures):
        return 2
    if any(result.assertion_failures for result in results):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
