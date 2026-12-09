#!/data/data/com.termux/files/usr/bin/env python

"""unused-imports - find and remove unused imports from Python source files.

A consolidated rewrite of four prototype scripts (afk.py, afk2.py, afkco.py,
afkx.py) with one goal: safely remove unused imports, fast.

How it works
------------
1.  Discovery: pathlib ``Path.walk`` (generator style) collects ``*.py`` files,
    honoring default and user exclude globs. Without arguments the current
    directory is scanned.
2.  Analysis: each file is parsed once with the fast stdlib ``ast`` module.
    Bound names are matched against every "load" of a name, string annotations
    (``x: "Path"``, ``cast("T", v)``, ``TypeVar("T", bound="U")``, ...),
    ``__all__`` entries, ``global``/``nonlocal`` and ``del`` statements.
3.  Transformation: files that contain removable imports are parsed with
    ``libcst`` (lossless, comment/formatting preserving) and the offending
    aliases or whole statements are removed. ``ast`` byte-offset columns are
    converted to codepoints so both trees agree on positions.
4.  Validation: rewritten code must ``compile()`` and must re-analyze as
    "no removable imports left" (idempotency check) before anything is
    written. Files are written atomically with mode preservation.
5.  Parallelism: analysis runs in a ``multiprocessing.Pool.imap_unordered``
    stream with 4 workers by default (``-j`` to change).

Safety rules (never removed)
----------------------------
* ``from __future__ import ...`` and ``import *`` statements.
* imports inside ``try``/``except`` blocks (optional-dependency pattern).
* lines marked with ``# noqa``.
* relative re-exports in ``__init__.py`` (the whole file is skipped unless
  ``--include-init`` is given).
* a name listed in ``__all__`` or referenced from any string annotation.

Removal that would empty an indented block (``if``/``def``/``with`` body with
a single unused import) inserts ``pass`` instead of breaking the file.

Modes
-----
default   dry-run: full report plus colored diff preview, writes nothing.
--apply   validated in-place edit; records an undo journal; ``--backup``
          additionally copies originals aside before modifying.
--check   CI gate: report only; exit 1 when removable unused imports exist.
--undo    revert the most recent ``--apply`` session.

State files (disable cache with --no-cache, relocate with --state-dir)
----------------------------------------------------------------------
``.unused-imports/cache.json``   analysis cache (sha256 + mtime keyed).
``.unused-imports/undo.json``    undo journal (original file contents).

Exit codes: 0 ok, 1 ``--check`` found removable imports (or nothing to undo),
2 errors (unreadable/invalid file, write failure, no targets), 130 aborted.
"""

from __future__ import annotations

import argparse
import ast
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Sequence

import libcst as cst
from libcst.metadata import PositionProvider


VERSION: str = "1.0.0"
STATE_DIR_NAME: str = ".unused-imports"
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
    STATE_DIR_NAME,
)

STR_TYPING_CALLS: frozenset[str] = frozenset({
    "cast",
    "TypeVar",
    "ParamSpec",
    "TypeVarTuple",
    "NewType",
    "NamedTuple",
    "TypedDict",
    "TypeAliasType",
})

TRY_NODES: tuple[type[ast.stmt], ...] = (ast.Try, ast.TryStar)

_EPILOG: str = """
examples:
  %(prog)s                        dry-run on the current directory (preview + diff)
  %(prog)s src/ app.py            report unused imports in a tree and in one file
  %(prog)s src/                   colored diff preview of the proposed rewrites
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


class Style:
    """ANSI styling that degrades to plain text when disabled."""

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


def color_enabled(mode: str) -> bool:
    """Resolve the --color setting against the environment and stdout."""
    import os

    if mode == "always":
        return True
    if mode == "never":
        return False
    if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb":
        return False
    return sys.stdout.isatty()


def setup_logging(level: str, log_file: str | None) -> None:
    """Configure loguru: colored stderr sink plus an optional file sink."""
    from loguru import logger

    logger.remove()
    logger.add(
        sys.stderr,
        level=level,
        format="<dim>{time:HH:mm:ss}</dim> | <level>{level:<8}</level> | <level>{message}</level>",
    )
    if log_file:
        logger.add(log_file, level="DEBUG", rotation="10 MB", encoding="utf-8")


def display_path(path: str | Path) -> str:
    """Show paths relative to the CWD when possible for compact output."""
    try:
        return str(Path(path).relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def print_diff(diff: str, style: Style) -> None:
    """Print a unified diff with colored +/-/@ lines."""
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
    """Unified diff of the proposed rewrite, keyed by the display path."""
    import difflib

    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{display}",
            tofile=f"b/{display}",
        )
    )


# --------------------------------------------------------------------------- #
# Small shared utilities
# --------------------------------------------------------------------------- #


def sha256_file(path: Path) -> str:
    """SHA-256 of a file, read in chunks (used by the cache on slow paths)."""
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def decode_source(data: bytes) -> tuple[str, str]:
    """Decode source bytes honoring BOM/PEP 263 encoding declarations."""
    import io
    import tokenize

    encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    return data.decode(encoding), encoding


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class Finding:
    """One unused (or deliberately skipped) import binding."""

    lineno: int
    display: str
    bound: str
    fixable: bool
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Plan:
    """Transformation plan for one import statement.

    Keyed by ``(lineno, codepoint column)`` of the ``import`` keyword.
    ``drop_all`` removes the statement, ``drop_names`` prunes aliases whose
    bound name is listed. ``sole`` marks statements that are the only member
    of an indented block; removal then inserts ``pass`` instead.
    """

    drop_all: bool
    drop_names: frozenset[str]
    sole: bool


@dataclass(slots=True)
class Analysis:
    findings: list[Finding] = field(default_factory=list)
    plans: dict[tuple[int, int], Plan] = field(default_factory=dict)

    @property
    def removable(self) -> int:
        return sum(1 for item in self.findings if item.fixable)


@dataclass(slots=True)
class FileResult:
    """Per-file outcome produced by a worker (picklable)."""

    path: str
    error: str | None = None
    findings: list[Finding] = field(default_factory=list)
    new_source: str | None = None
    diff: str | None = None
    encoding: str = "utf-8"
    sha: str = ""
    mtime_ns: int = 0
    size: int = 0
    is_init: bool = False
    skipped_init: bool = False


@dataclass(slots=True)
class Totals:
    scanned: int = 0
    clean: int = 0
    with_issues: int = 0
    found: int = 0
    removable: int = 0
    skipped: int = 0
    modified: int = 0
    errors: int = 0
    init_skipped: int = 0
    to_modify: int = 0


@dataclass(frozen=True, slots=True)
class Config:
    """Immutable run configuration shared with worker processes."""

    mode: str = "dry"  # dry | apply | check | undo
    excludes: tuple[str, ...] = ()
    include_init: bool = False
    scan_strings: bool = False
    show_diff: bool = False
    quiet: bool = False
    color: str = "auto"
    workers: int = DEFAULT_WORKERS
    max_file_size: int = DEFAULT_MAX_FILE_BYTES
    state_dir: str = STATE_DIR_NAME
    cache_enabled: bool = True
    backup: str | None = None
    log_file: str | None = None
    log_level: str = "INFO"


# --------------------------------------------------------------------------- #
# Analysis (stdlib ast - fast path)
# --------------------------------------------------------------------------- #


class _UsageVisitor(ast.NodeVisitor):
    """Collect every identifier that a human (or mypy) could consider used.

    Covers plain ``Load``/``Del`` name loads, ``global``/``nonlocal`` declares,
    string annotations in annotation slots (``x: "T"``, ``-> "R"``,
    ``Annotated[...]``), typing helpers that accept string type names
    (``cast``, ``TypeVar``, ``TypedDict``, ...), and - with ``scan_strings`` -
    every identifier inside any string literal (maximally conservative mode).
    """

    __slots__ = ("scan_strings", "used")

    def __init__(self, scan_strings: bool) -> None:
        self.scan_strings = scan_strings
        self.used: set[str] = set()

    def add_string_annotation(self, node: ast.AST | None) -> None:
        """Extract identifiers from every string constant inside *node*."""
        if node is None:
            return
        for child in ast.walk(node):
            if isinstance(child, ast.Constant) and isinstance(child.value, str):
                self.add_expression_text(child.value)

    def add_expression_text(self, text: str) -> None:
        """Parse *text* as an expression to collect names; regex fallback."""
        import re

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

    def visit_arg(self, node: ast.arg) -> None:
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
        import re

        if self.scan_strings and isinstance(node.value, str):
            self.used.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", node.value))
        self.generic_visit(node)


def _collect_exports(tree: ast.AST) -> set[str]:
    """Names re-exported via ``__all__`` (assignment, augmented, or methods)."""
    exports: set[str] = set()
    for node in ast.walk(tree):
        targets: tuple[ast.expr, ...] | None = None
        value: ast.expr | None = None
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


def _build_parents(tree: ast.AST) -> dict[int, ast.AST]:
    parents: dict[int, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[id(child)] = parent
    return parents


def _inside_try(node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    current = parents.get(id(node))
    while current is not None:
        if isinstance(current, TRY_NODES):
            return True
        current = parents.get(id(current))
    return False


def _containing_body(node: ast.AST, parents: dict[int, ast.AST]) -> list[ast.stmt] | None:
    """The statement list (body/orelse/finalbody/handlers...) holding *node*."""
    parent = parents.get(id(node))
    if parent is None:
        return None
    for _, value in ast.iter_fields(parent):
        if isinstance(value, list) and any(item is node for item in value):
            return value
    return None


def _is_sole_statement(node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    """True when removing *node* would leave its (non-module) block empty.

    Applies to any parent that owns a statement list (``if``/``for``/``def``
    bodies, ``except`` handlers, ``match_case`` bodies, ...); module-level
    statements never need a ``pass`` placeholder.
    """
    parent = parents.get(id(node))
    if parent is None or isinstance(parent, ast.Module):
        return False
    body = _containing_body(node, parents)
    return body is not None and len(body) == 1


def _import_display(node: ast.Import | ast.ImportFrom) -> str:
    """Canonical single-line rendering used in reports and diffs headers."""
    parts: list[str] = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            parts.append(alias.name if not alias.asname else f"{alias.name} as {alias.asname}")
        return "import " + ", ".join(parts)
    prefix = "." * node.level + (node.module or "")
    for alias in node.names:
        name = "*" if alias.name == "*" else alias.name
        parts.append(name if not alias.asname else f"{name} as {alias.asname}")
    return f"from {prefix} import {', '.join(parts)}"


def _alias_bound(node: ast.Import | ast.ImportFrom, alias: ast.alias) -> str:
    """The name an import alias binds in the current namespace."""
    if alias.asname:
        return alias.asname
    if isinstance(node, ast.Import):
        return alias.name.split(".")[0]
    return alias.name


def _line_texts(source: str) -> list[str]:
    """Line table matching the tokenizer's notion of a line (\\r aware)."""
    import io

    return io.StringIO(source, newline="").readlines()


def _codepoint_column(line: str, byte_offset: int) -> int:
    """ast columns are UTF-8 byte offsets; libcst counts codepoints."""
    return len(line.encode("utf-8")[:byte_offset].decode("utf-8", errors="ignore"))


def _has_noqa(line_texts: list[str], node: ast.Import | ast.ImportFrom) -> bool:
    end = node.end_lineno or node.lineno
    return any("noqa" in line.lower() for line in line_texts[node.lineno - 1 : end])


def analyze_source(source: str, *, is_init: bool, scan_strings: bool) -> Analysis:
    """Analyze *source* and return findings plus libcst transformation plans.

    Raises SyntaxError/ValueError/RecursionError on unparsable input.
    """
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
            continue  # never report or remove __future__ imports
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
        line = line_texts[node.lineno - 1]
        key = (node.lineno, _codepoint_column(line, node.col_offset))
        analysis.plans[key] = Plan(drop_all=drop_all, drop_names=drop_names, sole=sole)
        for alias in unused:
            bound = _alias_bound(node, alias)
            analysis.findings.append(Finding(node.lineno, display, bound, True, None))
    analysis.findings.sort(key=lambda item: item.lineno)
    return analysis


def _alias_display(node: ast.Import | ast.ImportFrom, alias: ast.alias) -> str:
    """Per-alias display such as ``os.path`` or ``Path as PathLike``."""
    if isinstance(node, ast.Import):
        base = alias.name
    else:
        base = "." * node.level + (node.module + "." if node.module else "") + alias.name
    return f"{base} as {alias.asname}" if alias.asname else base


# --------------------------------------------------------------------------- #
# Transformation (libcst - lossless rewrites)
# --------------------------------------------------------------------------- #


def _cst_alias_bound(alias: cst.ImportAlias) -> str:
    """Bound name of a libcst import alias (root of dotted names)."""
    if alias.asname is not None:
        name = alias.asname.name
        return name.value if isinstance(name, cst.Name) else ""
    node: cst.CSTNode = alias.name
    while isinstance(node, cst.Attribute):
        node = node.value
    return node.value if isinstance(node, cst.Name) else ""


def _fix_trailing_comma(kept: list[cst.ImportAlias], *, parenthesized: bool) -> list[cst.ImportAlias]:
    """Drop the trailing comma libcst would keep on unparenthesized lines.

    ``from x import a, b`` -> prune ``a`` renders ``from x import b,`` unless
    the last kept alias loses its comma. Parenthesized imports keep theirs.
    """
    if parenthesized or not kept:
        return kept
    last = kept[-1]
    if last.comma is not cst.MaybeSentinel.DEFAULT:
        kept[-1] = last.with_changes(comma=cst.MaybeSentinel.DEFAULT)
    return kept


class _ImportRemover(cst.CSTTransformer):
    """Apply ast-derived plans to the lossless libcst tree.

    Statements are matched by the ``(line, column)`` of their ``import``
    keyword. libcst counts columns in codepoints while ast uses UTF-8 byte
    offsets, so the analysis pre-converts ast columns to codepoints.
    """

    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, plans: dict[tuple[int, int], Plan]) -> None:
        self._plans = plans
        self._pending: set[tuple[int, int]] = set(plans)
        self._sole_drop = False
        self._dropped_here = False

    @property
    def unmatched(self) -> int:
        return len(self._pending)

    def on_visit_SimpleStatementLine(self, node: cst.SimpleStatementLine) -> bool | None:
        self._sole_drop = False
        self._dropped_here = False
        return None

    def _match(self, original_node: cst.CSTNode) -> Plan | None:
        position = self.get_metadata(PositionProvider, original_node)
        key = (position.start.line, position.start.column)
        plan = self._plans.get(key)
        if plan is not None:
            self._pending.discard(key)
        return plan

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import) -> cst.Import | cst.RemovalSentinel:
        plan = self._match(original_node)
        if plan is None:
            return updated_node
        if plan.drop_all:
            self._sole_drop = plan.sole
            self._dropped_here = True
            return cst.RemoveFromParent()
        kept = [alias for alias in updated_node.names if _cst_alias_bound(alias) not in plan.drop_names]
        if not kept:  # defensive: same bound name on every alias
            self._sole_drop = plan.sole
            self._dropped_here = True
            return cst.RemoveFromParent()
        return updated_node.with_changes(names=_fix_trailing_comma(kept, parenthesized=False))

    def leave_ImportFrom(
        self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom
    ) -> cst.ImportFrom | cst.RemovalSentinel:
        plan = self._match(original_node)
        if plan is None or isinstance(updated_node.names, cst.ImportStar):
            return updated_node
        if plan.drop_all:
            self._sole_drop = plan.sole
            self._dropped_here = True
            return cst.RemoveFromParent()
        names = list(updated_node.names)
        kept = [alias for alias in names if _cst_alias_bound(alias) not in plan.drop_names]
        if not kept:  # defensive
            self._sole_drop = plan.sole
            self._dropped_here = True
            return cst.RemoveFromParent()
        parenthesized = isinstance(updated_node.lpar, cst.LeftParen)
        if len(kept) < len(names) and kept[-1] is not names[-1]:
            # The original last alias carried the whitespace that owns the
            # line break before the closing parenthesis; when it is dropped
            # that whitespace must move to the new last alias, otherwise the
            # closing paren inherits the dropped line's indentation.
            kept[-1] = kept[-1].with_changes(comma=names[-1].comma)
        return updated_node.with_changes(names=_fix_trailing_comma(kept, parenthesized=parenthesized))

    def leave_SimpleStatementLine(
        self, original_node: cst.SimpleStatementLine, updated_node: cst.SimpleStatementLine
    ) -> cst.SimpleStatementLine | cst.RemovalSentinel:
        body = updated_node.body
        if not body:
            if self._sole_drop:
                # The statement was the only member of an indented block; keep
                # the block (and any trailing comment) valid with a ``pass``.
                return updated_node.with_changes(body=[cst.Pass()])
            return cst.RemoveFromParent()
        if self._dropped_here:
            # ``import sys; import os`` -> ``import sys;`` is valid but noisy;
            # strip the semicolon that the now-last statement no longer needs.
            last = body[-1]
            body = [*body[:-1], last.with_changes(semicolon=cst.MaybeSentinel.DEFAULT)]
        return updated_node.with_changes(body=body)


def transform_source(source: str, plans: dict[tuple[int, int], Plan]) -> tuple[str | None, str | None]:
    """Apply *plans* losslessly; returns (new_source, error)."""
    from libcst.metadata import MetadataWrapper
    from loguru import logger

    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        return None, f"libcst could not parse file: {exc}"
    remover = _ImportRemover(plans)
    new_module = MetadataWrapper(module).visit(remover)
    if remover.unmatched:
        logger.warning(
            "{} plan(s) did not match an import statement; leaving them untouched",
            remover.unmatched,
        )
    new_source = new_module.code
    if new_source == source:
        return None, "transformation produced no changes"
    return new_source, None


def validate_result(new_source: str, *, is_init: bool, scan_strings: bool) -> str | None:
    """Validate transformed code before it may touch the disk.

    The new source must compile, and re-running the analyzer must report zero
    removable imports (idempotency). Any failure means the file is left
    untouched and the problem is logged.
    """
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


# --------------------------------------------------------------------------- #
# Filesystem discovery (pathlib, generator style)
# --------------------------------------------------------------------------- #


def _is_excluded(rel_posix: str, name: str, excludes: tuple[str, ...]) -> bool:
    """Match a path against excludes by component, name, and glob pattern."""
    import fnmatch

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


def _walk_error(exc: OSError) -> None:
    from loguru import logger

    logger.warning("walk error: {}", exc)


def iter_python_files(targets: Sequence[Path], cfg: Config) -> Iterator[Path]:
    """Yield candidate ``*.py`` files for the given targets.

    Directories are walked with ``Path.walk`` (generator, symlink-safe, with
    in-place pruning of excluded directories). Explicitly passed files bypass
    exclude filtering and are accepted even without a ``.py`` suffix warning
    only. Files are deduplicated across overlapping targets.
    """
    from loguru import logger

    seen: set[str] = set()

    def dedupe(path: Path) -> Path | None:
        import os

        key = os.path.normpath(os.path.abspath(str(path)))
        if key in seen:
            return None
        seen.add(key)
        return path

    for target in targets:
        try:
            if target.is_file():
                if target.suffix != ".py":
                    logger.warning("not a Python file, skipping: {}", display_path(target))
                    continue
                unique = dedupe(target)
                if unique is not None:
                    yield unique
                continue
            if not target.is_dir():
                logger.error("target not found: {}", target)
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
            logger.error("cannot access {}: {}", target, exc)


# --------------------------------------------------------------------------- #
# Analysis cache
# --------------------------------------------------------------------------- #


def _finding_from_json(raw: dict[str, Any]) -> Finding:
    return Finding(
        lineno=raw["lineno"],
        display=raw["display"],
        bound=raw["bound"],
        fixable=raw["fixable"],
        reason=raw.get("reason"),
    )


def _finding_to_json(item: Finding) -> dict[str, Any]:
    return {
        "lineno": item.lineno,
        "display": item.display,
        "bound": item.bound,
        "fixable": item.fixable,
        "reason": item.reason,
    }


@dataclass(slots=True)
class CacheEntry:
    sha: str
    mtime_ns: int
    size: int
    findings: list[Finding]


class AnalysisCache:
    """JSON cache keyed by absolute path, validated by sha256/mtime/size.

    A matching ``mtime_ns``+``size`` short-circuits without reading the file;
    otherwise the file is hashed and the cached sha is compared, so touched
    but unmodified files stay cached. Entries are persisted only for files
    that still exist.
    """

    VERSION = 1

    def __init__(self, path: Path | None) -> None:
        import json
        from loguru import logger

        self.path = path
        self.entries: dict[str, dict[str, Any]] = {}
        self.dirty = False
        if path is not None and path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if payload.get("version") == self.VERSION:
                    self.entries = payload.get("entries", {})
            except (OSError, ValueError, AttributeError) as exc:
                logger.warning("ignoring unreadable cache {}: {}", path, exc)

    def lookup(self, path_str: str) -> CacheEntry | None:
        import os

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
    def _to_entry(raw: dict[str, Any]) -> CacheEntry:
        return CacheEntry(
            sha=raw["sha"],
            mtime_ns=raw["mtime_ns"],
            size=raw["size"],
            findings=[_finding_from_json(item) for item in raw.get("findings", [])],
        )

    def store(self, path_str: str, sha: str, mtime_ns: int, size: int, findings: Sequence[Finding]) -> None:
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
        import json
        import os
        from dh import atomic_write
        from loguru import logger

        if self.path is None or not self.dirty:
            return
        self.entries = {key: value for key, value in self.entries.items() if os.path.exists(key)}
        payload = {"version": self.VERSION, "entries": self.entries}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.path, json.dumps(payload, indent=1).encode("utf-8"))
            self.dirty = False
        except OSError as exc:
            logger.warning("could not save cache {}: {}", self.path, exc)


# --------------------------------------------------------------------------- #
# Undo journal and backups
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class AppliedFile:
    path: str
    original_b64: str
    original_sha: str
    new_sha: str


class UndoJournal:
    """Session history letting ``--undo`` restore pre-apply file contents."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.sessions: list[dict[str, Any]] = []

    @classmethod
    def load(cls, path: Path) -> UndoJournal:
        import json
        from loguru import logger

        journal = cls(path)
        if path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    journal.sessions = payload.get("sessions", [])
            except (OSError, ValueError, AttributeError) as exc:
                logger.warning("ignoring unreadable undo journal {}: {}", path, exc)
        return journal

    def record(self, applied: Sequence[AppliedFile]) -> None:
        import time
        from dataclasses import asdict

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
        import json
        from dh import atomic_write
        from loguru import logger

        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.sessions:
                payload = json.dumps({"sessions": self.sessions}, indent=1)
                atomic_write(self.path, payload.encode("utf-8"))
            elif self.path.exists():
                self.path.unlink()
        except OSError as exc:
            logger.warning("could not save undo journal {}: {}", self.path, exc)


def backup_file(path: Path, backup_root: Path) -> None:
    """Copy *path* under *backup_root* mirroring its absolute location."""
    import shutil

    relative = path.resolve().as_posix().lstrip("/")
    destination = backup_root / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, destination)


# --------------------------------------------------------------------------- #
# Worker (runs inside pool processes)
# --------------------------------------------------------------------------- #

_CFG: Config | None = None


def _worker_init(cfg: Config) -> None:
    global _CFG
    _CFG = cfg
    setup_logging(cfg.log_level, cfg.log_file)


def _worker_cfg() -> Config:
    assert _CFG is not None, "worker was not initialised"
    return _CFG


def worker_analyze(path_str: str) -> FileResult:
    """Pool entry point: analyze one file; never raises."""
    from loguru import logger

    try:
        return _analyze_one(path_str)
    except Exception as exc:  # noqa: BLE001 - a worker crash must not kill the run
        logger.opt(exception=True).error("internal error while analyzing {}", path_str)
        return FileResult(path=path_str, error=f"internal error: {exc!r}")


def _analyze_one(path_str: str) -> FileResult:
    import hashlib
    import os
    from loguru import logger

    cfg = _worker_cfg()
    result = FileResult(path=path_str)
    try:
        stats = os.stat(path_str)
    except OSError as exc:
        result.error = f"cannot stat file: {exc}"
        logger.error("{}: {}", display_path(path_str), result.error)
        return result
    result.size = stats.st_size
    result.mtime_ns = stats.st_mtime_ns
    if stats.st_size > cfg.max_file_size:
        result.error = f"file exceeds --max-file-size ({cfg.max_file_size} bytes)"
        logger.error("{}: {}", display_path(path_str), result.error)
        return result
    try:
        data = Path(path_str).read_bytes()
        source, encoding = decode_source(data)
    except (OSError, SyntaxError, ValueError, LookupError) as exc:
        result.error = f"cannot read/decode file: {exc}"
        logger.error("{}: {}", display_path(path_str), result.error)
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
    logger.error("{}: {}", display_path(path_str), result.error)
    return result


def _finish_analysis(cfg: Config, result: FileResult, source: str, analysis: Analysis) -> FileResult:
    from loguru import logger

    result.findings = analysis.findings
    if not analysis.plans:
        return result
    new_source, error = transform_source(source, analysis.plans)
    if error is not None or new_source is None:
        result.error = error or "transformation failed"
        logger.error("{}: {}", display_path(result.path), result.error)
        return result
    error = validate_result(new_source, is_init=result.is_init, scan_strings=cfg.scan_strings)
    if error is not None:
        result.error = error
        logger.error("{}: {}", display_path(result.path), result.error)
        return result
    result.new_source = new_source
    if cfg.show_diff:
        result.diff = make_diff(display_path(result.path), source, new_source)
    return result


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


def _run_pool(cfg: Config, pending: list[str], chunk: int) -> Iterator[FileResult]:
    """Stream results via Pool.imap_unordered (4 workers by default)."""
    from multiprocessing import Pool
    from loguru import logger

    if cfg.workers <= 1:
        _worker_init(cfg)
        yield from map(worker_analyze, pending)
        return
    try:
        with Pool(processes=cfg.workers, initializer=_worker_init, initargs=(cfg,)) as pool:
            yield from pool.imap_unordered(worker_analyze, pending, chunk)
    except KeyboardInterrupt:
        logger.error("interrupted - shutting down workers")
        raise


def _resolve_targets(raw_paths: Sequence[str]) -> tuple[list[Path], int]:
    from loguru import logger

    targets: list[Path] = []
    missing = 0
    for raw in raw_paths:
        path = Path(raw)
        try:
            exists = path.exists()
        except OSError as exc:
            exists = False
            logger.error("cannot access {}: {}", raw, exc)
        if not exists:
            logger.error("path does not exist: {}", raw)
            missing += 1
            continue
        targets.append(path)
    return targets, missing


def _report_result(cfg: Config, result: FileResult, totals: Totals, style: Style) -> None:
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
        return  # quiet mode: errors and the summary only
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


def _print_summary(cfg: Config, totals: Totals, style: Style) -> None:
    rows: list[tuple[str, int, bool]] = [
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


def _apply_results(cfg: Config, results: Sequence[FileResult], totals: Totals, cache: AnalysisCache | None) -> None:
    """Write validated rewrites; journal originals for --undo; optional backup."""
    import hashlib
    import time
    from dh import atomic_write
    from loguru import logger

    candidates = [item for item in results if item.new_source is not None]
    if not candidates:
        logger.info("nothing to write")
        return
    backup_root: Path | None = None
    if cfg.backup is not None:
        base = Path(cfg.backup) if cfg.backup else Path(cfg.state_dir) / "backup"
        backup_root = base / time.strftime("%Y%m%d-%H%M%S")
    journal = UndoJournal(Path(cfg.state_dir) / UNDO_NAME)
    applied: list[AppliedFile] = []
    for item in candidates:
        path = Path(item.path)
        assert item.new_source is not None
        try:
            original = path.read_bytes()
        except OSError as exc:
            totals.errors += 1
            logger.error("cannot read {} before writing: {}", display_path(item.path), exc)
            continue
        try:
            new_bytes = item.new_source.encode(item.encoding)
        except (UnicodeEncodeError, LookupError) as exc:
            totals.errors += 1
            logger.error("cannot re-encode {}: {}", display_path(item.path), exc)
            continue
        if backup_root is not None:
            try:
                backup_file(path, backup_root)
            except OSError as exc:
                totals.errors += 1
                logger.error("backup failed for {}: {}", display_path(item.path), exc)
                continue
        try:
            atomic_write(path, new_bytes)
        except OSError as exc:
            totals.errors += 1
            logger.error("write failed for {}: {}", display_path(item.path), exc)
            continue
        totals.modified += 1
        logger.info("cleaned {}", display_path(item.path))
        applied.append(
            AppliedFile(
                path=str(path),
                original_b64=base64.b64encode(original).decode("ascii"),
                original_sha=hashlib.sha256(original).hexdigest(),
                new_sha=hashlib.sha256(new_bytes).hexdigest(),
            )
        )
        try:
            stats = path.stat()
            if cache is not None:
                cache.store(
                    item.path,
                    hashlib.sha256(new_bytes).hexdigest(),
                    stats.st_mtime_ns,
                    stats.st_size,
                    [],
                )
        except OSError:
            pass
    if applied:
        journal.record(applied)
        logger.info("{} file(s) written; undo journal updated (--undo reverts)", len(applied))
    if backup_root is not None:
        logger.info("originals backed up under {}", backup_root)


def _scan(cfg: Config, targets: Sequence[Path], missing: int) -> int:
    from loguru import logger

    files = list(iter_python_files(targets, cfg))
    if not files:
        logger.error("no Python files found under the given targets")
        return 2
    cache = AnalysisCache(Path(cfg.state_dir) / CACHE_NAME if cfg.cache_enabled else None)
    style = Style(color_enabled(cfg.color))
    totals = Totals()
    results: list[FileResult] = []
    pending: list[str] = []
    for path in files:
        key = str(path)
        entry = cache.lookup(key) if cache is not None else None
        if entry is None:
            pending.append(key)
            continue
        if entry.findings and (cfg.mode == "apply" or cfg.show_diff):
            pending.append(key)  # cached findings exist, but a diff/apply needs a fresh parse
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
        logger.info(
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
        logger.info("all {} file(s) served from cache", totals.scanned)
    cache.save()
    if cfg.mode == "apply":
        _apply_results(cfg, results, totals, cache)
    _print_summary(cfg, totals, style)
    if totals.errors + missing:
        return 2
    if cfg.mode == "check" and totals.removable:
        return 1
    return 0


# --------------------------------------------------------------------------- #
# Undo
# --------------------------------------------------------------------------- #


def _run_undo(cfg: Config) -> int:
    import base64
    from dh import atomic_write
    from loguru import logger

    journal = UndoJournal.load(Path(cfg.state_dir) / UNDO_NAME)
    if not journal.sessions:
        logger.warning("nothing to undo: the journal is empty")
        return 1
    session = journal.sessions[-1]
    records: list[dict[str, Any]] = list(session.get("files", []))
    cache = AnalysisCache(Path(cfg.state_dir) / CACHE_NAME if cfg.cache_enabled else None)
    restored = unchanged = changed = failed = 0
    remaining: list[dict[str, Any]] = []
    for record in records:
        path = Path(record["path"])
        if not path.exists():
            changed += 1
            logger.warning("undo: {} no longer exists, skipping", record["path"])
            continue
        current = sha256_file(path)
        if current == record["new_sha"]:
            try:
                atomic_write(path, base64.b64decode(record["original_b64"]))
            except (OSError, ValueError) as exc:
                failed += 1
                logger.error("undo: failed to restore {}: {}", display_path(str(path)), exc)
                remaining.append(record)
                continue
            restored += 1
            logger.info("restored {}", display_path(str(path)))
            cache.drop(record["path"])
        elif current == record["original_sha"]:
            unchanged += 1
        else:
            changed += 1
            logger.warning("undo: {} changed since --apply, skipping", display_path(str(path)))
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


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="unused-imports",
        description=(
            "Find unused imports in Python files and (optionally) remove them: "
            "fast ast analysis, lossless libcst rewrites, parallel workers, "
            "result caching, colored diffs, undo journal."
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
        "-d",
        "--dry-run",
        dest="mode",
        action="store_const",
        const="dry",
        help="preview removals with a colored diff; writes nothing (default mode)",
    )
    mode.add_argument(
        "-a",
        "--apply",
        dest="mode",
        action="store_const",
        const="apply",
        help="remove unused imports in place (validated writes + undo journal)",
    )
    mode.add_argument(
        "-c",
        "--check",
        dest="mode",
        action="store_const",
        const="check",
        help="CI gate: report only; exit 1 when removable unused imports exist",
    )
    mode.add_argument(
        "-u",
        "--undo",
        dest="mode",
        action="store_const",
        const="undo",
        help="revert the most recent --apply session",
    )
    parser.set_defaults(mode="dry")
    parser.add_argument(
        "-D",
        "--diff",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="show a colored unified diff (default: automatic - on for dry-run, "
        "off for --check/--apply unless requested; --no-diff disables)",
    )
    parser.add_argument(
        "-b",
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
        "-n",
        "--no-default-excludes",
        action="store_true",
        help="do not skip .git, __pycache__, venv, node_modules, ... by default",
    )
    parser.add_argument(
        "-i",
        "--include-init",
        action="store_true",
        help="analyze __init__.py files too (relative re-exports inside are kept)",
    )
    parser.add_argument(
        "-s",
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
        "-m",
        "--max-file-size",
        type=int,
        default=DEFAULT_MAX_FILE_BYTES,
        metavar="BYTES",
        help="skip files larger than this (default: %(default)s)",
    )
    parser.add_argument(
        "-S",
        "--state-dir",
        default=STATE_DIR_NAME,
        metavar="DIR",
        help="directory for cache, undo journal and default backups (default: %(default)s)",
    )
    parser.add_argument(
        "-C",
        "--cache",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="cache analysis results between runs (default: on; --no-cache disables)",
    )
    parser.add_argument(
        "-o",
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="colorize output (default: auto)",
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="only errors and the final summary")
    parser.add_argument("-e", "--debug", action="store_true", help="verbose (DEBUG) logging")
    parser.add_argument("-l", "--log-file", default=None, metavar="FILE", help="also write logs to FILE")
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {VERSION}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    from dataclasses import replace
    from loguru import logger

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
        logger.warning("--backup is only meaningful with --apply; ignoring it")
        cfg = replace(cfg, backup=None)
    if cfg.mode == "undo":
        return _run_undo(cfg)
    targets, missing = _resolve_targets(args.paths or ["."])
    if not targets:
        return 2
    try:
        return _scan(cfg, targets, missing)
    except KeyboardInterrupt:
        logger.error("interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
