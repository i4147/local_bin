#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
import argparse
import ast
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
import difflib
import fnmatch
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
import tokenize
from typing import Any, Iterable

import libcst as cst
from libcst.metadata import MetadataWrapper, PositionProvider
from loguru import logger


VERSION: str = "2.0.0"
STATE_DIR: str = ".cache"
CACHE_FILE: str = "unused-imports.json"
UNDO_FILE: str = "undo.json"
MAX_FILE_SIZE: int = 8 * 1024 * 1024
DEFAULT_WORKERS: int = 4
JOURNAL_KEEP: int = 10

DEFAULT_EXCLUDES: set[str] = {
    ".git",
    ".hg",
    ".svn",
    "pycache",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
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
    STATE_DIR,
}

TYPING_CALLS: set[str] = {
    "cast",
    "TypeVar",
    "ParamSpec",
    "TypeVarTuple",
    "NewType",
    "NamedTuple",
    "TypedDict",
    "TypeAliasType",
}

TRY_NODES: tuple[Any, ...] = (ast.Try, ast.TryStar)


# ============================================================
# Data structures
# ============================================================


@dataclass(frozen=True)
class Finding:
    lineno: int
    display: str
    bound: str
    fixable: bool
    reason: str | None = None


@dataclass(frozen=True)
class ImportPlan:
    lineno: int
    col: int
    drop_all: bool
    drop_names: frozenset[str]


@dataclass
class FileResult:
    path: str
    findings: list[Finding] = field(default_factory=list)
    error: str | None = None
    original: str | None = None
    modified_source: str | None = None
    diff: str | None = None
    encoding: str = "utf-8"
    sha256: str = ""
    modified: bool = False


@dataclass
class Summary:
    scanned: int = 0
    clean: int = 0
    affected: int = 0
    findings: int = 0
    removable: int = 0
    skipped: int = 0
    modified: int = 0
    errors: int = 0


@dataclass
class Config:
    mode: str = "dry"
    workers: int = DEFAULT_WORKERS
    max_file_size: int = MAX_FILE_SIZE
    include_init: bool = False
    scan_strings: bool = False
    show_diff: bool = False
    quiet: bool = False
    json_output: bool = False
    backup: str | None = None
    state_dir: str = STATE_DIR
    excludes: tuple[str, ...] = ()
    cache: bool = True
    verbose: bool = False


# ============================================================
# Output and colors
# ============================================================


class Style:
    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled

    def paint(self, text: str, code: str) -> str:
        if not self.enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def bold(self, text: str) -> str:
        return self.paint(text, "1")

    def red(self, text: str) -> str:
        return self.paint(text, "31")

    def green(self, text: str) -> str:
        return self.paint(text, "32")

    def yellow(self, text: str) -> str:
        return self.paint(text, "33")

    def cyan(self, text: str) -> str:
        return self.paint(text, "36")

    def dim(self, text: str) -> str:
        return self.paint(text, "2")


def setup_logging(debug: bool = False, log_file: Path | None = None) -> None:
    logger.remove()
    logger.add(
        sys.stderr,
        level="DEBUG" if debug else "INFO",
        format="<dim>{time:HH:mm:ss}</dim> | <level>{level:<8}</level> | <level>{message}</level>",
    )
    if log_file:
        logger.add(
            log_file,
            level="DEBUG",
            rotation="10 MB",
            encoding="utf-8",
        )


def get_style(enabled: bool = True) -> Style:
    return Style(enabled and sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb")


# ============================================================
# File utilities
# ============================================================


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.",
        dir=path.parent,
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def decode_source(data: bytes) -> tuple[str,]:
    encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    return data.decode(encoding), encoding


def make_diff(path: Path, old: str, new: str) -> str:
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )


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


# ============================================================
# AST analysis
# ============================================================


class UsageVisitor(ast.NodeVisitor):
    """Collect names referenced throughout a Python module."""

    def __init__(self, scan_strings: bool = False) -> None:
        self.used = set()
        self.scan_strings = scan_strings

    def add_text(self, text: str) -> None:
        try:
            tree = ast.parse(text.strip(), mode="eval")
            for node in ast.walk(tree):
                if isinstance(node, ast.Name):
                    self.used.add(node.id)
        except (SyntaxError, ValueError, RecursionError):
            self.used.update(re.findall(r"\b[A-Za-z_]\w*\b", text))

    def add_annotation(self, node: cst.CSTNode) -> None:
        if node is None:
            return
        for child in ast.walk(node):
            if isinstance(child, ast.Constant):
                if isinstance(child.value, str):
                    self.add_text(child.value)

    def visit_Name(self, node: cst.Name) -> None:
        if isinstance(node.ctx, (ast.Load, ast.Del)):
            self.used.add(node.id)

    def visit_Global(self, node: cst.Global) -> None:
        self.used.update(node.names)

    def visit_Nonlocal(self, node: cst.Nonlocal) -> None:
        self.used.update(node.names)

    def visit_arg(self, node: cst.CSTNode) -> None:
        self.add_annotation(node.annotation)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
        self.add_annotation(node.returns)
        self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_AnnAssign(self, node: cst.AnnAssign) -> None:
        self.add_annotation(node.annotation)
        self.generic_visit(node)

    def visit_Call(self, node: cst.Call) -> None:
        func = node.func
        target = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
        if target == "cast" and node.args:
            self.add_annotation(node.args[0])
        elif target in TYPING_CALLS:
            for arg in node.args:
                self.add_annotation(arg)
            for keyword in node.keywords:
                self.add_annotation(keyword.value)
        self.generic_visit(node)

    def visit_Constant(self, node: cst.Constant) -> None:
        if self.scan_strings and isinstance(node.value, str):
            self.used.update(re.findall(r"\b[A-Za-z_]\w*\b", node.value))


def collect_exports(tree: ast.AST):
    """Collect statically declared __all__ exports."""
    exports = set()
    for node in ast.walk(tree):
        targets = None
        value = None
        if isinstance(node, ast.Assign):
            targets = node.targets
            value = node.value
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
            value = node.value

        if targets is not None and value is not None:
            if any(isinstance(target, ast.Name) and target.id == "__all__" for target in targets):
                for child in ast.walk(value):
                    if isinstance(child, ast.Constant) and isinstance(child.value, str):
                        exports.add(child.value)

        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"append", "extend", "insert"}
        ):
            for arg in node.args:
                for child in ast.walk(arg):
                    if isinstance(child, ast.Constant) and isinstance(child.value, str):
                        exports.add(child.value)

    return exports


def build_parents(tree: ast.AST):
    parents = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[id(child)] = parent
    return parents


def inside_try(node: ast.AST, parents: dict[str, Any]) -> bool:
    parent = parents.get(id(node))
    while parent is not None:
        if isinstance(parent, TRY_NODES):
            return True
        parent = parents.get(id(parent))
    return False


def alias_binding(node: ast.AST, alias: Any):
    if alias.asname:
        return alias.asname
    if isinstance(node, ast.Import):
        return alias.name.split(".")[0]
    return alias.name


def import_display(node: ast.AST) -> str:
    if isinstance(node, ast.Import):
        parts = [f"{a.name} as {a.asname}" if a.asname else a.name for a in node.names]
        return "import " + ", ".join(parts)
    prefix = "." * node.level + (node.module or "")
    parts = [f"{a.name} as {a.asname}" if a.asname else a.name for a in node.names]
    return f"from {prefix} import {', '.join(parts)}"


def analyze_source(
    source: str,
    *,
    is_init: bool = False,
    scan_strings: bool = False,
) -> tuple[list[Any], list[Any]]:
    tree = ast.parse(source)
    visitor = UsageVisitor(scan_strings)
    visitor.visit(tree)
    used = visitor.used | collect_exports(tree)
    parents = build_parents(tree)
    lines = source.splitlines()
    findings = []
    plans = []

    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue

        display = import_display(node)

        if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
            findings.append(
                Finding(
                    node.lineno,
                    display,
                    "*",
                    False,
                    "wildcard import",
                )
            )
            continue

        end = node.end_lineno or node.lineno
        if any("noqa" in line.lower() for line in lines[node.lineno - 1 : end]):
            findings.append(
                Finding(
                    node.lineno,
                    display,
                    "",
                    False,
                    "marked with noqa",
                )
            )
            continue

        if inside_try(node, parents):
            findings.append(
                Finding(
                    node.lineno,
                    display,
                    "",
                    False,
                    "inside try/except",
                )
            )
            continue

        if is_init and isinstance(node, ast.ImportFrom) and node.level > 0:
            findings.append(
                Finding(
                    node.lineno,
                    display,
                    "",
                    False,
                    "relative re-export in __init__.py",
                )
            )
            continue

        unused = [alias for alias in node.names if alias_binding(node, alias) not in used]

        if not unused:
            continue

        drop_names = frozenset(alias_binding(node, alias) for alias in unused)

        plans.append(
            ImportPlan(
                lineno=node.lineno,
                col=node.col_offset,
                drop_all=len(unused) == len(node.names),
                drop_names=drop_names,
            )
        )

        for alias in unused:
            findings.append(
                Finding(
                    node.lineno,
                    display,
                    alias_binding(node, alias),
                    True,
                )
            )

    findings.sort(key=lambda item: (item.lineno, item.bound))
    return findings, plans


# ============================================================
# LibCST transformations
# ============================================================


def cst_binding(alias: Any, is_import: bool):
    if alias.asname:
        return alias.asname.name.value
    node = alias.name
    if is_import:
        while isinstance(node, cst.Attribute):
            node = node.value
    return node.value if isinstance(node, cst.Name) else ""


class ImportRemover(cst.CSTTransformer):
    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, plans: Iterable[Any]) -> None:
        self.plans = {(p.lineno, p.col): p for p in plans}
        self.pending = set(self.plans)

    def match(self, node: cst.CSTNode):
        position = self.get_metadata(
            PositionProvider,
            node,
        )
        key = (
            position.start.line,
            position.start.column,
        )
        plan = self.plans.get(key)
        if plan:
            self.pending.discard(key)
        return plan

    def leave_Import(self, original: Any, updated: Any) -> cst.CSTNode:
        plan = self.match(original)
        if plan is None:
            return updated
        if plan.drop_all:
            return cst.RemoveFromParent()
        kept = [alias for alias in updated.names if cst_binding(alias, True) not in plan.drop_names]
        if not kept:
            return cst.RemoveFromParent()
        return updated.with_changes(names=kept)

    def leave_ImportFrom(self, original: Any, updated: Any) -> cst.CSTNode:
        plan = self.match(original)
        if plan is None or isinstance(updated.names, cst.ImportStar):
            return updated
        if plan.drop_all:
            return cst.RemoveFromParent()
        names = list(updated.names)
        kept = [alias for alias in names if cst_binding(alias, False) not in plan.drop_names]
        if not kept:
            return cst.RemoveFromParent()
        if not isinstance(updated.lpar, cst.LeftParen):
            last = kept[-1]
            if last.comma is not cst.MaybeSentinel.DEFAULT:
                kept[-1] = last.with_changes(comma=cst.MaybeSentinel.DEFAULT)
        elif len(kept) < len(names):
            kept[-1] = kept[-1].with_changes(comma=names[-1].comma)
        return updated.with_changes(names=kept)


def transform_source(source: str, plans: Any):
    try:
        module = cst.parse_module(source)
        remover = ImportRemover(plans)
        transformed = MetadataWrapper(module).visit(remover)
        if remover.pending:
            logger.warning(
                "{} import transformation(s) did not match",
                len(remover.pending),
            )
        result = transformed.code
        if result == source:
            return None, "No changes produced"
        return result, None
    except Exception as exc:
        return None, f"Transformation failed: {exc}"


def validate_source(source: str, is_init: bool, scan_strings: Any) -> str | None:
    try:
        compile(source, "<transformed>", "exec")
        findings, _ = analyze_source(
            source,
            is_init=is_init,
            scan_strings=scan_strings,
        )
        remaining = [item for item in findings if item.fixable]
        if remaining:
            return f"{len(remaining)} unused import(s) remain"
        return None
    except Exception as exc:
        return f"Validation failed: {exc}"


# ============================================================
# File discovery
# ============================================================


def excluded(path: Path, root: Path, patterns: Iterable[Any]) -> bool:
    relative = path.relative_to(root).as_posix()
    parts = relative.split("/")
    for pattern in patterns:
        if pattern in parts:
            return True
        if fnmatch.fnmatchcase(relative, pattern):
            return True
        if any(fnmatch.fnmatchcase(part, pattern) for part in parts):
            return True
    return False


def discover_files(targets: list[Any], patterns: Any):
    seen = set()
    for target in targets:
        if target.is_file():
            if target.suffix != ".py":
                continue
            key = str(target.resolve())
            if key not in seen:
                seen.add(key)
                yield target
            continue
        if not target.is_dir():
            logger.error("Target does not exist: {}", target)
            continue
        for directory, dirs, filenames in os.walk(target):
            current = Path(directory)
            dirs[:] = sorted(
                name
                for name in dirs
                if not excluded(
                    current / name,
                    target,
                    patterns,
                )
            )
            for filename in sorted(filenames):
                if not filename.endswith(".py"):
                    continue
                path = current / filename
                if excluded(path, target, patterns):
                    continue
                key = str(path.resolve())
                if key not in seen:
                    seen.add(key)
                    yield path


# ============================================================
# File processing
# ============================================================


def process_file(path: Path, cfg: Any) -> FileResult:
    result = FileResult(path=str(path))
    try:
        stats = path.stat()
        if stats.st_size > cfg.max_file_size:
            raise ValueError("File exceeds maximum size")

        data = path.read_bytes()
        source, encoding = decode_source(data)
        result.original = source
        result.encoding = encoding
        result.sha256 = sha256(data)

        is_init = path.name == "__init__.py"
        if is_init and not cfg.include_init:
            return result

        findings, plans = analyze_source(
            source,
            is_init=is_init,
            scan_strings=cfg.scan_strings,
        )
        result.findings = findings

        if not plans:
            return result

        new_source, error = transform_source(
            source,
            plans,
        )
        if error or new_source is None:
            raise ValueError(error or "Transformation failed")

        error = validate_source(
            new_source,
            is_init,
            cfg.scan_strings,
        )
        if error:
            raise ValueError(error)

        result.modified_source = new_source
        result.diff = make_diff(
            str(path),
            source,
            new_source,
        )

    except Exception as exc:
        result.error = str(exc)

    return result


# ============================================================
# Persistent cache
# ============================================================


class AnalysisCache:
    VERSION = 1

    def __init__(self, path: Path) -> None:
        self.path = path
        self.entries = {}
        self.dirty = False

        if not path or not path.is_file():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("version") == self.VERSION:
                self.entries = payload.get("entries", {})
        except (OSError, ValueError):
            logger.warning("Ignoring invalid cache")

    def lookup(self, path: Path) -> list[Finding] | None:
        raw = self.entries.get(str(path))
        if not raw:
            return None
        try:
            stats = path.stat()
            if raw["mtime_ns"] == stats.st_mtime_ns and raw["size"] == stats.st_size:
                return [Finding(**item) for item in raw["findings"]]
            if sha256_file(path) == raw["sha256"]:
                raw["mtime_ns"] = stats.st_mtime_ns
                raw["size"] = stats.st_size
                self.dirty = True
                return [Finding(**item) for item in raw["findings"]]
        except (OSError, KeyError, ValueError):
            pass
        return None

    def store(self, path: Path, result: Any) -> None:
        try:
            stats = path.stat()
            self.entries[str(path)] = {
                "sha256": result.sha256,
                "mtime_ns": stats.st_mtime_ns,
                "size": stats.st_size,
                "findings": [asdict(item) for item in result.findings],
            }
            self.dirty = True
        except OSError:
            pass

    def save(self) -> None:
        if not self.path or not self.dirty:
            return

        self.entries = {key: value for key, value in self.entries.items() if Path(key).exists()}
        payload = {
            "version": self.VERSION,
            "entries": self.entries,
        }
        try:
            atomic_write(
                self.path,
                json.dumps(payload, indent=2).encode(),
            )
            self.dirty = False
        except OSError as exc:
            logger.warning("Cache save failed: {}", exc)


# ============================================================
# Backups and undo
# ============================================================


class UndoJournal:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.sessions = []
        if path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                self.sessions = payload.get("sessions", [])
            except (OSError, ValueError):
                logger.warning("Ignoring invalid undo journal")

    def save(self) -> None:
        if not self.sessions:
            self.path.unlink(missing_ok=True)
            return
        atomic_write(
            self.path,
            json.dumps(
                {"sessions": self.sessions},
                indent=2,
            ).encode(),
        )

    def record(self, records: list[Any]) -> None:
        self.sessions.append({
            "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "files": records,
        })
        self.sessions = self.sessions[-JOURNAL_KEEP:]
        self.save()


def apply_results(results: list[Any], cfg: Any, cache: dict[str, Any]):
    journal = UndoJournal(Path(cfg.state_dir) / UNDO_FILE)
    records = []
    backup_root = None
    if cfg.backup is not None:
        base = Path(cfg.backup) if cfg.backup else Path(cfg.state_dir) / "backup"
        import time

        backup_root = base / time.strftime("%Y%m%d-%H%M%S")

    for result in results:
        if result.error or result.modified_source is None:
            continue
        path = Path(result.path)
        try:
            original = path.read_bytes()
            if sha256(original) != result.sha256:
                raise RuntimeError("File changed after analysis; refusing to overwrite")
            new_bytes = result.modified_source.encode(result.encoding)

            if backup_root:
                relative = (
                    path.resolve().relative_to(Path.cwd().resolve())
                    if path.resolve().is_relative_to(Path.cwd().resolve())
                    else Path(path.name)
                )
                backup_path = backup_root / relative
                backup_path.parent.mkdir(
                    parents=True,
                    exist_ok=True,
                )
                shutil.copy2(path, backup_path)

            atomic_write(path, new_bytes)

            records.append({
                "path": str(path),
                "original_b64": base64.b64encode(original).decode("ascii"),
                "original_sha": sha256(original),
                "new_sha": sha256(new_bytes),
            })

            result.modified = True
            cache.store(path, result)
            logger.info("Modified {}", path)

        except Exception as exc:
            result.error = str(exc)
            logger.error("{}: {}", path, exc)

    if records:
        journal.record(records)

    return records


def undo(cfg: Any, cache: dict[str, Any]) -> int:
    journal = UndoJournal(Path(cfg.state_dir) / UNDO_FILE)
    if not journal.sessions:
        logger.warning("Nothing to undo")
        return 1

    session = journal.sessions[-1]
    restored = 0
    skipped = 0
    failed = 0
    remaining = []

    for record in session["files"]:
        path = Path(record["path"])
        try:
            if not path.is_file():
                skipped += 1
                continue
            current_sha = sha256_file(path)
            if current_sha == record["original_sha"]:
                skipped += 1
                continue
            if current_sha != record["new_sha"]:
                skipped += 1
                remaining.append(record)
                continue

            original = base64.b64decode(record["original_b64"])
            atomic_write(path, original)
            restored += 1

            cache.entries.pop(str(path), None)
            cache.dirty = True
            logger.info("Restored {}", path)
        except Exception as exc:
            failed += 1
            remaining.append(record)
            logger.error("Undo failed for {}: {}", path, exc)

    if remaining:
        session["files"] = remaining
        journal.save()
    else:
        journal.sessions.pop()
        journal.save()

    cache.save()
    print(f"Undo: {restored} restored, {skipped} skipped, {failed} failed")
    return 2 if failed else (0 if restored or skipped else 1)


# ============================================================
# Reporting
# ============================================================


def report_result(result: Any, summary: Any, style: Any, cfg: Any) -> None:
    summary.scanned += 1

    if result.error:
        summary.errors += 1
        print(style.red(f"ERROR {result.path}: {result.error}"))
        return

    fixable = [item for item in result.findings if item.fixable]
    skipped = [item for item in result.findings if not item.fixable]

    summary.findings += len(result.findings)
    summary.removable += len(fixable)
    summary.skipped += len(skipped)

    if not result.findings:
        summary.clean += 1
        if not cfg.quiet:
            print(style.dim(f"+ {result.path} (clean)"))
        return

    summary.affected += 1

    if cfg.quiet or cfg.json_output:
        return

    print(style.bold(result.path))
    for item in result.findings:
        if item.fixable:
            detail = style.red(f"remove '{item.bound}'")
        else:
            detail = style.yellow(f"skipped: {item.reason}")
        print(f"  line {item.lineno:>5} {item.display} {detail}")

    if cfg.show_diff and result.diff:
        print_diff(result.diff, style)


def print_summary(summary: Any, cfg: Any, style: Any) -> None:
    print()
    print(style.bold("Summary"))
    rows = [
        ("Files scanned", summary.scanned),
        ("Clean files", summary.clean),
        ("Files with findings", summary.affected),
        ("Unused imports found", summary.findings),
        ("Removable imports", summary.removable),
        ("Informational findings", summary.skipped),
    ]
    if cfg.mode == "apply":
        rows.append(("Files modified", summary.modified))
    rows.append(("Errors", summary.errors))

    for label, value in rows:
        print(f"  {label:<28} {value:>6}")


def json_report(results: list[Any], summary: Any) -> str:
    return json.dumps(
        {
            "version": VERSION,
            "files_scanned": summary.scanned,
            "files_with_findings": summary.affected,
            "unused_imports": summary.findings,
            "removable_imports": summary.removable,
            "informational_findings": summary.skipped,
            "files_modified": summary.modified,
            "errors": summary.errors,
            "details": [
                {
                    "path": item.path,
                    "findings": [asdict(finding) for finding in item.findings],
                    "modified": item.modified,
                    "error": item.error,
                }
                for item in results
            ],
        },
        indent=2,
    )


# ============================================================
# Scanner
# ============================================================


def scan(cfg: Any, targets: list[Any]) -> int:
    style = get_style()
    files = sorted(discover_files(targets, cfg.excludes))
    if not files:
        logger.error("No Python files found")
        return 2

    cache = AnalysisCache(Path(cfg.state_dir) / CACHE_FILE if cfg.cache else None)

    results = []
    pending = []

    for path in files:
        findings = cache.lookup(path) if cfg.cache else None
        if findings is not None and cfg.mode != "apply":
            results.append(
                FileResult(
                    path=str(path),
                    findings=findings,
                )
            )
        else:
            pending.append(path)

    logger.info(
        "Scanning {} files; {} cached; {} pending",
        len(files),
        len(results),
        len(pending),
    )

    with ThreadPoolExecutor(max_workers=cfg.workers) as executor:
        futures = {executor.submit(process_file, path, cfg): path for path in pending}
        for future in as_completed(futures):
            path = futures[future]
            try:
                result = future.result()
            except Exception as exc:
                result = FileResult(
                    path=str(path),
                    error=str(exc),
                )
            results.append(result)
            if cfg.cache and not result.error:
                cache.store(path, result)

    results.sort(key=lambda item: item.path)

    summary = Summary()
    for result in results:
        report_result(
            result,
            summary,
            style,
            cfg,
        )

    if cfg.mode == "apply":
        records = apply_results(
            results,
            cfg,
            cache,
        )
        summary.modified = len(records)
        summary.errors = sum(1 for result in results if result.error)

    cache.save()

    if cfg.json_output:
        print(json_report(results, summary))
    else:
        print_summary(summary, cfg, style)

    if summary.errors:
        return 2
    if cfg.mode == "check" and summary.removable:
        return 1
    return 0


# ============================================================
# CLI
# ============================================================


def build_parser():
    parser = argparse.ArgumentParser(
        prog="unused-imports",
        description=("Detect and safely remove unused Python imports."),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        metavar="PATH",
    )

    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "-d",
        "--dry-run",
        dest="mode",
        action="store_const",
        const="dry",
    )
    modes.add_argument(
        "-w",
        "--write",
        dest="mode",
        action="store_const",
        const="apply",
    )
    modes.add_argument(
        "-c",
        "--check",
        dest="mode",
        action="store_const",
        const="check",
    )
    modes.add_argument(
        "-u",
        "--undo",
        dest="mode",
        action="store_const",
        const="undo",
    )
    parser.set_defaults(mode="dry")

    parser.add_argument(
        "--diff",
        action="store_true",
    )
    parser.add_argument(
        "--backup",
        nargs="?",
        const="",
        default=None,
        metavar="DIR",
    )
    parser.add_argument(
        "-j",
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
    )
    parser.add_argument(
        "-m",
        "--max-file-size",
        type=int,
        default=MAX_FILE_SIZE,
    )
    parser.add_argument(
        "-x",
        "--exclude",
        action="append",
        default=[],
    )
    parser.add_argument(
        "--no-default-excludes",
        action="store_true",
    )
    parser.add_argument(
        "--include-init",
        action="store_true",
    )
    parser.add_argument(
        "--scan-strings",
        action="store_true",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
    )
    parser.add_argument(
        "--state-dir",
        default=STATE_DIR,
    )
    parser.add_argument(
        "--json",
        action="store_true",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
    )
    parser.add_argument(
        "--log-file",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )

    return parser


def main(argv: list[str] | None = None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.workers < 1:
        parser.error("--workers must be >= 1")
    if args.max_file_size < 1:
        parser.error("--max-file-size must be positive")
    if args.backup is not None and args.mode != "apply":
        parser.error("--backup requires --apply")

    excludes = tuple(args.exclude) if args.no_default_excludes else tuple(DEFAULT_EXCLUDES) + tuple(args.exclude)

    cfg = Config(
        mode=args.mode,
        workers=args.workers,
        max_file_size=args.max_file_size,
        include_init=args.include_init,
        scan_strings=args.scan_strings,
        show_diff=args.diff or args.mode == "dry",
        quiet=args.quiet,
        json_output=args.json,
        backup=args.backup,
        state_dir=os.path.abspath(args.state_dir),
        excludes=excludes,
        cache=not args.no_cache,
        verbose=args.verbose,
    )

    setup_logging(
        args.debug,
        args.log_file,
    )

    cache = AnalysisCache(Path(cfg.state_dir) / CACHE_FILE if cfg.cache else None)

    if cfg.mode == "undo":
        return undo(cfg, cache)

    targets = []
    for raw in args.paths:
        path = Path(raw).resolve()
        if not path.exists():
            logger.error("Path does not exist: {}", raw)
            continue
        targets.append(path)

    if not targets:
        return 2

    try:
        return scan(cfg, targets)
    except KeyboardInterrupt:
        logger.error("Interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
