#!/data/data/com.termux/files/usr/bin/env python

"""
Find, age, and budget TODO-style debt in a Git repository (Python
3.11+).

"""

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
