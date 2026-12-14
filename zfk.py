#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
import argparse
import ast
import base64
import contextlib
import difflib
import fnmatch
import hashlib
import io
import json
import os
import re
import shutil
import stat as stat_module
import sys
import tempfile
import time
import tokenize
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass, field, replace
from multiprocessing import Pool
from pathlib import Path
from typing import Iterable, Any

VERSION: str = "2.0.0"
STATE_DIR_NAME: str = ".afk_cache"
CACHE_NAME: str = ".cache.json"
UNDO_NAME: str = ".undo.json"
JOURNAL_KEEP_SESSIONS: int = 10
DEFAULT_WORKERS: int = 4
DEFAULT_MAX_FILE_BYTES: int = 8 * 1024 * 1024
DEFAULT_EXCLUDES: tuple[str, ...] = (
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".afk_cache",
    ".nox",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "build",
    "dist",
    ".eggs",
    "site-packages",
    ".idea",
    ".vscode",
    STATE_DIR_NAME,
)
STR_TYPING_CALLS = frozenset({
    "cast",
    "TypeVar",
    "ParamSpec",
    "TypeVarTuple",
    "NewType",
    "NamedTuple",
    "TypedDict",
    "TypeAliasType",
})
TRY_NODES: tuple[Any, ...] = (ast.Try, ast.TryStar)
_EPILOG: str = """
examples:
  %(prog)s                        dry-run on the current directory (preview + diff)
  %(prog)s src/ app.py            report unused imports in a tree and in one file
  %(prog)s src/ -q --check        CI gate: exit 1 if removable imports are found
  %(prog)s src/ --apply --backup  clean files, keep originals in the backup dir
  %(prog)s --undo                 revert the most recent --apply session
  %(prog)s src/ -x 'tests/*' -j 8 scan, skipping tests/, with 8 workers

exit status:
  0    no findings (or successfully applied / undone)
  1    --check found removable unused imports (or --undo had nothing to do)
  2    errors: unreadable/invalid files, write failures, or no valid targets
  130  aborted with Ctrl-C
"""


class Log:
    LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40}
    _COLORS = {
        "DEBUG": "2",
        "INFO": "36",
        "WARNING": "33",
        "ERROR": "31",
    }

    def __init__(self) -> None:
        self.level = 20
        self.color = True
        self.file_path = None
        self._file = None

    def configure(self, level: int, file_path: Path, color: Any) -> None:
        self.level = self.LEVELS.get(level.upper(), 20)
        self.color = color
        if self._file is not None:
            self._file.close()
            self._file = None
        self.file_path = file_path
        if file_path:
            self._file = open(file_path, "a", encoding="utf-8")

    def _write(self, name: str, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        line = f"{stamp} | {name:<8} | {message}"
        if self._file is not None:
            try:
                self._file.write(line + "\n")
                self._file.flush()
            except OSError:
                pass
        if self.level <= self.LEVELS[name]:
            if self.color:
                code = self._COLORS[name]
                print(f"\x1b[2m{stamp}\x1b[0m \x1b[{code}m{name:<8}\x1b[0m {message}", file=sys.stderr)
            else:
                print(line, file=sys.stderr)

    @staticmethod
    def _fmt(message: str, args: list[Any]):
        if not args:
            return message
        parts = message.split("{}")
        try:
            if len(parts) > 1:
                filled = parts[0]
                for part, arg in zip(parts[1:], args):
                    filled += f"{arg}" + part
                return filled
        except (IndexError, ValueError):
            pass
        return message

    def debug(self, message: str, *args: Any) -> None:
        self._write("DEBUG", self._fmt(message, args))

    def info(self, message: str, *args: Any) -> None:
        self._write("INFO", self._fmt(message, args))

    def warning(self, message: str, *args: Any) -> None:
        self._write("WARNING", self._fmt(message, args))

    def error(self, message: str, *args: Any) -> None:
        self._write("ERROR", self._fmt(message, args))


log = Log()


class Style:
    __slots__ = ("enabled",)

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\x1b[{code}m{text}\x1b[0m"

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def red(self, text: str) -> str:
        return self._wrap("31", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def yellow(self, text: str) -> str:
        return self._wrap("33", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)


def color_enabled(mode: str):
    if mode == "always":
        return True
    if mode == "never":
        return False
    if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb":
        return False
    return sys.stdout.isatty()


def setup_logging(level: int, log_file: Path) -> None:
    log.configure(level, log_file, color=sys.stderr.isatty())


def display_path(path: Path) -> str:
    try:
        return str(Path(path).relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def print_diff(diff: str, style: Any) -> None:
    for line in diff.splitlines():
        if line.startswith(("--- ", "+++ ")):
            print(style.bold(line))
        elif line.startswith("@@"):
            print(style.cyan(line))
        elif line.startswith("+"):
            print(style.green(line))
        elif line.startswith("-"):
            print(style.red(line))
        else:
            print(line)


def make_diff(display: str, old: str, new: str) -> str:
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{display}",
            tofile=f"b/{display}",
        )
    )


def atomic_write(path: Path, data: Any) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        try:
            mode = stat_module.S_IMODE(path.stat().st_mode)
        except OSError:
            mode = 0o644
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def decode_source(data: bytes) -> tuple[str,]:
    encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    return data.decode(encoding), encoding


@dataclass(frozen=True, slots=True)
class Finding:
    reason = None


@dataclass(frozen=True, slots=True)
class StmtEdit:
    pass


@dataclass(slots=True)
class Analysis:
    findings: list = field(default_factory=list)
    edits: list = field(default_factory=list)

    @property
    def removable(self):
        return sum(1 for item in self.findings if item.fixable)


@dataclass(slots=True)
class FileResult:
    error = None
    findings = field(default_factory=list)
    new_source = None
    diff = None
    encoding = "utf-8"
    sha = ""
    mtime_ns = 0
    size = 0
    is_init = False
    skipped_init = False


@dataclass(slots=True)
class Totals:
    scanned = 0
    clean = 0
    with_issues = 0
    found = 0
    removable = 0
    skipped = 0
    modified = 0
    errors = 0
    init_skipped = 0
    to_modify = 0


@dataclass(frozen=True, slots=True)
class Config:
    mode = "dry"
    excludes = ()
    include_init = False
    scan_strings = False
    show_diff = False
    quiet = False
    color = "auto"
    workers = DEFAULT_WORKERS
    max_file_size = DEFAULT_MAX_FILE_BYTES
    state_dir = STATE_DIR_NAME
    cache_enabled = True
    backup = None
    log_file = None
    log_level = "INFO"


class _UsageVisitor(ast.NodeVisitor):
    __slots__ = ("scan_strings", "used")

    def __init__(self, scan_strings: Any) -> None:
        self.scan_strings = scan_strings
        self.used = set()

    def add_string_annotation(self, node: ast.AST) -> None:
        if node is None:
            return
        for child in ast.walk(node):
            if isinstance(child, ast.Constant) and isinstance(child.value, str):
                self.add_expression_text(child.value)

    def add_expression_text(self, text: str) -> None:
        try:
            parsed = ast.parse(text.strip(), mode="eval")
        except (SyntaxError, ValueError, RecursionError):
            self.used.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text))
            return
        for child in ast.walk(parsed):
            if isinstance(child, ast.Name):
                self.used.add(child.id)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Load, ast.Del)):
            self.used.add(node.id)

    def visit_Global(self, node: ast.Global) -> None:
        self.used.update(node.names)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self.used.update(node.names)

    def visit_arg(self, node: ast.AST) -> None:
        self.add_string_annotation(node.annotation)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.add_string_annotation(node.returns)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.add_string_annotation(node.returns)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.add_string_annotation(node.annotation)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Attribute):
            target = func.attr
        elif isinstance(func, ast.Name):
            target = func.id
        else:
            target = ""
        if target == "cast":
            if node.args:
                self.add_string_annotation(node.args[0])
        elif target in STR_TYPING_CALLS:
            for arg in node.args:
                self.add_string_annotation(arg)
            for keyword in node.keywords:
                self.add_string_annotation(keyword.value)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if self.scan_strings and isinstance(node.value, str):
            self.used.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", node.value))
        self.generic_visit(node)


def _collect_exports(tree: ast.AST):
    exports = set()
    for node in ast.walk(tree):
        targets = None
        value = None
        if isinstance(node, ast.Assign):
            targets, value = tuple(node.targets), node.value
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets, value = (node.target,), node.value
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {"append", "extend", "insert"}:
                for arg in node.args:
                    for child in ast.walk(arg):
                        if isinstance(child, ast.Constant) and isinstance(child.value, str):
                            exports.add(child.value)
            continue
        if targets is None or value is None:
            continue
        if any(isinstance(target, ast.Name) and target.id == "__all__" for target in targets):
            for child in ast.walk(value):
                if isinstance(child, ast.Constant) and isinstance(child.value, str):
                    exports.add(child.value)
    return exports


def _build_parents(tree: ast.AST):
    parents = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[id(child)] = parent
    return parents


def _inside_try(node: ast.AST, parents: dict[str, Any]) -> bool:
    current = parents.get(id(node))
    while current is not None:
        if isinstance(current, TRY_NODES):
            return True
        current = parents.get(id(current))
    return False


def _containing_body(node: ast.AST, parents: dict[str, Any]):
    parent = parents.get(id(node))
    if parent is None:
        return None
    for _, value in ast.iter_fields(parent):
        if isinstance(value, list) and any(item is node for item in value):
            return value
    return None


def _is_sole_statement(node: ast.AST, parents: dict[str, Any]) -> bool:
    parent = parents.get(id(node))
    if parent is None or isinstance(parent, ast.Module):
        return False
    body = _containing_body(node, parents)
    return body is not None and len(body) == 1


def _import_display(node: ast.AST) -> str:
    parts = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            parts.append(alias.name if not alias.asname else f"{alias.name} as {alias.asname}")
        return "import " + ", ".join(parts)
    prefix = "." * node.level + (node.module or "")
    for alias in node.names:
        name = "*" if alias.name == "*" else alias.name
        parts.append(name if not alias.asname else f"{name} as {alias.asname}")
    return f"from {prefix} import {', '.join(parts)}"


def _alias_bound(node: ast.AST, alias: Any):
    if alias.asname:
        return alias.asname
    if isinstance(node, ast.Import):
        return alias.name.split(".")[0]
    return alias.name


def _line_texts(source: str) -> list[str]:
    return io.StringIO(source, newline="").readlines()


def _has_noqa(line_texts: Sequence[Any], node: ast.AST) -> bool:
    end = node.end_lineno or node.lineno
    return any("noqa" in line.lower() for line in line_texts[node.lineno - 1 : end])


def analyze_source(source: str, *, is_init: bool, scan_strings: Any) -> Analysis:
    tree = ast.parse(source)
    parents = _build_parents(tree)
    visitor = _UsageVisitor(scan_strings)
    visitor.visit(tree)
    used = visitor.used | _collect_exports(tree)
    line_texts = _line_texts(source)
    analysis = Analysis()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue
        display = _import_display(node)
        if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
            analysis.findings.append(Finding(node.lineno, display, "*", False, "star import (never removed)"))
            continue
        if _has_noqa(line_texts, node):
            analysis.findings.append(Finding(node.lineno, display, "", False, "marked with # noqa"))
            continue
        if _inside_try(node, parents):
            analysis.findings.append(
                Finding(node.lineno, display, "", False, "inside try/except (possible optional import)")
            )
            continue
        if is_init and isinstance(node, ast.ImportFrom) and node.level > 0:
            analysis.findings.append(Finding(node.lineno, display, "", False, "relative re-export in __init__.py"))
            continue
        unused = [alias for alias in node.names if _alias_bound(node, alias) not in used]
        if not unused:
            continue
        drop_names = frozenset(_alias_bound(node, alias) for alias in unused)
        drop_all = len(unused) == len(node.names)
        sole = _is_sole_statement(node, parents)
        if node.end_lineno is None or node.end_col_offset is None:
            continue
        aliases = []
        for alias in node.names:
            if alias.end_lineno is None or alias.end_col_offset is None:
                continue
            aliases.append(((alias.lineno, alias.col_offset), (alias.end_lineno, alias.end_col_offset)))
        analysis.edits.append(
            StmtEdit(
                start=(node.lineno, node.col_offset),
                end=(node.end_lineno, node.end_col_offset),
                aliases=tuple(aliases),
                alias_bounds=tuple(_alias_bound(node, alias) for alias in node.names),
                drop_all=drop_all,
                drop_names=drop_names,
                sole=sole,
            )
        )
        for alias in unused:
            analysis.findings.append(Finding(node.lineno, display, _alias_bound(node, alias), True, None))
    analysis.findings.sort(key=lambda item: item.lineno)
    return analysis


class LineIndex:
    __slots__ = ("starts", "text", "line_count")

    def __init__(self, source: str) -> None:
        self.text = source
        lines = io.StringIO(source, newline="").readlines()
        starts = []
        offset = 0
        for line in lines:
            starts.append(offset)
            offset += len(line)
        self.starts = starts
        self.line_count = len(lines)

    def offset(self, line: str, byte_col: int):
        index = line - 1
        if index < 0 or index >= self.line_count:
            return len(self.text)
        base = self.starts[index]
        if byte_col <= 0:
            return base
        line_end = self.line_end(line)
        line_bytes = self.text[base:line_end].encode("utf-8")
        return base + len(line_bytes[:byte_col].decode("utf-8", errors="ignore"))

    def line_start(self, line: str):
        index = line - 1
        if index < 0 or index >= self.line_count:
            return len(self.text)
        return self.starts[index]

    def line_end(self, line: str):
        index = line - 1
        if index < 0 or index >= self.line_count:
            return len(self.text)
        if index + 1 < self.line_count:
            return self.starts[index + 1]
        return len(self.text)


def _absorb_backward_semicolon(source: str, cut_start: Any) -> int:
    stripped = source[:cut_start].rstrip()
    if stripped.endswith(";"):
        return len(stripped) - 1
    return cut_start


def _absorb_forward_semicolon(source: str, cut_end: Any, line_end: Any):
    rest = source[cut_end:line_end]
    stripped = rest.lstrip()
    if not stripped.startswith(";"):
        return cut_end
    after = stripped[1:].lstrip()
    if not after or after.startswith("#"):
        return cut_end
    lead = len(rest) - len(stripped)
    inner = len(stripped) - 1 - len(after)
    return cut_end + lead + 1 + inner


def _line_of_offset(li: Any, offset: int) -> int:
    lo, hi = 0, li.line_count - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if li.starts[mid] <= offset:
            lo = mid + 1
        else:
            hi = mid - 1
    return hi + 1 if hi >= 0 else 1


def _is_continuation_gap(gap: Any) -> bool:
    return "\n" not in re.sub(r"\\\r?\n", "", gap)


def _cut_spans(source: str, edit: Any, li: Any):
    stmt_start = li.offset(*edit.start)
    stmt_end = li.offset(*edit.end)
    if edit.drop_all:
        if edit.sole:
            return [(stmt_start, stmt_end, "pass")]
        cut_start = _absorb_backward_semicolon(source, stmt_start)
        cut_end = _absorb_forward_semicolon(source, stmt_end, li.line_end(edit.end[0]))
        return [(cut_start, cut_end, None)]
    spans = []
    positions = [(li.offset(*start), li.offset(*end)) for start, end in edit.aliases]
    drop_flags = [bound in edit.drop_names for bound in edit.alias_bounds]
    for index, ((a_start, a_end), drop) in enumerate(zip(positions, drop_flags)):
        if not drop:
            continue
        next_start = positions[index + 1][0] if index + 1 < len(positions) else None
        prev_end = None
        for back in range(index - 1, -1, -1):
            if not drop_flags[back]:
                prev_end = positions[back][1]
                break
        if next_start is not None and _is_continuation_gap(source[a_end:next_start]):
            spans.append((a_start, next_start, None))
        elif prev_end is not None and _is_continuation_gap(source[prev_end:a_start]):
            spans.append((prev_end, a_end, None))
        else:
            line = edit.aliases[index][0][0]
            spans.append((li.line_start(line), li.line_end(line), None))
    return spans


def _merge_spans(spans: Iterable[Any]):
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _collapse_whole_lines(source: str, spans: Iterable[Any], li: Any):
    result = []
    for start, end in spans:
        first_line = _line_of_offset(li, start)
        line_start = li.line_start(first_line)
        if source[line_start:start].strip() == "":
            start = line_start
            last_line = _line_of_offset(li, max(start, end - 1))
            rest = source[end : li.line_end(last_line)].strip()
            if rest == "" or rest.startswith("#") or set(rest) <= {";"}:
                end = li.line_end(last_line)
        result.append((start, end))
    return _merge_spans(result)


def transform_source(source: str, edits: Iterable[Any]):
    if not edits:
        return None, "no edits to apply"
    li = LineIndex(source)
    plain = []
    replacements = []
    for edit in sorted(edits, key=lambda item: (item.start[0], item.start[1])):
        for start, end, replacement in _cut_spans(source, edit, li):
            if replacement is None:
                if start < end:
                    plain.append((start, end))
            else:
                replacements.append((start, end, replacement))
    if not plain and not replacements:
        return None, "nothing to remove"
    spans = [(start, end, "") for start, end in _collapse_whole_lines(source, _merge_spans(plain), li)] + replacements
    spans.sort(key=lambda item: (item[0], item[1]), reverse=True)
    result = source
    for start, end, replacement in spans:
        if start < 0 or end > len(result) or start > end:
            log.debug("skipping bad span {}:{}", start, end)
            continue
        result = result[:start] + replacement + result[end:]
    if result == source:
        return None, "transformation produced no changes"
    return result, None


def validate_result(new_source: Any, *, is_init: bool, scan_strings: Any) -> str | None:
    try:
        compile(new_source, "<unused-imports-transformed>", "exec")
    except (SyntaxError, ValueError) as exc:
        return f"validation failed (compile): {exc}"
    try:
        recheck = analyze_source(new_source, is_init=is_init, scan_strings=scan_strings)
    except (SyntaxError, ValueError, RecursionError) as exc:
        return f"validation failed (re-analysis): {exc!r}"
    remaining = [item for item in recheck.findings if item.fixable]
    if remaining:
        return f"validation failed: {len(remaining)} unused import(s) remain after transform"
    return None


def _is_excluded(rel_posix: str, name: str, excludes: Iterable[Any]) -> bool:
    if name in excludes:
        return True
    parts = rel_posix.split("/")
    for pattern in excludes:
        if pattern in parts:
            return True
        cleaned = pattern.rstrip("/")
        if not cleaned:
            continue
        if fnmatch.fnmatchcase(rel_posix, cleaned):
            return True
        if fnmatch.fnmatchcase(name, cleaned):
            return True
        if any(fnmatch.fnmatchcase(part, cleaned) for part in parts):
            return True
    return False


def _walk_error(exc: Any) -> None:
    log.warning("walk error: {}", exc)


def iter_python_files(targets: list[Any], cfg: Any):
    seen = set()

    def dedupe(path: Path) -> Path | None:
        key = os.path.normpath(os.path.abspath(str(path)))
        if key in seen:
            return None
        seen.add(key)
        return path

    for target in targets:
        try:
            if target.is_file():
                if target.suffix != ".py":
                    log.warning("not a Python file, skipping: {}", display_path(target))
                    continue
                unique = dedupe(target)
                if unique is not None:
                    yield unique
                continue
            if not target.is_dir():
                log.error("target not found: {}", target)
                continue
            for dirpath, dirnames, filenames in target.walk(on_error=_walk_error):
                rel_dir = dirpath.relative_to(target)
                dirnames[:] = [
                    name
                    for name in sorted(dirnames)
                    if not _is_excluded((rel_dir / name).as_posix(), name, cfg.excludes)
                ]
                for filename in sorted(filenames):
                    if not filename.endswith(".py"):
                        continue
                    rel = (rel_dir / filename).as_posix()
                    if _is_excluded(rel, filename, cfg.excludes):
                        continue
                    unique = dedupe(dirpath / filename)
                    if unique is not None:
                        yield unique
        except OSError as exc:
            log.error("cannot access {}: {}", target, exc)


def _finding_from_json(raw: str) -> Finding:
    return Finding(
        lineno=raw["lineno"],
        display=raw["display"],
        bound=raw["bound"],
        fixable=raw["fixable"],
        reason=raw.get("reason"),
    )


def _finding_to_json(item: Any):
    return {
        "lineno": item.lineno,
        "display": item.display,
        "bound": item.bound,
        "fixable": item.fixable,
        "reason": item.reason,
    }


@dataclass(slots=True)
class CacheEntry:
    pass


class AnalysisCache:
    VERSION = 2

    def __init__(self, path: Path) -> None:
        self.path = path
        self.entries = {}
        self.dirty = False
        if path is not None and path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if payload.get("version") == self.VERSION:
                    self.entries = payload.get("entries", {})
            except (OSError, ValueError, AttributeError) as exc:
                log.warning("ignoring unreadable cache {}: {}", path, exc)

    def lookup(self, path_str: str) -> CacheEntry | None:
        raw = self.entries.get(path_str)
        if raw is None:
            return None
        try:
            stats = os.stat(path_str)
        except OSError:
            return None
        if raw.get("mtime_ns") == stats.st_mtime_ns and raw.get("size") == stats.st_size:
            return self._to_entry(raw)
        digest = sha256_file(Path(path_str))
        if digest == raw.get("sha"):
            raw["mtime_ns"] = stats.st_mtime_ns
            raw["size"] = stats.st_size
            self.dirty = True
            return self._to_entry(raw)
        return None

    @staticmethod
    def _to_entry(raw: str) -> CacheEntry:
        return CacheEntry(
            sha=raw["sha"],
            mtime_ns=raw["mtime_ns"],
            size=raw["size"],
            findings=[_finding_from_json(item) for item in raw.get("findings", [])],
        )

    def store(self, path_str: str, sha: str, mtime_ns: Any, size: int, findings: Iterable[Any]) -> None:
        self.entries[path_str] = {
            "sha": sha,
            "mtime_ns": mtime_ns,
            "size": size,
            "findings": [_finding_to_json(item) for item in findings],
        }
        self.dirty = True

    def drop(self, path_str: str) -> None:
        if path_str in self.entries:
            del self.entries[path_str]
            self.dirty = True

    def save(self) -> None:
        if self.path is None or not self.dirty:
            return
        self.entries = {key: value for key, value in self.entries.items() if os.path.exists(key)}
        payload = {"version": self.VERSION, "entries": self.entries}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.path, json.dumps(payload, indent=1).encode("utf-8"))
            self.dirty = False
        except OSError as exc:
            log.warning("could not save cache {}: {}", self.path, exc)


@dataclass(slots=True)
class AppliedFile:
    pass


class UndoJournal:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.sessions = []

    @classmethod
    def load(cls, path: Path):
        journal = cls(path)
        if path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    journal.sessions = payload.get("sessions", [])
            except (OSError, ValueError, AttributeError) as exc:
                log.warning("ignoring unreadable undo journal {}: {}", path, exc)
        return journal

    def record(self, applied: Iterable[Any]) -> None:
        self.sessions.append({
            "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "files": [asdict(item) for item in applied],
        })
        del self.sessions[:-JOURNAL_KEEP_SESSIONS]
        self.save()

    def drop_last(self) -> None:
        if self.sessions:
            self.sessions.pop()
            self.save()

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.sessions:
                payload = json.dumps({"sessions": self.sessions}, indent=1)
                atomic_write(self.path, payload.encode("utf-8"))
            elif self.path.exists():
                self.path.unlink()
        except OSError as exc:
            log.warning("could not save undo journal {}: {}", self.path, exc)


def backup_file(path: Path, backup_root: Any) -> None:
    relative = path.resolve().as_posix().lstrip("/")
    destination = backup_root / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, destination)


_CFG = None


def _worker_init(cfg: Any) -> None:
    global _CFG
    _CFG = cfg
    setup_logging(cfg.log_level, cfg.log_file)


def _worker_cfg() -> None:
    assert _CFG is not None, "worker was not initialised"
    return _CFG


def worker_analyze(path_str: str):
    try:
        return _analyze_one(path_str)
    except Exception as exc:
        log.error("internal error while analyzing {}: {!r}", path_str, exc)
        return FileResult(path=path_str, error=f"internal error: {exc!r}")


def _analyze_one(path_str: str):
    cfg = _worker_cfg()
    result = FileResult(path=path_str)
    try:
        stats = os.stat(path_str)
    except OSError as exc:
        result.error = f"cannot stat file: {exc}"
        log.error("{}: {}", display_path(path_str), result.error)
        return result
    result.size = stats.st_size
    result.mtime_ns = stats.st_mtime_ns
    if stats.st_size > cfg.max_file_size:
        result.error = f"file exceeds --max-file-size ({cfg.max_file_size} bytes)"
        log.error("{}: {}", display_path(path_str), result.error)
        return result
    try:
        data = Path(path_str).read_bytes()
        source, encoding = decode_source(data)
    except (OSError, SyntaxError, ValueError, LookupError) as exc:
        result.error = f"cannot read/decode file: {exc}"
        log.error("{}: {}", display_path(path_str), result.error)
        return result
    result.sha = hashlib.sha256(data).hexdigest()
    result.encoding = encoding
    result.is_init = Path(path_str).name == "__init__.py"
    if result.is_init and not cfg.include_init:
        result.skipped_init = True
        return result
    try:
        analysis = analyze_source(source, is_init=result.is_init, scan_strings=cfg.scan_strings)
    except SyntaxError as exc:
        result.error = f"syntax error (line {exc.lineno}): {exc.msg}"
    except (ValueError, RecursionError, MemoryError) as exc:
        result.error = f"cannot parse file: {exc!r}"
    else:
        return _finish_analysis(cfg, result, source, analysis)
    log.error("{}: {}", display_path(path_str), result.error)
    return result


def _finish_analysis(cfg: Any, result: Any, source: str, analysis: Any):
    result.findings = analysis.findings
    if not analysis.edits:
        return result
    new_source, error = transform_source(source, analysis.edits)
    if error is not None or new_source is None:
        result.error = error or "transformation failed"
        log.error("{}: {}", display_path(result.path), result.error)
        return result
    error = validate_result(new_source, is_init=result.is_init, scan_strings=cfg.scan_strings)
    if error is not None:
        result.error = error
        log.error("{}: {}", display_path(result.path), result.error)
        return result
    result.new_source = new_source
    if cfg.show_diff:
        result.diff = make_diff(display_path(result.path), source, new_source)
    return result


def _run_pool(cfg: Any, pending: Any, chunk: Any):
    if cfg.workers <= 1:
        _worker_init(cfg)
        yield from map(worker_analyze, pending)
        return
    try:
        with Pool(processes=cfg.workers, initializer=_worker_init, initargs=(cfg,)) as pool:
            yield from pool.imap_unordered(worker_analyze, pending, chunk)
    except KeyboardInterrupt:
        log.error("interrupted - shutting down workers")
        raise


def _resolve_targets(raw_paths: Iterable[Any]) -> tuple[list[Any], int]:
    targets = []
    missing = 0
    for raw in raw_paths:
        path = Path(raw)
        try:
            exists = path.exists()
        except OSError as exc:
            exists = False
            log.error("cannot access {}: {}", raw, exc)
        if not exists:
            log.error("path does not exist: {}", raw)
            missing += 1
            continue
        targets.append(path)
    return targets, missing


def _report_result(cfg: Any, result: Any, totals: Any, style: Any) -> None:
    totals.scanned += 1
    display = display_path(result.path)
    if result.error is not None:
        totals.errors += 1
        print(style.bold(display) + "  " + style.red("error:") + " " + result.error)
        return
    if result.skipped_init:
        totals.init_skipped += 1
        if not cfg.quiet:
            print(style.dim(f"- {display} (skipped: __init__.py; use --include-init)"))
        return
    fixable = [item for item in result.findings if item.fixable]
    skipped = [item for item in result.findings if not item.fixable]
    totals.found += len(result.findings)
    totals.removable += len(fixable)
    totals.skipped += len(skipped)
    if not result.findings:
        totals.clean += 1
        if not cfg.quiet:
            print(style.dim(f"+ {display} (clean)"))
        return
    totals.with_issues += 1
    if result.new_source is not None or fixable:
        totals.to_modify += 1
    if cfg.quiet:
        return
    header = style.bold(display) + style.dim(f"  ({len(fixable)} removable, {len(skipped)} skipped)")
    print(header)
    for item in result.findings:
        if item.fixable:
            detail = style.red(f"remove '{item.bound}'")
        else:
            detail = style.yellow(f"skipped: {item.reason}")
        print(f"  line {style.cyan(f'{item.lineno:>5}')}  {style.yellow(item.display)}  {detail}")
    if cfg.show_diff and result.diff:
        print()
        print_diff(result.diff, style)
        print()


def _print_summary(cfg: Any, totals: Any, style: Any) -> None:
    rows = [
        ("files scanned", totals.scanned, False),
        ("clean files", totals.clean, False),
        ("__init__.py skipped", totals.init_skipped, False),
        ("files with unused imports", totals.with_issues, False),
        ("unused imports found", totals.found, False),
        ("  ... removable", totals.removable, False),
        ("  ... skipped (informational)", totals.skipped, False),
    ]
    if cfg.mode == "apply":
        rows.append(("files modified", totals.modified, False))
    elif cfg.mode == "dry":
        rows.append(("files that would be modified", totals.to_modify, False))
    rows.append(("errors", totals.errors, True))
    width = max(len(label) for label, _, _ in rows)
    print()
    print(style.bold("Summary"))
    for label, value, is_error in rows:
        number = f"{value:>6}"
        if is_error and value:
            number = style.red(number)
        elif label.startswith("  ...") and value:
            number = style.yellow(number)
        print(f"  {label:<{width}}  {number}")


def _apply_results(cfg: Any, results: list[Any], totals: Any, cache: dict[str, Any]) -> None:
    candidates = [item for item in results if item.new_source is not None]
    if not candidates:
        log.info("nothing to write")
        return
    backup_root = None
    if cfg.backup is not None:
        base = Path(cfg.backup) if cfg.backup else Path(cfg.state_dir) / "backup"
        backup_root = base / time.strftime("%Y%m%d-%H%M%S")
    journal = UndoJournal(Path(cfg.state_dir) / UNDO_NAME)
    applied = []
    for item in candidates:
        path = Path(item.path)
        assert item.new_source is not None
        try:
            original = path.read_bytes()
        except OSError as exc:
            totals.errors += 1
            log.error("cannot read {} before writing: {}", display_path(item.path), exc)
            continue
        try:
            new_bytes = item.new_source.encode(item.encoding)
        except (UnicodeEncodeError, LookupError) as exc:
            totals.errors += 1
            log.error("cannot re-encode {}: {}", display_path(item.path), exc)
            continue
        if backup_root is not None:
            try:
                backup_file(path, backup_root)
            except OSError as exc:
                totals.errors += 1
                log.error("backup failed for {}: {}", display_path(item.path), exc)
                continue
        try:
            atomic_write(path, new_bytes)
        except OSError as exc:
            totals.errors += 1
            log.error("write failed for {}: {}", display_path(item.path), exc)
            continue
        totals.modified += 1
        log.info("cleaned {}", display_path(item.path))
        new_sha = hashlib.sha256(new_bytes).hexdigest()
        applied.append(
            AppliedFile(
                path=str(path),
                original_b64=base64.b64encode(original).decode("ascii"),
                original_sha=hashlib.sha256(original).hexdigest(),
                new_sha=new_sha,
            )
        )
        try:
            stats = path.stat()
            if cache is not None:
                cache.store(item.path, new_sha, stats.st_mtime_ns, stats.st_size, [])
        except OSError:
            pass
    if applied:
        journal.record(applied)
        log.info("{} file(s) written; undo journal updated (--undo reverts)", len(applied))
    if backup_root is not None:
        log.info("originals backed up under {}", backup_root)


def _scan(cfg: Any, targets: list[Any], missing: Any) -> int:
    files = list(iter_python_files(targets, cfg))
    if not files:
        log.error("no Python files found under the given targets")
        return 2
    cache = AnalysisCache(Path(cfg.state_dir) / CACHE_NAME if cfg.cache_enabled else None)
    style = Style(color_enabled(cfg.color))
    totals = Totals()
    results = []
    pending = []
    for path in files:
        key = str(path)
        entry = cache.lookup(key) if cache is not None else None
        if entry is None:
            pending.append(key)
            continue
        if entry.findings and (cfg.mode == "apply" or cfg.show_diff):
            pending.append(key)
        else:
            results.append(
                FileResult(
                    path=key,
                    findings=list(entry.findings),
                    sha=entry.sha,
                    mtime_ns=entry.mtime_ns,
                    size=entry.size,
                )
            )
    for result in results:
        _report_result(cfg, result, totals, style)
    if pending:
        log.info(
            "analyzing {} file(s), {} served from cache, with {} worker(s)",
            len(pending),
            len(results),
            cfg.workers,
        )
        chunk = max(1, len(pending) // (cfg.workers * 4))
        for result in _run_pool(cfg, pending, chunk):
            _report_result(cfg, result, totals, style)
            results.append(result)
            if cache is not None and result.sha and result.error is None and not result.skipped_init:
                cache.store(result.path, result.sha, result.mtime_ns, result.size, result.findings)
    elif totals.scanned:
        log.info("all {} file(s) served from cache", totals.scanned)
    cache.save()
    if cfg.mode == "apply":
        _apply_results(cfg, results, totals, cache)
    _print_summary(cfg, totals, style)
    if totals.errors + missing:
        return 2
    if cfg.mode == "check" and totals.removable:
        return 1
    return 0


def _run_undo(cfg: Any) -> int:
    journal = UndoJournal.load(Path(cfg.state_dir) / UNDO_NAME)
    if not journal.sessions:
        log.warning("nothing to undo: the journal is empty")
        return 1
    session = journal.sessions[-1]
    records = list(session.get("files", []))
    cache = AnalysisCache(Path(cfg.state_dir) / CACHE_NAME if cfg.cache_enabled else None)
    restored = unchanged = changed = failed = 0
    remaining = []
    for record in records:
        path = Path(record["path"])
        if not path.exists():
            changed += 1
            log.warning("undo: {} no longer exists, skipping", record["path"])
            continue
        current = sha256_file(path)
        if current == record["new_sha"]:
            try:
                atomic_write(path, base64.b64decode(record["original_b64"]))
            except (OSError, ValueError) as exc:
                failed += 1
                log.error("undo: failed to restore {}: {}", display_path(str(path)), exc)
                remaining.append(record)
                continue
            restored += 1
            log.info("restored {}", display_path(str(path)))
            cache.drop(record["path"])
        elif current == record["original_sha"]:
            unchanged += 1
        else:
            changed += 1
            log.warning("undo: {} changed since --apply, skipping", display_path(str(path)))
    cache.save()
    if remaining:
        session["files"] = remaining
        journal.save()
    else:
        journal.drop_last()
    print(
        f"undo: {restored} restored, {unchanged} already at original state, "
        f"{changed} skipped (changed), {failed} failed"
    )
    if failed:
        return 2
    if restored + unchanged == 0:
        return 1
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="unused-imports",
        description=(
            "Find unused imports in Python files and (optionally) remove them: "
            "dependency-free (stdlib only), fast ast analysis, hand-built "
            "lossless span rewrites, parallel workers, result caching, "
            "colored diffs, undo journal."
        ),
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "paths",
        nargs="*",
        metavar="PATH",
        help="Python file(s) and/or directory tree(s); default: '.'",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        dest="mode",
        action="store_const",
        const="dry",
        help="preview removals with a colored diff; writes nothing (default mode)",
    )
    mode.add_argument(
        "--apply",
        dest="mode",
        action="store_const",
        const="apply",
        help="remove unused imports in place (validated writes + undo journal)",
    )
    mode.add_argument(
        "--check",
        dest="mode",
        action="store_const",
        const="check",
        help="CI gate: report only; exit 1 when removable unused imports exist",
    )
    mode.add_argument(
        "--undo",
        dest="mode",
        action="store_const",
        const="undo",
        help="revert the most recent --apply session",
    )
    parser.set_defaults(mode="dry")
    parser.add_argument(
        "--diff",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="show a colored unified diff (default: automatic - on for dry-run, "
        "off for --check/--apply unless requested; --no-diff disables)",
    )
    parser.add_argument(
        "--backup",
        nargs="?",
        const="",
        default=None,
        metavar="DIR",
        help="with --apply: copy originals to DIR before modifying (default DIR: <state-dir>/backup/<timestamp>)",
    )
    parser.add_argument(
        "-x",
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="glob matched against relative paths and path components; repeatable",
    )
    parser.add_argument(
        "--no-default-excludes",
        action="store_true",
        help="do not skip .git, __pycache__, venv, node_modules, ... by default",
    )
    parser.add_argument(
        "--include-init",
        action="store_true",
        help="analyze __init__.py files too (relative re-exports inside are kept)",
    )
    parser.add_argument(
        "--scan-strings",
        action="store_true",
        help="conservative mode: identifiers inside ANY string literal count as "
        "usage (protects getattr/exec-style dynamic imports)",
    )
    parser.add_argument(
        "-j",
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        metavar="N",
        help="parallel worker processes (default: %(default)s)",
    )
    parser.add_argument(
        "--max-file-size",
        type=int,
        default=DEFAULT_MAX_FILE_BYTES,
        metavar="BYTES",
        help="skip files larger than this (default: %(default)s)",
    )
    parser.add_argument(
        "--state-dir",
        default=STATE_DIR_NAME,
        metavar="DIR",
        help="directory for cache, undo journal and default backups (default: %(default)s)",
    )
    parser.add_argument(
        "--cache",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="cache analysis results between runs (default: on; --no-cache disables)",
    )
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="colorize output (default: auto)",
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="only errors and the final summary")
    parser.add_argument("--debug", action="store_true", help="verbose (DEBUG) logging")
    parser.add_argument("--log-file", default=None, metavar="FILE", help="also write logs to FILE")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return parser


def main(argv: list[str] | None = None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers must be >= 1")
    if args.max_file_size < 1:
        parser.error("--max-file-size must be positive")
    if args.diff is None:
        show_diff = args.mode == "dry" and not args.quiet
    else:
        show_diff = args.diff
    excludes = tuple(args.exclude) if args.no_default_excludes else tuple(DEFAULT_EXCLUDES) + tuple(args.exclude)
    cfg = Config(
        mode=args.mode,
        excludes=excludes,
        include_init=args.include_init,
        scan_strings=args.scan_strings,
        show_diff=show_diff,
        quiet=args.quiet,
        color=args.color,
        workers=args.workers,
        max_file_size=args.max_file_size,
        state_dir=os.path.abspath(args.state_dir),
        cache_enabled=args.cache,
        backup=args.backup,
        log_file=args.log_file,
        log_level="DEBUG" if args.debug else "INFO",
    )
    setup_logging(cfg.log_level, cfg.log_file)
    if cfg.backup is not None and cfg.mode != "apply":
        log.warning("--backup is only meaningful with --apply; ignoring it")
        cfg = replace(cfg, backup=None)
    if cfg.mode == "undo":
        return _run_undo(cfg)
    targets, missing = _resolve_targets(args.paths or ["."])
    if not targets:
        return 2
    try:
        return _scan(cfg, targets, missing)
    except KeyboardInterrupt:
        log.error("interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
