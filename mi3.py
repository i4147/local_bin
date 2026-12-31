#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: mi3.py, a LibCST CLI that moves top-level imports into functions.

PURPOSE & SCOPE
- Single-file tool for Linux and Termux/Android; shebang
  "#!/data/data/com.termux/files/usr/bin/env python"; no module docstring.
- Moves module-level imports into every function or class that references them (lazy-import
  inlining), using LibCST (hard top-level dependency: "import libcst as cst" plus
  libcst.metadata MetadataWrapper/ScopeProvider and the scope_provider names Access,
  AnnotationScope, ClassScope, ComprehensionScope, FunctionScope, GlobalScope,
  ImportAssignment, Scope) so formatting and comments are preserved. loguru is imported
  lazily inside functions for logging.
- Safety-first: scope-aware analysis, generated code validated by compile() before any write,
  atomic replacement that refuses hard-linked or concurrently-changed files, and Termux-aware
  worker selection.

FUNCTIONAL REQUIREMENTS
- CLI: "mi3.py [PATH ...] [-c] [-d] [-D] [-3] [-j N|auto] [-e NAME] [-C auto|always|never]".
  Paths are .py/.pyw files and/or directories walked recursively (default "."). Exit codes:
  0 success; 1 on any discovery/file error, or when --check is set and any file would change;
  2 for argument errors (usage printed to stderr); 130 on KeyboardInterrupt.
- Modes: default writes changes atomically; -D/--dry-run reports without writing; -c/--check
  is a dry run that exits 1 when changes are needed; -d/--diff prints a unified diff and never
  writes. --check, --diff and --dry-run never modify files.
- Per-file console output (stdout, ANSI-styled when color is on): "Updated {path}" (green 32)
  or in dry-run "Would update {path}" (yellow 33); "No changes for {path}" (cyan 36); diffs
  colored with "--- "/"+++ " bold cyan (1;36), "@@" cyan (36), "-" red (31), "+" green (32).
  Final summary line "{changed} changed, {unchanged} unchanged, {errors} errors" (cyan 36,
  suppressed in --diff mode). Logging goes to stderr via loguru (format
  "<level>{level}</level>: {message}", colorized per the color mode, backtrace/diagnose off).
- --third-party-only (-3): only third-party imports are moved (stdlib, relative and local
  first-party imports stay at top level); local module names are discovered from the file's
  directory, its package parents, the cwd and ./src.
- --jobs/-j: "auto" (default) resolves to min(4, cpus) on Termux and min(8, cpus) elsewhere
  (at least 1); integers below 1 or non-numeric values raise argument errors ("--jobs must
  be at least 1, got {n}" / "Invalid --jobs value: {v!r} (expected 'auto' or positive
  integer)").
- Discovery: os.walk (topdown, no symlink following); directory names in SKIP_DIRS
  ({.cache, .git, .hg, .mypy_cache, .nox, .pytest_cache, .ruff_cache, .tox, .venv,
  __pycache__, build, dist, env, node_modules, venv}) or -e/--exclude are pruned; only
  .py/.pyw non-symlink files; each path deduplicated by strict resolve(); resolution/walk
  errors count as errors and are logged.
- Move rules (all must hold for an import alias to move): the statement is a top-level
  SimpleStatementLine import (not __future__, not a star import); the bound name has exactly
  one module-level assignment which is this import; the name is not "__all__"; every
  reference resolves to this import; no reference is an annotation that would break (string
  annotations, or any annotation when "from __future__ import annotations" is active); every
  reference has a owning function/class scope (module- or class-level uses block the move);
  the owner neither declares the name global nor rebinds it. Imports with attached comments
  are left alone when the move would split the statement or share its line.
- Output rewriting: moved imports are inserted right after the owner's docstring (a
  multi-statement docstring line is split first; a one-line suite becomes an indented block);
  the top-level statement keeps any remaining aliases (rebuilt with correct trailing commas,
  parenthesized from-imports keep their original last-comma style, stray semicolons dropped);
  when the first statement of the module is removed entirely, its non-comment leading blank
  lines are dropped.
- Every rewrite is validated by compile() before writing; failure raises InvalidPythonError
  ("Invalid Python generated for {filename}: {exc}") and is reported as a per-file error.

PUBLIC INTERFACE
- Type aliases: OwnerNode = cst.FunctionDef | cst.ClassDef; OwnerScope = FunctionScope |
  ClassScope; SmallImport = cst.Import | cst.ImportFrom; ColorMode = Literal["auto",
  "always", "never"].
- Constants: DEFAULT_WORKERS: int = 8; DISCOVER_SUFFIXES: frozenset[str] = {".py", ".pyw"};
  SKIP_DIRS: frozenset[str] (list above).
- @dataclass(frozen=True, slots=True) FileResult: path: Path, changed: bool, diff: str = "",
  error: str | None = None.
- @dataclass(slots=True) DiscoveryState: seen: set[Path] (default_factory set), discovered:
  int = 0, errors: int = 0.
- class InvalidPythonError(ValueError).
- Library entry points (exact signatures):
  - move_imports(source: str, *, filename: str = "<string>", encoding: str = "utf-8",
    third_party_only: bool = False, local: frozenset[str] = frozenset()) -> str: transform
    source text and return the rewritten source (BOM preserved; validated).
  - process_file(path: Path, *, third_party_only: bool = False) -> FileResult: public
    single-file API; writes in place, prints "Updated {path}" / "No changes for {path}",
    raises RuntimeError("Failed {path}: {error}") after logging on failure.
  - validate_python_code(source: str, *, filename: str = "<string>", encoding: str =
    "utf-8") -> None: compile() gate (utf-8-sig BOM handled); raises InvalidPythonError.
  - color_diff(diff: str, *, enabled: bool) -> str; _style(text: str, ansi_code: str,
    enabled: bool) -> str; _color_enabled(mode: ColorMode, stream: Any) -> bool (always, or
    auto and stream.isatty()).
- Analysis helpers (exact signatures): is_termux() -> bool (TERMUX_VERSION env, or PREFIX
  containing "com.termux", or /data/data/com.termux existing); resolve_worker_count(jobs_arg:
  str) -> int; binding_name(alias: cst.ImportAlias) -> str (asname or leftmost name of the
  dotted target); is_import(node: cst.CSTNode) -> TypeGuard[SmallImport]; is_future_import(
  node: cst.CSTNode) -> bool; owner_for_access(scope: Scope | None) -> tuple[OwnerNode,
  OwnerScope] | None (innermost enclosing function; a class only when the access happens in
  the class body itself or in an annotation scope directly under it); root_name(node:
  cst.CSTNode) -> str | None; references_import(ref: Access, name: str, assignments:
  Iterable[ImportAssignment]) -> bool (module/class-scope references always count; function/
  comprehension references count when the name's local assignments include this import);
  contains_comment(node: cst.CSTNode) -> bool; subset_import(original: SmallImport, aliases:
  Iterable[cst.ImportAlias], *, inserted: bool) -> SmallImport (ValueError on empty alias
  list or wildcard; comma/semicolon repair); is_docstring(stmt: cst.BaseStatement) -> bool;
  block_for_insertion(body: cst.BaseSuite, imports: list[cst.BaseStatement]) ->
  cst.IndentedBlock; _modules_in(directory: Path) -> frozenset[str] (lru_cache(maxsize=None);
  module stems plus package directory names, excluding SKIP_DIRS; OSError logged, not
  raised); local_modules(path: Path) -> frozenset[str] (file dir, package parents, cwd,
  cwd/src); is_third_party(module: str, local: frozenset[str]) -> bool; imported_module(
  small: SmallImport, alias: cst.ImportAlias) -> str; analyze(module: cst.Module, wrapper:
  MetadataWrapper, *, third_party_only: bool = False, local: frozenset[str] = frozenset())
  -> tuple[dict[tuple[int, int], SmallImport | None], dict[int, list[cst.BaseStatement]]].
- Classes: CommentFinder(cst.CSTVisitor) (found flag, stops at first comment);
  GlobalDeclarations(cst.CSTVisitor) (__init__(scopes: dict[cst.CSTNode, Scope]); records
  global-declared names per scope); ImportMover(cst.CSTTransformer) (__init__(plan:
  dict[tuple[int, int], SmallImport | None], inserts: dict[int, list[cst.BaseStatement]]);
  leave_FunctionDef/leave_ClassDef insert prepared import lines after the docstring;
  leave_Module applies the removal/substitution plan and cleans up semicolons and leading
  blank lines); LoggingArgumentParser(argparse.ArgumentParser) (error() logs
  "Argument error: {message}" via loguru, prints usage to stderr, exits 2).
- I/O helpers (exact signatures): _make_diff(path: Path, before: str, after: str) -> str
  (unified diff, both file labels str(path), each line newline-terminated);
  _stat_identity(info: os.stat_result) -> tuple of (st_dev, st_ino, st_size, st_mtime_ns,
  st_ctime_ns, st_mode, st_nlink); _write_atomic(path: Path, data: bytes, original:
  os.stat_result) -> None; _process_one(path: Path, *, dry_run: bool, include_diff: bool,
  third_party_only: bool = False) -> FileResult; discover_files(paths: list[Path], state:
  DiscoveryState, extra_excludes: frozenset[str] = frozenset()) -> Iterator[Path];
  _configure_logging(mode: ColorMode) -> None; build_parser() -> LoggingArgumentParser;
  main(argv: list[str] | None = None) -> int; guard "if __name__ == '__main__':
  raise SystemExit(main())".
- argparse: description "Move module imports into every function/class that uses them.
  Validate generated Python before atomic writes; tuned for Termux and multi-core runs.",
  RawDescriptionHelpFormatter, epilog with usage examples ("python move_imports.py",
  "python move_imports.py src/a.py src/b.py pkg/", "python move_imports.py --check pkg/",
  "python move_imports.py --dry-run -j 2 pkg/", "python move_imports.py --diff --color
  always .", "python move_imports.py -3 --diff ." plus the notes "--check, --diff, and
  --dry-run never write files." and "LibCST parses each source file in memory; paths/results
  stream, file text does not."). Options: paths nargs="*" type=Path default [Path()] metavar
  PATH; -c/--check; -d/--diff; -D/--dry-run; --third-party-only/-3; --jobs/-j default
  "auto" metavar "N|auto"; -e/--exclude (append, metavar NAME); -C/--color choices
  (auto, always, never) default auto. Parsing uses parse_intermixed_args.

ARCHITECTURE & ALGORITHMS
- analyze() builds: (a) a plan mapping (statement index, small-statement index) of the
  module body to the replacement import (subset of kept aliases) or None (remove entirely);
  (b) inserts mapping id(owner FunctionDef/ClassDef) to ready-to-insert
  SimpleStatementLine nodes. Import assignments are gathered from the global scope keyed by
  (id(import statement), id(bound node)); a name qualifies only when it has exactly one
  global assignment. When a whole single-import line moves to exactly one owner, the original
  statement line is reused (leading lines kept only when they carry comments; a trailing
  comment after a semicolon is preserved with its spacing); otherwise per-owner subset
  imports are synthesized via subset_import(..., inserted=True).
- References are considered only when they resolve to the import in question (function and
  comprehension scopes must bind the name to this import; module/class references always
  count as uses and block the move since they have no function owner).
- move_imports() runs MetadataWrapper(cst.parse_module(source)) (BOM stripped before parsing
  and re-prefixed after), analyze(), then ImportMover; the result is compiled before return.
- _process_one(): stat, read bytes, re-stat identity check ("File changed while being read:
  {path}"), encoding via tokenize.detect_encoding, decode, move_imports (with
  local_modules(path) when third_party_only), no-op detection, hard-link refusal ("Cannot
  atomically replace hard-linked file: {path}"), optional diff, then _write_atomic unless
  dry-run. Any exception becomes FileResult.error = "{type name}: {exc}".
- _write_atomic(): NamedTemporaryFile (prefix ".{name}.", suffix ".tmp", same directory,
  delete=False), write + flush + fsync, chmod to the original mode, re-stat identity check
  ("File changed during processing; refusing overwrite: {path}"), os.replace, temp unlinked
  in finally.
- main(): configures loguru twice (initial "auto", then the requested mode), resolves
  workers, streams discovery, submits _process_one per file to a ThreadPoolExecutor (the
  first file is submitted before consuming the rest of the iterator so discovery and
  processing overlap), aggregates as_completed results, and prints the summary. Mode name
  logged as "Starting {n} worker(s) in {diff|check|dry-run|write} mode"; "Finished {n}
  files: {summary}" logged at info. "No Python source files found" is a warning; an empty
  run with errors exits 1, without errors exits 0. KeyboardInterrupt exits 130 with
  "Interrupted after {n} changes; completed file writes remain applied".

EDGE CASES & ERROR HANDLING
- Never moves: __future__ imports, star imports, "__all__" bindings, multi-assigned names,
  names referenced at module or class level, annotation-only uses (string annotations or
  under future-annotations), names declared global or rebound in a candidate owner, imports
  sharing a statement line with comments when a split would be needed, dotted bindings used
  via their root name, wildcard imports.
- Hard-linked files and files that change mid-read or mid-write are refused, never clobbered.
- UTF-8 BOM and PEP 263 encodings are preserved (decode with detected encoding, re-encode for
  write; utf-8-sig BOM handled in validation).
- Symlinked files and directories are never followed or rewritten; walk errors are logged and
  counted, not fatal.
- Generated output that fails compile() is never written (InvalidPythonError per file).
- Invalid --jobs values and usage errors exit 2 through LoggingArgumentParser.error.

NON-FUNCTIONAL
- Deterministic: sorted directory traversal, deterministic diff labels, no timestamps.
- Atomicity: fsync + identity re-check + os.replace; dry modes guaranteed side-effect free.
- Performance: files processed concurrently in a thread pool (LibCST releases the GIL only
  partly; worker count is a knob), lru_cache on per-directory module listings, streaming
  discovery; each file's text is held in memory only while processing it.
- Portability: Termux detection adjusts default workers; no shell-outs; pure LibCST rewrite
  preserves formatting and comments."""

from __future__ import annotations
import argparse
from collections import defaultdict
from dataclasses import dataclass, field
import difflib
from fnmatch import translate
from functools import lru_cache
import io
import os
from pathlib import Path
import re
import stat
import sys
import tokenize
from typing import Any, Iterable, Iterator, Literal, TypeGuard, cast

import libcst as cst
from libcst.metadata import MetadataWrapper, ScopeProvider
from libcst.metadata.scope_provider import (
    Access,
    AnnotationScope,
    ClassScope,
    ComprehensionScope,
    FunctionScope,
    GlobalScope,
    ImportAssignment,
    Scope,
)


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


OwnerNode = cst.FunctionDef | cst.ClassDef
OwnerScope = FunctionScope | ClassScope
SmallImport = cst.Import | cst.ImportFrom
ColorMode = Literal["auto", "always", "never"]

DEFAULT_WORKERS: int = 8
DISCOVER_SUFFIXES: frozenset[str] = frozenset({".py", ".pyw"})
SKIP_DIRS: frozenset[str] = frozenset({
    ".cache",
    ".git",
    ".hg",
    ".mypy_cache",
    ".nox",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "env",
    "node_modules",
    "venv",
})


@dataclass(frozen=True, slots=True)
class FileResult:
    path: Path
    changed: bool
    diff: str = ""
    error: str | None = None


@dataclass(slots=True)
class DiscoveryState:
    seen: set[Path] = field(default_factory=set)
    discovered: int = 0
    errors: int = 0


class InvalidPythonError(ValueError):
    pass


def is_termux() -> bool:
    if "TERMUX_VERSION" in os.environ or ("PREFIX" in os.environ and "com.termux" in os.environ["PREFIX"]):
        return True
    return Path("/data/data/com.termux").exists()


def resolve_worker_count(jobs_arg: str) -> int:
    cpu_count = os.cpu_count() or 2
    if jobs_arg == "auto":
        if is_termux():
            return max(1, min(4, cpu_count))
        return max(1, min(DEFAULT_WORKERS, cpu_count))
    try:
        parsed = int(jobs_arg)
    except ValueError as exc:
        msg = f"Invalid --jobs value: {jobs_arg!r} (expected 'auto' or positive integer)"
        raise argparse.ArgumentTypeError(msg) from exc
    if parsed < 1:
        msg = f"--jobs must be at least 1, got {parsed}"
        raise argparse.ArgumentTypeError(msg)
    return parsed


def binding_name(alias: cst.ImportAlias) -> str:
    if alias.asname is not None:
        return cst.ensure_type(alias.asname.name, cst.Name).value
    expr: cst.BaseExpression = alias.name
    while isinstance(expr, cst.Attribute):
        expr = expr.value
    return cst.ensure_type(expr, cst.Name).value


def is_import(node: cst.CSTNode) -> TypeGuard[SmallImport]:
    return isinstance(node, (cst.Import, cst.ImportFrom))


def is_future_import(node: cst.CSTNode) -> bool:
    return (
        isinstance(node, cst.ImportFrom)
        and isinstance(node.module, cst.Name)
        and node.module.value == "__future__"
        and not node.relative
    )


def owner_for_access(scope: Scope | None) -> tuple[OwnerNode, OwnerScope] | None:
    access_scope = scope
    current = scope
    while current is not None and not isinstance(current, GlobalScope):
        node = getattr(current, "node", None)
        if isinstance(current, FunctionScope) and isinstance(node, cst.FunctionDef):
            return node, current
        if (
            isinstance(current, ClassScope)
            and isinstance(node, cst.ClassDef)
            and (
                current is access_scope
                or (isinstance(access_scope, AnnotationScope) and access_scope.parent is current)
            )
        ):
            return node, current
        parent = getattr(current, "parent", None)
        if parent is current:
            break
        current = parent if isinstance(parent, Scope) else None
    return None


def root_name(node: cst.CSTNode) -> str | None:
    current: cst.CSTNode = node
    while isinstance(current, cst.Attribute):
        current = current.value
    return current.value if isinstance(current, cst.Name) else None


def references_import(ref: Access, name: str, assignments: Iterable[ImportAssignment]) -> bool:
    if not isinstance(ref.scope, (FunctionScope, ComprehensionScope)):
        return True
    if root_name(ref.node) != name:
        return True
    root_assignments = set(ref.scope[name])
    return any(assignment.name == name and assignment in root_assignments for assignment in assignments)


class CommentFinder(cst.CSTVisitor):
    def __init__(self) -> None:
        super().__init__()
        self.found: bool = False

    def visit_Comment(self, node: cst.Comment) -> bool | None:
        self.found = True
        return False


def contains_comment(node: cst.CSTNode) -> bool:
    finder = CommentFinder()
    node.visit(finder)
    return finder.found


def subset_import(original: SmallImport, aliases: Iterable[cst.ImportAlias], *, inserted: bool) -> SmallImport:
    names = list(aliases)
    if not names:
        msg = "subset_import requires at least one alias"
        raise ValueError(msg)
    if isinstance(original, cst.Import):
        names[-1] = names[-1].with_changes(comma=cst.MaybeSentinel.DEFAULT)
        return original.with_changes(
            names=names, semicolon=cst.MaybeSentinel.DEFAULT if inserted else original.semicolon
        )
    if isinstance(original.names, cst.ImportStar):
        msg = "Cannot subset wildcard import"
        raise ValueError(msg)
    if original.lpar is not None:
        original_last = original.names[-1]
        names[-1] = names[-1].with_changes(comma=original_last.comma)
    else:
        names[-1] = names[-1].with_changes(comma=cst.MaybeSentinel.DEFAULT)
    return original.with_changes(names=names, semicolon=cst.MaybeSentinel.DEFAULT if inserted else original.semicolon)


@lru_cache(maxsize=None)
def _modules_in(directory: Path) -> frozenset[str]:
    from loguru import logger

    names: set[str] = set()
    try:
        for entry in directory.iterdir():
            if entry.suffix in DISCOVER_SUFFIXES and entry.is_file():
                names.add(entry.stem)
            elif entry.name not in SKIP_DIRS and entry.is_dir() and any(_scandir_glob(entry, "*.py")):
                names.add(entry.name)
    except OSError as exc:
        logger.warning("Cannot list {} for local module detection: {}", directory, exc)
    return frozenset(names)


def local_modules(path: Path) -> frozenset[str]:
    """First-party names visible from the file, its package parents, the cwd and ./src."""
    directory = path.resolve().parent
    roots = {directory, Path.cwd(), Path.cwd() / "src"}
    while (directory / "__init__.py").is_file() and directory.parent != directory:
        directory = directory.parent
        roots.add(directory)
    return frozenset().union(*(_modules_in(root) for root in roots if root.is_dir()))


def is_third_party(module: str, local: frozenset[str]) -> bool:
    """module is an absolute dotted name; an empty string means a relative import."""
    root = module.split(".", maxsplit=1)[0]
    return bool(root) and root not in sys.stdlib_module_names and root not in local


def imported_module(small: SmallImport, alias: cst.ImportAlias) -> str:
    if isinstance(small, cst.Import):
        return cst.helpers.get_full_name_for_node(alias.name) or ""
    if small.relative or small.module is None:
        return ""
    return cst.helpers.get_full_name_for_node(small.module) or ""


def is_docstring(stmt: cst.BaseStatement) -> bool:
    if not isinstance(stmt, cst.SimpleStatementLine) or not stmt.body:
        return False
    first = stmt.body[0]
    return isinstance(first, cst.Expr) and isinstance(first.value, (cst.SimpleString, cst.ConcatenatedString))


def block_for_insertion(body: cst.BaseSuite, imports: list[cst.BaseStatement]) -> cst.IndentedBlock:
    if isinstance(body, cst.SimpleStatementSuite):
        indented = cst.IndentedBlock(
            body=[cst.SimpleStatementLine(body=list(body.body), trailing_whitespace=body.trailing_whitespace)]
        )
    elif isinstance(body, cst.IndentedBlock):
        indented = body
    else:
        msg = f"Unsupported suite type for block insertion: {type(body).__name__}"
        raise TypeError(msg)

    statements: list[cst.BaseStatement] = list(indented.body)
    if statements and isinstance(statements[0], cst.SimpleStatementLine):
        first = statements[0]
        if is_docstring(first) and len(first.body) > 1:
            doc = first.body[0].with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
            statements[:1] = [
                cst.SimpleStatementLine(body=[doc], leading_lines=first.leading_lines),
                first.with_changes(body=first.body[1:], leading_lines=()),
            ]
    index = 1 if statements and is_docstring(statements[0]) else 0
    statements[index:index] = imports
    return indented.with_changes(body=statements)


class GlobalDeclarations(cst.CSTVisitor):
    def __init__(self, scopes: dict[cst.CSTNode, Scope]) -> None:
        super().__init__()
        self.scopes = scopes
        self.names: dict[Scope, set[str]] = defaultdict(set)

    def visit_Global(self, node: cst.Global) -> bool | None:
        scope = self.scopes.get(node)
        if scope is not None:
            self.names[scope].update(item.name.value for item in node.names)
        return False


def analyze(
    module: cst.Module, wrapper: MetadataWrapper, *, third_party_only: bool = False, local: frozenset[str] = frozenset()
) -> tuple[dict[tuple[int, int], SmallImport | None], dict[int, list[cst.BaseStatement]]]:
    scopes = cast("dict[cst.CSTNode, Scope]", wrapper.resolve(ScopeProvider))
    global_scope = scopes.get(module)
    if not isinstance(global_scope, GlobalScope):
        msg = "Expected GlobalScope for module root"
        raise RuntimeError(msg)

    declarations = GlobalDeclarations(scopes)
    module.visit(declarations)

    assignments_by_alias: dict[tuple[int, int], list[ImportAssignment]] = defaultdict(list)
    for assignment in global_scope.assignments:
        if isinstance(assignment, ImportAssignment):
            as_name_id = id(assignment.as_name) if assignment.as_name is not None else 0
            assignments_by_alias[(id(assignment.node), as_name_id)].append(assignment)

    plan: dict[tuple[int, int], SmallImport | None] = {}
    inserts: dict[int, list[cst.BaseStatement]] = defaultdict(list)

    future_annotations = any(
        isinstance(stmt, cst.SimpleStatementLine)
        and any(
            isinstance(small, cst.ImportFrom)
            and is_future_import(small)
            and not isinstance(small.names, cst.ImportStar)
            and any(isinstance(alias.name, cst.Name) and alias.name.value == "annotations" for alias in small.names)
            for small in stmt.body
        )
        for stmt in module.body
    )

    for i, statement in enumerate(module.body):
        if not isinstance(statement, cst.SimpleStatementLine):
            continue
        for j, small in enumerate(statement.body):
            if not is_import(small):
                continue
            if is_future_import(small) or isinstance(small.names, cst.ImportStar):
                continue

            groups: dict[int, list[cst.ImportAlias]] = defaultdict(list)
            kept: list[cst.ImportAlias] = []

            for alias in small.names:
                if third_party_only and not is_third_party(imported_module(small, alias), local):
                    kept.append(alias)
                    continue
                name = binding_name(alias)
                bound_node: cst.CSTNode = alias.asname.name if alias.asname is not None else alias.name
                assignments = assignments_by_alias.get((id(small), id(bound_node)), [])
                global_name_assignments = global_scope[name]
                if not assignments or len(global_name_assignments) != 1 or name == "__all__":
                    kept.append(alias)
                    continue

                references: set[Access] = set()
                for assignment in assignments:
                    for ref in assignment.references:
                        if isinstance(ref, Access) and references_import(ref, name, assignments):
                            references.add(ref)

                destinations: dict[int, tuple[OwnerNode, OwnerScope]] = {}
                unsafe = not references
                for ref in references:
                    if ref.is_annotation and (
                        future_annotations or isinstance(ref.node, (cst.SimpleString, cst.ConcatenatedString))
                    ):
                        unsafe = True
                        break
                    result = owner_for_access(ref.scope)
                    if result is None:
                        unsafe = True
                        break
                    owner, owner_scope = result
                    if name in declarations.names.get(owner_scope, set()) or owner_scope[name]:
                        unsafe = True
                        break
                    destinations[id(owner)] = result

                if unsafe:
                    kept.append(alias)
                    continue

                for owner_id in destinations:
                    groups[owner_id].append(alias)

            if not groups:
                continue

            split = bool(kept) or len(groups) > 1
            comment_on_line = contains_comment(statement)
            comment_in_import = contains_comment(small)
            if (split and comment_in_import) or (comment_on_line and (split or len(statement.body) > 1)):
                continue

            all_to_one = not kept and len(groups) == 1
            if all_to_one and len(statement.body) == 1:
                owner_id = next(iter(groups))
                leading = (
                    statement.leading_lines if any(line.comment is not None for line in statement.leading_lines) else ()
                )
                moved_line: cst.SimpleStatementLine = statement.with_changes(
                    body=[small.with_changes(semicolon=cst.MaybeSentinel.DEFAULT)], leading_lines=leading
                )
                if (
                    isinstance(small.semicolon, cst.Semicolon)
                    and isinstance(small.semicolon.whitespace_after, cst.SimpleWhitespace)
                    and statement.trailing_whitespace.comment is not None
                ):
                    spacing = small.semicolon.whitespace_after.value + statement.trailing_whitespace.whitespace.value
                    moved_line = moved_line.with_changes(
                        trailing_whitespace=statement.trailing_whitespace.with_changes(
                            whitespace=cst.SimpleWhitespace(value=spacing)
                        )
                    )
                inserts[owner_id].append(moved_line)
            else:
                for owner_id, aliases in groups.items():
                    imported: SmallImport
                    if all_to_one:
                        imported = small.with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
                    else:
                        imported = subset_import(small, aliases, inserted=True)
                    inserts[owner_id].append(cst.SimpleStatementLine(body=[imported]))

            plan[(i, j)] = subset_import(small, kept, inserted=False) if kept else None

    return plan, inserts


class ImportMover(cst.CSTTransformer):
    def __init__(
        self, plan: dict[tuple[int, int], SmallImport | None], inserts: dict[int, list[cst.BaseStatement]]
    ) -> None:
        super().__init__()
        self.plan = plan
        self.inserts = inserts

    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.FunctionDef:
        lines = self.inserts.get(id(original_node))
        if not lines:
            return updated_node
        return updated_node.with_changes(body=block_for_insertion(updated_node.body, lines))

    def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef) -> cst.ClassDef:
        lines = self.inserts.get(id(original_node))
        if not lines:
            return updated_node
        return updated_node.with_changes(body=block_for_insertion(updated_node.body, lines))

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        new_body: list[cst.BaseStatement] = []
        first_original_index: int | None = None
        for i, (original, updated) in enumerate(zip(original_node.body, updated_node.body)):
            if not isinstance(original, cst.SimpleStatementLine):
                if first_original_index is None:
                    first_original_index = i
                new_body.append(updated)
                continue
            assert isinstance(updated, cst.SimpleStatementLine)
            items: list[cst.SmallStatement] = []
            last_kept = -1
            for j, updated_small in enumerate(updated.body):
                replacement = self.plan.get((i, j), updated_small)
                if replacement is not None:
                    items.append(replacement)
                    last_kept = j
            if items:
                if last_kept < len(original.body) - 1:
                    items[-1] = items[-1].with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
                if first_original_index is None:
                    first_original_index = i
                new_body.append(updated.with_changes(body=items))
        if new_body and first_original_index and isinstance(new_body[0], cst.SimpleStatementLine):
            first = new_body[0]
            leading = list(first.leading_lines)
            while leading and leading[0].comment is None:
                leading.pop(0)
            new_body[0] = first.with_changes(leading_lines=leading)
        return updated_node.with_changes(body=new_body)


def validate_python_code(source: str, *, filename: str = "<string>", encoding: str = "utf-8") -> None:
    if source.startswith("\ufeff") and encoding.lower().replace("_", "-") == "utf-8-sig":
        source = source[1:]
    try:
        compile(source.encode(encoding), filename, "exec", dont_inherit=True)
    except (SyntaxError, UnicodeError, ValueError) as exc:
        msg = f"Invalid Python generated for {filename}: {exc}"
        raise InvalidPythonError(msg) from exc


def move_imports(
    source: str,
    *,
    filename: str = "<string>",
    encoding: str = "utf-8",
    third_party_only: bool = False,
    local: frozenset[str] = frozenset(),
) -> str:
    bom = "\ufeff" if source.startswith("\ufeff") else ""
    wrapper = MetadataWrapper(cst.parse_module(source[len(bom) :]))
    plan, inserts = analyze(wrapper.module, wrapper, third_party_only=third_party_only, local=local)
    transformed = wrapper.module.visit(ImportMover(plan, inserts))
    assert isinstance(transformed, cst.Module)
    result = bom + transformed.code
    validate_python_code(result, filename=filename, encoding=encoding)
    return result


def _make_diff(path: Path, before: str, after: str) -> str:
    return "".join(
        line + "\n"
        for line in difflib.unified_diff(
            before.splitlines(), after.splitlines(), fromfile=str(path), tofile=str(path), lineterm=""
        )
    )


def _color_enabled(mode: ColorMode, stream: Any) -> bool:
    isatty = getattr(stream, "isatty", None)
    return mode == "always" or (mode == "auto" and callable(isatty) and bool(isatty()))


def _style(text: str, ansi_code: str, enabled: bool) -> str:
    return f"\x1b[{ansi_code}m{text}\x1b[0m" if enabled else text


def color_diff(diff: str, *, enabled: bool) -> str:
    if not enabled:
        return diff
    output: list[str] = []
    for line in diff.splitlines(keepends=True):
        content = line.rstrip("\r\n")
        newline = line[len(content) :]
        if content.startswith(("--- ", "+++ ")):
            code = "1;36"
        elif content.startswith("@@"):
            code = "36"
        elif content.startswith("-"):
            code = "31"
        elif content.startswith("+"):
            code = "32"
        else:
            output.append(line)
            continue
        output.append(_style(content, code, True) + newline)
    return "".join(output)


def _stat_identity(info: os.stat_result) -> tuple[int, int, int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode, info.st_nlink)


def _write_atomic(path: Path, data: bytes, original: os.stat_result) -> None:
    import tempfile

    target = path.resolve(strict=True)
    if original.st_nlink > 1:
        msg = f"Cannot atomically replace hard-linked file: {path}"
        raise RuntimeError(msg)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, stat.S_IMODE(original.st_mode))
        if _stat_identity(target.stat()) != _stat_identity(original):
            msg = f"File changed during processing; refusing overwrite: {path}"
            raise RuntimeError(msg)
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _process_one(path: Path, *, dry_run: bool, include_diff: bool, third_party_only: bool = False) -> FileResult:
    try:
        original = path.stat()
        raw = path.read_bytes()
        if _stat_identity(path.stat()) != _stat_identity(original):
            msg = f"File changed while being read: {path}"
            raise RuntimeError(msg)
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
        source = raw.decode(encoding)
        del raw
        updated = move_imports(
            source,
            filename=str(path),
            encoding=encoding,
            third_party_only=third_party_only,
            local=local_modules(path) if third_party_only else frozenset(),
        )
        if updated == source:
            return FileResult(path=path, changed=False)
        if original.st_nlink > 1:
            msg = f"Cannot atomically replace hard-linked file: {path}"
            raise RuntimeError(msg)
        diff = _make_diff(path, source, updated) if include_diff else ""
        if not dry_run:
            _write_atomic(path, updated.encode(encoding), original)
        return FileResult(path=path, changed=True, diff=diff)
    except Exception as exc:
        return FileResult(path=path, changed=False, error=f"{type(exc).__name__}: {exc}")


def process_file(path: Path, *, third_party_only: bool = False) -> FileResult:
    from loguru import logger

    result = _process_one(path, dry_run=False, include_diff=False, third_party_only=third_party_only)
    if result.error is not None:
        logger.error("Failed {}: {}", path, result.error)
        msg = f"Failed {path}: {result.error}"
        raise RuntimeError(msg)
    if result.changed:
        print(f"Updated {path}")
    else:
        print(f"No changes for {path}")
    return result


def discover_files(
    paths: list[Path], state: DiscoveryState, extra_excludes: frozenset[str] = frozenset()
) -> Iterator[Path]:
    from loguru import logger

    excluded = SKIP_DIRS | extra_excludes

    def unique(path: Path) -> Iterator[Path]:
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            logger.error("Cannot resolve {}: {}", path, exc)
            state.errors += 1
            return
        if resolved not in state.seen:
            state.seen.add(resolved)
            state.discovered += 1
            yield path

    def on_walk_error(exc: OSError) -> None:
        logger.error("Cannot scan directory: {}", exc)
        state.errors += 1

    for raw_path in paths:
        try:
            if raw_path.name in extra_excludes:
                continue
            if raw_path.is_file():
                yield from unique(raw_path)
            elif raw_path.is_dir():
                for root, directories, names in os.walk(
                    raw_path, topdown=True, followlinks=False, onerror=on_walk_error
                ):
                    directories[:] = sorted(name for name in directories if name not in excluded)
                    root_path = Path(root)
                    for name in sorted(names):
                        if name in excluded:
                            continue
                        candidate = root_path / name
                        if candidate.suffix in DISCOVER_SUFFIXES and not candidate.is_symlink():
                            yield from unique(candidate)
            else:
                logger.error("Not a file or directory: {}", raw_path)
                state.errors += 1
        except (OSError, RuntimeError) as exc:
            logger.error("Cannot inspect {}: {}", raw_path, exc)
            state.errors += 1


def _configure_logging(mode: ColorMode) -> None:
    from loguru import logger

    logger.remove()
    logger.add(
        sys.stderr,
        format="<level>{level}</level>: {message}",
        colorize=_color_enabled(mode, sys.stderr),
        backtrace=False,
        diagnose=False,
    )


class LoggingArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        from loguru import logger

        logger.error("Argument error: {}", message)
        self.print_usage(sys.stderr)
        raise SystemExit(2)


def build_parser() -> LoggingArgumentParser:
    parser = LoggingArgumentParser(
        description=(
            "Move module imports into every function/class that uses them. "
            "Validate generated Python before atomic writes; tuned for Termux and multi-core runs."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python move_imports.py                          # recurse through .\n"
            "  python move_imports.py src/a.py src/b.py pkg/   # write multiple inputs\n"
            "  python move_imports.py --check pkg/             # CI check (exit 1 if changes)\n"
            "  python move_imports.py --dry-run -j 2 pkg/      # preview with 2 workers\n"
            "  python move_imports.py --diff --color always .  # colored patch only\n"
            "  python move_imports.py -3 --diff .              # third-party imports only\n"
            "\n--check, --diff, and --dry-run never write files.\n"
            "LibCST parses each source file in memory; paths/results stream, file text does not."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        default=[Path()],
        metavar="PATH",
        help="Python file(s) and/or recursive directories (default: .)",
    )
    parser.add_argument(
        "-c",
        "--check",
        action="store_true",
        help="exit with status 1 if any files would be modified without writing changes",
    )
    parser.add_argument(
        "-d", "--diff", action="store_true", help="show a colored unified diff without changing any files"
    )
    parser.add_argument(
        "-D", "--dry-run", action="store_true", help="report files that would change without changing them"
    )
    parser.add_argument(
        "--third-party-only",
        "-3",
        action="store_true",
        help="move only third-party imports; stdlib, relative and local imports stay at top level",
    )
    parser.add_argument(
        "--jobs", "-j", default="auto", metavar="N|auto", help="worker count or 'auto' (default: auto; Termux-aware)"
    )
    parser.add_argument(
        "-e",
        "--exclude",
        action="append",
        default=[],
        metavar="NAME",
        help="additional directory or file name to skip (repeatable)",
    )
    parser.add_argument(
        "-C",
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="when to color diffs and status output (default: auto)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from loguru import logger

    _configure_logging("auto")
    args = build_parser().parse_intermixed_args(argv)
    raw_paths = cast("list[Path]", args.paths)
    paths = raw_paths or [Path()]
    mode = cast("ColorMode", args.color)
    check_requested = cast("bool", args.check)
    diff_requested = cast("bool", args.diff)
    dry_run = cast("bool", args.dry_run) or diff_requested or check_requested
    extra_excludes = frozenset(cast("list[str]", args.exclude))
    third_party_only = cast("bool", args.third_party_only)
    workers = resolve_worker_count(cast("str", args.jobs))

    _configure_logging(mode)
    state = DiscoveryState()
    files_iter = discover_files(paths, state, extra_excludes=extra_excludes)
    try:
        first = next(files_iter, None)
    except Exception:
        logger.exception("Discovery failed before workers could start")
        return 1

    if first is None:
        if not state.errors:
            logger.warning("No Python source files found")
        return 1 if state.errors else 0

    mode_name = "diff" if diff_requested else "check" if check_requested else "dry-run" if dry_run else "write"
    logger.info("Starting {} worker(s) in {} mode", workers, mode_name)
    color = _color_enabled(mode, sys.stdout)
    changed = 0
    unchanged = 0
    file_errors = 0

    try:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [
                executor.submit(
                    _process_one, first, dry_run=dry_run, include_diff=diff_requested, third_party_only=third_party_only
                )
            ]
            for path in files_iter:
                futures.append(
                    executor.submit(
                        _process_one,
                        path,
                        dry_run=dry_run,
                        include_diff=diff_requested,
                        third_party_only=third_party_only,
                    )
                )

            for fut in as_completed(futures):
                result = fut.result()
                if result.error is not None:
                    logger.error("Failed {}: {}", result.path, result.error)
                    file_errors += 1
                elif result.changed:
                    changed += 1
                    if diff_requested:
                        sys.stdout.write(color_diff(result.diff, enabled=color))
                    else:
                        message = f"Would update {result.path}" if dry_run else f"Updated {result.path}"
                        print(_style(message, "33" if dry_run else "32", color))
                else:
                    unchanged += 1
                    if not diff_requested:
                        print(_style(f"No changes for {result.path}", "36", color))
    except KeyboardInterrupt:
        logger.error("Interrupted after {} changes; completed file writes remain applied", changed)
        return 130
    except Exception:
        logger.exception("Parallel processing failed after {} changes; completed writes remain", changed)
        return 1

    errors = state.errors + file_errors
    summary = f"{changed} changed, {unchanged} unchanged, {errors} errors"
    logger.info("Finished {} files: {}", state.discovered, summary)
    if not diff_requested:
        print(_style(summary, "36", color))
    if errors:
        return 1
    if check_requested and changed > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
