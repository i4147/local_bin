#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: move-imports.py, a Python import lazifier/hoister CLI.

PURPOSE & SCOPE
- Implement a refactoring CLI that moves eligible top-level Python imports into the
  function/method/class scopes that actually use them (lazy imports), optionally moves
  annotation-only imports into an 'if TYPE_CHECKING:' block, and can undo the transformation
  (restore backups, or hoist function/class-level imports back to the module header).
- Analysis is done on the ast; rewriting is done with libcst so comments and formatting are
  preserved; every rewrite is compile() verified before it is returned or written.
- libcst is a hard dependency: on ImportError print
  "Error: this tool requires the 'libcst' package.\nInstall it with: pip install libcst" to
  stderr and exit 1 at import time.

CLI SURFACE (exact; prog "move_imports.py"; description is the literal multi-line string
"Move eligible top-level Python imports into lazy function/method imports. Files are updated
in place by default; pass --diff / --dry-run / --check to preview without writing.")
- targets: nargs="*", type=Path, help "One or more .py files or directories (default: current
  directory)." Empty defaults to [Path()] (cwd).
- -b/--backup: create "<file>.py.bak" backups (shutil.copy2) before writing.
- -d/--diff: print a colored unified diff (implies no write).
- -n/--dry-run: preview without modifying files (implies no write).
- -c/--check: "Exit 1 if any file would change, 0 otherwise. Never writes."
- -u/--undo: restore from <file>.bak if present, or hoist local imports with --force.
- -f/--force: with --undo, hoist all function/class-level imports to the file header.
- -t/--type-checking: move annotation-only imports into an 'if TYPE_CHECKING:' block.
- -e/--exclude DIR: action append, default [] - extra directory names to skip (repeatable),
  unioned with DEFAULT_EXCLUDED_DIRS.
- -j/--jobs N: int, default 0 - worker processes (0 = auto: min(files, cpu_count) for
  multi-file runs, else 1).
- Exit codes: 0 ok (including "no .py files found" after a stderr note); 1 when --check found
  changes; 2 for target validation errors or any per-file error.

ANALYSIS SEMANTICS (which imports move)
- Parse with ast; run ScopeAnalyzer (an ast.NodeVisitor) building ScopeNode trees for module /
  function / class scopes; lambdas and comprehensions open nested "function" scopes (the first
  comprehension iterable is evaluated in the enclosing scope). Each scope tracks local_defs,
  global_or_nonlocal, runtime_refs, annotation_refs and eager_header_refs. Name loads record
  runtime refs (annotation refs while visiting annotations); Store/Del record defs; import
  statements record their bound names as defs; except-handler names are defs; global/nonlocal
  names are tracked so shadowing scopes are recognized.
- Eager contexts (recorded as eager_header_refs, forcing the import to stay top-level):
  decorators, function default values, class bases and metaclass keywords, and ALL annotations
  when inside a class scope or when deferred annotations are disabled; function annotations are
  deferred (annotation refs) by default.
- Per top-level import statement, skip (keep in place, with a "[skip]" note) when: it is a
  wildcard import; its module is literally "future"; the statement text contains a comment with
  type:/noqa/pragma/pylint/pyright (tokenize-based, TokenError counts as special) or the
  previous line is a comment (not "#!"); one statement binds the same root name twice; the
  module is in SIDE_EFFECT_MODULES (__future__, antigravity, this, site, faulthandler,
  readline, rlcompleter, gevent.monkey, eventlet.monkey_patch, dotenv, colorama, pytest,
  unittest - matched exactly or as a dotted prefix); the bound name is listed in a top-level
  __all__ = [...] literal; the bound name is imported more than once at top level or rebound
  later (any Store/Del of the name or a def/class named so in subsequent top-level statements);
  or classification says "unused".
- _classify_binding_usage over the scope tree returns: "eager" (module-level runtime/eager use,
  or any eager use anywhere, or use inside a lambda/comprehension expression scope, or any use
  in class bodies other than inside methods) -> keep; "unused" -> keep + note; "type_only"
  (only annotation references) -> TYPE_CHECKING block when enabled (unless the bound name is
  itself TYPE_CHECKING), else insert into the annotated scopes; "lazy_scopes" (runtime use only
  inside real function/method scopes) -> insert into those scopes. Child scopes that locally
  rebind the name (without global/nonlocal) are excluded; uses propagate up through
  _gather_descendant_refs.
- Output TransformPlan: remove_imports (start linenos to delete), keep_imports (lineno -> bound
  names to keep, statement partially rewritten), scope_insertions (target def/class lineno ->
  rendered import strings, dedup order-preserving), type_checking_imports, and
  add_type_checking_import (True when TYPE_CHECKING is not already imported/defined at top
  level and a block must be created).

REWRITING SEMANTICS (libcst)
- _apply_plan: cst.parse_module, MetadataWrapper + PositionProvider, then a CSTTransformer:
  top-level Import/ImportFrom statements whose start line is in remove_imports become
  RemovalSentinel; those in keep_imports keep only aliases whose bound name survives (removed
  entirely when empty); emptied SimpleStatementLines are removed; function/class defs whose
  name-start line matches scope_insertions get the parsed import statements inserted at the top
  of their body - after a leading docstring for IndentedBlock bodies, or by converting a
  SimpleStatementSuite into an IndentedBlock - deduped against imports already bound in that
  body; at module level the TYPE_CHECKING imports go into an existing 'if TYPE_CHECKING:' block
  (appended, deduped) or a newly created one (text "from typing import TYPE_CHECKING" when
  needed, "if TYPE_CHECKING:" plus 4-space indented imports) inserted after the last top-level
  import statement, else after the module docstring, else at the top.
- lazify_source(source, filename="", *, enable_type_checking: bool = False) ->
  tuple[str, list[str]]: ast.parse, splitlines; empty source returns (source, []); build the
  plan; noop plans return the source unchanged plus skip notes; otherwise rewrite via libcst
  and compile() the result (SyntaxError must never escape silently) before returning
  (new_source, skip_notes).
- undo_to_header(source, filename="") -> str: collect rendered forms ("import x [as y]" /
  "from m import n [as y]", relative dots preserved) of existing top-level imports; a
  transformer removes every Import/ImportFrom at function/class nesting depth > 0, collecting
  the rendered forms not already at top level (deduped, order-preserving); emptied lines are
  removed; hoisted statements are inserted after the module docstring and any __future__
  imports; compile() the result before returning.

FILE WORKER (process_file_worker(target: Path, opts: FileOptions) -> FileOutcome)
- Read UTF-8 (OSError -> error outcome "Error: Could not read {target}: {exc}"). Backup path is
  target.with_suffix(target.suffix + ".bak"). preview_mode = diff or dry_run or check; writes
  happen only outside preview mode.
- Undo mode: when the backup exists and not --force, restore it (optionally diffing; when
  writing, write the restored text, unlink the backup and note "Restored {target} from
  {backup}"). Without a backup and without --force: single-file runs error with "Error: No
  backup found at {backup}. Pass --undo --force to hoist all function/class-level imports to
  the head of the file."; batch runs silently no-op. With --force, run undo_to_header
  (SyntaxError -> "Error: Syntax error while parsing {target}: {exc}").
- Lazify mode: lazify_source (SyntaxError -> "Error: Syntax error in {target}: {exc}");
  --check appends "{target}: top-level imports can be lazified." to stderr when changed and
  returns early (still honoring --diff); --diff appends format_colored_diff; --dry-run (single
  file, no diff) prints the updated source and the "[skip] {note}" lines (batch runs prefix
  notes with "{target}: "); the write path re-compiles the result and refuses with
  "Error: Refusing to write {target}; result failed to compile: {exc}", then optionally backs
  up and writes. Single-file non-diff runs with no changes still print the (unchanged) source
  to stdout; unchanged batch runs print nothing.
- format_colored_diff(old, new, path, use_color=True) -> str: difflib.unified_diff with
  fromfile "a/{path}" and tofile "b/{path}"; "---"/"+++" bold, "@@" cyan, "+" green, "-" red
  (ANSI_RED "\033[31m", ANSI_GREEN "\033[32m", ANSI_CYAN "\033[36m", ANSI_BOLD "\033[1m",
  ANSI_RESET "\033[0m"); plain when color is off.

DISCOVERY & DRIVER
- discover_python_files(targets: list[Path], excluded_dirs: set[str]) -> list[Path]: explicit
  .py files plus recursive Path.walk over directories pruning excluded and any dot-prefixed
  directory names; only files ending ".py"; sorted, deduplicated.
- main(argv: list[str] | None = None) -> int: warn "Warning: designed for Python 3.14+
  (running {version})." to stderr when sys.version_info < (3, 14); parse; validate targets
  ("Error: Path not found: {t}", "Error: Target file must end with .py: {t}", "Error: Target
  must be a .py file or directory: {t}" -> exit 2); "No .py files found under {targets}" ->
  stderr, return 0; is_batch = multiple targets or any directory; use_color =
  sys.stdout.isatty(); run workers serially for 1 file/worker, else a ProcessPoolExecutor
  drained via as_completed; sort outcomes by path; write each outcome's stdout_text to stdout
  and stderr_lines to stderr; batch summary to stderr: "Scanned {n} file(s) across {w}
  worker(s): {c} {verb}, {e} error(s)." with verb "would change" under dry-run/check/diff else
  "updated". Exit 2 when any error, else 1 when --check and changes, else 0.
- 'if __name__ == "__main__": raise SystemExit(main())'.

PUBLIC INTERFACE (top-level names to pin exactly)
- Constants: SIDE_EFFECT_MODULES: frozenset[str]; DEFAULT_EXCLUDED_DIRS: frozenset[str]
  (.git .hg .svn .venv venv .env env __pycache__ .mypy_cache .pytest_cache .ruff_cache .tox
  .nox build dist node_modules site-packages); ANSI_RED/GREEN/CYAN/BOLD/RESET.
- @dataclass(frozen=True) ImportBinding(bound_name: str, stmt_index: int, is_from: bool,
  module: str | None, orig_name: str, asname: str | None, lineno: int, end_lineno: int) with
  render() -> "from {module} import {orig}[ as {asname}]" or "import {orig}[ as {asname}]".
- @dataclass(frozen=True) FileOptions(is_batch, backup, diff, dry_run, check, undo, force,
  type_checking, use_color: bool); @dataclass(frozen=True) FileOutcome(path: Path, changed:
  bool, had_error: bool, stdout_text: str = "", stderr_lines: tuple[str, ...] = ()).
- @dataclass ScopeNode(kind: Literal["module", "function", "class"], node: ast.AST, parent,
  children, local_defs, global_or_nonlocal, runtime_refs, annotation_refs, eager_header_refs).
- @dataclass TransformPlan(remove_imports: set[int], keep_imports: dict[int, set[str]],
  scope_insertions: dict[int, list[str]], type_checking_imports: list[str],
  add_type_checking_import: bool = False, skip_notes: list[str]) with is_noop().
- class ScopeAnalyzer(ast.NodeVisitor) with __init__(deferred_annotations: bool = True) and
  the visit_Methods for Module/FunctionDef/AsyncFunctionDef/ClassDef/Lambda/Name/Global/
  Nonlocal/Import/ImportFrom/ExceptHandler/AnnAssign/TypeAlias/ListComp/SetComp/GeneratorExp/
  DictComp (comprehension scopes: first iterable eager, targets/ifs/elts inside the scope).
- Helpers: _has_leading_comment(lines, start_lineno); _statement_has_special_comments(
  source_slice); _is_module_rebound_later(tree, name, after_stmt_idx);
  _gather_descendant_refs(scope, name) -> (runtime, annotation, eager); _can_receive_imports(
  scope) (True only for real FunctionDef/AsyncFunctionDef/ClassDef nodes);
  _classify_binding_usage(module_scope, name) -> (kind, target_scopes);
  _extract_bindings(stmt, idx, start_ln, end_ln) -> list[ImportBinding]; _analyze_source(tree,
  lines, enable_type_checking) -> TransformPlan.
- libcst helpers: _dotted_name_str(node); _bound_name_from_alias(alias);
  _render_import_small_statement(node); _bound_names_from_rendered(import_str);
  _existing_bound_names_in_body(body); _is_docstring_stmt(stmt);
  _insert_imports_into_body(body, import_stmts); _is_type_checking_block(stmt);
  _find_tc_insert_position(module).
- class _LazyImportTransformer(cst.CSTTransformer) (METADATA_DEPENDENCIES =
  (PositionProvider,)); _apply_plan(source, plan) -> str.
- class _UndoTransformer(cst.CSTTransformer); _find_header_insert_position(module);
  undo_to_header(source: str, filename: str = "") -> str.
- format_colored_diff(old: str, new: str, path: Path, use_color: bool = True) -> str;
  discover_python_files(targets, excluded_dirs) -> list[Path];
  lazify_source(source: str, filename: str = "", *, enable_type_checking: bool = False) ->
  tuple[str, list[str]]; process_file_worker(target: Path, opts: FileOptions) -> FileOutcome;
  parse_args(argv: list[str]) -> argparse.Namespace; main(argv) -> int.

EDGE CASES & ERROR HANDLING
- A statement importing the same root name twice is skipped whole; 'from __future__ import
  annotations' survives via the side-effect module list (the explicit silent skip only
  matches a module literally named "future" - preserve this).
- Imports used at module level, in decorators/defaults/bases, in class bodies (outside
  methods), in lambdas or comprehensions are never moved.
- TYPE_CHECKING itself is never re-imported into its own block; the block append path dedupes
  by bound names; single-line bodies are promoted to indented blocks.
- Undo restores then deletes the backup; --undo --force without a backup hoists; hoisting
  dedupes against existing header imports and lands after docstring/__future__.
- All rewrites are compile() checked twice (inside the transform entrypoints and again in the
  worker before writing); failures refuse the write and surface as per-file errors (exit 2).
- Multiprocessing workers receive (Path, FileOptions) tuples and must be picklable/top-level.

NON-FUNCTIONAL
- Preserve the Termux shebang '#!/data/data/com.termux/files/usr/bin/env python' as line 1.
- Python 3.11+ syntax with 'from __future__ import annotations'; libcst for lossless
  formatting-preserving rewrites, ast only for analysis; deterministic output (sorted
  discovery, sorted outcomes); plain write_text for in-place updates (backup only with -b)."""

from __future__ import annotations
import argparse
import ast
from dataclasses import dataclass, field
import difflib
import os
from pathlib import Path
import shutil
import sys
import tokenize
from typing import Literal


try:
    import libcst as cst
    from libcst import RemovalSentinel
    from libcst.metadata import MetadataWrapper, PositionProvider
except ImportError:
    print(
        "Error: this tool requires the 'libcst' package.\nInstall it with: pip install libcst",
        file=sys.stderr,
    )
    raise SystemExit(1)


# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

SIDE_EFFECT_MODULES: frozenset[str] = frozenset({
    "__future__",
    "antigravity",
    "this",
    "site",
    "faulthandler",
    "readline",
    "rlcompleter",
    "gevent.monkey",
    "eventlet.monkey_patch",
    "dotenv",
    "colorama",
    "pytest",
    "unittest",
})

DEFAULT_EXCLUDED_DIRS: frozenset[str] = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    ".env",
    "env",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    "build",
    "dist",
    "node_modules",
    "site-packages",
})

ANSI_RED = "\033[31m"
ANSI_GREEN = "\033[32m"
ANSI_CYAN = "\033[36m"
ANSI_BOLD = "\033[1m"
ANSI_RESET = "\033[0m"


# --------------------------------------------------------------------------- #
# Dataclasses
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ImportBinding:
    bound_name: str
    stmt_index: int
    is_from: bool
    module: str | None
    orig_name: str
    asname: str | None
    lineno: int
    end_lineno: int

    def render(self) -> str:
        if self.is_from:
            mod = self.module or ""
            alias_part = f" as {self.asname}" if self.asname else ""
            return f"from {mod} import {self.orig_name}{alias_part}"
        alias_part = f" as {self.asname}" if self.asname else ""
        return f"import {self.orig_name}{alias_part}"


@dataclass(frozen=True)
class FileOptions:
    is_batch: bool
    backup: bool
    diff: bool
    dry_run: bool
    check: bool
    undo: bool
    force: bool
    type_checking: bool
    use_color: bool


@dataclass(frozen=True)
class FileOutcome:
    path: Path
    changed: bool
    had_error: bool
    stdout_text: str = ""
    stderr_lines: tuple[str, ...] = ()


@dataclass
class ScopeNode:
    kind: Literal["module", "function", "class"]
    node: ast.AST
    parent: ScopeNode | None
    children: list[ScopeNode] = field(default_factory=list)
    local_defs: set[str] = field(default_factory=set)
    global_or_nonlocal: set[str] = field(default_factory=set)
    runtime_refs: set[str] = field(default_factory=set)
    annotation_refs: set[str] = field(default_factory=set)
    eager_header_refs: set[str] = field(default_factory=set)


@dataclass
class TransformPlan:
    # Top-level import statements to fully remove (keyed by starting line number).
    remove_imports: set[int] = field(default_factory=set)
    # Top-level import statements to partially keep: lineno -> set of bound names to KEEP.
    keep_imports: dict[int, set[str]] = field(default_factory=dict)
    # Function/class body insertions: def/class-name lineno -> list of rendered import strings.
    scope_insertions: dict[int, list[str]] = field(default_factory=dict)
    # Imports to put inside `if TYPE_CHECKING:`.
    type_checking_imports: list[str] = field(default_factory=list)
    # Whether we need to also add `from typing import TYPE_CHECKING`.
    add_type_checking_import: bool = False
    skip_notes: list[str] = field(default_factory=list)

    def is_noop(self) -> bool:
        return not (self.remove_imports or self.keep_imports or self.scope_insertions or self.type_checking_imports)


# --------------------------------------------------------------------------- #
# Scope analysis (ast-based; unchanged logic apart from lambda/comprehension
# handling noted below).
# --------------------------------------------------------------------------- #


class ScopeAnalyzer(ast.NodeVisitor):
    def __init__(self, deferred_annotations: bool = True) -> None:
        self.deferred_annotations = deferred_annotations
        self.root: ScopeNode | None = None
        self.current: ScopeNode | None = None
        self.scope_map: dict[ast.AST, ScopeNode] = {}
        self._in_annotation = False

    def _enter_scope(self, kind: Literal["module", "function", "class"], node: ast.AST) -> ScopeNode:
        scope = ScopeNode(kind=kind, node=node, parent=self.current)
        if self.current is not None:
            self.current.children.append(scope)
        else:
            self.root = scope
        self.current = scope
        self.scope_map[node] = scope
        return scope

    def _exit_scope(self) -> None:
        if self.current is not None:
            self.current = self.current.parent

    def _record_ref(self, name: str, *, eager: bool = False) -> None:
        if self.current is None:
            return
        if eager:
            self.current.eager_header_refs.add(name)
        elif self._in_annotation:
            self.current.annotation_refs.add(name)
        else:
            self.current.runtime_refs.add(name)

    def _record_def(self, name: str) -> None:
        if self.current is not None:
            self.current.local_defs.add(name)

    def _visit_annotation(self, ann: ast.expr | None) -> None:
        if ann is None:
            return
        is_eager = not self.deferred_annotations or (self.current is not None and self.current.kind == "class")
        if is_eager:
            self._visit_expr_with_eagerness(ann, eager=True)
            return
        prev_ann = self._in_annotation
        self._in_annotation = True
        try:
            self.visit(ann)
        finally:
            self._in_annotation = prev_ann

    def _visit_expr_with_eagerness(self, node: ast.AST | None, *, eager: bool) -> None:
        if node is None:
            return
        if not eager:
            self.visit(node)
            return
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                self._record_ref(sub.id, eager=True)

    def visit_Module(self, node: ast.Module) -> None:
        self._enter_scope("module", node)
        for stmt in node.body:
            self.visit(stmt)
        self._exit_scope()

    def _visit_func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self._record_def(node.name)
        for dec in node.decorator_list:
            self._visit_expr_with_eagerness(dec, eager=True)
        for default in node.args.defaults:
            self._visit_expr_with_eagerness(default, eager=True)
        for kw_default in node.args.kw_defaults:
            if kw_default is not None:
                self._visit_expr_with_eagerness(kw_default, eager=True)
        for tp in getattr(node, "type_params", ()):
            self._visit_type_param(tp)

        self._enter_scope("function", node)
        for arg in (
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
            *([node.args.vararg] if node.args.vararg else []),
            *([node.args.kwarg] if node.args.kwarg else []),
        ):
            self._record_def(arg.arg)
            self._visit_annotation(arg.annotation)
        self._visit_annotation(node.returns)
        for stmt in node.body:
            self.visit(stmt)
        self._exit_scope()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_func(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_func(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._record_def(node.name)
        for dec in node.decorator_list:
            self._visit_expr_with_eagerness(dec, eager=True)
        for base in node.bases:
            self._visit_expr_with_eagerness(base, eager=True)
        for kw in node.keywords:
            self._visit_expr_with_eagerness(kw.value, eager=True)
        for tp in getattr(node, "type_params", ()):
            self._visit_type_param(tp)
        self._enter_scope("class", node)
        for stmt in node.body:
            self.visit(stmt)
        self._exit_scope()

    def _visit_type_param(self, tp: ast.type_param) -> None:
        if isinstance(tp, ast.TypeVar):
            if tp.bound is not None:
                self._visit_annotation(tp.bound)
            if getattr(tp, "default_value", None) is not None:
                self._visit_annotation(tp.default_value)
        elif isinstance(tp, (ast.ParamSpec, ast.TypeVarTuple)):
            if getattr(tp, "default_value", None) is not None:
                self._visit_annotation(tp.default_value)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for default in node.args.defaults:
            self._visit_expr_with_eagerness(default, eager=True)
        for kw_default in node.args.kw_defaults:
            if kw_default is not None:
                self._visit_expr_with_eagerness(kw_default, eager=True)
        self._enter_scope("function", node)
        for arg in (
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
            *([node.args.vararg] if node.args.vararg else []),
            *([node.args.kwarg] if node.args.kwarg else []),
        ):
            self._record_def(arg.arg)
        self.visit(node.body)
        self._exit_scope()

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self._record_ref(node.id, eager=False)
        elif isinstance(node.ctx, (ast.Store, ast.Del)):
            self._record_def(node.id)

    def visit_Global(self, node: ast.Global) -> None:
        if self.current is not None:
            self.current.global_or_nonlocal.update(node.names)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        if self.current is not None:
            self.current.global_or_nonlocal.update(node.names)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            bound = alias.asname or alias.name.split(".", 1)[0]
            self._record_def(bound)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            if alias.name == "*":
                continue
            bound = alias.asname or alias.name
            self._record_def(bound)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.type is not None:
            self.visit(node.type)
        if node.name is not None:
            self._record_def(node.name)
        for stmt in node.body:
            self.visit(stmt)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._visit_annotation(node.annotation)
        if node.value is not None:
            self.visit(node.value)
        self.visit(node.target)

    def visit_TypeAlias(self, node: ast.TypeAlias) -> None:
        self.visit(node.name)
        for tp in node.type_params:
            self._visit_type_param(tp)
        self._visit_annotation(node.value)

    def _visit_comprehension(self, generators: list[ast.comprehension], elts: list[ast.AST], node: ast.AST) -> None:
        if generators:
            self.visit(generators[0].iter)
            self._enter_scope("function", node)
            for i, gen in enumerate(generators):
                if i > 0:
                    self.visit(gen.iter)
                self.visit(gen.target)
                for if_clause in gen.ifs:
                    self.visit(if_clause)
            for elt in elts:
                self.visit(elt)
            self._exit_scope()

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(node.generators, [node.elt], node)

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension(node.generators, [node.elt], node)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(node.generators, [node.elt], node)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node.generators, [node.key, node.value], node)


# --------------------------------------------------------------------------- #
# Analysis helpers
# --------------------------------------------------------------------------- #


def _has_leading_comment(lines: list[str], start_lineno: int) -> bool:
    if start_lineno > 1:
        prev = lines[start_lineno - 2].strip()
        if prev.startswith("#") and not prev.startswith("#!"):
            return True
    return False


def _statement_has_special_comments(source_slice: str) -> bool:
    try:
        tokens = tokenize.generate_tokens(iter(source_slice.splitlines(keepends=True)).next)
        for tok in tokens:
            if tok.type == tokenize.COMMENT:
                lower = tok.string.lower()
                if any(tag in lower for tag in ("type:", "noqa", "pragma", "pylint", "pyright")):
                    return True
    except tokenize.TokenError:
        return True
    return False


def _is_module_rebound_later(tree: ast.Module, name: str, after_stmt_idx: int) -> bool:
    for stmt in tree.body[after_stmt_idx + 1 :]:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if stmt.name == name:
                return True
            continue
        for sub in ast.walk(stmt):
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(sub, ast.Name) and sub.id == name and isinstance(sub.ctx, (ast.Store, ast.Del)):
                return True
    return False


def _gather_descendant_refs(scope: ScopeNode, name: str) -> tuple[bool, bool, bool]:
    used_runtime = name in scope.runtime_refs
    used_ann = name in scope.annotation_refs
    used_eager = name in scope.eager_header_refs
    for child in scope.children:
        if name in child.local_defs and name not in child.global_or_nonlocal:
            if name in child.eager_header_refs:
                used_eager = True
            continue
        c_rt, c_ann, c_eager = _gather_descendant_refs(child, name)
        used_runtime = used_runtime or c_rt
        used_ann = used_ann or c_ann
        used_eager = used_eager or c_eager
    return used_runtime, used_ann, used_eager


def _can_receive_imports(scope: ScopeNode) -> bool:
    """Only real function/class bodies can have imports inserted.
    Lambdas and comprehensions are expressions and cannot."""
    return isinstance(scope.node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))


def _classify_binding_usage(
    module_scope: ScopeNode, name: str
) -> tuple[Literal["eager", "unused", "type_only", "lazy_scopes"], list[ScopeNode]]:
    if name in module_scope.runtime_refs or name in module_scope.eager_header_refs:
        return "eager", []
    used_in_module_ann = name in module_scope.annotation_refs
    any_runtime_use = False
    any_ann_use = used_in_module_ann
    target_scopes: list[ScopeNode] = []

    for child in module_scope.children:
        if name in child.eager_header_refs:
            return "eager", []
        if name in child.local_defs and name not in child.global_or_nonlocal:
            continue
        c_rt, c_ann, c_eager = _gather_descendant_refs(child, name)
        if c_eager:
            return "eager", []
        if not (c_rt or c_ann):
            continue

        if child.kind == "class":
            if name in child.runtime_refs or name in child.annotation_refs or name in child.eager_header_refs:
                return "eager", []
            for method in child.children:
                if name in method.eager_header_refs:
                    return "eager", []
                if name in method.local_defs and name not in method.global_or_nonlocal:
                    continue
                m_rt, m_ann, m_eager = _gather_descendant_refs(method, name)
                if m_eager:
                    return "eager", []
                if m_rt or m_ann:
                    if isinstance(method.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        target_scopes.append(method)
                        any_runtime_use = any_runtime_use or m_rt
                        any_ann_use = any_ann_use or m_ann
                    else:
                        # lambda / comprehension inside class body -> eager
                        return "eager", []
        elif child.kind == "function":
            if not isinstance(child.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # module-level lambda / comprehension -> eager
                return "eager", []
            target_scopes.append(child)
            any_runtime_use = any_runtime_use or c_rt
            any_ann_use = any_ann_use or c_ann
        else:
            return "eager", []

    if not any_runtime_use and not any_ann_use:
        return "unused", []
    if not any_runtime_use and any_ann_use:
        return "type_only", target_scopes
    return "lazy_scopes", target_scopes


# --------------------------------------------------------------------------- #
# Analysis → TransformPlan
# --------------------------------------------------------------------------- #


def _extract_bindings(stmt: ast.Import | ast.ImportFrom, idx: int, start_ln: int, end_ln: int) -> list[ImportBinding]:
    bindings: list[ImportBinding] = []
    if isinstance(stmt, ast.Import):
        for alias in stmt.names:
            bound = alias.asname or alias.name.split(".", 1)[0]
            bindings.append(
                ImportBinding(
                    bound_name=bound,
                    stmt_index=idx,
                    is_from=False,
                    module=None,
                    orig_name=alias.name,
                    asname=alias.asname,
                    lineno=start_ln,
                    end_lineno=end_ln,
                )
            )
    else:
        mod_str = "." * stmt.level + (stmt.module or "")
        for alias in stmt.names:
            bound = alias.asname or alias.name
            bindings.append(
                ImportBinding(
                    bound_name=bound,
                    stmt_index=idx,
                    is_from=True,
                    module=mod_str,
                    orig_name=alias.name,
                    asname=alias.asname,
                    lineno=start_ln,
                    end_lineno=end_ln,
                )
            )
    return bindings


def _analyze_source(tree: ast.Module, lines: list[str], enable_type_checking: bool) -> TransformPlan:
    plan = TransformPlan()

    analyzer = ScopeAnalyzer(deferred_annotations=True)
    analyzer.visit(tree)
    assert analyzer.root is not None
    module_scope = analyzer.root

    # Counts of every top-level bound name (for "imported twice" detection).
    top_level_import_counts: dict[str, int] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                b = alias.asname or alias.name.split(".", 1)[0]
                top_level_import_counts[b] = top_level_import_counts.get(b, 0) + 1
        elif isinstance(stmt, ast.ImportFrom):
            for alias in stmt.names:
                if alias.name != "*":
                    b = alias.asname or alias.name
                    top_level_import_counts[b] = top_level_import_counts.get(b, 0) + 1

    exported_names: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    if isinstance(stmt.value, (ast.List, ast.Tuple, ast.Set)):
                        for elt in stmt.value.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                exported_names.add(elt.value)

    for idx, stmt in enumerate(tree.body):
        if not isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue

        start_ln = stmt.lineno
        end_ln = stmt.end_lineno or stmt.lineno
        stmt_slice = "".join(lines[start_ln - 1 : end_ln])

        if isinstance(stmt, ast.ImportFrom) and any(a.name == "*" for a in stmt.names):
            plan.skip_notes.append(f"Line {start_ln}: skipped wildcard import (from {stmt.module or ''} import *).")
            continue
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "future":
            continue
        if _statement_has_special_comments(stmt_slice) or _has_leading_comment(lines, start_ln):
            plan.skip_notes.append(f"Line {start_ln}: skipped import with attached comment/pragma.")
            continue

        bindings = _extract_bindings(stmt, idx, start_ln, end_ln)
        root_names = [b.bound_name for b in bindings]
        if len(set(root_names)) != len(root_names):
            plan.skip_notes.append(f"Line {start_ln}: skipped multi-import sharing root package name {root_names}.")
            continue

        kept: list[ImportBinding] = []
        moved_any = False

        for b in bindings:
            check_mod = b.module if b.is_from else b.orig_name
            if check_mod and any(check_mod == se or check_mod.startswith(f"{se}.") for se in SIDE_EFFECT_MODULES):
                plan.skip_notes.append(f"Line {start_ln}: skipped {b.render()} (known side-effect module).")
                kept.append(b)
                continue
            if b.bound_name in exported_names:
                plan.skip_notes.append(f"Line {start_ln}: skipped {b.bound_name} (listed in __all__).")
                kept.append(b)
                continue
            if top_level_import_counts.get(b.bound_name, 0) > 1 or _is_module_rebound_later(tree, b.bound_name, idx):
                plan.skip_notes.append(f"Line {start_ln}: skipped {b.bound_name} (rebound or imported multiple times).")
                kept.append(b)
                continue

            usage_kind, target_scopes = _classify_binding_usage(module_scope, b.bound_name)

            if usage_kind == "eager":
                kept.append(b)
                continue
            if usage_kind == "unused":
                plan.skip_notes.append(f"Line {start_ln}: skipped unused import {b.bound_name}.")
                kept.append(b)
                continue

            if usage_kind == "type_only":
                if enable_type_checking and b.bound_name != "TYPE_CHECKING":
                    moved_any = True
                    rendered = b.render()
                    if rendered not in plan.type_checking_imports:
                        plan.type_checking_imports.append(rendered)
                    continue
                if target_scopes:
                    moved_any = True
                    rendered = b.render()
                    for sc in target_scopes:
                        plan.scope_insertions.setdefault(sc.node.lineno, []).append(rendered)
                    continue
                kept.append(b)
                continue

            # lazy_scopes
            moved_any = True
            rendered = b.render()
            for sc in target_scopes:
                plan.scope_insertions.setdefault(sc.node.lineno, []).append(rendered)

        if moved_any:
            if not kept:
                plan.remove_imports.add(start_ln)
            else:
                plan.keep_imports[start_ln] = {kb.bound_name for kb in kept}

    if plan.type_checking_imports:
        has_tc = "TYPE_CHECKING" in module_scope.local_defs or "TYPE_CHECKING" in top_level_import_counts
        plan.add_type_checking_import = not has_tc

    return plan


# --------------------------------------------------------------------------- #
# libcst helpers
# --------------------------------------------------------------------------- #


def _dotted_name_str(node) -> str:
    if isinstance(node, cst.Name):
        return node.value
    if isinstance(node, cst.Attribute):
        return f"{_dotted_name_str(node.value)}.{node.attr.value}"
    if isinstance(node, cst.DottedName):
        return node.value
    msg = f"Unexpected name node: {type(node).__name__}"
    raise ValueError(msg)


def _bound_name_from_alias(alias: cst.ImportAlias) -> str:
    if alias.asname is not None:
        return alias.asname.name.value
    name = alias.name
    if isinstance(name, cst.Name):
        return name.value
    if isinstance(name, cst.Attribute):
        node = name
        while isinstance(node, cst.Attribute):
            node = node.value
        return node.value  # type: ignore[union-attr]
    if isinstance(name, cst.DottedName):
        return name.value.split(".")[0]
    msg = f"Unexpected alias name: {type(name).__name__}"
    raise ValueError(msg)


def _render_import_small_statement(node) -> str:
    line = cst.SimpleStatementLine(body=[node])
    return cst.Module(body=[line]).code.strip()


def _bound_names_from_rendered(import_str: str) -> set[str]:
    stmt = cst.parse_statement(import_str)
    names: set[str] = set()
    if isinstance(stmt, cst.SimpleStatementLine):
        for small in stmt.body:
            if isinstance(small, cst.Import):
                for alias in small.names:
                    names.add(_bound_name_from_alias(alias))
            elif isinstance(small, cst.ImportFrom):
                if isinstance(small.names, cst.ImportStar):
                    names.add("*")
                else:
                    for alias in small.names:
                        names.add(_bound_name_from_alias(alias))
    return names


def _existing_bound_names_in_body(body) -> set[str]:
    names: set[str] = set()
    for stmt in body:
        if not isinstance(stmt, cst.SimpleStatementLine):
            continue
        for small in stmt.body:
            if isinstance(small, cst.Import):
                for alias in small.names:
                    names.add(_bound_name_from_alias(alias))
            elif isinstance(small, cst.ImportFrom):
                if isinstance(small.names, cst.ImportStar):
                    names.add("*")
                else:
                    for alias in small.names:
                        names.add(_bound_name_from_alias(alias))
    return names


def _is_docstring_stmt(stmt) -> bool:
    if isinstance(stmt, cst.SimpleStatementLine) and len(stmt.body) == 1:
        inner = stmt.body[0]
        if isinstance(inner, cst.Expr) and isinstance(inner.value, cst.SimpleString):
            return True
    return False


def _insert_imports_into_body(body, import_stmts: list[cst.BaseStatement]):
    if isinstance(body, cst.IndentedBlock):
        stmts = list(body.body)
        insert_pos = 1 if stmts and _is_docstring_stmt(stmts[0]) else 0
        new_stmts = stmts[:insert_pos] + list(import_stmts) + stmts[insert_pos:]
        return body.with_changes(body=new_stmts)
    if isinstance(body, cst.SimpleStatementSuite):
        # Convert single-line body to indented block.
        original_line = cst.SimpleStatementLine(body=list(body.body))
        return cst.IndentedBlock(body=list(import_stmts) + [original_line])
    return body


def _is_type_checking_block(stmt) -> bool:
    if not isinstance(stmt, cst.If):
        return False
    test = stmt.test
    if isinstance(test, cst.Name) and test.value == "TYPE_CHECKING":
        return True
    return bool(isinstance(test, cst.Attribute) and test.attr.value == "TYPE_CHECKING")


def _find_tc_insert_position(module: cst.Module) -> int:
    last_import = -1
    for i, stmt in enumerate(module.body):
        if isinstance(stmt, cst.SimpleStatementLine):
            if any(isinstance(s, (cst.Import, cst.ImportFrom)) for s in stmt.body):
                last_import = i
    if last_import >= 0:
        return last_import + 1
    if module.body and _is_docstring_stmt(module.body[0]):
        return 1
    return 0


# --------------------------------------------------------------------------- #
# libcst transformer
# --------------------------------------------------------------------------- #


class _LazyImportTransformer(cst.CSTTransformer):
    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, plan: TransformPlan) -> None:
        super().__init__()
        self.plan = plan

    # -- top-level imports --------------------------------------------------- #

    def leave_Import(self, original_node, updated_node):
        pos = self.get_metadata(PositionProvider, original_node)
        return self._handle_import(updated_node, pos.start.line)

    def leave_ImportFrom(self, original_node, updated_node):
        pos = self.get_metadata(PositionProvider, original_node)
        return self._handle_import(updated_node, pos.start.line)

    def _handle_import(self, node, lineno: int):
        if lineno in self.plan.remove_imports:
            return RemovalSentinel.REMOVE
        if lineno in self.plan.keep_imports:
            keep = self.plan.keep_imports[lineno]
            if isinstance(node.names, cst.ImportStar):
                return node  # shouldn't happen, analysis skips wildcards
            new_names = [a for a in node.names if _bound_name_from_alias(a) in keep]
            if not new_names:
                return RemovalSentinel.REMOVE
            if len(new_names) == len(node.names):
                return node
            return node.with_changes(names=new_names)
        return node

    def leave_SimpleStatementLine(self, original_node, updated_node):
        if not updated_node.body:
            return RemovalSentinel.REMOVE
        return updated_node

    # -- scope-body insertions ----------------------------------------------- #

    def leave_FunctionDef(self, original_node, updated_node):
        name_pos = self.get_metadata(PositionProvider, original_node.name)
        lineno = name_pos.start.line
        return self._maybe_insert(updated_node, lineno)

    def leave_ClassDef(self, original_node, updated_node):
        name_pos = self.get_metadata(PositionProvider, original_node.name)
        lineno = name_pos.start.line
        return self._maybe_insert(updated_node, lineno)

    def _maybe_insert(self, node, lineno: int):
        import_strs = self.plan.scope_insertions.get(lineno)
        if not import_strs:
            return node
        # Dedup against any imports already in this scope body.
        existing_names = _existing_bound_names_in_body(node.body.body)
        to_add: list[str] = []
        for imp_str in import_strs:
            imp_names = _bound_names_from_rendered(imp_str)
            if not (imp_names & existing_names):
                to_add.append(imp_str)
                existing_names |= imp_names
        if not to_add:
            return node
        import_stmts = [cst.parse_statement(s) for s in to_add]
        new_body = _insert_imports_into_body(node.body, import_stmts)
        return node.with_changes(body=new_body)

    # -- TYPE_CHECKING block ------------------------------------------------- #

    def leave_Module(self, original_node, updated_node):
        if not self.plan.type_checking_imports:
            return updated_node

        for i, stmt in enumerate(updated_node.body):
            if _is_type_checking_block(stmt):
                return self._append_to_tc_block(updated_node, i, stmt)
        return self._create_tc_block(updated_node)

    def _append_to_tc_block(self, module, idx, tc_stmt):
        existing_names = _existing_bound_names_in_body(tc_stmt.body.body)
        to_add: list[str] = []
        for imp_str in self.plan.type_checking_imports:
            imp_names = _bound_names_from_rendered(imp_str)
            if not (imp_names & existing_names):
                to_add.append(imp_str)
                existing_names |= imp_names
        if not to_add:
            return module
        new_stmts = [cst.parse_statement(s) for s in to_add]
        new_block_body = list(tc_stmt.body.body) + new_stmts
        new_tc = tc_stmt.with_changes(body=tc_stmt.body.with_changes(body=new_block_body))
        new_body = list(module.body)
        new_body[idx] = new_tc
        return module.with_changes(body=new_body)

    def _create_tc_block(self, module):
        lines: list[str] = []
        if self.plan.add_type_checking_import:
            lines.append("from typing import TYPE_CHECKING")
        lines.append("if TYPE_CHECKING:")
        for imp in self.plan.type_checking_imports:
            lines.append(f"    {imp}")
        tc_module = cst.parse_module("\n".join(lines) + "\n")
        tc_stmts = list(tc_module.body)
        insert_pos = _find_tc_insert_position(module)
        new_body = list(module.body[:insert_pos]) + tc_stmts + list(module.body[insert_pos:])
        return module.with_changes(body=new_body)


def _apply_plan(source: str, plan: TransformPlan) -> str:
    module = cst.parse_module(source)
    wrapper = MetadataWrapper(module)
    transformer = _LazyImportTransformer(plan)
    new_module = wrapper.visit(transformer)
    return new_module.code


# --------------------------------------------------------------------------- #
# Public transformation entrypoints
# --------------------------------------------------------------------------- #


def lazify_source(source: str, filename: str = "", *, enable_type_checking: bool = False) -> tuple[str, list[str]]:
    """Refactor eligible top-level imports into lazy scope-local imports.

    The result is compile-checked before being returned. Raises SyntaxError
    if the transformation produced invalid code (this must not happen, but
    the check is required before any file is written).
    """
    tree = ast.parse(source, filename=filename)
    lines = source.splitlines(keepends=True)
    if not lines:
        return source, []

    plan = _analyze_source(tree, lines, enable_type_checking)
    if plan.is_noop():
        return source, plan.skip_notes

    new_source = _apply_plan(source, plan)

    # Verification: refuse to hand back source that doesn't compile.
    compile(new_source, filename or "<string>", "exec")

    return new_source, plan.skip_notes


# --------------------------------------------------------------------------- #
# Undo (hoist local imports back to module header) using libcst
# --------------------------------------------------------------------------- #


class _UndoTransformer(cst.CSTTransformer):
    def __init__(self, existing_top_level: set[str]) -> None:
        super().__init__()
        self.existing_top_level = existing_top_level
        self.hoisted: list[str] = []
        self._depth = 0

    def visit_FunctionDef(self, node):
        self._depth += 1
        return node

    def leave_FunctionDef(self, original_node, updated_node):
        self._depth -= 1
        return updated_node

    def visit_ClassDef(self, node):
        self._depth += 1
        return node

    def leave_ClassDef(self, original_node, updated_node):
        self._depth -= 1
        return updated_node

    def leave_Import(self, original_node, updated_node):
        if self._depth > 0:
            for alias in updated_node.names:
                name = _dotted_name_str(alias.name)
                if alias.asname is not None:
                    rendered = f"import {name} as {alias.asname.name.value}"
                else:
                    rendered = f"import {name}"
                if rendered not in self.existing_top_level and rendered not in self.hoisted:
                    self.hoisted.append(rendered)
            return RemovalSentinel.REMOVE
        return updated_node

    def leave_ImportFrom(self, original_node, updated_node):
        if self._depth > 0:
            rel = "." * len(updated_node.relative)
            mod_part = _dotted_name_str(updated_node.module) if updated_node.module else ""
            mod_str = rel + mod_part
            if isinstance(updated_node.names, cst.ImportStar):
                rendered = f"from {mod_str} import *"
                if rendered not in self.existing_top_level and rendered not in self.hoisted:
                    self.hoisted.append(rendered)
                return RemovalSentinel.REMOVE
            for alias in updated_node.names:
                name = _dotted_name_str(alias.name)
                if alias.asname is not None:
                    rendered = f"from {mod_str} import {name} as {alias.asname.name.value}"
                else:
                    rendered = f"from {mod_str} import {name}"
                if rendered not in self.existing_top_level and rendered not in self.hoisted:
                    self.hoisted.append(rendered)
            return RemovalSentinel.REMOVE
        return updated_node

    def leave_SimpleStatementLine(self, original_node, updated_node):
        if not updated_node.body:
            return RemovalSentinel.REMOVE
        return updated_node

    def leave_Module(self, original_node, updated_node):
        if not self.hoisted:
            return updated_node
        insert_pos = _find_header_insert_position(updated_node)
        new_stmts = [cst.parse_statement(s) for s in self.hoisted]
        new_body = list(updated_node.body[:insert_pos]) + new_stmts + list(updated_node.body[insert_pos:])
        return updated_node.with_changes(body=new_body)


def _find_header_insert_position(module: cst.Module) -> int:
    """Position right after any docstring and __future__ imports."""
    pos = 0
    for i, stmt in enumerate(module.body):
        if i == 0 and _is_docstring_stmt(stmt):
            pos = i + 1
            continue
        if (
            isinstance(stmt, cst.SimpleStatementLine)
            and stmt.body
            and all(
                isinstance(s, cst.ImportFrom) and s.module is not None and _dotted_name_str(s.module) == "__future__"
                for s in stmt.body
            )
        ):
            pos = i + 1
            continue
        break
    return pos


def undo_to_header(source: str, filename: str = "") -> str:
    """Move function/class-level imports back to the module header."""
    module = cst.parse_module(source)

    # Collect imports already at the top level so we can deduplicate.
    existing_top: set[str] = set()
    for stmt in module.body:
        if isinstance(stmt, cst.SimpleStatementLine):
            for small in stmt.body:
                if isinstance(small, cst.Import):
                    for alias in small.names:
                        name = _dotted_name_str(alias.name)
                        if alias.asname is not None:
                            existing_top.add(f"import {name} as {alias.asname.name.value}")
                        else:
                            existing_top.add(f"import {name}")
                elif isinstance(small, cst.ImportFrom):
                    rel = "." * len(small.relative)
                    mod_part = _dotted_name_str(small.module) if small.module else ""
                    mod_str = rel + mod_part
                    if isinstance(small.names, cst.ImportStar):
                        existing_top.add(f"from {mod_str} import *")
                    else:
                        for alias in small.names:
                            name = _dotted_name_str(alias.name)
                            if alias.asname is not None:
                                existing_top.add(f"from {mod_str} import {name} as {alias.asname.name.value}")
                            else:
                                existing_top.add(f"from {mod_str} import {name}")

    transformer = _UndoTransformer(existing_top)
    new_module = module.visit(transformer)
    new_source = new_module.code

    # Verify before returning.
    compile(new_source, filename or "<string>", "exec")
    return new_source


# --------------------------------------------------------------------------- #
# Diff formatting
# --------------------------------------------------------------------------- #


def format_colored_diff(old: str, new: str, path: Path, use_color: bool = True) -> str:
    diff_lines = difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
    )
    if not use_color:
        return "".join(diff_lines)
    colored: list[str] = []
    for line in diff_lines:
        if line.startswith(("---", "+++")):
            colored.append(f"{ANSI_BOLD}{line}{ANSI_RESET}")
        elif line.startswith("@@"):
            colored.append(f"{ANSI_CYAN}{line}{ANSI_RESET}")
        elif line.startswith("+"):
            colored.append(f"{ANSI_GREEN}{line}{ANSI_RESET}")
        elif line.startswith("-"):
            colored.append(f"{ANSI_RED}{line}{ANSI_RESET}")
        else:
            colored.append(line)
    return "".join(colored)


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #


def discover_python_files(targets: list[Path], excluded_dirs: set[str]) -> list[Path]:
    discovered: set[Path] = set()
    for target in targets:
        if target.is_file():
            if target.suffix == ".py":
                discovered.add(target)
        elif target.is_dir():
            for root, dirs, files in target.walk(on_error=None):
                dirs[:] = sorted(d for d in dirs if d not in excluded_dirs and not (d.startswith(".") and d != "."))
                for fname in sorted(files):
                    if fname.endswith(".py"):
                        discovered.add(root / fname)
    return sorted(discovered)


# --------------------------------------------------------------------------- #
# Worker
# --------------------------------------------------------------------------- #


def process_file_worker(target: Path, opts: FileOptions) -> FileOutcome:
    try:
        original_source = target.read_text(encoding="utf-8")
    except OSError as exc:
        return FileOutcome(
            path=target,
            changed=False,
            had_error=True,
            stderr_lines=(f"Error: Could not read {target}: {exc}",),
        )

    backup_path = target.with_suffix(target.suffix + ".bak")
    stdout_chunks: list[str] = []
    stderr_msgs: list[str] = []

    preview_mode = opts.diff or opts.dry_run or opts.check
    will_write = not preview_mode

    # ---- UNDO MODE -------------------------------------------------------- #
    if opts.undo:
        if backup_path.exists() and not opts.force:
            try:
                restored = backup_path.read_text(encoding="utf-8")
            except OSError as exc:
                return FileOutcome(
                    path=target,
                    changed=False,
                    had_error=True,
                    stderr_lines=(f"Error: Could not read backup {backup_path}: {exc}",),
                )
            changed = restored != original_source
            if opts.diff and changed:
                stdout_chunks.append(format_colored_diff(original_source, restored, target, opts.use_color))
            if will_write and changed:
                target.write_text(restored, encoding="utf-8")
                backup_path.unlink()
                stderr_msgs.append(f"Restored {target} from {backup_path}")
            return FileOutcome(
                path=target,
                changed=changed,
                had_error=False,
                stdout_text="".join(stdout_chunks),
                stderr_lines=tuple(stderr_msgs),
            )

        if not opts.force:
            if not opts.is_batch:
                stderr_msgs.append(
                    f"Error: No backup found at {backup_path}. Pass --undo --force "
                    f"to hoist all function/class-level imports to the head of the file."
                )
                return FileOutcome(
                    path=target,
                    changed=False,
                    had_error=True,
                    stderr_lines=tuple(stderr_msgs),
                )
            return FileOutcome(path=target, changed=False, had_error=False)

        try:
            hoisted_source = undo_to_header(original_source, filename=str(target))
        except SyntaxError as exc:
            return FileOutcome(
                path=target,
                changed=False,
                had_error=True,
                stderr_lines=(f"Error: Syntax error while parsing {target}: {exc}",),
            )

        changed = hoisted_source != original_source
        if opts.diff and changed:
            stdout_chunks.append(format_colored_diff(original_source, hoisted_source, target, opts.use_color))
        if will_write and changed:
            if opts.backup:
                shutil.copy2(target, backup_path)
            target.write_text(hoisted_source, encoding="utf-8")
        elif not opts.diff and not opts.is_batch:
            stdout_chunks.append(hoisted_source)
        return FileOutcome(
            path=target,
            changed=changed,
            had_error=False,
            stdout_text="".join(stdout_chunks),
            stderr_lines=tuple(stderr_msgs),
        )

    # ---- LAZIFY MODE ------------------------------------------------------ #
    try:
        updated_source, skip_notes = lazify_source(
            original_source,
            filename=str(target),
            enable_type_checking=opts.type_checking,
        )
    except SyntaxError as exc:
        return FileOutcome(
            path=target,
            changed=False,
            had_error=True,
            stderr_lines=(f"Error: Syntax error in {target}: {exc}",),
        )

    changed = updated_source != original_source

    if opts.check:
        if changed:
            stderr_msgs.append(f"{target}: top-level imports can be lazified.")
        if opts.diff:
            stdout_chunks.append(format_colored_diff(original_source, updated_source, target, opts.use_color))
        return FileOutcome(
            path=target,
            changed=changed,
            had_error=False,
            stdout_text="".join(stdout_chunks),
            stderr_lines=tuple(stderr_msgs),
        )

    if opts.diff and changed:
        stdout_chunks.append(format_colored_diff(original_source, updated_source, target, opts.use_color))

    if opts.dry_run:
        if not opts.diff and not opts.is_batch:
            stdout_chunks.append(updated_source)
        for note in skip_notes:
            prefix = f"{target}: " if opts.is_batch else ""
            stderr_msgs.append(f"[skip] {prefix}{note}")
        return FileOutcome(
            path=target,
            changed=changed,
            had_error=False,
            stdout_text="".join(stdout_chunks),
            stderr_lines=tuple(stderr_msgs),
        )

    # ---- WRITE PATH (with explicit compile verification) ------------------ #
    if changed:
        # Defense-in-depth: verify again right before writing (requirement).
        try:
            compile(updated_source, str(target), "exec")
        except SyntaxError as exc:
            return FileOutcome(
                path=target,
                changed=False,
                had_error=True,
                stderr_lines=(f"Error: Refusing to write {target}; result failed to compile: {exc}",),
            )
        if will_write:
            if opts.backup:
                shutil.copy2(target, backup_path)
            target.write_text(updated_source, encoding="utf-8")
    elif not opts.diff and not opts.is_batch:
        stdout_chunks.append(updated_source)

    for note in skip_notes:
        prefix = f"{target}: " if opts.is_batch else ""
        stderr_msgs.append(f"[skip] {prefix}{note}")

    return FileOutcome(
        path=target,
        changed=changed,
        had_error=False,
        stdout_text="".join(stdout_chunks),
        stderr_lines=tuple(stderr_msgs),
    )


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="move_imports.py",
        description=(
            "Move eligible top-level Python imports into lazy function/method imports. "
            "Files are updated in place by default; pass --diff / --dry-run / --check "
            "to preview without writing."
        ),
    )
    parser.add_argument(
        "targets",
        nargs="*",
        type=Path,
        help="One or more .py files or directories (default: current directory).",
    )
    parser.add_argument(
        "-b",
        "--backup",
        action="store_true",
        help="Create <file>.bak backups before writing.",
    )
    parser.add_argument(
        "-d",
        "--diff",
        action="store_true",
        help="Print a colored unified diff (implies no write).",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Preview changes without modifying files (implies no write).",
    )
    parser.add_argument(
        "-c",
        "--check",
        action="store_true",
        help="Exit 1 if any file would change, 0 otherwise. Never writes.",
    )
    parser.add_argument(
        "-u",
        "--undo",
        action="store_true",
        help="Restore from <file>.bak if present, or hoist local imports with --force.",
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="With --undo, hoist all function/class-level imports to file header.",
    )
    parser.add_argument(
        "-t",
        "--type-checking",
        action="store_true",
        help="Move annotation-only imports into an `if TYPE_CHECKING:` block.",
    )
    parser.add_argument(
        "-e",
        "--exclude",
        action="append",
        default=[],
        metavar="DIR",
        help="Additional directory name(s) to skip during traversal (repeatable).",
    )
    parser.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=0,
        metavar="N",
        help="Worker processes (default: auto for multi-file runs, 1 for single file).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    from concurrent.futures import ProcessPoolExecutor, as_completed

    if sys.version_info < (3, 14):
        print(
            f"Warning: designed for Python 3.14+ (running {sys.version.split()[0]}).",
            file=sys.stderr,
        )

    args = parse_args(argv if argv is not None else sys.argv[1:])
    targets: list[Path] = list(args.targets) if args.targets else [Path()]

    # Validate every target.
    for t in targets:
        if not t.exists():
            print(f"Error: Path not found: {t}", file=sys.stderr)
            return 2
        if t.is_file() and t.suffix != ".py":
            print(f"Error: Target file must end with .py: {t}", file=sys.stderr)
            return 2
        if not t.is_file() and not t.is_dir():
            print(f"Error: Target must be a .py file or directory: {t}", file=sys.stderr)
            return 2

    excluded_dirs = set(DEFAULT_EXCLUDED_DIRS) | set(args.exclude)
    py_files = discover_python_files(targets, excluded_dirs)
    if not py_files:
        print(f"No .py files found under {', '.join(str(t) for t in targets)}", file=sys.stderr)
        return 0

    is_batch = len(targets) > 1 or any(t.is_dir() for t in targets)

    opts = FileOptions(
        is_batch=is_batch,
        backup=args.backup,
        diff=args.diff,
        dry_run=args.dry_run,
        check=args.check,
        undo=args.undo,
        force=args.force,
        type_checking=args.type_checking,
        use_color=sys.stdout.isatty(),
    )

    if args.jobs > 0:
        max_workers = args.jobs
    else:
        max_workers = min(len(py_files), os.cpu_count() or 1) if len(py_files) > 1 else 1

    outcomes: list[FileOutcome] = []
    if max_workers <= 1 or len(py_files) == 1:
        for py_file in py_files:
            outcomes.append(process_file_worker(py_file, opts))
    else:
        with ProcessPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(process_file_worker, f, opts): f for f in py_files}
            for fut in as_completed(futures):
                outcomes.append(fut.result())

    outcomes.sort(key=lambda o: o.path)

    changed_count = 0
    error_count = 0
    for out in outcomes:
        if out.stdout_text:
            sys.stdout.write(out.stdout_text)
        for msg in out.stderr_lines:
            print(msg, file=sys.stderr)
        if out.changed:
            changed_count += 1
        if out.had_error:
            error_count += 1

    if is_batch:
        verb = "would change" if (args.dry_run or args.check or args.diff) else "updated"
        print(
            f"Scanned {len(py_files)} file(s) across {max_workers} worker(s): "
            f"{changed_count} {verb}, {error_count} error(s).",
            file=sys.stderr,
        )

    if error_count > 0:
        return 2
    if args.check and changed_count > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
