#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: log-fold.py (CLI "logfold") folds log lines into Drain templates.

PURPOSE & SCOPE
- Implement a single-file, zero-dependency Python 3.11+ CLI that mines log templates: tokenize
  and mask log records, cluster them with a compact Drain (length-group prefix tree plus
  similarity merge), and print a per-template summary (count, pattern, first/last timestamp,
  example raw line).
- Targets Linux and Termux/Android; shebang "#!/data/data/com.termux/files/usr/bin/env python".
- Stdlib only: argparse, collections.OrderedDict, dataclasses, datetime, json, os, pathlib.Path,
  re, sys, time, typing (Any, Iterator, Optional); "from __future__ import annotations".

FUNCTIONAL REQUIREMENTS
- Input selection (collect_log_files): positional "files" (nargs="*"). Empty list means a
  recursive os.walk of "." collecting files whose lowercased name ends with .log/.out/.err,
  pruning directories that start with ".", iterating dirs and names in sorted order. The exact
  raw list ["-"] short-circuits to ["-"]. A path that is "-" denotes stdin. Non-dir non-file
  paths print "warning: path not found: {item}" to stderr and are skipped. Deduplicate by
  os.path.realpath preserving first-seen order.
- Reading: no sources -> iterate sys.stdin; each file opened encoding="utf-8",
  errors="replace"; "-" maps to stdin. All stages are lazy generators.
- Multi-line joining (on unless --no-join): buffer lines; skip blank lines while the buffer is
  empty; a line is a continuation iff it does not match TIMESTAMP_OR_LEVEL_START and the buffer
  holds fewer than max_join (40) lines; records are "\n"-joined buffers. A line starts a new
  record when it begins with: YYYY-MM-DD; optional "[" then HH:MM:SS; an English month
  abbreviation (Jan..Dec) at a word boundary; one of DEBUG/INFO/WARN/WARNING/ERROR/FATAL/
  CRITICAL/TRACE at a word boundary; or "{".
- Per record (process_line): if longer than truncate (4096 chars), cut to truncate chars and
  append chr(0x2026). Format detection: if the stripped record starts with "{" and ends with
  "}" and json.loads succeeds -> JSON extraction; elif regex r"\b\w+=\S+" finds a match AND "="
  occurs in the record -> logfmt extraction; else raw content.
  - JSON: message = first string value among keys ("message","msg","log","text","event"), else
    json.dumps(obj, sort_keys=True). meta = {k: str(obj[k])} for k in
    ("level","lvl","severity","service","app","logger","name") present in obj.
  - logfmt: pairs via regex r'(\w+)=("(?:\\.|[^"])*"|[^\s]+)' (raw string, single-quoted);
    strip surrounding double quotes from values; msg = d.pop("msg", d.pop("message", line));
    meta from keys ("level","lvl","severity","service") present in d.
- Tokenize+mask the content: raw tokens from re.findall on a pattern that matches (a) runs of
  characters excluding whitespace, both quote chars, "=", ":", ",", "[", "]", (b) quoted
  segments of either quote char around non-quote content, (c) single separator characters
  "=", ":", ",", "[", "]". Drop blank tokens, then mask each: unchanged if token or
  token.upper() is in the keep set; else "<*>" if the token fully matches, in order, a UUID
  (8-4-4-4-12 hex), a hex literal (0x-prefixed, or a bare run of >=8 hex chars), an IPv4
  address, an absolute path matching (?:/[\w.\-]+)+/? , a quoted string, a bare integer or
  decimal number, or a common timestamp (ISO "YYYY-MM-DD[T ]HH:MM:SS(.frac)?(Z|offset)?",
  "Mon dd HH:MM:SS", or "HH:MM:SS(.frac)?"); else "<*>" if len >= 16 and the token contains
  both a digit and an ASCII letter; else unchanged. Empty masked token list -> record dropped
  (process_line returns None).
- If meta yields a level (key "level", else "lvl", else "severity"), prepend level.upper() to
  the token list so severity participates in clustering.
- ts = extract_ts(record) (first regex search of the timestamp pattern in the record) or
  meta.get("ts") or meta.get("timestamp"); may be None. Feed tokens to Drain.add.
- New-template alerts (only with --alert-on new-template): when a returned template id is not
  in the seen set and id != -1, add it; if no baseline is loaded or the pattern is not in the
  baseline, print to stderr "NEW TEMPLATE:" (or "NEW TEMPLATE (not in baseline):" with a
  baseline), then "  {count}x {pattern}" where x is chr(0x00D7), then, unless --no-examples,
  "    e.g. {first_raw[:200]}".
- Output: templates sorted by (-count, id), excluding the overflow dummy id -1. Human line:
  "{count:>8,}x  {pattern:<60}  first {first}  last {last}" where x is chr(0x00D7) and
  first/last are "?" when None; then, unless --no-examples, an example line of 9 spaces plus
  "e.g. {first_raw[:120]}". JSON: json.dumps(list, indent=2) of template dicts. On Drain
  overflow, print to stderr a blank line then "[warn] template table hit max
  ({max_templates}); some lines dropped".
- Baselines: --diff BASELINE loads JSON that is either a list (items are dicts with key
  "template" or plain strings) or an object with key "templates" (list of dicts); anything
  else raises ValueError("Unrecognised baseline format: {path}"). --save-baseline OUT writes
  {"generated_at": datetime.utcnow().isoformat()+"Z", "templates": [to_dict()...]} via
  json.dumps(..., indent=2) and write_text with encoding utf-8 (plain write, not atomic).
- Timing: with --exit-after SECS, stop consuming records once time.monotonic() minus the start
  (captured just before iteration) exceeds the limit; the summary is still produced.
  KeyboardInterrupt during iteration is swallowed; the summary still prints.
- Exit code 0 from main(); entry guard "raise SystemExit(main())".

PUBLIC INTERFACE (exact)
- Constants: DEFAULT_DEPTH: int = 4; DEFAULT_SIM_TH: float = 0.5; DEFAULT_MAX_CHILDREN:
  int = 100; DEFAULT_MAX_TEMPLATES: int = 10_000; DEFAULT_TRUNCATE: int = 4096; KEEP_TOKENS:
  set[str] = {"ERROR","WARN","WARNING","FATAL","CRITICAL","INFO","DEBUG","TRACE"}; compiled
  regexes UUID_RE, HEX_RE, IP_RE, PATH_RE, QUOTED_RE, NUM_RE, TS_RE,
  TIMESTAMP_OR_LEVEL_START (semantics above); LOG_EXTENSIONS = ('.log','.out','.err').
- def mask_token(token: str, keep: set[str]) -> str: single-token masking rules.
- def tokenize_and_mask(line: str, keep: set[str]) -> list[str]: split, mask, drop blanks.
- def try_parse_json(line: str) -> Optional[dict]: parsed dict or None.
- def extract_message_from_json(obj: dict) -> tuple[str, dict]: (message, meta).
- def is_logfmt_line(line: str) -> bool.
- def extract_from_logfmt(line: str) -> tuple[str, dict].
- def join_multiline(lines: Iterator[str], max_join: int = 40) -> Iterator[str].
- def extract_ts(line: str) -> Optional[str].
- def process_line(line: str, drain: Drain, cfg: Config, seen_templates: set[int],
  baseline: Optional[set[str]] = None) -> Optional[Template]: per-record pipeline; may print
  alerts to stderr; returns matched/created Template or None.
- def load_baseline(path: Path) -> set[str].
- def save_baseline(path: Path, templates: list[Template]) -> None.
- def render_human(templates: list[Template], keep_examples: bool = True) -> str.
- def render_json(templates: list[Template]) -> str.
- def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace: prog="logfold",
  description="Collapse repeated log lines into templates (streaming capable)"; positional
  "files" nargs="*"; options: -s/--stream (store_true; stored in Config.stream; the pipeline
  is already lazy so this flag does not alter processing); -a/--alert-on
  choices=["new-template"]; -d/--diff type=Path metavar="BASELINE"; -S/--save-baseline
  type=Path metavar="OUT"; -e/--exit-after type=float metavar="SECS"; -j/--json store_true;
  -n/--no-join store_true; -m/--max-templates type=int default DEFAULT_MAX_TEMPLATES;
  -D/--depth type=int default DEFAULT_DEPTH; -i/--sim type=float default DEFAULT_SIM_TH
  dest="sim_th"; -k/--keep-tokens default ",".join(sorted(KEEP_TOKENS)) with help
  "Comma-separated tokens that must never be masked"; -t/--truncate type=int
  default DEFAULT_TRUNCATE help "Max line length"; -N/--no-examples store_true.
- def collect_log_files(raw) -> list[str]: input expansion rules above.
- def main(argv: Optional[list[str]] = None) -> int: build keep set (split on ",", strip,
  upper), Config, optional baseline, Drain, sources, lazy record generator, timed loop,
  render outputs, overflow warning; return 0.
- @dataclass Template: tokens: list[str]; count: int = 0; first_ts: Optional[str] = None;
  last_ts: Optional[str] = None; first_raw: Optional[str] = None; last_raw: Optional[str]
  = None; id: int = 0. pattern() -> " ".join(self.tokens). to_dict() -> dict keys: id,
  template, count, first, last, first_raw, last_raw.
- class Node with __slots__ ("children","depth","digit","templates"); def __init__(self,
  depth: int = 0, digit: Optional[int] = None) -> None; self.children: dict[Any, Node] = {};
  self.templates: list[Template] = [].
- class Drain: def __init__(self, depth: int = DEFAULT_DEPTH, sim_th: float =
  DEFAULT_SIM_TH, max_children: int = DEFAULT_MAX_CHILDREN, max_templates: int =
  DEFAULT_MAX_TEMPLATES, keep_tokens: Optional[set[str]] = None) -> None. Attributes: keep
  (keep_tokens or KEEP_TOKENS), root Node, templates: OrderedDict[int, Template],
  _next_id = 1, overflow = False. Methods _sim, _has_numbers, add, _search, _update,
  all_templates.
- @dataclass Config defaults: depth, sim_th, max_children, max_templates as above;
  keep_tokens: set[str] = field(default_factory=lambda: set(KEEP_TOKENS)); truncate =
  DEFAULT_TRUNCATE; join_multiline: bool = True; max_join: int = 40; stream: bool = False;
  alert_on_new: bool = False; json_out: bool = False; keep_first_last: bool = True;
  exit_after: Optional[float] = None; baseline_path: Optional[Path] = None;
  save_baseline: Optional[Path] = None.

ARCHITECTURE & ALGORITHMS
- Drain.add(tokens, raw, ts): if len(self.templates) >= max_templates: set overflow=True; try
  _search(tokens); on match _update and return it; else return a transient dummy
  Template(tokens=["<*>"], count=0, id=-1) that is NOT registered anywhere. Otherwise: pick
  length-group child key ln = len(tokens) at the root; if absent and the root already has
  max_children keys, use ln = -1 as catch-all; create Node(depth=1, digit=ln); descend with
  children.get(ln) falling back to children.get(-1) then the current node. Then for i in
  range(min(depth - 1, len(tokens))): key = tokens[i] if it contains no digit else "<*>";
  create the child if room remains, else collapse the key to "<*>" (creating that child only
  if also absent). At the leaf, scan node.templates for the max _sim (ties keep the first);
  if best_sim >= sim_th: set best.tokens = [a if a == b else "<*>" for a, b in
  zip(best.tokens, tokens)] and _update(best, raw, ts); else create Template(tokens=
  list(tokens), id=self._next_id), increment _next_id, _update it, append to
  node.templates, register self.templates[tpl.id] = tpl and move_to_end.
- _sim(t1, t2): 0.0 if lengths differ; 1.0 if both empty; else equal-position matches / len.
- _has_numbers(token): any char isdigit.
- _update(tpl, raw, ts): count += 1; if first_raw is None: first_raw = raw[:500], first_ts
  = ts; always last_raw = raw[:500], last_ts = ts or last_ts; move_to_end the id in the
  OrderedDict if present.
- _search(tokens): walk without creating (children.get(key) or children.get("<*>"); None on
  dead end; length group via children.get(ln) or children.get(-1)); return best template iff
  its sim >= sim_th else None.
- all_templates(): sorted(self.templates.values(), key=lambda t: (-t.count, t.id)).
- Data flow: raw lines -> joined records -> format detection -> masked tokens (+level prefix)
  -> Drain -> sorted Template list -> human or JSON render.

EDGE CASES & ERROR HANDLING
- Undecodable bytes: errors="replace" on file reads.
- Overlong records truncated with chr(0x2026) suffix.
- Records whose masked token list is empty are silently dropped.
- Invalid JSON falls through to logfmt/raw handling; never raises.
- Missing input paths: stderr warning, continue. Empty stdin: empty summary, exit 0.
- Template table overflow: no new templates past max_templates; existing matches still
  count; unmatched overflow records vanish into the dummy; final stderr warning.
- Unparseable baseline file: ValueError propagates.
- Ctrl-C: KeyboardInterrupt caught around the read loop; summary still printed; exit 0.

NON-FUNCTIONAL
- Deterministic for identical input order: template ids increase in first-seen order; final
  sort by count desc, id asc.
- No files written except the explicit --save-baseline target.
- No third-party imports. Python 3.11+.
- Performance: O(tokens) tree walk per record; O(leaf_size * tokens) similarity scan; merge
  O(tokens). Memory bounded by the template table, not input size (fully streaming)."""

from __future__ import annotations
import argparse
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Iterator, Optional


# ---------------------------------------------------------------------------
# Constants / defaults
# ---------------------------------------------------------------------------

DEFAULT_DEPTH: int = 4
DEFAULT_SIM_TH: float = 0.5
DEFAULT_MAX_CHILDREN: int = 100
DEFAULT_MAX_TEMPLATES: int = 10_000
DEFAULT_TRUNCATE: int = 4096
KEEP_TOKENS: set[str] = {"ERROR", "WARN", "WARNING", "FATAL", "CRITICAL", "INFO", "DEBUG", "TRACE"}

# ---------------------------------------------------------------------------
# Masking
# ---------------------------------------------------------------------------

# Order matters. We mask after tokenisation for most things, but timestamps
# and numbers are handled carefully so severity tokens survive.
UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
HEX_RE = re.compile(r"\b0x[0-9a-fA-F]+\b|\b[0-9a-fA-F]{8,}\b")
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
PATH_RE = re.compile(r"(?:/[\w.\-]+)+/?")
QUOTED_RE = re.compile(r"""(['"])(?:(?!\1).)*\1""")
NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
# Common timestamp patterns (ISO, common syslog, etc.)
TS_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
    r"|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\b"
    r"|\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b"
)


def mask_token(token: str, keep: set[str]) -> str:
    if token in keep or token.upper() in keep:
        return token
    if UUID_RE.fullmatch(token):
        return "<*>"
    if HEX_RE.fullmatch(token):
        return "<*>"
    if IP_RE.fullmatch(token):
        return "<*>"
    if PATH_RE.fullmatch(token):
        return "<*>"
    if QUOTED_RE.fullmatch(token):
        return "<*>"
    if NUM_RE.fullmatch(token):
        return "<*>"
    if TS_RE.fullmatch(token):
        return "<*>"
    # Heuristic: long mixed alphanum → id-like
    if len(token) >= 16 and re.search(r"[0-9]", token) and re.search(r"[a-zA-Z]", token):
        return "<*>"
    return token


def tokenize_and_mask(line: str, keep: set[str]) -> list[str]:
    # Simple whitespace + punctuation split that keeps separators useful
    raw = re.findall(r"""[^\s"'=:,\[\]]+|['"][^'"]*['"]|[=:,\[\]]""", line)
    return [mask_token(t, keep) for t in raw if t.strip()]


# ---------------------------------------------------------------------------
# Log format helpers
# ---------------------------------------------------------------------------


def try_parse_json(line: str) -> Optional[dict]:

    line = line.strip()
    if not (line.startswith("{") and line.endswith("}")):
        return None
    try:
        return json.loads(line)
    except Exception:
        return None


def extract_message_from_json(obj: dict) -> tuple[str, dict]:
    """Return (message, meta) where meta holds level/service etc."""

    msg = None
    for key in ("message", "msg", "log", "text", "event"):
        if key in obj and isinstance(obj[key], str):
            msg = obj[key]
            break
    if msg is None:
        # fallback: stringify the whole thing (less ideal)
        msg = json.dumps(obj, sort_keys=True)

    meta = {}
    for k in ("level", "lvl", "severity", "service", "app", "logger", "name"):
        if k in obj:
            meta[k] = str(obj[k])
    return msg, meta


def is_logfmt_line(line: str) -> bool:
    # crude: presence of key=value pairs
    return bool(re.search(r"\b\w+=\S+", line)) and "=" in line


def extract_from_logfmt(line: str) -> tuple[str, dict]:
    pairs = re.findall(r'(\w+)=("(?:\\.|[^"])*"|[^\s]+)', line)
    d = {k: v.strip('"') for k, v in pairs}
    msg = d.pop("msg", d.pop("message", line))
    meta = {k: d[k] for k in ("level", "lvl", "severity", "service") if k in d}
    return msg, meta


# ---------------------------------------------------------------------------
# Multi-line joining
# ---------------------------------------------------------------------------

# JSON
TIMESTAMP_OR_LEVEL_START = re.compile(
    r"^(?:"
    r"\d{4}-\d{2}-\d{2}"
    r"|\[?\d{2}:\d{2}:\d{2}"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b"
    r"|(?:DEBUG|INFO|WARN|WARNING|ERROR|FATAL|CRITICAL|TRACE)\b"
    r"|\{"
    r")"
)


def join_multiline(lines: Iterator[str], max_join: int = 40) -> Iterator[str]:
    """Yield complete logical log records by joining continuation lines."""
    buf: list[str] = []
    for raw in lines:
        line = raw.rstrip("\n")
        if not line and not buf:
            continue
        if not buf:
            buf.append(line)
            continue
        # Continuation if it does not look like a new record start
        if not TIMESTAMP_OR_LEVEL_START.match(line) and len(buf) < max_join:
            buf.append(line)
        else:
            yield "\n".join(buf)
            buf = [line]
    if buf:
        yield "\n".join(buf)


# ---------------------------------------------------------------------------
# Drain-style prefix tree
# ---------------------------------------------------------------------------


@dataclass
class Template:
    tokens: list[str]
    count: int = 0
    first_ts: Optional[str] = None
    last_ts: Optional[str] = None
    first_raw: Optional[str] = None
    last_raw: Optional[str] = None
    id: int = 0

    def pattern(self) -> str:
        return " ".join(self.tokens)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "template": self.pattern(),
            "count": self.count,
            "first": self.first_ts,
            "last": self.last_ts,
            "first_raw": self.first_raw,
            "last_raw": self.last_raw,
        }


class Node:
    __slots__ = ("children", "depth", "digit", "templates")

    def __init__(self, depth: int = 0, digit: Optional[int] = None) -> None:
        self.depth = depth
        self.digit = digit  # length group at root level
        self.children: dict[Any, Node] = {}
        self.templates: list[Template] = []


class Drain:
    def __init__(
        self,
        depth: int = DEFAULT_DEPTH,
        sim_th: float = DEFAULT_SIM_TH,
        max_children: int = DEFAULT_MAX_CHILDREN,
        max_templates: int = DEFAULT_MAX_TEMPLATES,
        keep_tokens: Optional[set[str]] = None,
    ) -> None:
        self.depth = depth
        self.sim_th = sim_th
        self.max_children = max_children
        self.max_templates = max_templates
        self.keep = keep_tokens or KEEP_TOKENS
        self.root = Node(depth=0)
        self.templates: OrderedDict[int, Template] = OrderedDict()
        self._next_id = 1
        self.overflow = False

    def _sim(self, t1: list[str], t2: list[str]) -> float:
        if len(t1) != len(t2):
            return 0.0
        if not t1:
            return 1.0
        matches = sum(1 for a, b in zip(t1, t2) if a == b)
        return matches / len(t1)

    def _has_numbers(self, token: str) -> bool:
        return any(c.isdigit() for c in token)

    def add(self, tokens: list[str], raw: str, ts: Optional[str] = None) -> Template:
        if len(self.templates) >= self.max_templates:
            self.overflow = True
            # still try to match existing; if none, drop (or could LRU)
            # For simplicity we just refuse new templates
            matched = self._search(tokens)
            if matched:
                self._update(matched, raw, ts)
                return matched
            # return a dummy "overflow" template
            dummy = Template(tokens=["<*>"], count=0, id=-1)
            return dummy

        node = self.root
        # length group
        ln = len(tokens)
        if ln not in node.children:
            if len(node.children) >= self.max_children:
                # fall into a catch-all
                ln = -1
            node.children[ln] = Node(depth=1, digit=ln)
        node = node.children.get(ln, node.children.get(-1, node))

        # walk / create path by token content (skip first token sometimes)
        for i in range(min(self.depth - 1, len(tokens))):
            tok = tokens[i]
            key = tok if not self._has_numbers(tok) else "<*>"
            if key not in node.children:
                if len(node.children) >= self.max_children:
                    key = "<*>"
                    if key not in node.children:
                        node.children[key] = Node(depth=node.depth + 1)
                else:
                    node.children[key] = Node(depth=node.depth + 1)
            node = node.children[key]

        # find best matching template at this leaf
        best: Optional[Template] = None
        best_sim = -1.0
        for t in node.templates:
            s = self._sim(t.tokens, tokens)
            if s > best_sim:
                best_sim = s
                best = t

        if best is not None and best_sim >= self.sim_th:
            # merge: create new token list with <*> where they differ
            new_tokens = [a if a == b else "<*>" for a, b in zip(best.tokens, tokens)]
            best.tokens = new_tokens
            self._update(best, raw, ts)
            return best

        # create new template
        tpl = Template(tokens=list(tokens), id=self._next_id)
        self._next_id += 1
        self._update(tpl, raw, ts)
        node.templates.append(tpl)
        self.templates[tpl.id] = tpl
        # LRU-ish: move to end
        self.templates.move_to_end(tpl.id)
        return tpl

    def _search(self, tokens: list[str]) -> Optional[Template]:
        """Find best existing match without creating."""
        node = self.root
        ln = len(tokens)
        node = node.children.get(ln) or node.children.get(-1)
        if node is None:
            return None
        for i in range(min(self.depth - 1, len(tokens))):
            tok = tokens[i]
            key = tok if not self._has_numbers(tok) else "<*>"
            node = node.children.get(key) or node.children.get("<*>")
            if node is None:
                return None
        best = None
        best_sim = -1.0
        for t in node.templates:
            s = self._sim(t.tokens, tokens)
            if s > best_sim:
                best_sim = s
                best = t
        if best is not None and best_sim >= self.sim_th:
            return best
        return None

    def _update(self, tpl: Template, raw: str, ts: Optional[str]) -> None:
        tpl.count += 1
        if tpl.first_raw is None:
            tpl.first_raw = raw[:500]
            tpl.first_ts = ts
        tpl.last_raw = raw[:500]
        tpl.last_ts = ts or tpl.last_ts
        if tpl.id in self.templates:
            self.templates.move_to_end(tpl.id)

    def all_templates(self) -> list[Template]:
        return sorted(self.templates.values(), key=lambda t: (-t.count, t.id))


# ---------------------------------------------------------------------------
# Timestamp extraction (best-effort)
# ---------------------------------------------------------------------------


def extract_ts(line: str) -> Optional[str]:
    m = TS_RE.search(line)
    return m.group(0) if m else None


# ---------------------------------------------------------------------------
# Core processing
# ---------------------------------------------------------------------------


@dataclass
class Config:
    depth: int = DEFAULT_DEPTH
    sim_th: float = DEFAULT_SIM_TH
    max_children: int = DEFAULT_MAX_CHILDREN
    max_templates: int = DEFAULT_MAX_TEMPLATES
    keep_tokens: set[str] = field(default_factory=lambda: set(KEEP_TOKENS))
    truncate: int = DEFAULT_TRUNCATE
    join_multiline: bool = True
    max_join: int = 40
    stream: bool = False
    alert_on_new: bool = False
    json_out: bool = False
    keep_first_last: bool = True
    exit_after: Optional[float] = None
    baseline_path: Optional[Path] = None
    save_baseline: Optional[Path] = None


def process_line(
    line: str, drain: Drain, cfg: Config, seen_templates: set[int], baseline: Optional[set[str]] = None
) -> Optional[Template]:
    if len(line) > cfg.truncate:
        line = line[: cfg.truncate] + "…"

    # Detect format
    obj = try_parse_json(line)
    meta: dict = {}
    if obj is not None:
        msg, meta = extract_message_from_json(obj)
        content = msg
    elif is_logfmt_line(line):
        content, meta = extract_from_logfmt(line)
    else:
        content = line

    tokens = tokenize_and_mask(content, cfg.keep_tokens)
    if not tokens:
        return None

    # Optionally prepend level so it participates in clustering
    level = meta.get("level") or meta.get("lvl") or meta.get("severity")
    if level:
        tokens = [level.upper()] + tokens

    ts = extract_ts(line) or meta.get("ts") or meta.get("timestamp")
    tpl = drain.add(tokens, raw=line, ts=ts)

    if cfg.alert_on_new and tpl.id not in seen_templates and tpl.id != -1:
        seen_templates.add(tpl.id)
        is_new_vs_baseline = True
        if baseline is not None:
            is_new_vs_baseline = tpl.pattern() not in baseline
        if is_new_vs_baseline:
            print(f"NEW TEMPLATE{' (not in baseline)' if baseline is not None else ''}:", file=sys.stderr)
            print(f"  {tpl.count}× {tpl.pattern()}", file=sys.stderr)
            if cfg.keep_first_last and tpl.first_raw:
                print(f"    e.g. {tpl.first_raw[:200]}", file=sys.stderr)

    return tpl


def load_baseline(path: Path) -> set[str]:

    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return {item["template"] if isinstance(item, dict) else str(item) for item in data}
    if isinstance(data, dict) and "templates" in data:
        return {t["template"] for t in data["templates"]}
    msg = f"Unrecognised baseline format: {path}"
    raise ValueError(msg)


def save_baseline(path: Path, templates: list[Template]) -> None:

    payload = {"generated_at": datetime.utcnow().isoformat() + "Z", "templates": [t.to_dict() for t in templates]}
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def render_human(templates: list[Template], keep_examples: bool = True) -> str:
    lines = []
    for t in templates:
        if t.id == -1:
            continue
        count_str = f"{t.count:,}×"
        first = t.first_ts or "?"
        last = t.last_ts or "?"
        lines.append(f"{count_str:>8}  {t.pattern():<60}  first {first}  last {last}")
        if keep_examples and t.first_raw:
            lines.append(f"         e.g. {t.first_raw[:120]}")
    return "\n".join(lines)


def render_json(templates: list[Template]) -> str:

    return json.dumps([t.to_dict() for t in templates if t.id != -1], indent=2)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="logfold", description="Collapse repeated log lines into templates (streaming capable)"
    )
    p.add_argument("files", nargs="*", help="Log files (default: stdin)")
    p.add_argument("-s", "--stream", action="store_true", help="Streaming mode (online)")
    p.add_argument("-a", "--alert-on", choices=["new-template"], help="Emit alerts for new templates to stderr")
    p.add_argument("-d", "--diff", type=Path, metavar="BASELINE", help="Baseline .fold.json for new-template detection")
    p.add_argument("-S", "--save-baseline", type=Path, metavar="OUT", help="Write final template set as baseline")
    p.add_argument(
        "-e", "--exit-after", type=float, metavar="SECS", help="Exit after N seconds (useful with -f streams)"
    )
    p.add_argument("-j", "--json", action="store_true", help="JSON output")
    p.add_argument("-n", "--no-join", action="store_true", help="Disable multi-line joining")
    p.add_argument("-m", "--max-templates", type=int, default=DEFAULT_MAX_TEMPLATES)
    p.add_argument("-D", "--depth", type=int, default=DEFAULT_DEPTH)
    p.add_argument("-i", "--sim", type=float, default=DEFAULT_SIM_TH, dest="sim_th")
    p.add_argument(
        "-k",
        "--keep-tokens",
        default=",".join(sorted(KEEP_TOKENS)),
        help="Comma-separated tokens that must never be masked",
    )
    p.add_argument("-t", "--truncate", type=int, default=DEFAULT_TRUNCATE, help="Max line length")
    p.add_argument("-N", "--no-examples", action="store_true", help="Do not show example raw lines")
    return p.parse_args(argv)


LOG_EXTENSIONS = (".log", ".out", ".err")


def collect_log_files(raw):
    """Expand path arguments; empty means a recursive walk of the current directory."""
    if raw and raw == ["-"]:
        return ["-"]
    sources = []
    seen = set()
    for item in raw or ["."]:
        if item == "-":
            sources.append("-")
            continue
        if os.path.isdir(item):
            candidates = []
            for root, dirs, names in os.walk(item):
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                for name in sorted(names):
                    if name.lower().endswith(LOG_EXTENSIONS):
                        candidates.append(os.path.join(root, name))
        elif os.path.isfile(item):
            candidates = [item]
        else:
            print(f"warning: path not found: {item}", file=sys.stderr)
            continue
        for candidate in candidates:
            key = os.path.realpath(candidate)
            if key not in seen:
                seen.add(key)
                sources.append(candidate)
    return sources


def main(argv: Optional[list[str]] = None) -> int:

    args = parse_args(argv)

    keep = {t.strip().upper() for t in args.keep_tokens.split(",") if t.strip()}
    cfg = Config(
        depth=args.depth,
        sim_th=args.sim_th,
        max_templates=args.max_templates,
        keep_tokens=keep,
        truncate=args.truncate,
        join_multiline=not args.no_join,
        stream=args.stream,
        alert_on_new=args.alert_on == "new-template",
        json_out=args.json,
        keep_first_last=not args.no_examples,
        exit_after=args.exit_after,
        baseline_path=args.diff,
        save_baseline=args.save_baseline,
    )

    baseline: Optional[set[str]] = None
    if cfg.baseline_path:
        baseline = load_baseline(cfg.baseline_path)

    drain = Drain(depth=cfg.depth, sim_th=cfg.sim_th, max_templates=cfg.max_templates, keep_tokens=cfg.keep_tokens)
    seen: set[int] = set()

    source_files = collect_log_files(args.files)

    def line_source() -> Iterator[str]:
        if not source_files:
            yield from sys.stdin
        else:
            for f in source_files:
                if f == "-":
                    yield from sys.stdin
                else:
                    with open(f, encoding="utf-8", errors="replace") as fh:
                        yield from fh

    start = time.monotonic()
    records = (
        join_multiline(line_source(), cfg.max_join) if cfg.join_multiline else (ln.rstrip("\n") for ln in line_source())
    )

    try:
        for rec in records:
            if cfg.exit_after is not None and (time.monotonic() - start) > cfg.exit_after:
                break
            process_line(rec, drain, cfg, seen, baseline)
            # In pure streaming alert mode we may want to keep going;
            # final summary still printed at end unless user only wants alerts.
    except KeyboardInterrupt:
        pass

    templates = drain.all_templates()

    if cfg.save_baseline:
        save_baseline(cfg.save_baseline, templates)

    if cfg.json_out:
        print(render_json(templates))
    else:
        print(render_human(templates, keep_examples=cfg.keep_first_last))

    if drain.overflow:
        print(f"\n[warn] template table hit max ({cfg.max_templates}); some lines dropped", file=sys.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
