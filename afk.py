#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: afk.py (CLI name "unused-imports"), a cached,
LibCST-backed detector and safe remover of unused Python imports with undo.

PURPOSE & SCOPE
- Implement afk.py, VERSION "2.0.0": scan Python files for imports whose bound names are
  never used, report them (console or JSON), optionally remove them in place with atomic
  writes, backups, an undo journal and a content-hash cache. Third-party dependencies:
  libcst and libcst.metadata (MetadataWrapper, PositionProvider) at top level; loguru is
  imported lazily inside every function that logs. Everything else is stdlib.
- Shebang: "#!/data/data/com.termux/files/usr/bin/env python" (Termux).
- Entry: "if __name__ == '__main__': raise SystemExit(main())".

FUNCTIONAL REQUIREMENTS
- CLI (build_parser): prog "unused-imports", description "Detect and safely remove
  unused Python imports.", formatter_class=argparse.ArgumentDefaultsHelpFormatter.
  - paths: nargs="*", default ["."], metavar "PATH".
  - Mutually exclusive mode group (dest="mode", store_const): -d/--dry-run -> "dry",
    -w/--write -> "apply", -c/--check -> "check", -u/--undo -> "undo"; default "dry".
  - --diff (store_true); --backup (nargs="?", const="", default=None, metavar "DIR");
    -j/--workers (int, default 4); -m/--max-file-size (int, default 8388608);
    -x/--exclude (append, default []); --no-default-excludes; --include-init;
    --scan-strings; --no-cache; --state-dir (default ".cache"); --json; -q/--quiet;
    -v/--verbose; --debug; --log-file; --version ("%(prog)s {VERSION}").
- main(argv: list[str] | None = None) validations (parser.error, exit 2): workers < 1
  ("--workers must be >= 1"), max_file_size < 1 ("--max-file-size must be positive"),
  backup given while mode != "apply" ("--backup requires --apply").
- Excludes: tuple(args.exclude) when --no-default-excludes, else DEFAULT_EXCLUDES +
  args.exclude. Config.state_dir is os.path.abspath(args.state_dir). show_diff is
  args.diff or mode == "dry".
- Non-undo flow: resolve each path argument; nonexistent paths are logged
  ("Path does not exist: {raw}") and skipped; no targets left -> return 2. Then
  scan(cfg, targets); KeyboardInterrupt logs "Interrupted" and returns 130.
- Modes: dry (default) analyzes and prints findings with diffs; apply additionally
  rewrites files; check analyzes only; undo restores the last apply session. Exit codes:
  0 clean; 1 check mode with removable findings, or undo with nothing restored; 2 any
  error, no Python files found, no targets, or failed undo restores; 130 interrupt.
- Console report per file (skipped entirely when quiet or --json): errors as red
  "ERROR {path}: {error}"; clean files as dim "+ {path} (clean)" (unless quiet); affected
  files as a bold path header then one line per finding:
  "  line {lineno:>5} {display} {detail}" where detail is red "remove '{bound}'" for
  fixable findings or yellow "skipped: {reason}" otherwise; diffs printed colored when
  enabled (-- / +++ bold, @@ cyan, + green, - red).
- Summary block: bold "Summary" after a blank line, rows printed as
  "  {label:<28} {value:>6}": Files scanned, Clean files, Files with findings, Unused
  imports found, Removable imports, Informational findings, (apply mode only) Files
  modified, Errors.
- --json prints json_report() instead: {"version", "files_scanned",
  "files_with_findings", "unused_imports", "removable_imports",
  "informational_findings", "files_modified", "errors", "details": [{"path", "findings"
  (asdict list), "modified", "error"} per file]}, indent=2.
- Undo output: "Undo: {restored} restored, {skipped} skipped, {failed} failed".
- Logging (loguru): stderr sink, level DEBUG with --debug else INFO, format "<dim>
  {time:HH:mm:ss}</dim> | <level>{level:<8}</level> | <level>{message}</level>";
  --log-file adds a DEBUG sink with rotation "10 MB", encoding utf-8.

PUBLIC INTERFACE
- Constants: VERSION = "2.0.0"; STATE_DIR = ".cache"; CACHE_FILE = "unused-imports.json";
  UNDO_FILE = "undo.json"; MAX_FILE_SIZE = 8 * 1024 * 1024; DEFAULT_WORKERS = 4;
  JOURNAL_KEEP = 10; DEFAULT_EXCLUDES: set[str] = {".git", ".hg", ".svn", "pycache",
  ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", ".nox", ".venv", "venv", "env",
  "node_modules", "build", "dist", ".eggs", "site-packages", ".idea", ".vscode",
  ".cache"}; TYPING_CALLS: set[str] = {"cast", "TypeVar", "ParamSpec", "TypeVarTuple",
  "NewType", "NamedTuple", "TypedDict", "TypeAliasType"}; TRY_NODES = (ast.Try,
  ast.TryStar).
- @dataclass(frozen=True) Finding: lineno: int; display: str; bound: str; fixable: bool;
  reason: str | None = None.
- @dataclass(frozen=True) ImportPlan: lineno: int; col: int; drop_all: bool;
  drop_names: frozenset[str].
- @dataclass FileResult: path: str; findings: list[Finding] = []; error: str | None =
  None; original: str | None = None; modified_source: str | None = None; diff: str |
  None = None; encoding: str = "utf-8"; sha256: str = ""; modified: bool = False.
- @dataclass Summary: scanned/clean/affected/findings/removable/skipped/modified/errors,
  all int, default 0.
- @dataclass Config: mode="dry"; workers=DEFAULT_WORKERS; max_file_size=MAX_FILE_SIZE;
  include_init=False; scan_strings=False; show_diff=False; quiet=False;
  json_output=False; backup: str | None = None; state_dir=STATE_DIR; excludes: tuple =
  (); cache=True; verbose=False.
- class Style: __init__(enabled: bool = True); paint(text, code) wraps in
  "\033[{code}m...\033[0m" when enabled; helpers bold("1"), red("31"), green("32"),
  yellow("33"), cyan("36"), dim("2").
- def setup_logging(debug: bool = False, log_file: Path | None = None) -> None.
- def get_style(enabled: bool = True) -> Style: enabled and sys.stdout.isatty() and
  "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb".
- def atomic_write(path: Path, data: bytes) -> None: mkdir parents, mkstemp in
  path.parent, write, flush, fsync, os.replace; unlink temp on failure.
- def sha256(data: bytes) -> str; def sha256_file(path: Path) -> str (64 KiB chunks).
- def decode_source(data: bytes) -> tuple[str,]: tokenize.detect_encoding then decode;
  returns (source, encoding) - annotation is literal "tuple[str,]" in the source.
- def make_diff(path: Path, old: str, new: str) -> str: unified_diff, keepends,
  fromfile "a/{path}", tofile "b/{path}".
- def print_diff(diff: str, style: Any) -> None.
- class UsageVisitor(ast.NodeVisitor): collects referenced names. NOTE: its method
  annotations name libcst node types, but the visitor actually receives stdlib ast
  nodes; behavior is defined on ast. Methods: __init__(scan_strings: bool = False)
  (self.used = set()); add_text(text) parses the text in eval mode and collects ast.Name
  ids, falling back to re.findall(r"\b[A-Za-z_]\w*\b", text) on SyntaxError/ValueError/
  RecursionError; add_annotation(node) walks a node and add_texts every string Constant
  (type expressions in strings count as uses); visit_Name adds ids with Load or Del ctx;
  visit_Global/visit_Nonlocal add the listed names; visit_arg add_annotations
  node.annotation; visit_FunctionDef (and visit_AsyncFunctionDef, same function)
  add_annotations node.returns; visit_AnnAssign add_annotations node.annotation;
  visit_Call: for target attr/id "cast" annotate the first positional arg, elif target
  in TYPING_CALLS annotate every positional arg and keyword value; visit_Constant: with
  scan_strings, every string constant contributes all regex-identified identifiers.
- def collect_exports(tree: ast.AST): string constants of any assignment whose target
  includes Name "__all__" (Assign/AnnAssign/AugAssign) plus string constants passed to
  __all__.append/extend/insert calls; returns a set.
- def build_parents(tree: ast.AST): {id(child): parent} via iter_child_nodes.
- def inside_try(node: ast.AST, parents: dict[str, Any]) -> bool: any ancestor is
  ast.Try or ast.TryStar.
- def alias_binding(node: ast.AST, alias: Any): alias.asname if set; for plain Import
  the first dotted component of alias.name; for ImportFrom the alias name itself.
- def import_display(node: ast.AST) -> str: "import a as b, c" or
  "from {dots}{module} import x as y, z".
- def analyze_source(source: str, *, is_init: bool = False, scan_strings: bool = False)
  -> tuple[list[Any], list[Any]]: ast.parse; used = visitor names union exports;
  iterate all Import/ImportFrom nodes (skip __future__); classify:
  wildcard import -> Finding(lineno, display, "*", False, "wildcard import"); a "noqa"
  (case-insensitive) on any statement line -> Finding(..., "", False, "marked with
  noqa"); inside try/except -> "inside try/except"; is_init with relative ImportFrom ->
  "relative re-export in __init__.py"; otherwise unused aliases (binding not in used)
  produce an ImportPlan(lineno, col_offset, drop_all = all aliases unused, drop_names)
  plus one fixable Finding per alias. Findings sorted by (lineno, bound); returns
  (findings, plans).
- def cst_binding(alias: Any, is_import: bool): libcst alias binding name (asname's
  name value, else the base Name of a dotted import, else "").
- class ImportRemover(cst.CSTTransformer): METADATA_DEPENDENCIES = (PositionProvider,);
  __init__(plans: Iterable[Any]) keys plans by (lineno, col) and tracks pending;
  leave_Import / leave_ImportFrom match the original node by PositionProvider start
  line/column; drop_all or empty kept list -> cst.RemoveFromParent(); otherwise keep the
  aliases whose cst_binding is not in drop_names; leave_ImportFrom additionally handles
  comma hygiene (unparenthesized lists drop the trailing comma via MaybeSentinel.DEFAULT;
  parenthesized lists copy the final comma from the original last alias when it shrank)
  and never touches cst.ImportStar nodes.
- def transform_source(source: str, plans: Any): cst.parse_module, MetadataWrapper
  visit; warn "{n} import transformation(s) did not match" via loguru when plans stayed
  pending; unchanged output -> (None, "No changes produced"); exception ->
  (None, "Transformation failed: {exc}").
- def validate_source(source: str, is_init: bool, scan_strings: Any) -> str | None:
  compile(source, "<transformed>", "exec") then re-run analyze_source; returns None when
  clean, "{n} unused import(s) remain" when fixable findings remain, or "Validation
  failed: {exc}".
- def excluded(path: Path, root: Path, patterns: Iterable[Any]) -> bool: True when a
  pattern equals a path part, fnmatchcases the root-relative posix path, or
  fnmatchcases any single part.
- def discover_files(targets: list[Any], patterns: Any): explicit files must end ".py";
  nonexistent targets are logged; directories walked with os.walk, subdir names sorted
  and pruned via excluded, filenames sorted, ".py" only, excluded paths skipped,
  everything deduplicated by resolved path string.
- def process_file(path: Path, cfg: Any) -> FileResult: size over cfg.max_file_size ->
  error "File exceeds maximum size"; decode; record original/encoding/sha256;
  __init__.py files return untouched unless cfg.include_init; analyze; if plans exist,
  transform then validate (either failing -> result.error); store modified_source and
  diff. All exceptions captured as result.error.
- class AnalysisCache: VERSION = 1; __init__(path: Path) loads {"version", "entries"}
  (invalid JSON -> loguru warning "Ignoring invalid cache"); lookup(path) returns
  findings when mtime_ns and size match, or when sha256_file matches (then refreshes
  mtime/size and marks dirty), else None; store(path, result) saves sha256, mtime_ns,
  size and asdict findings; save() drops entries for deleted paths and atomically
  writes {"version": 1, "entries": {...}} with indent=2 (OSError -> warning
  "Cache save failed: {exc}").
- class UndoJournal: __init__(path: Path) loads {"sessions": [...]} (invalid ->
  "Ignoring invalid undo journal"); save() unlinks the file when no sessions remain;
  record(records) appends {"time": "%Y-%m-%dTH:%M:%S" via time.strftime, "files":
  records}, keeps the last JOURNAL_KEEP sessions, saves.
- def apply_results(results: list[Any], cfg: Any, cache: dict[str, Any]): with a backup
  root (cfg.backup dir, or state_dir/"backup" when --backup given without a value,
  plus a "%Y%m%d-%H%M%S" subdirectory), for each result with modified_source: re-read
  the file and verify sha256 equals result.sha256 (else RuntimeError "File changed
  after analysis; refusing to overwrite"), copy2 the original to the backup tree
  (relative to cwd when possible, else basename), atomic_write the re-encoded source
  (result.encoding), append a journal record {"path", "original_b64" (base64),
  "original_sha", "new_sha"}, mark result.modified, cache.store; per-file failures set
  result.error and are logged; records journaled when non-empty; returns records.
- def undo(cfg: Any, cache: dict[str, Any]) -> int: restores the newest session;
  records whose file is missing or already original are skipped; records whose current
  sha256 differs from new_sha stay in the journal; otherwise base64-decode and
  atomically write the original, drop the cache entry, count restored; failed restores
  stay recorded; the session is removed once empty; prints the Undo line; exit 2 on
  failures, 0 when anything was restored or skipped, 1 otherwise.
- def report_result / print_summary / json_report / scan / build_parser / main as above.
- scan(cfg, targets): sorted discovery (empty -> "No Python files found", exit 2);
  cached findings are reused only when mode != "apply"; pending files processed through
  a concurrent.futures.ThreadPoolExecutor(max_workers=cfg.workers) (threads, despite the
  flag name); results sorted by path; report; apply mode then runs apply_results,
  sets summary.modified and recomputes summary.errors; cache.save(); JSON or summary
  output; exit code per rules above.

ARCHITECTURE & ALGORITHMS
- Analysis is two-pass: stdlib ast for usage/binding facts, libcst (with
  PositionProvider metadata) for lossless source rewriting; plans anchor on
  (lineno, col_offset) so the transformer only touches the planned statements.
- Safety invariants: a file is rewritten only when the transformed source compiles AND
  re-analysis reports no remaining fixable findings AND the on-disk bytes still hash to
  the analyzed sha256; every rewrite is atomic (temp file + os.replace) and journaled
  for undo; removal never drops a whole statement when a used alias remains on it.
- Persistence layout under state_dir (default ".cache", made absolute): cache file
  "unused-imports.json" (version-tagged, content-hash validated), undo journal
  "undo.json" (last 10 sessions), backups under "backup/YYYYMMDD-HHMMSS/" or the
  --backup directory.

EDGE CASES & ERROR HANDLING
- Files over --max-file-size are reported as errors ("File exceeds maximum size").
- __init__.py is skipped by default (its relative imports are treated as re-exports);
  --include-init analyzes it, with relative ImportFrom still reported non-fixable.
- Non-fixable findings: wildcard imports, noqa-marked statements, imports inside
  try/except, relative re-exports in __init__.py.
- Strings are not scanned for usage unless --scan-strings; string annotations (typing
  constructs, "cast" first argument) always count as usage.
- Cache survives mtime-only changes via sha256 fallback; missing/invalid cache files
  are ignored with a warning; undo tolerates already-restored, deleted or diverged
  files by skipping them.
- Symlinks and dedupe: discovery deduplicates by resolved path.

NON-FUNCTIONAL
- Determinism: sorted discovery, results and findings; cache keyed by absolute path.
- Concurrency: thread pool with configurable workers; per-file isolation; errors never
  abort the scan.
- Color output auto-disabled when not a tty, under NO_COLOR, or TERM=dumb.
- Atomic writes everywhere (sources, cache, journal); backups via copy2 preserve
  metadata."""

from __future__ import annotations
import argparse
import ast
import base64
import contextlib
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
import time
import tokenize
from typing import Any, Iterable

import libcst as cst
from libcst.metadata import MetadataWrapper, PositionProvider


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
    from loguru import logger

    logger.remove()
    logger.add(
        sys.stderr,
        level="DEBUG" if debug else "INFO",
        format="<dim>{time:HH:mm:ss}</dim> | <level>{level:<8}</level> | <level>{message}</level>",
    )
    if log_file:
        logger.add(log_file, level="DEBUG", rotation="10 MB", encoding="utf-8")


def get_style(enabled: bool = True) -> Style:
    return Style(enabled and sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb")


# ============================================================
# File utilities
# ============================================================


def atomic_write(path: Path, data: bytes) -> None:
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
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
            old.splitlines(keepends=True), new.splitlines(keepends=True), fromfile=f"a/{path}", tofile=f"b/{path}"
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
            if isinstance(child, ast.Constant) and isinstance(child.value, str):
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


def analyze_source(source: str, *, is_init: bool = False, scan_strings: bool = False) -> tuple[list[Any], list[Any]]:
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
            findings.append(Finding(node.lineno, display, "*", False, "wildcard import"))
            continue

        end = node.end_lineno or node.lineno
        if any("noqa" in line.lower() for line in lines[node.lineno - 1 : end]):
            findings.append(Finding(node.lineno, display, "", False, "marked with noqa"))
            continue

        if inside_try(node, parents):
            findings.append(Finding(node.lineno, display, "", False, "inside try/except"))
            continue

        if is_init and isinstance(node, ast.ImportFrom) and node.level > 0:
            findings.append(Finding(node.lineno, display, "", False, "relative re-export in __init__.py"))
            continue

        unused = [alias for alias in node.names if alias_binding(node, alias) not in used]

        if not unused:
            continue

        drop_names = frozenset(alias_binding(node, alias) for alias in unused)

        plans.append(
            ImportPlan(
                lineno=node.lineno, col=node.col_offset, drop_all=len(unused) == len(node.names), drop_names=drop_names
            )
        )

        for alias in unused:
            findings.append(Finding(node.lineno, display, alias_binding(node, alias), True))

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
        position = self.get_metadata(PositionProvider, node)
        key = (position.start.line, position.start.column)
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
    from loguru import logger

    try:
        module = cst.parse_module(source)
        remover = ImportRemover(plans)
        transformed = MetadataWrapper(module).visit(remover)
        if remover.pending:
            logger.warning("{} import transformation(s) did not match", len(remover.pending))
        result = transformed.code
        if result == source:
            return None, "No changes produced"
        return result, None
    except Exception as exc:
        return None, f"Transformation failed: {exc}"


def validate_source(source: str, is_init: bool, scan_strings: Any) -> str | None:
    try:
        compile(source, "<transformed>", "exec")
        findings, _ = analyze_source(source, is_init=is_init, scan_strings=scan_strings)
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
    from loguru import logger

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
            dirs[:] = sorted(name for name in dirs if not excluded(current / name, target, patterns))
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
            msg = "File exceeds maximum size"
            raise ValueError(msg)

        data = path.read_bytes()
        source, encoding = decode_source(data)
        result.original = source
        result.encoding = encoding
        result.sha256 = sha256(data)

        is_init = path.name == "__init__.py"
        if is_init and not cfg.include_init:
            return result

        findings, plans = analyze_source(source, is_init=is_init, scan_strings=cfg.scan_strings)
        result.findings = findings

        if not plans:
            return result

        new_source, error = transform_source(source, plans)
        if error or new_source is None:
            raise ValueError(error or "Transformation failed")

        error = validate_source(new_source, is_init, cfg.scan_strings)
        if error:
            raise ValueError(error)

        result.modified_source = new_source
        result.diff = make_diff(str(path), source, new_source)

    except Exception as exc:
        result.error = str(exc)

    return result


# ============================================================
# Persistent cache
# ============================================================


class AnalysisCache:
    VERSION = 1

    def __init__(self, path: Path) -> None:
        from loguru import logger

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
        from loguru import logger

        if not self.path or not self.dirty:
            return

        self.entries = {key: value for key, value in self.entries.items() if Path(key).exists()}
        payload = {"version": self.VERSION, "entries": self.entries}
        try:
            atomic_write(self.path, json.dumps(payload, indent=2).encode())
            self.dirty = False
        except OSError as exc:
            logger.warning("Cache save failed: {}", exc)


# ============================================================
# Backups and undo
# ============================================================


class UndoJournal:
    def __init__(self, path: Path) -> None:
        from loguru import logger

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
        atomic_write(self.path, json.dumps({"sessions": self.sessions}, indent=2).encode())

    def record(self, records: list[Any]) -> None:
        self.sessions.append({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "files": records})
        self.sessions = self.sessions[-JOURNAL_KEEP:]
        self.save()


def apply_results(results: list[Any], cfg: Any, cache: dict[str, Any]):
    from loguru import logger

    journal = UndoJournal(Path(cfg.state_dir) / UNDO_FILE)
    records = []
    backup_root = None
    if cfg.backup is not None:
        base = Path(cfg.backup) if cfg.backup else Path(cfg.state_dir) / "backup"

        backup_root = base / time.strftime("%Y%m%d-%H%M%S")

    for result in results:
        if result.error or result.modified_source is None:
            continue
        path = Path(result.path)
        try:
            original = path.read_bytes()
            if sha256(original) != result.sha256:
                msg = "File changed after analysis; refusing to overwrite"
                raise RuntimeError(msg)
            new_bytes = result.modified_source.encode(result.encoding)

            if backup_root:
                relative = (
                    path.resolve().relative_to(Path.cwd().resolve())
                    if path.resolve().is_relative_to(Path.cwd().resolve())
                    else Path(path.name)
                )
                backup_path = backup_root / relative
                backup_path.parent.mkdir(parents=True, exist_ok=True)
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
    from loguru import logger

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
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from loguru import logger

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
            results.append(FileResult(path=str(path), findings=findings))
        else:
            pending.append(path)

    logger.info("Scanning {} files; {} cached; {} pending", len(files), len(results), len(pending))

    with ThreadPoolExecutor(max_workers=cfg.workers) as executor:
        futures = {executor.submit(process_file, path, cfg): path for path in pending}
        for future in as_completed(futures):
            path = futures[future]
            try:
                result = future.result()
            except Exception as exc:
                result = FileResult(path=str(path), error=str(exc))
            results.append(result)
            if cfg.cache and not result.error:
                cache.store(path, result)

    results.sort(key=lambda item: item.path)

    summary = Summary()
    for result in results:
        report_result(result, summary, style, cfg)

    if cfg.mode == "apply":
        records = apply_results(results, cfg, cache)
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

    parser.add_argument("paths", nargs="*", default=["."], metavar="PATH")

    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("-d", "--dry-run", dest="mode", action="store_const", const="dry")
    modes.add_argument("-w", "--write", dest="mode", action="store_const", const="apply")
    modes.add_argument("-c", "--check", dest="mode", action="store_const", const="check")
    modes.add_argument("-u", "--undo", dest="mode", action="store_const", const="undo")
    parser.set_defaults(mode="dry")

    parser.add_argument("--diff", action="store_true")
    parser.add_argument("--backup", nargs="?", const="", default=None, metavar="DIR")
    parser.add_argument("-j", "--workers", type=int, default=DEFAULT_WORKERS)
    parser.add_argument("-m", "--max-file-size", type=int, default=MAX_FILE_SIZE)
    parser.add_argument("-x", "--exclude", action="append", default=[])
    parser.add_argument("--no-default-excludes", action="store_true")
    parser.add_argument("--include-init", action="store_true")
    parser.add_argument("--scan-strings", action="store_true")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--state-dir", default=STATE_DIR)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("-q", "--quiet", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--log-file")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")

    return parser


def main(argv: list[str] | None = None):
    from loguru import logger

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

    setup_logging(args.debug, args.log_file)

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
