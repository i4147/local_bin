#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: ai-log-rca.py, a CLI ("log-rca",
Python 3.11+) that turns large log files into a deterministic, redacted,
token-bounded digest, optionally sends it to an LLM (ollama/openai/
anthropic) for root-cause hypotheses, and keeps only claims that pass a
citation gate (valid template IDs plus exact verbatim digest lines).

PURPOSE & SCOPE
- stdlib only (argparse, collections, dataclasses, datetime, fnmatch.
  translate, json, math, os, pathlib, re, sys, typing, urllib.error,
  urllib.request, zoneinfo.ZoneInfo) plus the optional tiktoken package
  for exact token counts (chars/4 estimate otherwise). Shebang
  '#!/data/data/com.termux/files/usr/bin/env python'.
- Streaming parse (records assembled without loading the file), template
  reduction with masking, deterministic digest, hard token budget.

CLI SURFACE (argparse, description "Create an inspectable root-cause
digest from a large log.")
- Positional paths (nargs="*", metavar PATH, help "Log file(s) or
  directories to scan recursively (default: current directory)").
- -f/--format (choices auto|json|logfmt|plain, default auto); -i/
  --include-debug; -b/--baseline ("Previous good-run log"); -c/--changes
  ("Optional deployment/change diff to include as unverified context");
  -t/--tz ("Timezone for naive timestamps, e.g. America/Los_Angeles");
  -p/--provider (choices ollama|openai|anthropic, default ollama); -m/
  --model (default "llama3.1:8b"); -M/--max-tokens (int, default 6000);
  -n/--no-llm ("Print deterministic digest only"); -s/--show-prompt;
  -j/--json (dest as_json); -r/--redact (choices auto|basic|strict,
  default auto).
- main(argv) -> int: the baseline log (if any) is reduced first (errors
  print "log-rca: <exc>" to stderr, exit 2); paths are expanded via
  collect_files; no files -> with paths given print "log-rca: [Errno 2]
  No such file or directory: '<first path>'", otherwise "log-rca: no log
  files found in '.'", exit 2 (an empty invocation is therefore an
  error, despite the help text). Multiple files print "==>
  <path> <==" headers and per-file errors are prefixed with the path;
  exit 0 when every file analyzed, else 2. __main__ guard raises
  SystemExit(main()).

PARSING
- @dataclass Record(line, timestamp, level, logger, source, message,
  exception_type="", top_frame="").
- Regexes: TIMESTAMP_RE matches ISO-ish timestamps (YYYY-MM-DD[T ]time
  with optional Z or +HH:MM offset, YYYY/MM/DD form, bare YYYY-MM-DD);
  LEVEL_RE matches \b(TRACE|DEBUG|INFO|NOTICE|WARN(?:ING)?|ERROR|FATAL|
  CRITICAL)\b case-insensitively; LOGFMT_RE detects key= tokens;
  EXCEPTION_RE captures exception-looking class names ending in
  Exception/Error/Failure/Timeout/Interrupt; FRAME_PATTERNS recognizes
  Java ("at pkg.Class("), Python ('File "x", line N, in f') and native
  ("func(args) + N") frames; CONTINUATION_RE matches indented lines,
  "at ", "Caused by:", "Suppressed:", "Traceback", "During handling",
  "... N more".
- _parse_timestamp(value, tz_name): blank/non-str -> None; trailing "Z"
  becomes "+00:00"; tries fromisoformat on the text and on the text with
  "/" replaced by "-"; naive results get ZoneInfo(tz_name) attached when
  a timezone was given; parse failure -> None.
- _json_record(line, line_no, tz_name): parses JSON object lines,
  picking the first present key from (timestamp|time|@timestamp|ts),
  (level|severity|lvl), (logger|name|component), (source|service|app|
  host), (message|msg|text, falling back to error.message); exception
  type from error.type or exception_type; dict/list messages are
  re-serialized (sort_keys, ensure_ascii False); level uppercased;
  source falls back to logger.
- _plain_record: extracts logfmt key=value fields (quoted values honor
  backslash escapes) for the same key families; falls back to regex
  searches for timestamp and level; when the message is the whole line,
  strips the timestamp prefix, then the level token, then leading
  " :-]" characters, and finally tries to split a "logger: message"
  prefix when no logger field existed.
- _is_record_start(line, fmt): JSON mode requires a line starting with
  "{"; otherwise a timestamp or level token starts a record; otherwise a
  logfmt key= token does.
- _detect_format(first lines): first non-empty line that parses as a
  JSON record -> "json"; matches logfmt -> "logfmt"; else "plain".
- parse_records(path, fmt="auto", tz_name=None, include_debug=False):
  generator; reads the first 50 lines to detect the format when auto,
  then streams the rest; records are assembled across continuation lines
  (tracebacks); a non-indented line that is not a record start still
  begins a new record; at completion each record's message is the joined
  parts, exception_type is filled from EXCEPTION_RE when absent, and
  top_frame from the first FRAME_PATTERNS match (groups joined with
  ":"); DEBUG/TRACE records are dropped unless include_debug.

REDUCTION
- MASK_PATTERNS applied in order for templating: UUIDs -> <UUID>, IPv4
  -> <IP>, timestamps -> <TIME>, 0x hex -> <HEX>, integers -> <N>.
- redact(text, strict=False): SECRET_RE (api key/token/password/passwd/
  secret/authorization followed by a separator and a non-space value,
  optional "Bearer") keeps the key and separator and replaces the value
  with <REDACTED>; emails -> <EMAIL>; strict mode additionally masks
  phone-like strings as <PHONE> and public-looking IPv4 addresses as
  <IP> while keeping 10./127./192.168. addresses visible.
- template_of(message): apply MASK_PATTERNS, collapse whitespace,
  truncate to 1000 chars.
- _severity(level): TRACE 5, DEBUG 10, INFO 20, NOTICE 25, WARN and
  WARNING 30, ERROR 40, FATAL and CRITICAL 50, unknown 0.
- @dataclass TemplateStats(id, template, first, last, count=0, minutes
  Counter, context list, context_after=0, is_new=False) with property
  peak_rate = max per-minute count.
- @dataclass Reduction(templates, exceptions Counter, histogram Counter,
  total_records, error_records, naive_timestamps, first_seen list).
- reduce_records(records, baseline_templates=None): per record: count;
  flag naive timestamps; redact the message and derive its template
  (empty -> "<empty message>"); each new template gets id "T<n>",
  context = the 10 preceding lines plus its own line ("line: message",
  redacted) and is_new = template not in the baseline set, and starts a
  10-line forward context window; minutes are bucketed per 60 s and a
  global histogram per 5 minutes (epoch minutes // 5 * 5; naive
  timestamps treated as UTC); exceptions are counted by (type, top_frame
  or "<frame unavailable>"); error_records counts severity >= 40 or any
  exception type.
- _rank_templates: sort by (is_new first, then peak per-minute rate
  desc, count desc, first line asc).

DIGEST & PROMPT BUDGET
- _token_count(text) -> (count, method): tiktoken cl100k_base when the
  package is available; otherwise math.ceil(len(text) / 4) with method
  "chars/4 estimate (install tiktoken for a tokenizer)". tiktoken is
  optional and must degrade to the estimate.
- build_digest(reduction, baseline=None) -> multi-line string with
  sections, in order: header "DETERMINISTIC LOG DIGEST (observations
  only)"; "Records: <n>; error/exception records: <n>"; a timezone note
  for naive timestamps; "NO ERRORS FOUND in parsed levels or exception
  types." when none, else "TOP EXCEPTION CHAINS (type + top traceback
  frame; observed counts):" with up to 10 "- <type> at <frame>: <n>x";
  "TEMPLATES (ranked by novelty, then peak per-minute rate and count):"
  with the top 10 as "<id> [<count>x; peak <rate>/min; first <HH:MM:SS>
  (line <n>); last <HH:MM:SS>][ NEW vs baseline]: <template>"; "FIRST-
  SEEN ORDER (observed; not proof of causality):" with the first 10
  template ids; "5-MINUTE HISTOGRAM (records with timestamps):" with
  "- <YYYY-MM-DD HH:MMZ>: <count>" rows; "FIRST-OCCURRENCE CONTEXT (top
  3 ranked templates; redacted):" with "[<id>]" and up to 21 context
  lines each; with a baseline, "BASELINE DIFF:" listing up to 10 new
  templates or "- No new templates detected.".
- fit_prompt(reduction, baseline, max_tokens, model) -> (digest, prompt,
  prompt_tokens) (model is accepted but unused): build the digest; while
  the digest exceeds the budget, deterministically shed the LAST context
  line (lines starting with a space, or "N:"-prefixed evidence lines
  other than the first) and then the LAST histogram row; when nothing
  sheddable remains raise ValueError "Digest requires <n> tokens,
  exceeding --max-tokens=<max>; increase the budget." The prompt is the
  fixed instruction: "You are analyzing a deterministic, redacted log
  digest, not raw logs. Separate observed facts from hypotheses. Do not
  infer facts absent from evidence. Return JSON only with this shape:
  {"claims":[{"text":"...","citations":["T1"],"quote_lines":["exact
  complete line from digest"]}]} Every claim must cite one or more
  template IDs present in the digest and include an exact verbatim
  digest line as evidence. If evidence is insufficient, return no claim.
  Do not give operationally risky instructions." followed by a blank
  line and "DIGEST:" and the digest; a prompt over budget raises
  ValueError "Prompt requires <n> tokens, exceeding --max-tokens=<max>;
  increase the budget."

MODEL CALLS & CITATION GATE
- _post_json(url, payload, headers=None): urllib POST, Content-Type
  application/json, timeout 120, JSON-decoded response.
- call_model(provider, model, prompt): ollama -> POST to OLLAMA_URL
  (default http://127.0.0.1:11434/api/generate) with model/prompt/
  stream False/format json, returns response text; openai -> requires
  OPENAI_API_KEY (RuntimeError "OPENAI_API_KEY is not set"), POST to
  OPENAI_BASE_URL (default https://api.openai.com/v1/chat/completions)
  with a single user message and response_format json_object, Bearer
  auth, returns choices[0].message.content; anthropic -> requires
  ANTHROPIC_API_KEY, POST to ANTHROPIC_BASE_URL (default
  https://api.anthropic.com/v1/messages) with max_tokens 1500, headers
  x-api-key and anthropic-version 2023-06-01, returns concatenated text
  content blocks; unknown provider -> ValueError "Unknown provider:
  <provider>".
- verify_response(response, digest) -> (accepted claims, cited count,
  dropped count): parse JSON (failure -> ([], 0, 1)); known template ids
  are the T<number> tokens in the digest and known lines are its exact
  lines; each claim needs a string "text", a non-empty "citations" list
  of known ids and a non-empty "quote_lines" list of exact digest lines;
  accepted claims keep {"text", "citations", "quotes"}; anything else is
  counted dropped.

REPORT & FILE HANDLING
- render_report(reduction, digest, claims, cited, dropped, as_json):
  json mode returns {"digest", "hypotheses" (claims),
  "citation_ids_checked", "claims_dropped"} (indent 2, ensure_ascii
  False); text mode returns "ROOT-CAUSE SUMMARY (deterministic
  observations; no causal claim implied)", the digest, "HYPOTHESES /
  NEXT STEPS (model-generated; citation-verified):", one "- <text>
  [<citations>]" per claim with each quote as an indented '  > "<quote>"'
  line (or "- None returned or none passed citation verification."), and
  "EVIDENCE: <cited - dropped> claims accepted; <dropped> claims
  dropped.".
- collect_files(paths): directories expand to all files recursively
  (sorted); plain files pass through; missing paths warn on stderr
  ("warning: path not found: <p>"); results deduplicated by resolved
  path.
- _analyze_log(log_path, args, baseline_reduction, baseline_templates):
  reduce the parsed records; fit the prompt; --changes reads at most
  20000 chars, redacts them strictly, and appends
  "\nUSER-SUPPLIED CHANGE NOTES (unverified):\n<text>" to BOTH the
  digest and the prompt (over budget -> ValueError "Prompt with
  --changes requires <n> tokens, exceeding --max-tokens=<max>."); with
  --show-prompt print "# Prompt budget: <n>/<max> tokens (<method>)" to
  stderr followed by the prompt; LLM is skipped when --no-llm OR the CI
  environment variable is set; for hosted providers (openai/anthropic)
  the digest is re-redacted (strict when --redact strict or auto) before
  sending and a "Privacy notice: sending the bounded digest only
  (provider=..., model=...); redaction=<strict|basic>; raw log is not
  sent." is printed to stderr; model/verification failures print "LLM
  unavailable; showing deterministic digest only: <exc>" to stderr and
  fall back to the digest-only report; the final report goes to stdout
  unless --show-prompt was given (in which case only the no-llm report
  is printed, to stderr).

EDGE CASES & ERROR HANDLING
- Undecodable bytes are replaced, not fatal; unparsable lines become
  plain records; multi-line tracebacks fold into one record.
- Empty paths and unreadable files are explicit errors (exit 2); per-
  file failures never abort the whole run.
- The token budget is a hard gate: the tool fails loudly rather than
  silently truncating evidence.
- Claims without verifiable citations are dropped and counted.

NON-FUNCTIONAL
- Deterministic given the same input: template ids in first-seen order,
  fixed ranking, fixed masking; redaction happens before anything leaves
  the process.
- Streaming parse keeps memory bounded; only the bounded digest (never
  raw logs) is sent to hosted providers.
- Timezone-aware bucketing with an explicit escape hatch (--tz) for
  naive timestamps."""

from __future__ import annotations
import argparse
import collections
import dataclasses
import datetime as dt
from fnmatch import translate
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, Iterator
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo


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


# ---------- Parsing ----------


@dataclasses.dataclass
class Record:
    line: int
    timestamp: dt.datetime | None
    level: str
    logger: str
    source: str
    message: str
    exception_type: str = ""
    top_frame: str = ""


TIMESTAMP_RE = re.compile(
    r"(?P<ts>\d{4}-\d\d-\d\d[T ][0-9:.]+(?:Z|[+-]\d\d:?\d\d)?" r"|\d{4}/\d\d/\d\d[ T][0-9:.]+" r"|\d\d\d\d-\d\d-\d\d)"
)
LEVEL_RE = re.compile(r"\b(TRACE|DEBUG|INFO|NOTICE|WARN(?:ING)?|ERROR|FATAL|CRITICAL)\b", re.IGNORECASE)
LOGFMT_RE = re.compile(r"(?:^|\s)[A-Za-z_][\w.-]*=")
EXCEPTION_RE = re.compile(r"(?<![\w.])([A-Za-z_$][\w.$]*(?:Exception|Error|Failure|Timeout|Interrupt))\b")
# Java
# Python
# native-ish
FRAME_PATTERNS: tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]] = (
    re.compile(r"^\s*at\s+([\w.$<>]+)\("),
    re.compile(r'^\s*File "([^"]+)", line \d+, in ([\w<>.-]+)'),
    re.compile(r"^\s*([\w.$]+)\([^)]*\)\s*\+\s*\d+"),
)
CONTINUATION_RE = re.compile(r"^(?:\s+|at\s+|Caused by:|Suppressed:|Traceback\b|During handling\b|\.\.\. \d+ more)")


def _parse_timestamp(value: object, tz_name: str | None) -> dt.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    candidates = (text, text.replace("/", "-"))
    parsed = None
    for candidate in candidates:
        try:
            parsed = dt.datetime.fromisoformat(candidate)
            break
        except ValueError:
            continue
    if parsed is None:
        return None
    if parsed.tzinfo is None and tz_name:
        parsed = parsed.replace(tzinfo=ZoneInfo(tz_name))
    return parsed


def _json_record(line: str, line_no: int, tz_name: str | None) -> Record | None:
    try:
        obj = json.loads(line)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None

    error = obj.get("error")
    error = error if isinstance(error, dict) else {}
    timestamp = next((obj.get(k) for k in ("timestamp", "time", "@timestamp", "ts") if obj.get(k) is not None), None)
    level = next((obj.get(k) for k in ("level", "severity", "lvl") if obj.get(k) is not None), "")
    logger = next((obj.get(k) for k in ("logger", "name", "component") if obj.get(k) is not None), "")
    source = next((obj.get(k) for k in ("source", "service", "app", "host") if obj.get(k) is not None), "")
    message = next((obj.get(k) for k in ("message", "msg", "text") if obj.get(k) is not None), error.get("message", ""))
    exception_type = error.get("type") or obj.get("exception_type") or ""
    if isinstance(message, (dict, list)):
        message = json.dumps(message, ensure_ascii=False, sort_keys=True)
    if not exception_type:
        exception_type = ""
    return Record(
        line_no,
        _parse_timestamp(timestamp, tz_name),
        str(level).upper(),
        str(logger),
        str(source or logger),
        str(message),
        str(exception_type),
    )


def _logfmt_fields(line: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for match in re.finditer(r'([A-Za-z_][\w.-]*)=(?:"((?:\\.|[^"])*)"|(\S+))', line):
        fields[match.group(1)] = match.group(2) if match.group(2) is not None else match.group(3)
    return fields


def _plain_record(line: str, line_no: int, tz_name: str | None) -> Record:
    fields = _logfmt_fields(line)
    timestamp_text = next((fields[k] for k in ("timestamp", "time", "ts") if k in fields), None)
    if timestamp_text is None:
        match = TIMESTAMP_RE.search(line)
        timestamp_text = match.group("ts") if match else None

    level = next((fields[k] for k in ("level", "severity", "lvl") if k in fields), "")
    if not level:
        match = LEVEL_RE.search(line)
        level = match.group(1) if match else ""
    logger = next((fields[k] for k in ("logger", "name", "component") if k in fields), "")
    source = next((fields[k] for k in ("source", "service", "app", "host") if k in fields), logger)
    message = next((fields[k] for k in ("message", "msg") if k in fields), line)

    # For conventional "timestamp LEVEL logger: message" lines, remove the
    # parsed prefix from the message where possible.
    if message == line:
        start = 0
        if timestamp_text:
            match = TIMESTAMP_RE.search(line)
            if match:
                start = match.end()
        remainder = line[start:].strip()
        level_match = LEVEL_RE.search(remainder)
        if level_match:
            remainder = remainder[level_match.end() :].lstrip(" :-]")
        if remainder:
            message = remainder
            if not logger:
                logger_match = re.match(r"([\w.$/-]+):\s*(.*)", message)
                if logger_match:
                    logger, message = logger_match.groups()

    return Record(
        line_no,
        _parse_timestamp(timestamp_text, tz_name),
        str(level).upper(),
        str(logger),
        str(source or logger),
        str(message),
    )


def _is_record_start(line: str, fmt: str) -> bool:
    if fmt == "json":
        return line.lstrip().startswith("{")
    if TIMESTAMP_RE.search(line) or LEVEL_RE.search(line):
        return True
    return bool(LOGFMT_RE.search(line))


def _detect_format(lines: list[str]) -> str:
    sample = [line.strip() for line in lines if line.strip()]
    if sample:
        if _json_record(sample[0], 1, None):
            return "json"
        if LOGFMT_RE.search(sample[0]):
            return "logfmt"
    return "plain"


def parse_records(path: str, fmt: str = "auto", tz_name: str | None = None, include_debug: bool = False):
    """Yield assembled records without loading the input log into memory."""
    with open(path, "r", encoding="utf-8", errors="replace") as stream:
        first_lines = []
        for _ in range(50):
            line = stream.readline()
            if not line:
                break
            first_lines.append(line.rstrip("\n"))
        chosen = _detect_format(first_lines) if fmt == "auto" else fmt

        def all_lines() -> Iterator[str]:
            yield from first_lines
            for line in stream:
                yield line.rstrip("\n")

        pending: Record | None = None
        pending_parts: list[str] = []
        pending_line = 0

        def finish() -> Record | None:
            nonlocal pending, pending_parts
            if pending is None:
                return None
            pending.message = "\n".join(pending_parts)
            exc = EXCEPTION_RE.search(pending.message)
            if not pending.exception_type and exc:
                pending.exception_type = exc.group(1)
            for msg_line in pending.message.splitlines():
                for pattern in FRAME_PATTERNS:
                    frame = pattern.search(msg_line)
                    if frame:
                        pending.top_frame = ":".join(frame.groups())
                        break
                if pending.top_frame:
                    break
            result = pending
            pending, pending_parts = None, []
            if not include_debug and result.level in {"DEBUG", "TRACE"}:
                return None
            return result

        for line_no, line in enumerate(all_lines(), 1):
            if not line.strip():
                continue
            is_json = chosen == "json"
            starts = is_json or pending is None or _is_record_start(line, chosen)
            if pending is not None and not starts and CONTINUATION_RE.match(line):
                pending_parts.append(line)
                continue
            if pending is not None and not starts:
                # A non-indented line in a traceback/log record is a new record.
                starts = True
            if starts:
                completed = finish()
                if completed is not None:
                    yield completed
                pending_line = line_no
                if chosen == "json":
                    pending = _json_record(line, line_no, tz_name)
                    pending_parts = [line]
                    if pending is None:
                        pending = _plain_record(line, line_no, tz_name)
                else:
                    pending = _plain_record(line, line_no, tz_name)
                    pending_parts = [pending.message]
            elif pending is not None:
                pending_parts.append(line)

        completed = finish()
        if completed is not None:
            yield completed


# ---------- Reduction ----------

MASK_PATTERNS: list[tuple[Any, ...]] = [
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f-]{27,}\b", re.IGNORECASE), "<UUID>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<IP>"),
    (re.compile(r"\b\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?"), "<TIME>"),
    (re.compile(r"\b0x[0-9a-f]+\b", re.IGNORECASE), "<HEX>"),
    (re.compile(r"\b\d+\b"), "<N>"),
]
SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|token|password|passwd|secret|authorization)" r"(\s*[:=]\s*|\s+)(Bearer\s+)?[^\s,;]+"
)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d .()-]{7,}\d)(?!\w)")


def redact(text: str, strict: bool = False) -> str:
    text = SECRET_RE.sub(lambda m: m.group(1) + m.group(2) + "<REDACTED>", text)
    text = EMAIL_RE.sub("<EMAIL>", text)
    if strict:
        text = PHONE_RE.sub("<PHONE>", text)
        # Keep loopback/private network topology useful in local analysis; mask
        # public-looking IPv4 addresses in material sent to hosted providers.
        text = re.sub(
            r"\b(?:\d{1,3}\.){3}\d{1,3}\b",
            lambda m: "<IP>" if not m.group().startswith(("10.", "127.", "192.168.")) else m.group(),
            text,
        )
    return text


def template_of(message: str) -> str:
    result = message
    for pattern, replacement in MASK_PATTERNS:
        result = pattern.sub(replacement, result)
    result = re.sub(r"\s+", " ", result).strip()
    return result[:1000]


def _epoch(timestamp: dt.datetime | None) -> float | None:
    if timestamp is None:
        return None
    if timestamp.tzinfo is None:
        # Naive timestamps are treated as UTC for deterministic bucketing.
        timestamp = timestamp.replace(tzinfo=dt.timezone.utc)
    return timestamp.timestamp()


def _display_time(timestamp: dt.datetime | None) -> str:
    return timestamp.strftime("%H:%M:%S") if timestamp else "unknown"


def _severity(level: str) -> int:
    return {
        "TRACE": 5,
        "DEBUG": 10,
        "INFO": 20,
        "NOTICE": 25,
        "WARN": 30,
        "WARNING": 30,
        "ERROR": 40,
        "FATAL": 50,
        "CRITICAL": 50,
    }.get(level.upper(), 0)


@dataclasses.dataclass
class TemplateStats:
    id: str
    template: str
    first: Record
    last: Record
    count: int = 0
    minutes: collections.Counter = dataclasses.field(default_factory=collections.Counter)
    context: list[str] = dataclasses.field(default_factory=list)
    context_after: int = 0
    is_new: bool = False

    @property
    def peak_rate(self) -> int:
        return max(self.minutes.values(), default=0)


@dataclasses.dataclass
class Reduction:
    templates: dict[str, TemplateStats]
    exceptions: collections.Counter
    histogram: collections.Counter
    total_records: int
    error_records: int
    naive_timestamps: bool
    first_seen: list[str]


def reduce_records(records: list[Any], baseline_templates: set[str] | None = None) -> Reduction:
    baseline_templates = baseline_templates or set()
    templates: dict[str, TemplateStats] = {}
    exceptions: collections.Counter = collections.Counter()
    histogram: collections.Counter = collections.Counter()
    rolling = collections.deque(maxlen=10)
    pending_context: dict[str, int] = {}
    first_seen: list[str] = []
    total = error_records = 0
    naive_timestamps = False

    for record in records:
        total += 1
        if record.timestamp and record.timestamp.tzinfo is None:
            naive_timestamps = True
        safe_message = redact(record.message)
        normalized = template_of(safe_message)
        if not normalized:
            normalized = "<empty message>"

        # Extend first-occurrence context windows already in progress.
        for template_id in list(pending_context):
            stats = next((s for s in templates.values() if s.id == template_id), None)
            if stats and stats.context_after < 10:
                stats.context.append(f"{record.line}: {redact(record.message)}")
                stats.context_after += 1
            if not stats or stats.context_after >= 10:
                pending_context.pop(template_id, None)

        stats = templates.get(normalized)
        if stats is None:
            template_id = f"T{len(templates) + 1}"
            stats = TemplateStats(
                template_id,
                normalized,
                record,
                record,
                context=[*rolling, f"{record.line}: {redact(record.message)}"],
                is_new=normalized not in baseline_templates,
            )
            templates[normalized] = stats
            first_seen.append(template_id)
            pending_context[template_id] = 0
        stats.count += 1
        stats.last = record

        epoch = _epoch(record.timestamp)
        if epoch is not None:
            minute = int(epoch // 60)
            stats.minutes[minute] += 1
            histogram[(minute // 5) * 5] += 1

        if record.exception_type:
            exceptions[(record.exception_type, record.top_frame or "<frame unavailable>")] += 1
        if _severity(record.level) >= 40 or record.exception_type:
            error_records += 1

        rolling.append(f"{record.line}: {redact(record.message)}")

    return Reduction(templates, exceptions, histogram, total, error_records, naive_timestamps, first_seen)


def _rank_templates(reduction: Reduction):
    # With a baseline, new templates get priority. Otherwise, rank by peak
    # per-minute rate, then count, then first appearance.
    return sorted(
        reduction.templates.values(), key=lambda s: (0 if s.is_new else 1, -s.peak_rate, -s.count, s.first.line)
    )


# ---------- Digest and prompt budget ----------


def _token_count(text: str) -> tuple[int, str]:
    import tiktoken

    try:
        encoder = tiktoken.get_encoding("cl100k_base")
        return len(encoder.encode(text)), "tiktoken cl100k_base"
    except ImportError:
        return math.ceil(len(text) / 4), "chars/4 estimate (install tiktoken for a tokenizer)"


def build_digest(reduction: Reduction, baseline: Reduction | None = None) -> str:
    ranked = _rank_templates(reduction)
    lines = [
        "DETERMINISTIC LOG DIGEST (observations only)",
        f"Records: {reduction.total_records}; error/exception records: {reduction.error_records}",
    ]
    if reduction.naive_timestamps:
        lines.append("Timezone note: naive timestamps treated as UTC for bucketing; specify --tz if appropriate.")
    if not reduction.error_records:
        lines.append("NO ERRORS FOUND in parsed levels or exception types.")
    else:
        lines.append("TOP EXCEPTION CHAINS (type + top traceback frame; observed counts):")
        for (exc_type, frame), count in reduction.exceptions.most_common(10):
            lines.append(f"- {exc_type} at {frame}: {count}x")

    lines.append("TEMPLATES (ranked by novelty, then peak per-minute rate and count):")
    for stats in ranked[:10]:
        change = " NEW vs baseline" if baseline and stats.is_new else ""
        rate = stats.peak_rate
        lines.append(
            f"{stats.id} [{stats.count}x; peak {rate}/min; first "
            f"{_display_time(stats.first.timestamp)} (line {stats.first.line}); "
            f"last {_display_time(stats.last.timestamp)}]{change}: {stats.template}"
        )

    lines.append("FIRST-SEEN ORDER (observed; not proof of causality):")
    for template_id in reduction.first_seen[:10]:
        stats = next(s for s in reduction.templates.values() if s.id == template_id)
        lines.append(f"- {template_id} first at line {stats.first.line}, {_display_time(stats.first.timestamp)}")

    lines.append("5-MINUTE HISTOGRAM (records with timestamps):")
    for bucket, count in sorted(reduction.histogram.items()):
        stamp = dt.datetime.fromtimestamp(bucket * 60, tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%MZ")
        lines.append(f"- {stamp}: {count}")

    lines.append("FIRST-OCCURRENCE CONTEXT (top 3 ranked templates; redacted):")
    for stats in ranked[:3]:
        lines.append(f"[{stats.id}]")
        lines.extend(stats.context[:21])

    if baseline:
        new_stats = [s for s in ranked if s.is_new]
        lines.append("BASELINE DIFF:")
        if new_stats:
            lines.extend(f"- New template {s.id}: {s.template}" for s in new_stats[:10])
        else:
            lines.append("- No new templates detected.")

    return "\n".join(lines)


def fit_prompt(reduction: Reduction, baseline: Reduction | None, max_tokens: int, model: str) -> tuple[str, str, int]:
    """Build a bounded digest; fail rather than silently truncate evidence."""
    digest = build_digest(reduction, baseline)
    token_count, method = _token_count(digest)
    if token_count > max_tokens:
        # Deterministically shed lower-priority histogram rows and context lines
        # only. Never truncate template or exception evidence silently.
        lines = digest.splitlines()
        while token_count > max_tokens:
            context_index = next(
                (
                    i
                    for i in range(len(lines) - 1, -1, -1)
                    if lines[i].startswith(" ") or (re.match(r"^\d+:", lines[i]) and i > 0)
                ),
                None,
            )
            if context_index is not None:
                lines.pop(context_index)
            else:
                hist_indices = [
                    i for i, line in enumerate(lines) if line.startswith("- ") and ":" in line and "Z:" in line
                ]
                if not hist_indices:
                    msg = (
                        f"Digest requires {token_count} tokens, exceeding --max-tokens={max_tokens}; "
                        "increase the budget."
                    )
                    raise ValueError(msg)
                lines.pop(hist_indices[-1])
            digest = "\n".join(lines)
            token_count, _method = _token_count(digest)
    prompt = (
        "You are analyzing a deterministic, redacted log digest, not raw logs. "
        "Separate observed facts from hypotheses. Do not infer facts absent from evidence. "
        "Return JSON only with this shape: "
        '{"claims":[{"text":"...","citations":["T1"],"quote_lines":["exact complete line from digest"]}]} '
        "Every claim must cite one or more template IDs present in the digest and include an exact "
        "verbatim digest line as evidence. If evidence is insufficient, return no claim. "
        "Do not give operationally risky instructions.\n\n"
        f"DIGEST:\n{digest}"
    )
    prompt_tokens, _ = _token_count(prompt)
    if prompt_tokens > max_tokens:
        msg = f"Prompt requires {prompt_tokens} tokens, exceeding --max-tokens={max_tokens}; increase the budget."
        raise ValueError(msg)
    return digest, prompt, prompt_tokens


# ---------- Model providers and citation gate ----------


def _post_json(url: str, payload: dict, headers: dict[str, str] | None = None) -> dict:
    data = json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read().decode("utf-8"))


def call_model(provider: str, model: str, prompt: str) -> str:
    if provider == "ollama":
        result = _post_json(
            os.getenv("OLLAMA_URL", "http://127.0.0.1:11434/api/generate"),
            {"model": model, "prompt": prompt, "stream": False, "format": "json"},
        )
        return str(result.get("response", ""))
    if provider == "openai":
        key = os.getenv("OPENAI_API_KEY")
        if not key:
            msg = "OPENAI_API_KEY is not set"
            raise RuntimeError(msg)
        result = _post_json(
            os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions"),
            {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
            },
            {"Authorization": f"Bearer {key}"},
        )
        return str(result["choices"][0]["message"]["content"])
    if provider == "anthropic":
        key = os.getenv("ANTHROPIC_API_KEY")
        if not key:
            msg = "ANTHROPIC_API_KEY is not set"
            raise RuntimeError(msg)
        result = _post_json(
            os.getenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1/messages"),
            {"model": model, "max_tokens": 1500, "messages": [{"role": "user", "content": prompt}]},
            {"x-api-key": key, "anthropic-version": "2023-06-01"},
        )
        return "".join(part.get("text", "") for part in result.get("content", []))
    msg = f"Unknown provider: {provider}"
    raise ValueError(msg)


def verify_response(response: str, digest: str) -> tuple[list[dict], int, int]:
    """Keep only claims with valid template citations and exact digest quotations."""
    try:
        parsed = json.loads(response)
    except json.JSONDecodeError:
        return [], 0, 1
    known_ids = set(re.findall(r"\bT\d+\b", digest))
    digest_lines = set(digest.splitlines())
    accepted: list[dict] = []
    cited = dropped = 0
    claims = parsed.get("claims", []) if isinstance(parsed, dict) else []
    if not isinstance(claims, list):
        return [], 0, 1
    for claim in claims:
        if not isinstance(claim, dict):
            dropped += 1
            continue
        citations = claim.get("citations", [])
        quotes = claim.get("quote_lines", [])
        text = claim.get("text")
        if not isinstance(citations, list) or not isinstance(quotes, list) or not isinstance(text, str):
            dropped += 1
            continue
        citations = [c for c in citations if isinstance(c, str)]
        quotes = [q for q in quotes if isinstance(q, str)]
        valid = bool(citations) and all(c in known_ids for c in citations)
        valid = valid and bool(quotes) and all(q in digest_lines for q in quotes)
        cited += len(citations)
        if valid:
            accepted.append({"text": text, "citations": citations, "quotes": quotes})
        else:
            dropped += 1
    return accepted, cited, dropped


# ---------- Rendering and CLI ----------


def render_report(
    reduction: Reduction,
    digest: str,
    claims: list[dict] | None = None,
    cited: int = 0,
    dropped: int = 0,
    as_json: bool = False,
) -> str:
    claims = claims or []
    if as_json:
        return json.dumps(
            {"digest": digest, "hypotheses": claims, "citation_ids_checked": cited, "claims_dropped": dropped},
            indent=2,
            ensure_ascii=False,
        )

    out = ["ROOT-CAUSE SUMMARY (deterministic observations; no causal claim implied)", digest]
    out.append("HYPOTHESES / NEXT STEPS (model-generated; citation-verified):")
    if claims:
        for claim in claims:
            refs = ", ".join(claim["citations"])
            out.append(f"- {claim['text']} [{refs}]")
            for quote in claim["quotes"]:
                out.append(f'  > "{quote}"')
    else:
        out.append("- None returned or none passed citation verification.")
    out.append(f"EVIDENCE: {cited - dropped} claims accepted; {dropped} claims dropped.")
    return "\n".join(out)


def collect_files(paths):
    """Expand directories recursively into individual log files; default to the current directory."""
    out = []
    seen = set()
    for p in map(Path, paths):
        if p.is_dir():
            cands = sorted(_scandir_glob(p, "*", recursive=True))
        elif p.is_file():
            cands = [p]
        else:
            print(f"warning: path not found: {p}", file=sys.stderr)
            continue
        for f in cands:
            if f.is_file() and f.resolve() not in seen:
                seen.add(f.resolve())
                out.append(f)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create an inspectable root-cause digest from a large log.")
    parser.add_argument(
        "paths",
        nargs="*",
        metavar="PATH",
        help="Log file(s) or directories to scan recursively (default: current directory)",
    )
    parser.add_argument("-f", "--format", choices=("auto", "json", "logfmt", "plain"), default="auto")
    parser.add_argument("-i", "--include-debug", action="store_true")
    parser.add_argument("-b", "--baseline", help="Previous good-run log")
    parser.add_argument("-c", "--changes", help="Optional deployment/change diff to include as unverified context")
    parser.add_argument("-t", "--tz", help="Timezone for naive timestamps, e.g. America/Los_Angeles")
    parser.add_argument("-p", "--provider", choices=("ollama", "openai", "anthropic"), default="ollama")
    parser.add_argument("-m", "--model", default="llama3.1:8b")
    parser.add_argument("-M", "--max-tokens", type=int, default=6000)
    parser.add_argument("-n", "--no-llm", action="store_true", help="Print deterministic digest only")
    parser.add_argument("-s", "--show-prompt", action="store_true")
    parser.add_argument("-j", "--json", action="store_true", dest="as_json")
    parser.add_argument("-r", "--redact", choices=("auto", "basic", "strict"), default="auto")
    args = parser.parse_args(argv)

    try:
        baseline_reduction = None
        baseline_templates: set[str] = set()
        if args.baseline:
            baseline_reduction = reduce_records(parse_records(args.baseline, args.format, args.tz, args.include_debug))
            baseline_templates = set(baseline_reduction.templates)
    except (OSError, ValueError, KeyError) as exc:
        print(f"log-rca: {exc}", file=sys.stderr)
        return 2

    files = collect_files(args.paths)
    if not files:
        if args.paths:
            print(f"log-rca: [Errno 2] No such file or directory: '{args.paths[0]}'", file=sys.stderr)
        else:
            print("log-rca: no log files found in '.'", file=sys.stderr)
        return 2

    status = 0
    multi = len(files) > 1
    for log_path in files:
        if multi:
            print(f"==> {log_path} <==")
        try:
            _analyze_log(log_path, args, baseline_reduction, baseline_templates)
        except (OSError, ValueError, KeyError) as exc:
            prefix = f"log-rca: {log_path}: " if multi else "log-rca: "
            print(f"{prefix}{exc}", file=sys.stderr)
            status = 2
    return status


def _analyze_log(log_path, args, baseline_reduction, baseline_templates) -> None:
    """Produce and print the digest/report for one log file."""
    reduction = reduce_records(parse_records(log_path, args.format, args.tz, args.include_debug), baseline_templates)
    digest, prompt, prompt_tokens = fit_prompt(reduction, baseline_reduction, args.max_tokens, args.model)
    if args.changes:
        # Treat change notes as explicitly supplied, unverified context.
        with open(args.changes, encoding="utf-8", errors="replace") as changes_file:
            change_text = redact(changes_file.read(20_000), strict=True)
        addition = "\nUSER-SUPPLIED CHANGE NOTES (unverified):\n" + change_text
        digest += addition
        prompt += addition
        prompt_tokens, method = _token_count(prompt)
        if prompt_tokens > args.max_tokens:
            msg = f"Prompt with --changes requires {prompt_tokens} tokens, exceeding --max-tokens={args.max_tokens}."
            raise ValueError(msg)

    token_count, method = _token_count(prompt)
    if args.show_prompt:
        print(f"# Prompt budget: {token_count}/{args.max_tokens} tokens ({method})", file=sys.stderr)
        print(prompt)

    no_llm = args.no_llm or bool(os.getenv("CI"))
    claims: list[dict] = []
    cited = dropped = 0
    if not no_llm:
        api_provider = args.provider in {"openai", "anthropic"}
        strict = args.redact == "strict" or (args.redact == "auto" and api_provider)
        if api_provider:
            # Digest content is already redacted; strict mode additionally masks
            # public IPs and phone-like strings before sending it to a hosted API.
            sent_digest = redact(digest, strict=strict)
            prompt = prompt.split("DIGEST:\n", 1)[0] + "DIGEST:\n" + sent_digest
            print(
                "Privacy notice: sending the bounded digest only "
                f"(provider={args.provider}, model={args.model}); "
                f"redaction={'strict' if strict else 'basic'}; raw log is not sent.",
                file=sys.stderr,
            )
        try:
            raw = call_model(args.provider, args.model, prompt)
            claims, cited, dropped = verify_response(raw, digest)
        except (OSError, urllib.error.URLError, RuntimeError, ValueError, KeyError) as exc:
            print(f"LLM unavailable; showing deterministic digest only: {exc}", file=sys.stderr)
    output = render_report(reduction, digest, claims, cited, dropped, args.as_json)
    if not args.show_prompt:
        print(output)
    elif no_llm:
        print(output, file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
