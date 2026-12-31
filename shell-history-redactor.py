#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: shell-history-redactor.py - scrub secrets from bash/zsh history.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ CLI named shell-history-redactor (VERSION = '0.2.0',
  shebang '#!/data/data/com.termux/files/usr/bin/env python', 'from __future__ import
  annotations') that detects and redacts secrets in bash and zsh history files with byte-exact
  round-tripping. Fish support is deliberately absent.
- Stdlib only: argparse, collections.Counter, contextlib, dataclasses, datetime as dt,
  fnmatch.translate, json, math, os, pathlib.Path, re, shutil, stat, sys, typing
  (TYPE_CHECKING, Optional, Sequence); collections.abc.Iterator imported only under
  TYPE_CHECKING; tempfile imported lazily inside atomic_write.

CLI SURFACE (build_parser(); prog='shell-history-redactor', description 'Scrub secrets out of
bash/zsh history files.'; description is a literal, not the docstring)
- --version: action='version', prints '%(prog)s 0.2.0'.
- Subparsers dest='command', required=True: scan, redact, install-hook.
- scan: files nargs='*' (history files; default auto-discover); --since (help: only entries
  newer than e.g. 90d, 2w, 12h); --json store_true; --min-confidence choices ('high',
  'medium', 'low'), default 'medium'.
- redact: files nargs='*'; --in-place store_true; --backup store_true default True;
  --no-backup store_false dest='backup'; --yes store_true; --force store_true;
  --min-confidence choices ('high', 'medium'), default 'high'.
- install-hook: no arguments.
- main(argv: Optional[Sequence[str]] = None) -> int parses and returns args.func(args);
  __main__ guard raises SystemExit(main()).

DATA MODEL
- @dataclasses.dataclass(frozen=True) Record: start_line: int; end_line: int; command_text:
  str; raw_span: bytes; shell: str ('bash' or 'zsh'); meta: dict (epoch, elapsed,
  cmd_byte_start, cmd_byte_end).
- @dataclasses.dataclass(frozen=True) Finding: record: Record; start: int; end: int; label:
  str; confidence: str; matched: str; context: str; start/end are character offsets into
  record.command_text.
- Codec: _decode/_encode convert bytes to str and back with UTF-8 errors='surrogateescape' so
  arbitrary history bytes round-trip; _char_to_byte(data, char_offset) maps a character offset
  to a byte offset under that codec (0 when <= 0, len(data) past the end, else the encoded
  length of the prefix).

SECRET DETECTION (detect_secrets(command: str, min_confidence: str = 'medium') ->
list[tuple[int, int, str, str]])
- KNOWN_PREFIX_PATTERNS (confidence 'high', priority 100), whole-word matches: AKIA/ASIA +
  16 chars of [0-9A-Z] (aws-access-key, aws-temp-key); ghp_/ghs_/gho_ + 36 of [A-Za-z0-9_]
  (github-pat, github-secret, github-oauth); github_pat_ + 20 (github-pat); sk_live_/sk_test_
  + 20 (stripe-live, stripe-test); xox + one of [baprs] + '-' + 10+ (slack-token); glpat- +
  20 of [A-Za-z0-9_-] (gitlab-pat); npm_ + 36 (npm-token); pypi- + 20 (pypi-token); AIza + 35
  (google-api-key); 'SG.' + two 20+ runs of [A-Za-z0-9_-] joined by '.' (sendgrid); xoxe. +
  80 (slack-enterprise).
- CLI_FLAG_PATTERNS (high, 90; capture group = last matched group): '-p' immediately followed
  by a non-space, non-quote value (mysql-password); a long flag from
  password|passwd|token|api[_-]?key|secret|access[_-]?key|auth (case-insensitive) followed by
  '=' or whitespace then a value (cli-secret-flag); '-H' or '--header' then a quoted
  'Authorization|X-Api-Key|X-Auth-Token : (Bearer )?value' header (auth-header).
- ASSIGNMENT_PATTERNS (high, 85; value is group 2): optional 'export ' then an identifier
  containing SECRET, TOKEN, PASSWORD, PASSWD, API[_-]?KEY, ACCESS[_-]?KEY, AUTH or
  CREDENTIALS, '=' then a run excluding whitespace/semicolon/quotes (env-secret,
  case-insensitive); or DATABASE_URL, DB_URL, REDIS_URL, MONGO_URL, CONNECTION_STRING '='
  then a non-space non-semicolon run (connection-string, case-insensitive).
- URL_CRED_PATTERN (high, 80, 'url-credentials'): scheme://user:password@ with the match
  spanning user through password. PEM_PATTERN (high, 95, 'private-key-pem'): a whole
  '-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----' through matching END line,
  case-insensitive, newlines allowed inside.
- min_confidence 'medium' or 'low' additionally scans for 'high-entropy' (priority 40):
  optionally quoted runs of 32+ characters from letters, digits, underscore, hyphen, plus,
  slash, equals, dot that pass _is_probably_secret_token. min_confidence 'low' also adds
  'long-blob' (priority 10): 40+ char runs of [A-Za-z0-9+/] with optional '=' padding, or 40+
  hex chars, not placeholders.
- _is_probably_secret_token(s): False under 32 chars or if it contains any of [<>{}] or the
  substrings YOUR_, PLACEHOLDER, EXAMPLE, xxxx or '...' (case-insensitive); True when at
  least 3 of the 4 classes (lowercase, uppercase, digit, other) appear and Shannon entropy
  (negative sum of p*log2 p over character frequencies) exceeds 4.2.
- A candidate is dropped when its matched text matches PLACEHOLDER_RE (any of [<>{}] or
  YOUR_, PLACEHOLDER, EXAMPLEKEY, EXAMPLE, xxxx, '...', REDACTED, case-insensitive) or when
  it is under 6 characters and not 'high' confidence.
- Selection: sort candidates by (-priority, -length, start), greedily keep non-overlapping
  matches via an occupied-character array, then sort kept matches by start.

HISTORY PARSING
- detect_shell(path, data): filename containing 'zsh' -> zsh; containing 'bash' or equal to
  '.sh_history', 'sh_history' or '.history' -> bash; else if the first 8192 bytes contain a
  newline-anchored ': <digits>:<digits>;' header -> zsh; else bash.
- parse_bash(data): one record per physical line, command_text = line minus trailing CR/LF,
  raw_span = the raw line, meta cmd_byte_start 0 and cmd_byte_end = content length. A line
  fully matching '#<digits>' immediately followed by another line is a HISTTIMEFORMAT
  preamble: both lines form one record with epoch in meta, cmd_byte_start = preamble line
  length and cmd_byte_end = that plus the command line minus its trailing CR/LF. start_line
  and end_line are 1-based and count the pair as two lines.
- parse_zsh(data): scan bytes for EXTENDED_HISTORY headers (at data start or after a newline:
  ': <epoch>:<elapsed>;'). With no headers, delegate to parse_bash and rewrite each record's
  shell to 'zsh' via dataclasses.replace. With headers: each record spans its header to the
  next header or EOF (raw_span is that exact slice; multi-line commands stay one record);
  command bytes run from after the header to the span end, minus one trailing LF and then one
  trailing CR for command_text; meta carries epoch, elapsed, cmd_byte_start = header length
  within the span, cmd_byte_end = header length + command bytes length; start_line = 1 +
  newline count before the span; end_line = start_line + newlines inside the span, minus one
  when the span ends with a newline and covers more than one line.
- parse_history(path, data) dispatches on detect_shell.

REDACTION
- redact_record(record, findings: Sequence[Finding], only_high: bool = True) -> bytes: keep
  findings whose .record is this record (identity check), drop non-'high' when only_high;
  return raw_span unchanged when empty or when meta lacks cmd_byte_start/cmd_byte_end. Map
  each finding's character offsets to byte offsets inside the command region with
  _char_to_byte, offset by cmd_byte_start, build marker '[REDACTED:{label}]' encoded UTF-8,
  and splice into a bytearray from the highest offset down, skipping any replacement whose
  bounds (0 <= start <= end <= len(raw)) fail.
- redact_file(path, min_confidence: str = 'high', in_place: bool = False, do_backup: bool =
  True, force: bool = False) -> tuple[bytes, list[Finding], Optional[Path]]: detection always
  runs at 'medium'; to_redact is high-only when min_confidence is 'high' else high+medium;
  no matches -> (original bytes, [], None). Otherwise rebuild the file by concatenating each
  record's redacted span (or raw_span when untouched). In-place: raise SystemExit('refusing
  to write {path}: symlink into a git repo. Use --force.') when is_symlink_into_git and not
  force; make a backup when do_backup; atomic_write; re-scan at 'high' and print 'warning:
  {n} high-confidence finding(s) remain in {path}' to stderr when residue remains.

FILE DISCOVERY & I/O
- default_history_paths(): $HISTFILE (expanduser) first, then ~/.zsh_history,
  ~/.bash_history, ~/.history, ~/.sh_history, ~/.local/state/zsh/history,
  ~/.local/state/bash/history, then rotated siblings of ~/.zsh_history and ~/.bash_history
  with suffixes .1, .2, .old, .bak. Keep only existing regular files, dedup by resolved path.
- expand_history_paths(paths) -> list[Path]: files pass through; directories are walked with
  _scandir_glob(p, '*', recursive=True) keeping only files whose basename is in
  HISTORY_BASENAMES {'.bash_history', '.zsh_history', '.sh_history', '.ksh_history',
  '.history', 'bash_history', 'zsh_history', 'sh_history', 'ksh_history', '_history'};
  missing paths print 'warning: path not found: {p}' to stderr; dedup by resolved path.
- is_symlink_into_git(path): True when path is a symlink whose resolved target, or any parent
  of it, contains a .git entry; all errors swallowed as False.
- atomic_write(path, data, mode: Optional[int] = None): expanduser; mkdir parents; mkstemp
  with prefix '.histredact-' in the parent dir; write/flush/fsync; chmod to the existing
  file's stat.S_IMODE or 0o600 when absent; best-effort chown to the original uid/gid;
  os.replace onto path; unlink the temp file if it still exists.
- backup_file(path): shutil.copy2 to '{name}.bak-{ts}' with ts the UTC timestamp formatted
  '%Y%m%dT%H%M%SZ'.
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  drop-in for Path.glob/rglob backed by os.scandir: fnmatch.translate per '/'-separated
  component (dotfiles matched), '**' valid only as a whole component, does not descend into
  symlinked directories, rejects absolute patterns (NotImplementedError), empty non-recursive
  patterns (ValueError) and embedded '**'; recursive=True prepends '**' (rglob semantics).

SCAN SEMANTICS
- scan_file(path, min_confidence='medium', since: Optional[dt.datetime] = None): read errors
  print 'warning: unreadable (permission denied): {path}' or 'warning: cannot read {path}:
  {e}' to stderr and yield []. Per record: skip only when meta has an 'epoch' older than
  since.timestamp() (records without epoch are always scanned); detect secrets; build context
  as up to 20 characters on each side of the match with the matched region replaced by the
  single character chr(0x2026).
- parse_since(value): '<n><unit>' with unit d/h/w/m/y (case-insensitive; m = 30 days,
  y = 365 days) subtracted from datetime.now(timezone.utc); otherwise
  datetime.fromisoformat(value) with tzinfo forced to UTC; ValueError becomes
  argparse.ArgumentTypeError('invalid --since: {value}').

COMMAND BEHAVIOR
- scan (cmd_scan) -> int: expand paths or use defaults; empty set prints 'No history files
  found.' to stderr and returns 1. Per path print '# scanning {path}' to stderr, then prefix
  each finding's context with '{path}: ' via object.__setattr__ on the frozen dataclass.
  Report with print_findings: plain line '[{confidence:6}] {label:20}  lines {loc:8}
  {context}' where confidence/label/loc are left-justified in 6/20/8 columns and loc is 'N'
  or 'N-M'; 'No findings.' when empty; --json prints json.dumps(list of dicts with keys
  shell, lines ('N-M'), label, confidence, context, matched omitted), indent=2. Exit 0 with
  no findings, 2 with findings, 1 with no files.
- redact (cmd_redact) -> int: same discovery and 'No history files found.' path (return 1).
  In-place without --yes on non-TTY stdin: 'refusing in-place redact in non-TTY without
  --yes' to stderr, return 1. In-place on TTY without --yes: print 'About to redact
  in-place:' and each path, prompt input('Continue? [y/N] '); anything not y/yes
  (case-insensitive, stripped) prints 'Aborted.' and returns 1. Per file call redact_file;
  SystemExit and generic Exceptions are caught and printed to stderr ('error processing
  {path}: {e}' for the generic case), returning 1. In-place success prints 'redacted {n}
  finding(s) in {path}' to stderr plus ' (backup: {bak})' when a backup exists. Dry mode
  with exactly one path writes the new bytes to sys.stdout.buffer; with several paths prints
  'would redact {n} finding(s) in {path}' to stderr per file. Return 0 when all files done.
- install-hook (cmd_install_hook) -> 0: print, verbatim and in order:
  '# Prevent secrets from being written to history in the first place.',
  '# Bash (~/.bashrc):',
  'export HISTIGNORE="*AWS_SECRET_ACCESS_KEY=*:*SECRET=*:*TOKEN=*:*PASSWORD=*:*API_KEY=*"',
  '# Zsh (~/.zshrc):',
  'HISTORY_IGNORE="*AWS_SECRET_ACCESS_KEY=*|*SECRET=*|*TOKEN=*|*PASSWORD=*|*API_KEY=*"',
  '# pre-commit (dotfiles repo):',
  '#   shell-history-redactor scan --min-confidence high',
  '#   exit non-zero if findings present'.

EDGE CASES & ERROR HANDLING
- Byte-exactness: only matched secret bytes change; timestamps, zsh headers, newlines, CRLF
  and invalid UTF-8 (surrogateescape) are preserved through parse and redact.
- Unreadable or missing files never abort the run; they warn on stderr.
- Redact never writes without --in-place; it refuses git-repo symlinks without --force.
- An invalid --since raises argparse.ArgumentTypeError from parse_since (called directly in
  cmd_scan, so it surfaces as a traceback exit).

NON-FUNCTIONAL
- Safety-first defaults: scan is read-only; redact defaults to backups, prompts on TTY,
  requires --yes non-interactively; atomic writes with fsync plus mode and best-effort
  ownership preservation.
- Detection uses compiled regex tables, linear per record; whole file held in memory (fine
  for multi-MB histories)."""

from __future__ import annotations
import argparse
from collections import Counter
import contextlib
import dataclasses
import datetime as dt
from fnmatch import translate
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import sys
from typing import TYPE_CHECKING, Optional, Sequence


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


VERSION: str = "0.2.0"

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Record:
    start_line: int
    end_line: int
    command_text: str
    raw_span: bytes
    shell: str  # "bash" | "zsh"
    meta: dict  # epoch, elapsed, cmd_byte_start, cmd_byte_end, …


@dataclasses.dataclass(frozen=True)
class Finding:
    record: Record
    start: int
    end: int
    label: str
    confidence: str
    matched: str
    context: str


# ---------------------------------------------------------------------------
# Codec helpers (lossless round-trip)
# ---------------------------------------------------------------------------


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="surrogateescape")


def _encode(text: str) -> bytes:
    return text.encode("utf-8", errors="surrogateescape")


def _char_to_byte(data: bytes, char_offset: int) -> int:
    """Character offset → byte offset under surrogateescape."""
    if char_offset <= 0:
        return 0
    text = _decode(data)
    if char_offset >= len(text):
        return len(data)
    return len(_encode(text[:char_offset]))


def _entropy(s: str) -> float:
    if not s:
        return 0.0

    counts = Counter(s)
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def _is_probably_secret_token(s: str) -> bool:
    if len(s) < 32:
        return False
    if re.search(r"[<>{}]|YOUR_|PLACEHOLDER|EXAMPLE|xxxx|XXXX|\.\.\.", s, re.IGNORECASE):
        return False
    classes = sum([
        bool(re.search(r"[a-z]", s)),
        bool(re.search(r"[A-Z]", s)),
        bool(re.search(r"[0-9]", s)),
        bool(re.search(r"[^a-zA-Z0-9]", s)),
    ])
    return classes >= 3 and _entropy(s) > 4.2


# ---------------------------------------------------------------------------
# Secret detectors
# ---------------------------------------------------------------------------

KNOWN_PREFIX_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(AKIA[0-9A-Z]{16})\b"), "aws-access-key"),
    (re.compile(r"\b(ASIA[0-9A-Z]{16})\b"), "aws-temp-key"),
    (re.compile(r"\b(ghp_[A-Za-z0-9_]{36,})\b"), "github-pat"),
    (re.compile(r"\b(ghs_[A-Za-z0-9_]{36,})\b"), "github-secret"),
    (re.compile(r"\b(gho_[A-Za-z0-9_]{36,})\b"), "github-oauth"),
    (re.compile(r"\b(github_pat_[A-Za-z0-9_]{20,})\b"), "github-pat"),
    (re.compile(r"\b(sk_live_[A-Za-z0-9]{20,})\b"), "stripe-live"),
    (re.compile(r"\b(sk_test_[A-Za-z0-9]{20,})\b"), "stripe-test"),
    (re.compile(r"\b(xox[baprs]-[A-Za-z0-9-]{10,})\b"), "slack-token"),
    (re.compile(r"\b(glpat-[A-Za-z0-9\-_]{20,})\b"), "gitlab-pat"),
    (re.compile(r"\b(npm_[A-Za-z0-9]{36,})\b"), "npm-token"),
    (re.compile(r"\b(pypi-[A-Za-z0-9\-_]{20,})\b"), "pypi-token"),
    (re.compile(r"\b(AIza[0-9A-Za-z\-_]{35})\b"), "google-api-key"),
    (re.compile(r"\b(SG\.[A-Za-z0-9\-_]{20,}\.[A-Za-z0-9\-_]{20,})\b"), "sendgrid"),
    (re.compile(r"\b(xoxe\.[A-Za-z0-9\-.]{80,})\b"), "slack-enterprise"),
]

CLI_FLAG_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?:^|\s)(-p)([^\s\"']+)"), "mysql-password"),
    (
        re.compile(
            r"(?:^|\s)(--(?:password|passwd|token|api[_-]?key|secret|access[_-]?key|auth)(?:=|\s+))([^\s\"']+)",
            re.IGNORECASE,
        ),
        "cli-secret-flag",
    ),
    (
        re.compile(
            r"""(?:-H|--header)\s+(['"])((?:Authorization|X-Api-Key|X-Auth-Token)\s*:\s*(?:Bearer\s+)?[^\1]+)\1""",
            re.IGNORECASE,
        ),
        "auth-header",
    ),
]

ASSIGNMENT_PATTERNS: list[tuple[re.Pattern, str]] = [
    (
        re.compile(
            r"""(?:^|[\s;])((?:export\s+)?[A-Za-z_][A-Za-z0-9_]*(?:SECRET|TOKEN|PASSWORD|PASSWD|API[_-]?KEY|ACCESS[_-]?KEY|AUTH|CREDENTIALS?)[A-Za-z0-9_]*)=([^\s;\"']+)""",
            re.IGNORECASE,
        ),
        "env-secret",
    ),
    (
        re.compile(
            r"""(?:^|[\s;])((?:export\s+)?(?:DATABASE_URL|DB_URL|REDIS_URL|MONGO_URL|CONNECTION_STRING))=([^\s;]+)""",
            re.IGNORECASE,
        ),
        "connection-string",
    ),
]

URL_CRED_PATTERN = re.compile(r"""((?:[a-z][a-z0-9+.-]*)://)([^/\s:@]+):([^/\s@]+)@""", re.IGNORECASE)

PEM_PATTERN = re.compile(
    r"(-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----[\s\S]+?-----END (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----)",
    re.IGNORECASE,
)

BLOB_PATTERN = re.compile(r"\b([A-Za-z0-9+/]{40,}={0,2})\b|\b([0-9a-fA-F]{40,})\b")

PLACEHOLDER_RE = re.compile(r"[<>{}]|YOUR_|PLACEHOLDER|EXAMPLEKEY|EXAMPLE|xxxx|XXXX|\.\.\.|REDACTED", re.IGNORECASE)


def _is_placeholder(text: str) -> bool:
    return bool(PLACEHOLDER_RE.search(text))


def detect_secrets(command: str, min_confidence: str = "medium") -> list[tuple[int, int, str, str]]:
    findings: list[tuple[int, int, str, str, int]] = []

    def add(start: int, end: int, label: str, conf: str, prio: int = 0) -> None:
        matched = command[start:end]
        if _is_placeholder(matched):
            return
        if end - start < 6 and conf != "high":
            return
        findings.append((start, end, label, conf, prio))

    for pat, label in KNOWN_PREFIX_PATTERNS:
        for m in pat.finditer(command):
            add(m.start(1), m.end(1), label, "high", 100)

    for pat, label in CLI_FLAG_PATTERNS:
        for m in pat.finditer(command):
            g = m.lastindex or 1
            add(m.start(g), m.end(g), label, "high", 90)

    for pat, label in ASSIGNMENT_PATTERNS:
        for m in pat.finditer(command):
            add(m.start(2), m.end(2), label, "high", 85)

    for m in URL_CRED_PATTERN.finditer(command):
        add(m.start(2), m.end(3), "url-credentials", "high", 80)

    for m in PEM_PATTERN.finditer(command):
        add(m.start(1), m.end(1), "private-key-pem", "high", 95)

    if min_confidence in ("medium", "low"):
        for m in re.finditer(r"""(['"]?)([A-Za-z0-9_\-+/=.]{32,})\1""", command):
            token = m.group(2)
            if _is_probably_secret_token(token):
                add(m.start(2), m.end(2), "high-entropy", "medium", 40)

    if min_confidence == "low":
        for m in BLOB_PATTERN.finditer(command):
            g = 1 if m.group(1) else 2
            token = m.group(g)
            if not _is_placeholder(token) and len(token) >= 40:
                add(m.start(g), m.end(g), "long-blob", "low", 10)

    findings.sort(key=lambda x: (-x[4], -(x[1] - x[0]), x[0]))
    selected: list[tuple[int, int, str, str]] = []
    occupied = [False] * len(command)
    for start, end, label, conf, _ in findings:
        if any(occupied[start:end]):
            continue
        for i in range(start, end):
            occupied[i] = True
        selected.append((start, end, label, conf))
    selected.sort(key=lambda x: x[0])
    return selected


# ---------------------------------------------------------------------------
# Parsers — bash & zsh only, byte-exact
# ---------------------------------------------------------------------------


def parse_bash(data: bytes) -> list[Record]:
    """
    Bash history: plain lines.
    Optional HISTTIMEFORMAT → '#<epoch>' on its own line before the command.
    Multi-line commands are stored as separate lines — treated independently.
    """
    records: list[Record] = []
    lines = data.splitlines(keepends=True)
    i = 0
    line_no = 1
    while i < len(lines):
        raw = lines[i]
        text = _decode(raw).rstrip("\r\n")

        # Timestamp preamble: #<epoch>
        if text.startswith("#") and re.fullmatch(r"#\d+", text) and i + 1 < len(lines):
            cmd_raw = lines[i + 1]
            cmd_text = _decode(cmd_raw).rstrip("\r\n")
            span = raw + cmd_raw
            # Command region: after the preamble line, strip trailing linebreak
            # for detection, but cmd_byte_end excludes only the final linebreak
            # of cmd_raw for offset mapping of the command text itself.
            cmd_content = cmd_raw.rstrip(b"\r\n")
            records.append(
                Record(
                    start_line=line_no,
                    end_line=line_no + 1,
                    command_text=cmd_text,
                    raw_span=span,
                    shell="bash",
                    meta={
                        "epoch": int(text[1:]),
                        "cmd_byte_start": len(raw),
                        "cmd_byte_end": len(raw) + len(cmd_content),
                    },
                )
            )
            i += 2
            line_no += 2
            continue

        content = raw.rstrip(b"\r\n")
        records.append(
            Record(
                start_line=line_no,
                end_line=line_no,
                command_text=text,
                raw_span=raw,
                shell="bash",
                meta={"cmd_byte_start": 0, "cmd_byte_end": len(content)},
            )
        )
        i += 1
        line_no += 1
    return records


# zsh EXTENDED_HISTORY header: ": <epoch>:<elapsed>;"
_ZSH_HEADER = re.compile(rb"(?:^|(?<=\n))(: (\d+):(\d+);)")


def parse_zsh(data: bytes) -> list[Record]:
    """
    zsh EXTENDED_HISTORY (byte-exact):

        : <epoch>:<elapsed>;<command>

    Multi-line commands contain literal newlines until the next line-leading
    ': <digits>:<digits>;'.  raw_span is a pure slice of the input bytes.
    """
    records: list[Record] = []

    starts: list[tuple[int, int, int, int]] = []
    for m in _ZSH_HEADER.finditer(data):
        # m.start(1) points at the leading ':'
        starts.append((m.start(1), m.end(1), int(m.group(2)), int(m.group(3))))

    if not starts:
        # Non-extended zsh history — fall back to line-oriented (like bash)
        return [dataclasses.replace(r, shell="zsh") for r in parse_bash(data)]

    for i, (start, header_end, epoch, elapsed) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(data)
        raw_span = data[start:end]
        cmd_bytes = data[header_end:end]

        # Detection text: strip a single trailing newline (record separator)
        if cmd_bytes.endswith(b"\n"):
            cmd_content = cmd_bytes[:-1]
            if cmd_content.endswith(b"\r"):
                cmd_content = cmd_content[:-1]
        else:
            cmd_content = cmd_bytes

        cmd_text = _decode(cmd_content)

        start_line = data[:start].count(b"\n") + 1
        nl_count = raw_span.count(b"\n")
        end_line = start_line + nl_count
        if raw_span.endswith(b"\n") and end_line > start_line:
            end_line -= 1

        records.append(
            Record(
                start_line=start_line,
                end_line=end_line,
                command_text=cmd_text,
                raw_span=raw_span,
                shell="zsh",
                meta={
                    "epoch": epoch,
                    "elapsed": elapsed,
                    "cmd_byte_start": header_end - start,
                    "cmd_byte_end": (header_end - start) + len(cmd_content),
                },
            )
        )
    return records


def detect_shell(path: Path, data: bytes) -> str:
    name = path.name.lower()
    if "zsh" in name:
        return "zsh"
    if "bash" in name or name in (".sh_history", "sh_history", ".history"):
        return "bash"
    # Content heuristic
    if re.search(rb"(?:^|\n): \d+:\d+;", data[:8192]):
        return "zsh"
    return "bash"


def parse_history(path: Path, data: bytes) -> list[Record]:
    if detect_shell(path, data) == "zsh":
        return parse_zsh(data)
    return parse_bash(data)


# ---------------------------------------------------------------------------
# Redaction — in-place byte splice
# ---------------------------------------------------------------------------


def redact_record(record: Record, findings: Sequence[Finding], only_high: bool = True) -> bytes:
    """
    Replace secret substrings inside record.raw_span with [REDACTED:label].
    Only the matched secret bytes change; everything else is byte-identical.
    """
    relevant = [f for f in findings if f.record is record]
    if only_high:
        relevant = [f for f in relevant if f.confidence == "high"]
    if not relevant:
        return record.raw_span

    cmd_start = record.meta.get("cmd_byte_start")
    cmd_end = record.meta.get("cmd_byte_end")
    if cmd_start is None or cmd_end is None:
        return record.raw_span

    raw = bytearray(record.raw_span)
    cmd_bytes = bytes(raw[cmd_start:cmd_end])

    replacements: list[tuple[int, int, bytes]] = []
    for f in relevant:
        b0 = _char_to_byte(cmd_bytes, f.start)
        b1 = _char_to_byte(cmd_bytes, f.end)
        marker = f"[REDACTED:{f.label}]".encode("utf-8")
        replacements.append((cmd_start + b0, cmd_start + b1, marker))

    for start, end, new in sorted(replacements, key=lambda x: -x[0]):
        if 0 <= start <= end <= len(raw):
            raw[start:end] = new

    return bytes(raw)


# ---------------------------------------------------------------------------
# File discovery & safe I/O
# ---------------------------------------------------------------------------


def default_history_paths() -> list[Path]:
    home = Path.home()
    candidates: list[Path] = []

    histfile = os.environ.get("HISTFILE")
    if histfile:
        candidates.append(Path(histfile).expanduser())

    candidates += [
        home / ".zsh_history",
        home / ".bash_history",
        home / ".history",
        home / ".sh_history",
        home / ".local/state/zsh/history",
        home / ".local/state/bash/history",
    ]

    # Rotated common names
    for base in (home / ".zsh_history", home / ".bash_history"):
        for suffix in (".1", ".2", ".old", ".bak"):
            candidates.append(Path(str(base) + suffix))

    seen: set = set()
    result: list[Path] = []
    for p in candidates:
        try:
            rp = p.resolve()
        except Exception:
            rp = p
        if rp in seen or not p.exists() or not p.is_file():
            continue
        seen.add(rp)
        result.append(p)
    return result


HISTORY_BASENAMES = {
    ".bash_history",
    ".zsh_history",
    ".sh_history",
    ".ksh_history",
    ".history",
    "bash_history",
    "zsh_history",
    "sh_history",
    "ksh_history",
    "_history",
}


def expand_history_paths(paths) -> list[Path]:
    """Expand directories (recursively) into history files; files pass through."""
    out: list[Path] = []
    seen: set = set()
    for p in paths:
        if p.is_dir():
            candidates = (
                q for q in _scandir_glob(p, "*", recursive=True) if q.is_file() and q.name in HISTORY_BASENAMES
            )
        elif p.is_file():
            candidates = (p,)
        else:
            print(f"warning: path not found: {p}", file=sys.stderr)
            continue
        for f in candidates:
            try:
                rp = f.resolve()
            except OSError:
                rp = f
            if rp not in seen:
                seen.add(rp)
                out.append(f)
    return out


def is_symlink_into_git(path: Path) -> bool:
    try:
        if not path.is_symlink():
            return False
        target = path.resolve()
        for parent in [target, *target.parents]:
            if (parent / ".git").exists():
                return True
    except Exception:
        pass
    return False


def atomic_write(path: Path, data: bytes, mode: Optional[int] = None) -> None:
    import tempfile

    path = path.expanduser()
    dir_ = path.parent
    dir_.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".histredact-", dir=str(dir_))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is None:
            try:
                mode = stat.S_IMODE(path.stat().st_mode)
            except FileNotFoundError:
                mode = 0o600
        os.chmod(tmp_path, mode)
        try:
            st = path.stat()
            os.chown(tmp_path, st.st_uid, st.st_gid)
        except Exception:
            pass
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            with contextlib.suppress(Exception):
                tmp_path.unlink()


def backup_file(path: Path) -> Path:
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    bak = path.with_name(path.name + f".bak-{ts}")
    shutil.copy2(path, bak)
    return bak


# ---------------------------------------------------------------------------
# Scan / redact
# ---------------------------------------------------------------------------


def scan_file(path: Path, min_confidence: str = "medium", since: Optional[dt.datetime] = None) -> list[Finding]:
    try:
        data = path.read_bytes()
    except PermissionError:
        print(f"warning: unreadable (permission denied): {path}", file=sys.stderr)
        return []
    except OSError as e:
        print(f"warning: cannot read {path}: {e}", file=sys.stderr)
        return []

    records = parse_history(path, data)
    findings: list[Finding] = []
    for rec in records:
        if since is not None:
            epoch = rec.meta.get("epoch")
            if epoch is not None and epoch < since.timestamp():
                continue
        matches = detect_secrets(rec.command_text, min_confidence=min_confidence)
        for start, end, label, conf in matches:
            matched = rec.command_text[start:end]
            left = max(0, start - 20)
            right = min(len(rec.command_text), end + 20)
            ctx = rec.command_text[left:right]
            ctx = ctx[: start - left] + "…" + ctx[end - left :]
            findings.append(
                Finding(record=rec, start=start, end=end, label=label, confidence=conf, matched=matched, context=ctx)
            )
    return findings


def redact_file(
    path: Path, min_confidence: str = "high", in_place: bool = False, do_backup: bool = True, force: bool = False
) -> tuple[bytes, list[Finding], Optional[Path]]:
    data = path.read_bytes()
    records = parse_history(path, data)

    all_findings: list[Finding] = []
    for rec in records:
        matches = detect_secrets(rec.command_text, min_confidence="medium")
        for start, end, label, conf in matches:
            all_findings.append(
                Finding(
                    record=rec,
                    start=start,
                    end=end,
                    label=label,
                    confidence=conf,
                    matched=rec.command_text[start:end],
                    context="",
                )
            )

    if min_confidence == "high":
        to_redact = [f for f in all_findings if f.confidence == "high"]
    else:
        to_redact = [f for f in all_findings if f.confidence in ("high", "medium")]

    if not to_redact:
        return data, [], None

    by_id: dict = {}
    for f in to_redact:
        by_id.setdefault(id(f.record), []).append(f)

    new_parts: list[bytes] = []
    for rec in records:
        fs = by_id.get(id(rec), [])
        if fs:
            new_parts.append(redact_record(rec, fs, only_high=(min_confidence == "high")))
        else:
            new_parts.append(rec.raw_span)

    new_data = b"".join(new_parts)

    backup_path = None
    if in_place:
        if is_symlink_into_git(path) and not force:
            msg = f"refusing to write {path}: symlink into a git repo. Use --force."
            raise SystemExit(msg)
        if do_backup:
            backup_path = backup_file(path)
        atomic_write(path, new_data)

        remaining = scan_file(path, min_confidence="high")
        if remaining:
            print(f"warning: {len(remaining)} high-confidence finding(s) remain in {path}", file=sys.stderr)
    return new_data, to_redact, backup_path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_since(value: str) -> dt.datetime:
    value = value.strip()
    m = re.fullmatch(r"(\d+)([dhwmy])", value, re.IGNORECASE)
    now = dt.datetime.now(dt.timezone.utc)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        deltas = {
            "d": dt.timedelta(days=n),
            "h": dt.timedelta(hours=n),
            "w": dt.timedelta(weeks=n),
            "m": dt.timedelta(days=30 * n),
            "y": dt.timedelta(days=365 * n),
        }
        return now - deltas[unit]
    try:
        return dt.datetime.fromisoformat(value).replace(tzinfo=dt.timezone.utc)
    except ValueError as e:
        msg = f"invalid --since: {value}"
        raise argparse.ArgumentTypeError(msg) from e


def print_findings(findings: list[Finding], as_json: bool = False) -> None:
    if as_json:
        out = [
            {
                "shell": f.record.shell,
                "lines": f"{f.record.start_line}-{f.record.end_line}",
                "label": f.label,
                "confidence": f.confidence,
                "context": f.context,
            }
            for f in findings
        ]
        print(json.dumps(out, indent=2))
        return
    if not findings:
        print("No findings.")
        return
    for f in findings:
        loc = (
            str(f.record.start_line)
            if f.record.start_line == f.record.end_line
            else f"{f.record.start_line}-{f.record.end_line}"
        )
        print(f"[{f.confidence:6}] {f.label:20}  lines {loc:8}  {f.context}")


def cmd_scan(args: argparse.Namespace) -> int:
    paths = expand_history_paths([Path(p) for p in args.files]) if args.files else default_history_paths()
    if not paths:
        print("No history files found.", file=sys.stderr)
        return 1
    since = parse_since(args.since) if args.since else None
    all_findings: list[Finding] = []
    for p in paths:
        print(f"# scanning {p}", file=sys.stderr)
        findings = scan_file(p, min_confidence=args.min_confidence, since=since)
        for f in findings:
            object.__setattr__(f, "context", f"{p}: {f.context}")  # type: ignore
        all_findings.extend(findings)
    print_findings(all_findings, as_json=args.json)
    return 0 if not all_findings else 2


def cmd_redact(args: argparse.Namespace) -> int:
    paths = expand_history_paths([Path(p) for p in args.files]) if args.files else default_history_paths()
    if not paths:
        print("No history files found.", file=sys.stderr)
        return 1

    if args.in_place and not args.yes and not sys.stdin.isatty():
        print("refusing in-place redact in non-TTY without --yes", file=sys.stderr)
        return 1

    if args.in_place and sys.stdin.isatty() and not args.yes:
        print("About to redact in-place:")
        for p in paths:
            print(f"  {p}")
        if input("Continue? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Aborted.")
            return 1

    for p in paths:
        try:
            new_data, redacted, bak = redact_file(
                p, min_confidence=args.min_confidence, in_place=args.in_place, do_backup=args.backup, force=args.force
            )
        except SystemExit as e:
            print(e, file=sys.stderr)
            return 1
        except Exception as e:
            print(f"error processing {p}: {e}", file=sys.stderr)
            return 1

        if args.in_place:
            msg = f"redacted {len(redacted)} finding(s) in {p}"
            if bak:
                msg += f" (backup: {bak})"
            print(msg, file=sys.stderr)
        elif len(paths) == 1:
            sys.stdout.buffer.write(new_data)
        else:
            print(f"would redact {len(redacted)} finding(s) in {p}", file=sys.stderr)
    return 0


def cmd_install_hook(_: argparse.Namespace) -> int:
    print("""\
# Prevent secrets from being written to history in the first place.

# Bash (~/.bashrc):
export HISTIGNORE="*AWS_SECRET_ACCESS_KEY=*:*SECRET=*:*TOKEN=*:*PASSWORD=*:*API_KEY=*"

# Zsh (~/.zshrc):
HISTORY_IGNORE="*AWS_SECRET_ACCESS_KEY=*|*SECRET=*|*TOKEN=*|*PASSWORD=*|*API_KEY=*"

# pre-commit (dotfiles repo):
#   shell-history-redactor scan --min-confidence high
#   exit non-zero if findings present
""")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="shell-history-redactor", description="Scrub secrets out of bash/zsh history files."
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("scan", help="List findings (never writes)")
    sp.add_argument("files", nargs="*", help="History files (default: auto-discover)")
    sp.add_argument("--since", help="Only entries newer than e.g. 90d, 2w, 12h")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--min-confidence", choices=("high", "medium", "low"), default="medium")
    sp.set_defaults(func=cmd_scan)

    rp = sub.add_parser("redact", help="Rewrite history with secrets replaced")
    rp.add_argument("files", nargs="*", help="History files (default: auto-discover)")
    rp.add_argument("--in-place", action="store_true")
    rp.add_argument("--backup", action="store_true", default=True)
    rp.add_argument("--no-backup", action="store_false", dest="backup")
    rp.add_argument("--yes", action="store_true")
    rp.add_argument("--force", action="store_true")
    rp.add_argument("--min-confidence", choices=("high", "medium"), default="high")
    rp.set_defaults(func=cmd_redact)

    ip = sub.add_parser("install-hook", help="Print HISTIGNORE / HISTORY_IGNORE advice")
    ip.set_defaults(func=cmd_install_hook)

    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
