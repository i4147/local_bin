#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: todo-age.py, a git-powered CLI that finds TODO/FIXME-style
comment debt in a repository, attributes age and authorship via git blame, and enforces
per-path budgets and ticket allowances configured in TOML.

PURPOSE & SCOPE
- Implement "todo-age": scan tracked files for configurable debt tags inside comments, attach
  blame metadata (commit, author, email, date, age in days) with a content-hash cache, print
  summaries (totals, median/oldest age, directory hotspots, owner leaderboards, item lists),
  check path-glob budgets and ticket allowances, and produce PR-style reports of added/removed
  debt versus a base branch.
- Stdlib only (argparse, ast, collections.Counter/defaultdict, dataclasses, datetime, fnmatch,
  json, pathlib, re, subprocess, sys, tokenize, tomllib and statistics imported lazily).
  Python 3.11+. Requires git on PATH. Entry: main() -> int under a __main__ guard.

CONSTANTS AND DATA MODEL
- DEFAULT_TAGS: list[str] = ["TODO", "FIXME", "HACK", "XXX", "BUG"]; DEFAULT_EXCLUDES =
  ("*.min.js", "*_pb2.py", "migrations/*", "*/migrations/*"); REGEX_METHODS: set[str] =
  {"compile", "search", "match", "fullmatch", "findall", "finditer", "sub", "subn", "split"}.
- @dataclass Item: path: str; line: int; tag: str; text: str; author: str = "unknown";
  author_email: str = ""; date: str = ""; commit: str = ""; age_days: int | None = None;
  owner: str = "".

PUBLIC INTERFACE (exact signatures)
- run_git(root: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]
  (git with cwd=root, text, utf-8, errors="replace", piped stdout/stderr; check=True raises
  RuntimeError with stderr or "git {args} failed").
- git_root() -> Path (git rev-parse --show-toplevel; failure -> RuntimeError "Not inside a
  Git repository."; resolved).
- read_tags(raw: str | None) -> list[str] (comma-split, stripped, non-empty; default
  DEFAULT_TAGS; empty result -> ValueError "At least one tag is required."; order-preserving
  dedupe).
- tag_pattern(tags: list[str]) -> re.Pattern[str] - regex
  \b(?P<tag>ALT)(?P<owner>\([^)\r\n]*\)|\[[^\]\r\n]*\])? where ALT is the escaped tags
  sorted by length descending; the owner group captures TODO(name) / TODO[PROJ-1] suffixes.
- is_excluded(path: str) -> bool (fnmatchcase against DEFAULT_EXCLUDES on the backslash-
  normalized path or its basename); generated_header(path: Path) -> bool (first 3 lines,
  lowercased, contain "generated"; OSError -> False).
- python_regex_ranges(source: str) -> list[tuple[int, int, int, int]] - AST positions of
  string constants passed directly as arguments to re.<method>(...) calls for methods in
  REGEX_METHODS; unparseable source yields [].
- in_ranges(line, column, ranges) -> bool; python_comment_or_string(path, source,
  line_number, column, regex_ranges) -> bool (tokenize-based: a COMMENT or STRING token
  covering the position counts, except STRING tokens that are re-method pattern arguments
  which still count; tokenization failures -> False).
- heuristic_comment(line: str, column: int, suffixes: tuple[str, ...]) -> bool - lightweight
  scanner honoring ', ", and backtick quoting with backslash escapes before the column.
- comment_check(path: Path, source: str, line: str, line_number: int, column: int,
  regex_ranges: list[tuple[int, int, int, int]]) -> bool - .py uses the tokenize path; other
  suffixes use marker tuples: .js/.jsx/.ts/.tsx/.php -> ("//", "/*", "*", "#"); .go/.rs/
  .java/.kt/.c/.h/.cpp/.cc/.cs/.swift -> ("//", "/*", "*"); .sh/.bash/.yml/.yaml/.toml/.rb
  -> ("#",); .html -> ("<!--",); .css -> ("/*", "*"); .sql -> ("--", "/*", "*"); unknown
  suffix -> ("//", "#", "/*", "*").
- scan_matches(root: Path, tags: list[str]) -> list[Item]; load_cache(cache_path: Path)
  -> dict[str, Any]; blame_file(root: Path, relative_path: str, ignore_revs_file: str |
  None, cache: dict[str, Any]) -> dict[int, dict[str, str]]; attach_blame(root: Path,
  items: list[Item], ignore_revs_file: str | None, cache: dict[str, Any]) -> None;
  save_cache(root: Path, cache: dict[str, Any]) -> None.
- parse_duration(value: str) -> int (regex \s*(\d+(?:\.\d+)?)\s*(d|w|mo|y)\s*; scales d=1,
  w=7, mo=30.4375, y=365.25; invalid -> ValueError "Invalid duration {value!r}; use values
  like 14d, 6mo, or 2y.").
- load_config(path: Path) -> dict[str, Any]; allowance_map(config) -> dict[str,
  dict[str, str]]; item_key(item: Item) -> str; allowance_status(item: Item, allowances,
  today: dt.date) -> tuple[bool, bool, str]; budget_results(items, config) ->
  tuple[list[tuple[str, int, int, Item]], list[tuple[Item, str]]]; age_string(days: int |
  None) -> str; print_budget_failures(failures, expired) -> None; apply_config_tags(args:
  argparse.Namespace, config: dict[str, Any]) -> list[str].
- command_scan(args: argparse.Namespace, root: Path) -> int; parse_diff(root: Path, base:
  str, tags: list[str]) -> dict[str, dict[str, Any]]; print_pr_report(args, root, items,
  config, tags) -> int; command_budget / command_owners / command_list (each
  (args, root) -> int); make_parser() -> argparse.ArgumentParser; main() -> int.

SCANNING AND BLAME SEMANTICS
- scan_matches: run "git grep -n -I -E <pattern> --" from the root (returncodes 0 and 1 are
  both fine; anything else raises). Each stdout line is split on the first two colons into
  path, line number, text (colons inside matched text stay intact); excluded paths and files
  whose 3-line header contains "generated" are dropped; the file is read as utf-8 with
  errors="replace" (unreadable -> skipped) and the actual source line replaces the grep text
  when the line number is in range. Every pattern match that passes comment_check at the
  match column becomes an Item with the full stripped line as text and the owner suffix
  (parens/brackets stripped) as owner.
- blame_file: cache key "{relative_path}:{blob-sha}" using git hash-object of the file; hit
  returns the cached line map. Otherwise run git blame --line-porcelain (plus
  --ignore-revs-file when given); any failure returns {} (shallow clones, untracked files,
  submodules simply have unknown age/author). Parse porcelain records: header
  ^([0-9a-f]{7,40}) \d+ (\d+)(?: \d+)?$ starts a record (commit hash and final line number),
  "author ", "author-mail " (angle brackets stripped), "author-time " (UTC date ISO string),
  and a tab-prefixed content line commits the record at the final line number. Results are
  cached back.
- attach_blame: for each unique item path, apply the blame map to every item; age_days =
  max(0, (today UTC - blame date).days). save_cache writes root/.todo-age-cache.json through
  a sibling temp file (suffix .tmp) then replace; OSError ignored.
- Cache files load as JSON with errors mapping to {}.

CONFIGURATION (TOML, default .todo-age.toml in the repo root)
- Missing file -> {}. Decode/OS errors -> RuntimeError "Could not read config {path}: {exc}".
  The config table is [tool.todo-age], falling back to a top-level [todo-age] table (must be
  a dict, else RuntimeError "Expected [tool.todo-age] to be a TOML table."); a top-level
  [allow] table is merged in when the tool table lacks one.
- [allow] maps "path:line" keys to tables with both "ticket" and "until" (else RuntimeError
  "Allowance {key!r} must include both ticket and until."). Status: no entry -> not allowed,
  not expired; invalid ISO date -> expired with "invalid expiry date {until!r}"; date before
  today -> expired with "allowance expired {until} (ticket {ticket})"; otherwise allowed
  with note "{ticket} until {until}".
- [budget] maps path globs to integer limits (non-integer -> RuntimeError "Budget for
  {pattern!r} must be an integer."). Eligible items are those without an active allowance;
  a glob (fnmatchcase on the item path) whose eligible count exceeds its limit fails with
  the first matching item attached.
- "tags" may be a list of tag strings overriding the defaults.

CLI (make_parser, prog "todo-age", description "Measure TODO-style debt, attribute it with
git blame, and enforce budgets."; subparsers dest "command", required)
- Common options on every subcommand: roots (nargs="*", metavar "ROOT", "repository root(s)
  (default: the enclosing git repository)"); --tags ("Comma-separated tag override (for
  example TODO,FIXME)."); --ignore-revs-file ("Pass this file to git blame's ignore-revs
  option.").
- scan: --pr (flag, "Report changes against a base branch."); --base (default "origin/main",
  "PR diff base (default: origin/main)."); --config ("TOML config path (default:
  .todo-age.toml).").
- budget: --config. owners: --top (int, default 10, "Number of authors to show.") (note:
  owners always reads root/.todo-age.toml, no --config). list: --older-than ("Minimum age,
  such as 2y or 18mo."); --tag ("Show only this tag."); --format (choices text|json, default
  text).
- main: roots default to [git_root()]; run args.func per root, OR-ing the return codes;
  RuntimeError/ValueError print "todo-age: error: {exc}" to stderr and return 2.

COMMAND OUTPUTS
- scan (no --pr): header "TODO DEBT  {n} items ({TAG count, ...} or 'no tagged items')";
  when ages exist: "  median age {age} {mid} oldest {age}  {path}:{line}  (author: {author},
  {date[:7] or 'date unknown'})" where {mid} is a middle dot character chr(0xB7); otherwise
  "  age unknown (blame unavailable)". Then "  hotspots: " plus up to 5 directory counts
  (sorted by count desc, path asc) as "{path} ({count} items)". Then budget failures
  ("BUDGET FAILED  {pattern}: {count} > {limit} allowed ({path}:{line}, author: {author})"
  and expired allowances ("ALLOWANCE FAILED  {path}:{line} ({author}): {message}"); when a
  budget is configured and everything passed, "  budgets passed". Exit 1 on any failure or
  expired allowance, else 0.
- scan --pr: parse "git diff --unified=0 {base}...HEAD --" (failure -> RuntimeError);
  header "TODO DEBT PR  base {base}"; per changed path (sorted): "  {path}: +{added}
  -{removed} (author: {author})" with the author from "git log -1 --format=%an -- path"
  (fallback "unknown"); only budget failures whose glob matches a path with additions block.
  Exit 1 on blocking failures or expired allowances, else 0.
- budget: "No budgets configured." when no budget table; otherwise failures/expired lines
  and "Budgets passed." when clean. Exit 1 on failures or expired, else 0.
- owners: "No TODO debt found." (exit 0) when empty; else up to --top authors as
  f"{count:>5}  {author}" in most_common order. Exit 0.
- list: filter by --older-than (age >= minimum; unknown ages excluded) and --tag; sort by
  (age unknown last, age desc, path, line). JSON format prints json.dumps of dataclass dicts
  (indent=2); text format prints "{path}:{line}  {tag}  age {age_string}  author: {author}
  {text}". Exit 0.
- age_string: None -> "unknown"; >= 1 year -> "{y}y {m}m"; >= 1 month -> "{m} months"; 1 ->
  "1 day"; else "{n} days".

EDGE CASES & ERROR HANDLING
- git grep returncode 1 (no matches) is not an error; blame failures degrade to unknown
  ages/authors, never crash.
- Unparseable Python files lose the regex-argument exemption and tokenize fallbacks rather
  than failing.
- Tags inside code (non-comment) positions are filtered by the comment check per language;
  TODO inside a regex pattern string in Python still counts.
- Multiple repository roots run sequentially; the worst exit code wins; usage/config errors
  exit 2.

NON-FUNCTIONAL
- Blame results cached per file content hash (git hash-object), persisted atomically in
  .todo-age-cache.json at the repo root; cache writes never fail the run.
- Read-only besides the cache file; deterministic ordering (items sorted by age desc then
  path/line in list; hotspots sorted; PR paths sorted).
- Works on Linux and Termux/Android."""

from __future__ import annotations
import argparse
import ast
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
import datetime as dt
import fnmatch
import json
from pathlib import Path
import re
import subprocess
import sys
import tokenize
from typing import Any


DEFAULT_TAGS: list[str] = ["TODO", "FIXME", "HACK", "XXX", "BUG"]
DEFAULT_EXCLUDES: tuple[str, str, str, str] = ("*.min.js", "*_pb2.py", "migrations/*", "*/migrations/*")
REGEX_METHODS: set[str] = {"compile", "search", "match", "fullmatch", "findall", "finditer", "sub", "subn", "split"}


@dataclass
class Item:
    path: str
    line: int
    tag: str
    text: str
    author: str = "unknown"
    author_email: str = ""
    date: str = ""
    commit: str = ""
    age_days: int | None = None
    owner: str = ""


def run_git(root: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result


def git_root() -> Path:
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    if result.returncode:
        msg = "Not inside a Git repository."
        raise RuntimeError(msg)
    return Path(result.stdout.strip()).resolve()


def read_tags(raw: str | None) -> list[str]:
    tags = [part.strip() for part in raw.split(",") if part.strip()] if raw else DEFAULT_TAGS
    if not tags:
        msg = "At least one tag is required."
        raise ValueError(msg)
    return list(dict.fromkeys(tags))


def tag_pattern(tags: list[str]) -> re.Pattern[str]:
    alternatives = "|".join(sorted((re.escape(tag) for tag in tags), key=len, reverse=True))
    # Also match TODO(name), TODO[PROJ-1], etc., without counting the suffix as a tag.
    return re.compile(rf"\b(?P<tag>{alternatives})(?P<owner>\([^)\r\n]*\)|\[[^\]\r\n]*\])?")


def is_excluded(path: str) -> bool:
    normalized = path.replace("\\", "/")
    return any(
        fnmatch.fnmatchcase(normalized, pattern) or fnmatch.fnmatchcase(normalized.rsplit("/", 1)[-1], pattern)
        for pattern in DEFAULT_EXCLUDES
    )


def generated_header(path: Path) -> bool:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            header = "".join(stream.readline() for _ in range(3)).lower()
        return "generated" in header
    except OSError:
        return False


def python_regex_ranges(source: str) -> list[tuple[int, int, int, int]]:
    """Find string literals used directly as arguments to common `re` methods."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []

    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent

    ranges: list[tuple[int, int, int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        parent = parents.get(node)
        if not isinstance(parent, ast.Call) or node not in parent.args:
            continue
        func = parent.func
        if (
            (
                isinstance(func, ast.Attribute)
                and func.attr in REGEX_METHODS
                and isinstance(func.value, ast.Name)
                and func.value.id == "re"
            )
            and node.end_lineno is not None
            and node.end_col_offset is not None
        ):
            ranges.append((node.lineno, node.col_offset, node.end_lineno, node.end_col_offset))
    return ranges


def in_ranges(line: int, column: int, ranges: list[tuple[int, int, int, int]]) -> bool:
    for start_line, start_col, end_line, end_col in ranges:
        if start_line < line < end_line:
            return True
        if line == start_line == end_line and start_col <= column < end_col:
            return True
        if line == start_line and column >= start_col:
            return True
        if line == end_line and column < end_col:
            return True
    return False


def python_comment_or_string(
    path: Path, source: str, line_number: int, column: int, regex_ranges: list[tuple[int, int, int, int]]
) -> bool:
    try:
        tokens = tokenize.generate_tokens(iter(source.splitlines(keepends=True)).__next__)
        for token in tokens:
            (start_line, start_col), (end_line, end_col) = token.start, token.end
            if token.type not in (tokenize.COMMENT, tokenize.STRING):
                continue
            if not (start_line <= line_number <= end_line):
                continue
            if line_number == start_line and column < start_col:
                continue
            if line_number == end_line and column >= end_col:
                continue
            return not (token.type == tokenize.STRING and in_ranges(line_number, column, regex_ranges))
    except (tokenize.TokenError, IndentationError, OSError):
        return False
    return False


def heuristic_comment(line: str, column: int, suffixes: tuple[str, ...]) -> bool:
    """Recognize comment markers outside quoted strings; intentionally lightweight."""
    prefix = line[:column]
    if line.lstrip().startswith(suffixes):
        return True

    quote: str | None = None
    escaped = False
    i = 0
    while i < len(prefix):
        char = prefix[i]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            i += 1
            continue

        if char in ("'", '"', "`"):
            quote = char
            i += 1
            continue

        marker = next((marker for marker in suffixes if prefix.startswith(marker, i)), None)
        if marker:
            return True
        i += 1
    return False


def comment_check(
    path: Path, source: str, line: str, line_number: int, column: int, regex_ranges: list[tuple[int, int, int, int]]
) -> bool:
    suffix = path.suffix.lower()
    if suffix == ".py":
        return python_comment_or_string(path, source, line_number, column, regex_ranges)

    # A small heuristic for the other common languages. This does not attempt
    # to parse nested block comments or language-specific interpolation.
    markers = {
        ".js": ("//", "/*", "*", "#"),
        ".jsx": ("//", "/*", "*", "#"),
        ".ts": ("//", "/*", "*", "#"),
        ".tsx": ("//", "/*", "*", "#"),
        ".go": ("//", "/*", "*"),
        ".rs": ("//", "/*", "*"),
        ".java": ("//", "/*", "*"),
        ".kt": ("//", "/*", "*"),
        ".c": ("//", "/*", "*"),
        ".h": ("//", "/*", "*"),
        ".cpp": ("//", "/*", "*"),
        ".cc": ("//", "/*", "*"),
        ".cs": ("//", "/*", "*"),
        ".swift": ("//", "/*", "*"),
        ".sh": ("#",),
        ".bash": ("#",),
        ".yml": ("#",),
        ".yaml": ("#",),
        ".toml": ("#",),
        ".rb": ("#",),
        ".php": ("//", "/*", "*", "#"),
        ".html": ("<!--",),
        ".css": ("/*", "*"),
        ".sql": ("--", "/*", "*"),
    }.get(suffix, ("//", "#", "/*", "*"))
    return heuristic_comment(line, column, markers)


def scan_matches(root: Path, tags: list[str]) -> list[Item]:
    pattern = tag_pattern(tags)
    grep = run_git(root, "grep", "-n", "-I", "-E", pattern.pattern, "--")
    if grep.returncode not in (0, 1):
        raise RuntimeError(grep.stderr.strip() or "git grep failed")

    by_file: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for record in grep.stdout.splitlines():
        # Split from the left so colons in the matched source remain intact.
        first = record.find(":")
        second = record.find(":", first + 1)
        if first < 0 or second < 0:
            continue
        path, line_raw, text = record[:first], record[first + 1 : second], record[second + 1 :]
        try:
            line_number = int(line_raw)
        except ValueError:
            continue
        if is_excluded(path):
            continue
        by_file[path].append((line_number, text))

    items: list[Item] = []
    for relative_path, rows in by_file.items():
        absolute_path = root / relative_path
        if generated_header(absolute_path):
            continue
        try:
            source = absolute_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        source_lines = source.splitlines()
        regex_ranges = python_regex_ranges(source) if absolute_path.suffix.lower() == ".py" else []

        for line_number, grep_text in rows:
            text = source_lines[line_number - 1] if 0 < line_number <= len(source_lines) else grep_text
            for match in pattern.finditer(text):
                if not comment_check(absolute_path, source, text, line_number, match.start(), regex_ranges):
                    continue
                owner_suffix = (match.group("owner") or "").strip("()[]")
                items.append(
                    Item(
                        path=relative_path,
                        line=line_number,
                        tag=match.group("tag"),
                        text=text.strip(),
                        owner=owner_suffix,
                    )
                )
    return items


def load_cache(cache_path: Path) -> dict[str, Any]:
    try:
        return json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def blame_file(
    root: Path, relative_path: str, ignore_revs_file: str | None, cache: dict[str, Any]
) -> dict[int, dict[str, str]]:
    file_path = root / relative_path
    blob = run_git(root, "hash-object", "--", relative_path)
    if blob.returncode:
        return {}
    blob_sha = blob.stdout.strip()
    cache_key = f"{relative_path}:{blob_sha}"
    cached = cache.get(cache_key)
    if isinstance(cached, dict):
        try:
            return {int(line): value for line, value in cached.items()}
        except (TypeError, ValueError):
            pass

    args = ["blame", "--line-porcelain"]
    if ignore_revs_file:
        args.extend(["--ignore-revs-file", ignore_revs_file])
    args.extend(["--", relative_path])
    result = run_git(root, *args)
    if result.returncode:
        # Shallow clones, untracked files, submodules, and unsupported blame
        # operations simply have unknown ages/authors.
        return {}

    mapping: dict[int, dict[str, str]] = {}
    current: dict[str, str] = {}
    final_line = 0
    for line in result.stdout.splitlines():
        header = re.match(r"^([0-9a-f]{7,40}) \d+ (\d+)(?: \d+)?$", line)
        if header:
            current = {"commit": header.group(1)}
            final_line = int(header.group(2))
        elif line.startswith("author "):
            current["author"] = line[7:]
        elif line.startswith("author-mail "):
            current["author_email"] = line[12:].strip("<>")
        elif line.startswith("author-time "):
            try:
                instant = dt.datetime.fromtimestamp(int(line[12:]), tz=dt.timezone.utc)
                current["date"] = instant.date().isoformat()
            except (ValueError, OverflowError):
                pass
        elif line.startswith("\t") and final_line:
            mapping[final_line] = dict(current)
            final_line = 0

    cache[cache_key] = {str(line): value for line, value in mapping.items()}
    return mapping


def attach_blame(root: Path, items: list[Item], ignore_revs_file: str | None, cache: dict[str, Any]) -> None:
    for path in dict.fromkeys(item.path for item in items):
        mapping = blame_file(root, path, ignore_revs_file, cache)
        for item in items:
            if item.path != path:
                continue
            entry = mapping.get(item.line, {})
            item.commit = entry.get("commit", "")
            item.author = entry.get("author", "unknown")
            item.author_email = entry.get("author_email", "")
            item.date = entry.get("date", "")
            if item.date:
                try:
                    written = dt.date.fromisoformat(item.date)
                    item.age_days = max(0, (dt.datetime.now(dt.timezone.utc).date() - written).days)
                except ValueError:
                    pass


def save_cache(root: Path, cache: dict[str, Any]) -> None:
    cache_path = root / ".todo-age-cache.json"
    try:
        temp = cache_path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(cache, separators=(",", ":")), encoding="utf-8")
        temp.replace(cache_path)
    except OSError:
        pass


def parse_duration(value: str) -> int:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(d|w|mo|y)\s*", value, re.IGNORECASE)
    if not match:
        msg = f"Invalid duration {value!r}; use values like 14d, 6mo, or 2y."
        raise ValueError(msg)
    amount = float(match.group(1))
    unit = match.group(2).lower()
    scale = {"d": 1, "w": 7, "mo": 30.4375, "y": 365.25}[unit]
    return int(amount * scale)


def load_config(path: Path) -> dict[str, Any]:
    import tomllib

    try:
        config = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (tomllib.TOMLDecodeError, OSError) as exc:
        msg = f"Could not read config {path}: {exc}"
        raise RuntimeError(msg) from exc
    tool_config = config.get("tool", {}).get("todo-age", {})
    # Also accept a top-level table for simple/legacy configs.
    if not tool_config:
        tool_config = config.get("todo-age", {})
    if not isinstance(tool_config, dict):
        msg = "Expected [tool.todo-age] to be a TOML table."
        raise RuntimeError(msg)
    merged = dict(tool_config)
    if "allow" not in merged and "allow" in config:
        merged["allow"] = config["allow"]
    return merged


def allowance_map(config: dict[str, Any]) -> dict[str, dict[str, str]]:
    raw = config.get("allow", {})
    if not isinstance(raw, dict):
        msg = "The [allow] section must be a TOML table."
        raise RuntimeError(msg)
    result: dict[str, dict[str, str]] = {}
    for key, value in raw.items():
        if not isinstance(value, dict) or not value.get("ticket") or not value.get("until"):
            msg = f"Allowance {key!r} must include both ticket and until."
            raise RuntimeError(msg)
        result[str(key)] = {"ticket": str(value["ticket"]), "until": str(value["until"])}
    return result


def item_key(item: Item) -> str:
    return f"{item.path}:{item.line}"


def allowance_status(item: Item, allowances: dict[str, dict[str, str]], today: dt.date) -> tuple[bool, bool, str]:
    entry = allowances.get(item_key(item))
    if not entry:
        return False, False, ""
    try:
        expiry = dt.date.fromisoformat(entry["until"])
    except ValueError:
        return False, True, f"invalid expiry date {entry['until']!r}"
    if expiry < today:
        return False, True, f"allowance expired {entry['until']} (ticket {entry['ticket']})"
    return True, False, f"{entry['ticket']} until {entry['until']}"


def budget_results(
    items: list[Item], config: dict[str, Any]
) -> tuple[list[tuple[str, int, int, Item]], list[tuple[Item, str]]]:
    budgets = config.get("budget", {})
    if not isinstance(budgets, dict):
        msg = "The [tool.todo-age.budget] section must be a TOML table."
        raise RuntimeError(msg)
    allowances = allowance_map(config)
    today = dt.datetime.now(dt.timezone.utc).date()

    eligible: list[Item] = []
    expired: list[tuple[Item, str]] = []
    for item in items:
        allowed, is_expired, message = allowance_status(item, allowances, today)
        if is_expired:
            expired.append((item, message))
        elif not allowed:
            eligible.append(item)

    failures: list[tuple[str, int, int, Item]] = []
    for pattern, maximum in budgets.items():
        try:
            limit = int(maximum)
        except (TypeError, ValueError) as exc:
            msg = f"Budget for {pattern!r} must be an integer."
            raise RuntimeError(msg) from exc
        matching = [item for item in eligible if fnmatch.fnmatchcase(item.path, str(pattern))]
        if len(matching) > limit:
            failures.append((str(pattern), len(matching), limit, matching[0]))
    return failures, expired


def age_string(days: int | None) -> str:
    if days is None:
        return "unknown"
    years, remainder = divmod(days, 365)
    months = remainder // 30
    if years:
        return f"{years}y {months}m"
    if months:
        return f"{months} months"
    if days == 1:
        return "1 day"
    return f"{days} days"


def print_budget_failures(failures: list[tuple[str, int, int, Item]], expired: list[tuple[Item, str]]) -> None:
    for pattern, count, limit, item in failures:
        print(f"BUDGET FAILED  {pattern}: {count} > {limit} allowed ({item.path}:{item.line}, author: {item.author})")
    for item, message in expired:
        print(f"ALLOWANCE FAILED  {item.path}:{item.line} ({item.author}): {message}")


def apply_config_tags(args: argparse.Namespace, config: dict[str, Any]) -> list[str]:
    if args.tags:
        return read_tags(args.tags)
    configured = config.get("tags")
    if isinstance(configured, list) and configured:
        return read_tags(",".join(str(tag) for tag in configured))
    return read_tags(None)


def command_scan(args: argparse.Namespace, root: Path) -> int:
    import statistics

    config = load_config(Path(args.config)) if args.config else load_config(root / ".todo-age.toml")
    tags = apply_config_tags(args, config)
    cache = load_cache(root / ".todo-age-cache.json")
    items = scan_matches(root, tags)
    attach_blame(root, items, args.ignore_revs_file, cache)
    save_cache(root, cache)

    if args.pr:
        return print_pr_report(args, root, items, config, tags)

    counts = Counter(item.tag for item in items)
    print(
        f"TODO DEBT  {len(items)} items ({', '.join(f'{tag} {counts[tag]}' for tag in tags if counts[tag]) or 'no tagged items'})"
    )
    aged = [item.age_days for item in items if item.age_days is not None]
    if aged:
        median = int(statistics.median(aged))
        oldest = max((item for item in items if item.age_days is not None), key=lambda x: x.age_days or 0)
        print(
            f"  median age {age_string(median)} · oldest {age_string(oldest.age_days)}  "
            f"{oldest.path}:{oldest.line}  (author: {oldest.author}, {oldest.date[:7] or 'date unknown'})"
        )
    else:
        print("  age unknown (blame unavailable)")

    directory_counts: Counter[str] = Counter()
    for item in items:
        parent = str(Path(item.path).parent)
        directory_counts[parent if parent != "." else "."] += 1
    if directory_counts:
        hotspots = sorted(directory_counts.items(), key=lambda row: (-row[1], row[0]))[:5]
        print("  hotspots: " + "  ".join(f"{path} ({count} items)" for path, count in hotspots))

    failures, expired = budget_results(items, config)
    print_budget_failures(failures, expired)
    if not failures and not expired and config.get("budget"):
        print("  budgets passed")
    return 1 if failures or expired else 0


def parse_diff(root: Path, base: str, tags: list[str]) -> dict[str, dict[str, Any]]:
    result = run_git(root, "diff", "--unified=0", f"{base}...HEAD", "--")
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"Could not diff against {base!r}")
    pattern = tag_pattern(tags)
    changes: dict[str, dict[str, Any]] = defaultdict(lambda: {"added": [], "removed": []})
    current_path: str | None = None
    new_line = 0

    for line in result.stdout.splitlines():
        if line.startswith("+++ "):
            current_path = line[6:] if line.startswith("+++ b/") else line[4:]
            if current_path == "/dev/null":
                current_path = None
            continue
        if line.startswith("--- "):
            continue
        if line.startswith("@@"):
            hunk = re.search(r"\+(\d+)(?:,(\d+))?", line)
            if hunk:
                new_line = int(hunk.group(1))
            continue
        if current_path is None:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            text = line[1:]
            for match in pattern.finditer(text):
                changes[current_path]["added"].append((new_line, match.group("tag"), text.strip()))
            new_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            text = line[1:]
            for match in pattern.finditer(text):
                changes[current_path]["removed"].append((match.group("tag"), text.strip()))
        elif line.startswith(" "):
            new_line += 1
    return changes


def print_pr_report(
    args: argparse.Namespace, root: Path, items: list[Item], config: dict[str, Any], tags: list[str]
) -> int:
    changes = parse_diff(root, args.base, tags)
    print(f"TODO DEBT PR  base {args.base}")
    for path in sorted(changes):
        added = changes[path]["added"]
        removed = changes[path]["removed"]
        if not added and not removed:
            continue
        last_commit = run_git(root, "log", "-1", "--format=%an", "--", path)
        author = last_commit.stdout.strip() or "unknown"
        print(f"  {path}: +{len(added)} -{len(removed)} (author: {author})")

    failures, expired = budget_results(items, config)
    added_paths = {path for path, data in changes.items() if data["added"]}
    blocking = [failure for failure in failures if any(fnmatch.fnmatchcase(path, failure[0]) for path in added_paths)]
    print_budget_failures(blocking, expired)
    return 1 if blocking or expired else 0


def command_budget(args: argparse.Namespace, root: Path) -> int:
    config = load_config(Path(args.config) if args.config else root / ".todo-age.toml")
    tags = apply_config_tags(args, config)
    cache = load_cache(root / ".todo-age-cache.json")
    items = scan_matches(root, tags)
    attach_blame(root, items, args.ignore_revs_file, cache)
    save_cache(root, cache)
    failures, expired = budget_results(items, config)
    if not config.get("budget"):
        print("No budgets configured.")
    else:
        print_budget_failures(failures, expired)
        if not failures and not expired:
            print("Budgets passed.")
    return 1 if failures or expired else 0


def command_owners(args: argparse.Namespace, root: Path) -> int:
    config = load_config(root / ".todo-age.toml")
    tags = apply_config_tags(args, config)
    cache = load_cache(root / ".todo-age-cache.json")
    items = scan_matches(root, tags)
    attach_blame(root, items, args.ignore_revs_file, cache)
    save_cache(root, cache)
    owners = Counter(item.author for item in items)
    if not owners:
        print("No TODO debt found.")
        return 0
    for author, count in owners.most_common(args.top):
        print(f"{count:>5}  {author}")
    return 0


def command_list(args: argparse.Namespace, root: Path) -> int:
    config = load_config(root / ".todo-age.toml")
    tags = read_tags(args.tags) if args.tags else apply_config_tags(args, config)
    minimum_age = parse_duration(args.older_than) if args.older_than else None
    cache = load_cache(root / ".todo-age-cache.json")
    items = scan_matches(root, tags)
    attach_blame(root, items, args.ignore_revs_file, cache)
    save_cache(root, cache)

    selected = [
        item
        for item in items
        if (minimum_age is None or (item.age_days is not None and item.age_days >= minimum_age))
        and (not args.tag or item.tag == args.tag)
    ]
    selected.sort(key=lambda item: (item.age_days is None, -(item.age_days or 0), item.path, item.line))

    if args.format == "json":
        print(json.dumps([asdict(item) for item in selected], indent=2))
    else:
        for item in selected:
            print(
                f"{item.path}:{item.line}  {item.tag}  age {age_string(item.age_days)}  "
                f"author: {item.author}  {item.text}"
            )
    return 0


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="todo-age", description="Measure TODO-style debt, attribute it with git blame, and enforce budgets."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    def common(command: argparse.ArgumentParser) -> None:
        command.add_argument(
            "roots", nargs="*", metavar="ROOT", help="repository root(s) (default: the enclosing git repository)"
        )
        command.add_argument("--tags", help="Comma-separated tag override (for example TODO,FIXME).")
        command.add_argument("--ignore-revs-file", help="Pass this file to git blame's ignore-revs option.")

    scan = subparsers.add_parser("scan", help="Scan the repository and summarize its debt.")
    common(scan)
    scan.add_argument("--pr", action="store_true", help="Report changes against a base branch.")
    scan.add_argument("--base", default="origin/main", help="PR diff base (default: origin/main).")
    scan.add_argument("--config", help="TOML config path (default: .todo-age.toml).")
    scan.set_defaults(func=command_scan)

    budget = subparsers.add_parser("budget", help="Check configured path budgets.")
    common(budget)
    budget.add_argument("--config", help="TOML config path (default: .todo-age.toml).")
    budget.set_defaults(func=command_budget)

    owners = subparsers.add_parser("owners", help="Show debt by blame author.")
    common(owners)
    owners.add_argument("--top", type=int, default=10, help="Number of authors to show.")
    owners.set_defaults(func=command_owners)

    listing = subparsers.add_parser("list", help="List individual debt items.")
    common(listing)
    listing.add_argument("--older-than", help="Minimum age, such as 2y or 18mo.")
    listing.add_argument("--tag", help="Show only this tag.")
    listing.add_argument("--format", choices=("text", "json"), default="text")
    listing.set_defaults(func=command_list)
    return parser


def main() -> int:
    parser = make_parser()
    args = parser.parse_args()
    try:
        roots = [Path(r) for r in args.roots] or [git_root()]
        rc = 0
        for root in roots:
            rc = args.func(args, root) or rc
        return rc
    except (RuntimeError, ValueError) as exc:
        print(f"todo-age: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
