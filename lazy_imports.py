#!/data/data/com.termux/files/usr/bin/env python

"""Lazy-load imports for the standalone scripts in the repo root.

For every root-level ``*.py`` file, top-level imports (``import X`` /
``from X import Y``) that are used only inside function bodies are moved into
the smallest enclosing function(s) that use them.  Imports used only in
annotations (and the file has ``from __future__ import annotations`` or quoted
annotations, i.e. annotations are never evaluated at runtime) are moved under
``if TYPE_CHECKING:``.

Kept at module level:
  * ``from __future__`` imports
  * ``from pathlib import Path`` (standalone scripts almost always need it at
    import time for ``ROOT = Path(__file__)...`` style code)
  * imports needed at import time: decorators, default argument values, base
    classes, class-level (direct) attributes, module-level code, runtime
    evaluated type aliases
  * names re-exported via ``__all__`` or imported by other repo modules
  * imports flagged as having side effects (noqa / explicit comments, or a
    small known list) -- logged with the reason
  * imports used in runtime-evaluated annotations (files without
    ``from __future__ import annotations``) -- logged

Safety rules the rewriter follows:
  * only imports that are *direct* statements of the module body move;
    imports inside ``if TYPE_CHECKING:`` are left alone, and imports guarded
    by module-level ``if``/``try`` stay put (their ImportError fallback
    semantics would break)
  * names shadowed by parameters or local assignments are never mistaken for
    uses of the import (full lexical-scope analysis, CPython scoping rules)
  * ``import *`` in the file itself -- or in any module doing
    ``from thismodule import *`` -- disables all transformations in the
    affected file
  * one-line functions (``def f(): return x``) cannot host an inserted
    statement, so the import is kept at module level instead (logged)
  * statements sharing a physical line (``import a; import b``) are never
    deleted, only ever replaced
  * the rewritten file must still parse and compile, otherwise the original
    file is left untouched

Side-effect flags
  * a ``# noqa`` comment on the import line
  * comments containing: "side effect", "not lazy", "keep at module level",
    "required at import time" (case insensitive)
  * a small known list of modules: readline, rlcompleter, matplotlib.pyplot,
    mpl_toolkits.mplot3d, seaborn (each logged with its reason)

Usage:
    python lazy_imports.py [files...]            # rewrite in place
    python lazy_imports.py --diff [files...]     # show a diff, change nothing
    python lazy_imports.py --check [files...]    # exit 1 if changes are needed
    python lazy_imports.py --verbose             # log every move

With no file arguments the tool processes every ``*.py`` file in the repo root
(non-recursive).  The repo root is ``git rev-parse --show-toplevel`` when
available, otherwise the current directory (override with ``--root``).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

# Modules whose import is known to have side effects at import time.
KNOWN_SIDE_EFFECT_MODULES: dict[str, str] = {
    "readline": "configures interactive line editing at import time",
    "rlcompleter": "sets up tab-completion at import time",
    "matplotlib.pyplot": "initialises a matplotlib backend at import time",
    "mpl_toolkits.mplot3d": "registers the 3d projection at import time",
    "seaborn": "applies default plot styles at import time",
}

# Comment markers (case insensitive, matched against the whole import line)
# that flag an import as having side effects / as required at module level.
SIDE_EFFECT_MARKERS: tuple[str, ...] = (
    "side effect",
    "side-effect",
    "side_effect",
    "not lazy",
    "not-lazy",
    "keep at module level",
    "keep-at-module-level",
    "required at import time",
)

# Directories skipped when scanning the repo for other importing modules.
EXCLUDED_SCAN_DIRS: set[str] = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "node_modules",
    "venv",
    ".venv",
    "env",
    "build",
    "dist",
    ".tox",
    ".eggs",
    "site-packages",
}

# Reasons that are always logged; other keep reasons need --verbose.
ALWAYS_LOGGED: tuple[str, ...] = (
    "flagged with",
    "known side-effect import",
    "used in runtime-evaluated annotations",
    "star import",
    "module participates in a star import",
    "imported conditionally",
    "used via a global declaration",
    "name imported by multiple",
    "shares a physical line",
    "cannot move into one-line",
    "cannot delete",
)
SILENT: str = "no runtime use detected; left in place"


def log_always(reason: str) -> bool:
    return reason.startswith(ALWAYS_LOGGED)


# --------------------------------------------------------------------------
# Small data holders
# --------------------------------------------------------------------------


class UseSite:
    """One use of an imported name."""

    __slots__ = ("node", "kind", "func", "detail")

    def __init__(self, node: ast.AST, kind: Any, func: Callable[..., Any] | None = None, detail: str = "") -> None:
        self.node = node  # the ast.Name node (may be a synthetic one)
        self.kind = kind  # module|class|function|lazy_annot|runtime_annot
        self.func = func  # smallest enclosing FunctionDef (kind=="function")
        self.detail = detail  # human-readable context fragment


class Alias:
    """One imported alias of one top-level import statement."""

    def __init__(self, stmt: ast.stmt, alias: Any, bound_name: str) -> None:
        self.stmt = stmt
        self.alias = alias
        self.name = bound_name  # name the binding actually binds
        self.uses = []
        self.keep_reason = None  # str when the alias must stay at module level
        self.targets = None  # list of FunctionDef when moved into functions
        self.to_typing = False  # moved under ``if TYPE_CHECKING:``


class Scope:
    """Lexical scope discovered by :class:`ScopeBuilder`."""

    def __init__(self, kind: Any, node: ast.AST, parent: Path) -> None:
        self.kind = kind  # module|function|class|lambda|comprehension
        self.node = node
        self.parent = parent
        self.bound = set()  # names bound in this scope
        self.import_names = set()  # names bound by import statements here
        self.rebound = set()  # module scope only: names bound by non-imports
        self.global_decl = set()
        self.nonlocal_decl = set()
        self.star = False  # a ``from ... import *`` ran in this scope


SCOPE_CREATORS: tuple[Any, ...] = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)

# --------------------------------------------------------------------------
# Scope analysis
# --------------------------------------------------------------------------


class ScopeBuilder:
    """Builds the scope tree, name bindings and a node->scope map.

    The walker binds names the way CPython does closely enough for deciding
    whether a ``Name`` load really refers to a module-level import:
    parameters, assignment/for/with/except/match targets, walrus, nested
    defs/classes/imports all shadow; class scopes are invisible to code
    inside nested functions, lambdas and comprehensions.
    """

    def __init__(self, tree: ast.AST) -> None:
        self.module = Scope("module", tree, None)
        self.scope_of = {}  # id(node) -> Scope
        self.parent = {}  # id(child) -> parent node
        self.build(tree)
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                self.parent[id(child)] = node

    # -- helpers ------------------------------------------------------

    def _reg(self, node: ast.AST, scope: Any) -> None:
        self.scope_of[id(node)] = scope

    def _bind(self, target: Path, scope: Any, walrus_scope: Any = None) -> None:
        """Bind assignment-style targets (Name/Tuple/List/Starred)."""
        ws = walrus_scope or scope
        if isinstance(target, ast.Name):
            scope.bound.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._bind(elt, scope, ws)
        elif isinstance(target, ast.Starred):
            self._bind(target.value, scope, ws)
        elif isinstance(target, ast.NamedExpr):
            ws.bound.add(target.target.id)
            self.visit_expr(target.value, scope, ws)
        # Attribute/Subscript targets do not bind a local name.

    def _collect_walrus(self, expr: ast.expr, scope: Any) -> None:
        """Bind ``x := ...`` names found anywhere inside *expr* into *scope*."""
        for sub in ast.walk(expr):
            if isinstance(sub, ast.NamedExpr):
                scope.bound.add(sub.target.id)

    # -- expression walker --------------------------------------------

    def visit_expr(self, node: ast.AST, scope: Any, walrus_scope: Any = None) -> None:
        if node is None:
            return
        self._reg(node, scope)
        ws = walrus_scope or scope
        if isinstance(node, ast.Lambda):
            child = Scope("lambda", node, scope)
            args = node.args
            for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
                child.bound.add(a.arg)
            if args.vararg:
                child.bound.add(args.vararg.arg)
            if args.kwarg:
                child.bound.add(args.kwarg.arg)
            for d in args.defaults + [d for d in args.kw_defaults if d is not None]:
                self.visit_expr(d, scope, ws)  # defaults evaluate in caller scope
            self.visit_expr(node.body, child)
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            child = Scope("comprehension", node, scope)
            for gen in node.generators:
                self._bind(gen.target, child)
            for gen in node.generators:
                self._collect_walrus(gen.iter, ws)
                self.visit_expr(gen.iter, child)
                for cond in gen.ifs:
                    self._collect_walrus(cond, ws)
                    self.visit_expr(cond, child)
            if isinstance(node, ast.DictComp):
                self._collect_walrus(node.key, ws)
                self._collect_walrus(node.value, ws)
                self.visit_expr(node.key, child)
                self.visit_expr(node.value, child)
            else:
                self._collect_walrus(node.elt, ws)
                self.visit_expr(node.elt, child)
            return
        if isinstance(node, ast.NamedExpr):
            ws.bound.add(node.target.id)
            self.visit_expr(node.value, scope, ws)
            return
        if isinstance(node, ast.Constant):
            return
        for child in ast.iter_child_nodes(node):
            self.visit_expr(child, scope, ws)

    # -- statement walker ----------------------------------------------

    def visit_body(self, body: ast.Module, scope: Any) -> None:
        for stmt in body:
            self.visit_stmt(stmt, scope)

    def visit_stmt(self, node: ast.AST, scope: Any) -> None:
        self._reg(node, scope)

        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "*":
                    scope.star = True
                else:
                    bound = alias.asname or alias.name.split(".")[0]
                    scope.bound.add(bound)
                    scope.import_names.add(bound)
            return

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope.bound.add(node.name)
            for dec in node.decorator_list:
                self.visit_expr(dec, scope)
                self._collect_walrus(dec, scope)
            self._visit_signature(node.args, node.returns, scope)
            child = Scope("function", node, scope)
            args = node.args
            for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
                child.bound.add(a.arg)
            if args.vararg:
                child.bound.add(args.vararg.arg)
            if args.kwarg:
                child.bound.add(args.kwarg.arg)
            self.visit_body(node.body, child)
            return

        if isinstance(node, ast.ClassDef):
            scope.bound.add(node.name)
            for dec in node.decorator_list:
                self.visit_expr(dec, scope)
            for base in node.bases:
                self.visit_expr(base, scope)
            for kw in node.keywords:
                self.visit_expr(kw.value, scope)
            child = Scope("class", node, scope)
            self.visit_body(node.body, child)
            return

        if isinstance(node, ast.Assign):
            for t in node.targets:
                self._bind(t, scope)
            self.visit_expr(node.value, scope)
            return

        if isinstance(node, ast.AugAssign):
            # AugAssign is a load followed by a store: it requires the name
            # to be already bound, so treat the target as a local binding.
            self._bind(node.target, scope)
            self.visit_expr(node.value, scope)
            return

        if isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name):
                # PEP 526: an annotated name is local to its scope even
                # without a value.
                scope.bound.add(node.target.id)
                if scope.kind == "module":
                    scope.rebound.add(node.target.id)
            elif isinstance(node.target, (ast.Attribute, ast.Subscript)):
                self.visit_expr(node.target, scope)
            self.visit_expr(node.annotation, scope)
            self.visit_expr(node.value, scope)
            return

        if isinstance(node, (ast.For, ast.AsyncFor)):
            self.visit_expr(node.iter, scope)
            self._bind(node.target, scope)
            self.visit_body(node.body, scope)
            self.visit_body(node.orelse, scope)
            return

        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                self.visit_expr(item.context_expr, scope)
                if item.optional_vars is not None:
                    self._bind(item.optional_vars, scope)
            self.visit_body(node.body, scope)
            return

        if isinstance(node, (ast.Try, getattr(ast, "TryStar", ast.Try))):
            self.visit_body(node.body, scope)
            for handler in node.handlers:
                self.visit_expr(handler.type, scope)
                if handler.name:
                    scope.bound.add(handler.name)
                self.visit_body(handler.body, scope)
            self.visit_body(node.orelse, scope)
            self.visit_body(node.finalbody, scope)
            return

        if hasattr(ast, "Match") and isinstance(node, ast.Match):
            self.visit_expr(node.subject, scope)
            for case in node.cases:
                self._bind_match_pattern(case.pattern, scope)
                if case.guard:
                    self.visit_expr(case.guard, scope)
                self.visit_body(case.body, scope)
            return

        if isinstance(node, ast.Global):
            scope.global_decl.update(node.names)
            return

        if isinstance(node, ast.Nonlocal):
            scope.nonlocal_decl.update(node.names)
            return

        # generic: If/While/Return/Expr/Raise/Assert/Pass/... -- every child
        # expression stays in this scope, nested statement lists too.
        for _field, value in ast.iter_fields(node):
            if isinstance(value, list):
                if value and isinstance(value[0], ast.expr):
                    for item in value:
                        self.visit_expr(item, scope)
                elif value and isinstance(value[0], ast.stmt):
                    self.visit_body(value, scope)
            elif isinstance(value, ast.expr):
                self.visit_expr(value, scope)
            elif isinstance(value, ast.stmt):
                self.visit_stmt(value, scope)

    # -- misc -----------------------------------------------------------

    def _visit_signature(self, args: list[Any], returns: Any, scope: Any) -> None:
        all_args = list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs)
        if args.vararg:
            all_args.append(args.vararg)
        if args.kwarg:
            all_args.append(args.kwarg)
        for d in args.defaults:
            self.visit_expr(d, scope)
        for d in args.kw_defaults:
            if d is not None:
                self.visit_expr(d, scope)
        for a in all_args:
            self.visit_expr(a.annotation, scope)
        self.visit_expr(returns, scope)

    def _bind_match_pattern(self, pattern: str, scope: Any) -> None:
        for sub in ast.walk(pattern):
            if hasattr(ast, "MatchAs") and isinstance(sub, ast.MatchAs) and sub.name:
                scope.bound.add(sub.name)
            elif hasattr(ast, "MatchStar") and isinstance(sub, ast.MatchStar) and sub.name:
                scope.bound.add(sub.name)
            elif hasattr(ast, "MatchMapping") and isinstance(sub, ast.MatchMapping) and sub.rest:
                scope.bound.add(sub.rest)

    def build(self, tree: ast.AST) -> None:
        self.visit_body(tree.body, self.module)


def _walk_without_scopes(node: ast.AST) -> Iterator[ast.AST]:
    """Yield descendants of *node* without descending into new scopes."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, SCOPE_CREATORS):
            continue
        yield child
        yield from _walk_without_scopes(child)


def resolve_owner(name_node: Any, name: str, builder: Any):
    """Decide which binding a Name load really resolves to.

    Returns one of:
      * ``("module", via_global_bool)`` -- a module-level binding
      * ``("local", None)``             -- shadowed by a closer binding
      * ``("unresolved", None)``        -- builtin / unknown / nonlocal
    """
    scope = builder.scope_of.get(id(name_node))
    crossed_function = False
    while scope is not None:
        if scope.kind == "class" and crossed_function:
            # methods/lambdas/comprehensions cannot see enclosing class scopes
            scope = scope.parent
            continue
        if name in scope.nonlocal_decl:
            return ("unresolved", None)
        if name in scope.global_decl:
            return ("module", True)
        if name in scope.bound:
            if scope.kind == "module":
                if name in scope.rebound:
                    return ("local", None)  # rebound at module level: not ours
                if name in scope.import_names:
                    return ("module", False)
                return ("local", None)
            return ("local", None)
        if scope.kind in ("function", "lambda", "comprehension"):
            crossed_function = True
        scope = scope.parent
    return ("unresolved", None)


def classify_context(name_node: Any, builder: Any):
    """Classify *where* a Name node sits (purely syntactic ancestry).

    Returns ``(context, owner, detail)``:
      * ``("module", None, detail)``   -- executed when the module is imported
      * ``("class", cls, detail)``     -- directly in a class body
      * ``("function", func, detail)`` -- inside the function body of *func*
    Decorator lists, default values, base classes and annotations of a
    def/class belong to the *enclosing* context (they run where the
    statement runs), so those are transparent here -- but they are reported
    in *detail* so the log can say *why* the import had to stay.
    """
    parent = builder.parent
    cur = name_node
    detail = "module-level code"
    while True:
        p = parent.get(id(cur))
        if p is None:
            return ("module", None, detail)
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if any(cur is b for b in p.body):
                return ("function", p, detail)
            if any(cur is d for d in p.decorator_list):
                detail = "decorator of %s()" % p.name
            elif (
                cur is p.args
                or any(cur is d for d in p.args.defaults)
                or any(cur is d for d in p.args.kw_defaults if d is not None)
            ):
                detail = "default argument of %s()" % p.name
        elif isinstance(p, ast.ClassDef):
            if any(cur is b for b in p.body):
                return ("class", p, detail)
            if any(cur is b for b in p.bases) or any(cur is kw.value for kw in p.keywords):
                detail = "base class of %s" % p.name
            elif any(cur is d for d in p.decorator_list):
                detail = "decorator of class %s()" % p.name
        cur = p


# --------------------------------------------------------------------------
# File analysis
# --------------------------------------------------------------------------


class Analyzer:
    def __init__(self, path: Path, source: str, tree: ast.AST, constraint_names: Any, star_imported: Any) -> None:
        self.path = path
        self.source = source
        self.tree = tree
        self.constraints = constraint_names  # names other modules import from us
        self.star_imported = star_imported  # someone does "from us import *"
        self.source_lines = source.splitlines()
        self.eol = "\r\n" if "\r\n" in source else "\n"
        self.verbose_logging = False
        self.builder = ScopeBuilder(tree)
        self._collect_module_facts()
        self._collect_annotation_names()
        self.candidates = self._collect_candidate_imports()

    # -- module facts ---------------------------------------------------

    def _collect_module_facts(self) -> None:
        self.has_future_annotations = False
        self.all_names = set()
        self.uses_get_type_hints = False
        self.typing_binds_type_checking = False
        self.tc_block = None  # existing ``if TYPE_CHECKING:``
        self.direct_import_stmts = []

        def all_strings(value: Any):
            out = []
            if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
                for v in value.elts:
                    out.extend(all_strings(v))
            elif isinstance(value, ast.Constant) and isinstance(value.value, str):
                out.append(value.value)
            return out

        for stmt in self.tree.body:
            for sub in ast.walk(stmt):
                if isinstance(sub, ast.ImportFrom):
                    if sub.module == "__future__" and any(a.name == "annotations" for a in sub.names):
                        self.has_future_annotations = True
                    if sub.module == "typing" and any(a.name == "TYPE_CHECKING" for a in sub.names):
                        self.typing_binds_type_checking = True
                elif isinstance(sub, (ast.Name, ast.Attribute)):
                    nm = sub.id if isinstance(sub, ast.Name) else sub.attr
                    if nm == "get_type_hints":
                        self.uses_get_type_hints = True
            targets = []
            value = None
            if isinstance(stmt, ast.Assign):
                targets, value = stmt.targets, stmt.value
            elif isinstance(stmt, ast.AnnAssign):
                targets, value = [stmt.target], stmt.value
            elif isinstance(stmt, ast.AugAssign):
                targets, value = [stmt.target], stmt.value
            if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
                self.all_names.update(all_strings(value))
            if isinstance(stmt, ast.If) and self._is_type_checking_test(stmt.test):
                self.tc_block = stmt
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                self.direct_import_stmts.append(stmt)

    @staticmethod
    def _is_type_checking_test(test: dict[str, Any]) -> bool:
        if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
            return True
        if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
            return True
        if isinstance(test, ast.BoolOp):
            return all(Analyzer._is_type_checking_test(v) for v in test.values)
        return False

    # -- annotations ------------------------------------------------------

    def _annotation_slots(self):
        """Yield every annotation expression node in the file."""
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield node.returns
                for a in list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs):
                    yield a.annotation
                if node.args.vararg:
                    yield node.args.vararg.annotation
                if node.args.kwarg:
                    yield node.args.kwarg.annotation
            elif isinstance(node, ast.AnnAssign):
                yield node.annotation
            elif isinstance(node, ast.arg):
                yield node.annotation

    @staticmethod
    def _names_in_string_annotation(text: str, seen: None | None = None) -> None:
        """Names referenced inside a (possibly nested) string annotation."""
        if seen is None:
            seen = set()
        try:
            expr = ast.parse(text, mode="eval").body
        except (SyntaxError, ValueError, RecursionError):
            return seen
        for node in ast.walk(expr):
            if isinstance(node, ast.Name):
                seen.add(node.id)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) < 200:
                Analyzer._names_in_string_annotation(node.value, seen)
        return seen

    def _collect_annotation_names(self) -> None:
        self.lazy_annot_names = set()  # names only needed for lazy annotations
        self.runtime_annot_names = set()  # names needed when annotations evaluate
        self.annot_name_ids = set()  # ids of Name nodes in annotation slots
        for annot in self._annotation_slots():
            if annot is None:
                continue
            if isinstance(annot, ast.Constant) and isinstance(annot.value, str):
                self.lazy_annot_names |= self._names_in_string_annotation(annot.value)
                continue
            for node in ast.walk(annot):
                if isinstance(node, ast.Name):
                    self.annot_name_ids.add(id(node))
                elif isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) < 200:
                    # quoted name nested inside an evaluated annotation
                    # (e.g. List["MyType"] in a file without the future import)
                    self.runtime_annot_names |= self._names_in_string_annotation(node.value)

    # -- candidate imports --------------------------------------------------

    def _collect_candidate_imports(self):
        """Top-level import statements eligible for moving, per alias."""
        guarded_bound = set()
        guarded_star = False
        for stmt in self.tree.body:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                continue  # direct candidates handled below
            if self.tc_block is not None and stmt is self.tc_block:
                continue  # already lazy
            for sub in _walk_without_scopes(stmt):
                if isinstance(sub, (ast.Import, ast.ImportFrom)):
                    for alias in sub.names:
                        if alias.name == "*":
                            guarded_star = True
                        else:
                            guarded_bound.add(alias.asname or alias.name.split(".")[0])
        self.guarded_star = guarded_star
        self.guarded_bound = guarded_bound

        candidates = []
        for stmt in self.tree.body:
            if isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__":
                continue  # never touched
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    candidates.append(Alias(stmt, alias, alias.asname or alias.name.split(".")[0]))
            elif isinstance(stmt, ast.ImportFrom):
                for alias in stmt.names:
                    bound = "*" if alias.name == "*" else (alias.asname or alias.name)
                    candidates.append(Alias(stmt, alias, bound))
        return candidates

    def candidate_stmts(self):
        seen = []
        for x in self.candidates:
            if x.stmt not in seen:
                seen.append(x.stmt)
        return seen

    # -- usage collection ------------------------------------------------

    def collect_uses(self) -> None:
        """Walk every Name load/del and attribute it to a candidate alias."""
        by_name = {}
        for alias in self.candidates:
            if alias.name != "*":
                by_name.setdefault(alias.name, []).append(alias)

        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Name) or isinstance(node.ctx, ast.Store):
                continue
            hits = by_name.get(node.id)
            if not hits:
                continue
            owner, via_global = resolve_owner(node, node.id, self.builder)
            if owner != "module":
                continue  # shadowed, nonlocal, or a builtin
            context, func, detail = classify_context(node, self.builder)
            for alias in hits:
                alias.uses.append(self._make_use(node, context, func, detail, via_global))

        # Names referenced only inside string annotations never produce Name
        # nodes: attach them as synthetic uses.
        for alias in self.candidates:
            if alias.name == "*" or alias.uses:
                continue
            if alias.name in self.runtime_annot_names:
                fake = ast.Name(id=alias.name, ctx=ast.Load())
                fake.lineno = alias.stmt.lineno
                alias.uses.append(
                    UseSite(fake, "runtime_annot", None, "quoted reference inside an evaluated annotation")
                )
            elif alias.name in self.lazy_annot_names and not self.uses_get_type_hints:
                fake = ast.Name(id=alias.name, ctx=ast.Load())
                fake.lineno = alias.stmt.lineno
                alias.uses.append(UseSite(fake, "lazy_annot", None, "quoted annotation"))

    def _make_use(self, node: ast.AST, context: str, func: Callable[..., Any], detail: Any, via_global: Any) -> UseSite:
        if id(node) in self.annot_name_ids:
            if self.has_future_annotations and not self.uses_get_type_hints:
                return UseSite(node, "lazy_annot", None, "annotation")
            return UseSite(node, "runtime_annot", None, "annotation")
        if via_global:
            # the name is declared global: it must exist at module level
            return UseSite(node, "module", None, "used via a global declaration")
        if context == "module":
            return UseSite(node, "module", None, detail)
        if context == "class":
            return UseSite(node, "class", None, detail)
        return UseSite(node, "function", func, "inside %s()" % func.name)


# --------------------------------------------------------------------------
# Decision logic
# --------------------------------------------------------------------------


def side_effect_reason(analyzer: Any, alias: Any) -> str | None:
    """Return a reason string when the alias must stay for side effects."""
    lines = analyzer.source_lines
    text = "\n".join(lines[alias.stmt.lineno - 1 : alias.stmt.end_lineno]).lower()
    if "noqa" in text:
        return 'flagged with "# noqa"'
    for marker in SIDE_EFFECT_MARKERS:
        if marker in text:
            return 'flagged with comment "%s"' % marker
    if isinstance(alias.stmt, ast.ImportFrom):
        dotted = [alias.stmt.module or ""]
        dotted += ["%s.%s" % (alias.stmt.module or "", a.name) for a in alias.stmt.names]
    else:
        dotted = [a.name for a in alias.stmt.names]
    for name in dotted:
        for known, why in KNOWN_SIDE_EFFECT_MODULES.items():
            if name == known or name.startswith(known + "."):
                return "known side-effect import (%s)" % why
    return None


def keep_reason_for(analyzer: Any, alias: Any):
    """Return a reason string when the alias must stay at module level."""
    if alias.name == "*":
        return "star import"
    if analyzer.guarded_star or alias.name in analyzer.guarded_bound:
        return "imported conditionally at module level (if/try guard)"
    if alias.name in analyzer.all_names:
        return "re-exported via __all__"
    if alias.name in analyzer.constraints:
        return "imported by other repo modules"
    if analyzer.star_imported or analyzer.builder.module.star:
        return "module participates in a star import"
    reason = side_effect_reason(analyzer, alias)
    if reason:
        return reason
    if isinstance(alias.stmt, ast.ImportFrom) and alias.stmt.module == "pathlib":
        return "from pathlib import Path is kept at module level"
    kinds = {u.kind for u in alias.uses}
    if "module" in kinds:
        u = next(u for u in alias.uses if u.kind == "module")
        return "needed at import time (%s)" % u.detail
    if "class" in kinds:
        return "needed at import time (class-level attribute)"
    if "runtime_annot" in kinds:
        return "used in runtime-evaluated annotations (%s)" % (
            "annotations are evaluated via get_type_hints()"
            if analyzer.uses_get_type_hints
            else "file lacks 'from __future__ import annotations'"
        )
    return None


def decide(analyzer: Any) -> None:
    """Assign a disposition to every candidate alias."""
    for alias in analyzer.candidates:
        # ambiguity: the same name imported by several top-level statements
        if len([a for a in analyzer.candidates if a.name == alias.name]) > 1:
            alias.keep_reason = "name imported by multiple top-level statements"
            continue

        reason = keep_reason_for(analyzer, alias)
        if reason:
            alias.keep_reason = reason
            continue

        kinds = {u.kind for u in alias.uses}
        if not kinds:
            alias.keep_reason = SILENT
            continue

        funcs = []
        for u in alias.uses:
            if u.kind == "function" and u.func is not None and u.func not in funcs:
                funcs.append(u.func)

        if funcs:
            alias.targets = funcs
        elif kinds <= {"lazy_annot"}:
            alias.to_typing = True
        else:
            alias.keep_reason = keep_reason_for(analyzer, alias) or "used at module level"


# --------------------------------------------------------------------------
# Rewriter
# --------------------------------------------------------------------------


class Rewriter:
    def __init__(self, analyzer: Any) -> None:
        self.a = analyzer
        self.source = analyzer.source
        self.lines = analyzer.source_lines
        self.eol = analyzer.eol
        self.line_starts = [0]
        for line in self.lines:
            self.line_starts.append(self.line_starts[-1] + len(line) + len(self.eol))
        self.edits = []  # (start_offset, end_offset, replacement)
        self.logs = []

    # -- offsets -----------------------------------------------------------

    def line_start(self, lineno: int):
        return self.line_starts[min(lineno, len(self.line_starts)) - 1]

    def stmt_span(self, stmt: ast.stmt):
        start = self.line_start(stmt.lineno) + stmt.col_offset
        end = self.line_start(stmt.end_lineno) + stmt.end_col_offset
        return start, end

    # -- text helpers ------------------------------------------------------

    def canonical_stmt(self, stmt: ast.stmt, aliases: Iterable[Any]) -> str:
        """Rebuild an import statement limited to *aliases* (single line)."""
        parts = []
        for a in aliases:
            if a.name == "*":
                parts.append("*")
            elif a.alias.asname:
                parts.append("%s as %s" % (a.alias.name, a.alias.asname))
            else:
                parts.append(a.alias.name)
        if isinstance(stmt, ast.ImportFrom):
            mod = "." * stmt.level + (stmt.module or "")
            return "from %s import %s" % (mod, ", ".join(parts))
        return "import " + ", ".join(parts)

    def shared_line_stmts(self, stmt: ast.stmt):
        """Other module-level statements sharing a physical line with stmt."""
        out = []
        for other in self.a.tree.body:
            if other is stmt:
                continue
            if other.lineno <= stmt.end_lineno and stmt.lineno <= other.end_lineno:
                out.append(other)
        return out

    # -- edits ---------------------------------------------------------------

    def add_edit(self, start: int, end: int, text: str) -> None:
        self.edits.append((start, end, text))

    def can_delete(self, stmt: ast.stmt) -> bool:
        if self.shared_line_stmts(stmt):
            return False
        _start, end = self.stmt_span(stmt)
        line_end = self.line_start(stmt.end_lineno) + len(self.lines[stmt.end_lineno - 1])
        tail = self.source[end:line_end]
        return tail.strip() == "" or tail.strip().startswith("#")

    def delete_stmt(self, stmt: ast.stmt) -> None:
        """Remove a whole import statement including its line."""
        start, end = self.stmt_span(stmt)
        line_end = self.line_start(stmt.end_lineno) + len(self.lines[stmt.end_lineno - 1])
        tail = self.source[end:line_end]
        if tail.strip().startswith("#"):
            end = line_end
        if end < len(self.source):
            if self.source[end : end + 2] == "\r\n":
                end += 2
            elif self.source[end : end + 1] == "\n":
                end += 1
        # collapse a leftover blank line between two blank lines
        before = self.source[max(0, start - 2) : start]
        if before.endswith("\n\n") and self.source[end : end + 1] == "\n":
            end += 1
        self.add_edit(start, end, "")

    def replace_stmt(self, stmt: ast.stmt, text: str) -> None:
        start, end = self.stmt_span(stmt)
        self.add_edit(start, end, text)

    def func_can_host(self, func: Callable[..., Any]) -> bool:
        """True when an import line can be inserted at the top of *func*."""
        if any(st.lineno == func.lineno for st in func.body):
            return False  # one-line function body
        return self._body_indent(func) is not None

    def _body_indent(self, owner: Any):
        for st in owner.body:
            if st.lineno > owner.lineno:
                line = self.lines[st.lineno - 1]
                stripped = line[: len(line) - len(line.lstrip())]
                if stripped.strip() == "":
                    return stripped
        return None

    def insert_into_func(self, func: Callable[..., Any], lines: list[Any]) -> bool:
        body0 = func.body[0]
        if isinstance(body0, ast.Expr) and isinstance(body0.value, ast.Constant) and isinstance(body0.value.value, str):
            if body0.end_lineno >= len(self.lines):
                return False
            offset = self.line_start(body0.end_lineno + 1)
        else:
            offset = self.line_start(body0.lineno)
        indent = self._body_indent(func)
        if indent is None:
            return False
        payload = "".join(indent + ln + self.eol for ln in lines)
        self.add_edit(offset, offset, payload)
        return True

    def insert_type_checking_block(self, import_lines: Iterable[Any]) -> None:
        a = self.a
        if a.tc_block is not None:
            last = a.tc_block.body[-1]
            offset = self.line_start(last.end_lineno + 1) if last.end_lineno < len(self.lines) else len(self.source)
            indent = self._body_indent(a.tc_block) or "    "
            payload = "".join(indent + ln + self.eol for ln in import_lines)
            self.add_edit(offset, offset, payload)
            return
        # build a brand new block right after the last module-level import
        if a.direct_import_stmts:
            anchor = max(a.direct_import_stmts, key=lambda s: s.end_lineno)
            offset = self.line_start(anchor.end_lineno + 1) if anchor.end_lineno < len(self.lines) else len(self.source)
        elif self._module_docstring():
            doc = self._module_docstring()
            offset = self.line_start(doc.end_lineno + 1) if doc.end_lineno < len(self.lines) else len(self.source)
        else:
            offset = 0
        lines = []
        if not a.typing_binds_type_checking:
            lines.append("from typing import TYPE_CHECKING")
            lines.append("")
        lines.append("if TYPE_CHECKING:")
        lines.extend("    " + ln for ln in import_lines)
        block = "".join(ln + self.eol for ln in lines)
        # keep a blank line between the block and whatever precedes it, but
        # never at the very top of the file
        deleted_before = sum(e - s for s, e, t in self.edits if s != e and e <= offset)
        if offset - deleted_before > 0:
            block = self.eol + block
        if offset < len(self.source) and self.source[offset] != "\n":
            block += self.eol
        self.add_edit(offset, offset, block)

    def _module_docstring(self) -> None:
        body0 = self.a.tree.body[0] if self.a.tree.body else None
        if isinstance(body0, ast.Expr) and isinstance(body0.value, ast.Constant) and isinstance(body0.value.value, str):
            return body0
        return None

    # -- top level -----------------------------------------------------------

    def _fallback_keep_all(self, stmt: ast.stmt, aliases: Iterable[Any], reason: str) -> None:
        for x in aliases:
            if not x.keep_reason:
                x.keep_reason = reason
            x.targets = None
            x.to_typing = False
        self.logs.append(
            "%s:%d: kept %s at module level (%s)"
            % (self.a.path.name, stmt.lineno, self.canonical_stmt(stmt, aliases), reason)
        )

    def run(self) -> None:
        a = self.a
        moves = {}  # id(func) -> [func, [import lines]]
        typing_lines = []

        for stmt in a.candidate_stmts():
            aliases = [x for x in a.candidates if x.stmt is stmt]
            moving = [x for x in aliases if x.targets]
            to_tc = [x for x in aliases if x.to_typing]
            if not moving and not to_tc:
                continue
            keeping = [x for x in aliases if x.keep_reason is not None]

            # statements sharing a physical line can only ever be replaced
            if self.shared_line_stmts(stmt) and not keeping:
                self._fallback_keep_all(stmt, aliases, "shares a physical line with another statement")
                continue

            # one-line target functions cannot host the import
            bad = []
            for x in list(moving):
                for f in list(x.targets):
                    if not self.func_can_host(f):
                        x.targets.remove(f)
                if not x.targets:
                    x.keep_reason = "cannot move into one-line function"
                    moving.remove(x)
                    bad.append(x)
            if bad:
                self.logs.append(
                    "%s:%d: kept %s at module level (one-line target function)"
                    % (self.a.path.name, stmt.lineno, self.canonical_stmt(stmt, bad))
                )

            moving = [x for x in aliases if x.targets]
            to_tc = [x for x in aliases if x.to_typing]
            keeping = [x for x in aliases if x.keep_reason is not None]
            if not moving and not to_tc:
                continue
            if not keeping and not self.can_delete(stmt):
                self._fallback_keep_all(stmt, aliases, "cannot delete the line safely")
                continue

            # commit: module-level replacement / deletion
            if keeping:
                self.replace_stmt(stmt, self.canonical_stmt(stmt, keeping))
            else:
                self.delete_stmt(stmt)

            # commit: function insertions
            for x in moving:
                if a.verbose_logging:
                    self.logs.append(
                        "%s:%d: moved %s into %s()"
                        % (
                            self.a.path.name,
                            stmt.lineno,
                            self.canonical_stmt(stmt, [x]),
                            ", ".join(f.name for f in x.targets),
                        )
                    )
                for f in x.targets:
                    entry = moves.setdefault(id(f), (f, []))
                    xs = [y for y in moving if f in y.targets]
                    line = self.canonical_stmt(stmt, xs)
                    if line not in entry[1]:
                        entry[1].append(line)

            # commit: TYPE_CHECKING block
            if to_tc:
                line = self.canonical_stmt(stmt, to_tc)
                if line not in typing_lines:
                    typing_lines.append(line)

        for _fid, (f, lines) in sorted(moves.items(), key=lambda kv: kv[1][0].lineno):
            self.insert_into_func(f, lines)
        if typing_lines:
            self.insert_type_checking_block(typing_lines)

    def counts(self):
        moved = sum(1 for x in self.a.candidates if x.targets)
        typed = sum(1 for x in self.a.candidates if x.to_typing)
        return moved, typed


# --------------------------------------------------------------------------
# Repo scan: which names are re-exported / imported by other modules?
# --------------------------------------------------------------------------


def iter_repo_py_files(root: Path):
    import os

    if not root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDED_SCAN_DIRS and not d.startswith(".")]
        for fn in filenames:
            if fn.endswith(".py"):
                yield Path(dirpath) / fn


def scan_repo_constraints(root: Path, target_names: Iterable[Any]) -> tuple[dict[Any, set[Any]], set[Any]]:
    """Return ({module_name: {names}}, {module_name}) for *target_names*."""
    constraints = {n: set() for n in target_names}
    star_imported = set()
    if not target_names:
        return constraints, star_imported
    for path in iter_repo_py_files(root):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, ValueError, OSError):
            continue
        parts = list(path.relative_to(root).parts)[:-1]
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            if node.level:
                if node.level - 1 > len(parts):
                    continue
                base = parts[: len(parts) - (node.level - 1)] if node.level > 1 else parts
                resolved = ".".join(base + ([node.module] if node.module else []))
            else:
                resolved = node.module
            if not resolved:
                continue
            if resolved in constraints:
                for name in node.names:
                    if name.name == "*":
                        star_imported.add(resolved)
                    else:
                        constraints[resolved].add(name.name)
    return constraints, star_imported


_CONSTRAINT_CACHE: dict[str, Any] = {}


def constraints_for(path: Path) -> tuple[Any, bool]:
    key = str(path.parent)
    if key not in _CONSTRAINT_CACHE:
        stems = {p.stem for p in path.parent.glob("*.py")}
        _CONSTRAINT_CACHE[key] = scan_repo_constraints(path.parent, stems)
    constraints, star = _CONSTRAINT_CACHE[key]
    return constraints.get(path.stem, set()), path.stem in star


# --------------------------------------------------------------------------
# Per-file driver
# --------------------------------------------------------------------------


def read_source(path: Path) -> tuple[str,]:
    """Read the file honouring PEP 263 encoding declarations; return (text, enc)."""
    import io
    import tokenize

    with open(path, "rb") as fh:
        raw = fh.read()
    encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
    return raw.decode(encoding), encoding


def apply_edits(source: str, edits: Iterable[Any]) -> str:
    """Apply non-overlapping edits; inserts inside a deleted span are snapped
    to the start of the deletion (the TYPE_CHECKING block lands where the
    deleted import was)."""
    dels = [(s, e) for s, e, t in edits if s != e]
    fixed = []
    for s, e, t in edits:
        if s == e:
            for ds, de in dels:
                if ds < s < de:
                    s = ds
                    break
        fixed.append((s, e, t))
    # apply from the end; at equal offsets deletes go first
    ordered = sorted(fixed, key=lambda x: (-x[0], 0 if x[0] != x[1] else 1))
    result = source
    for s, e, t in ordered:
        result = result[:s] + t + result[e:]
    return result


def diff_text(path: Path, old: str, new: str) -> str:
    import difflib

    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile="%s (before)" % path,
            tofile="%s (after)" % path,
        )
    )


def process_file(path: Path, args: list[Any]) -> tuple[bool, list[Any]]:
    """Rewrite one file.  Returns (changed, log_lines)."""
    logs = []
    try:
        source, encoding = read_source(path)
        tree = ast.parse(source)
    except (SyntaxError, ValueError, UnicodeDecodeError, OSError) as exc:
        logs.append("%s: skipped, cannot parse (%s)" % (path, exc))
        return False, logs

    constraint_names, star_imported = constraints_for(path)
    analyzer = Analyzer(path, source, tree, constraint_names, star_imported)
    analyzer.verbose_logging = args.verbose
    analyzer.collect_uses()
    decide(analyzer)

    rewriter = Rewriter(analyzer)
    rewriter.run()
    move_count, typing_count = rewriter.counts()

    for x in analyzer.candidates:
        if x.keep_reason and x.keep_reason != SILENT and (args.verbose or log_always(x.keep_reason)):
            logs.append(
                "%s:%d: kept %s at module level (%s)"
                % (path.name, x.stmt.lineno, rewriter.canonical_stmt(x.stmt, [x]), x.keep_reason)
            )
    logs.extend(rewriter.logs)

    if not rewriter.edits:
        return False, logs

    new_source = apply_edits(source, rewriter.edits)
    try:
        ast.parse(new_source)
        compile(new_source, str(path), "exec")
    except (SyntaxError, ValueError, TypeError) as exc:
        logs.append("%s: rewrite did not compile (%s); file left unchanged" % (path, exc))
        return False, logs

    if args.diff:
        logs.append(diff_text(path, source, new_source))
        return True, logs
    if not args.check:
        with open(path, "w", encoding=encoding, newline="") as fh:
            fh.write(new_source)
    verb = "would rewrite" if (args.check or args.diff) else "rewrote"
    logs.append(
        "%s: %s (%d import(s) moved into functions, %d under TYPE_CHECKING)"
        % (path.name, verb, move_count, typing_count)
    )
    return True, logs


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def find_repo_root(explicit: Path):
    if explicit:
        return Path(explicit).resolve()
    try:
        import subprocess

        out = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return Path.cwd()


def default_files(root: Path):
    self_path = Path(__file__).resolve()
    files = []
    for path in sorted(root.glob("*.py")):
        if path.name.startswith(".") or path.name == "__init__.py":
            continue
        if path.resolve() == self_path:
            continue
        files.append(path)
    return files


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Lazy-load imports for the standalone scripts in the repo root.")
    parser.add_argument("files", nargs="*", type=Path, help="specific .py files (default: every root-level *.py)")
    parser.add_argument("-r", "--root", type=Path, default=None, help="repo root (default: git toplevel or cwd)")
    parser.add_argument("-d", "--diff", action="store_true", help="print unified diffs instead of rewriting")
    parser.add_argument("-c", "--check", action="store_true", help="exit 1 when changes would be made; rewrite nothing")
    parser.add_argument("-v", "--verbose", action="store_true", help="log every move and every keep reason")
    parser.add_argument("-q", "--quiet", action="store_true", help="only report errors")
    args = parser.parse_args(argv)

    _root = find_repo_root(args.root)  # informational; per-file scan uses file dir
    files = [Path(f).resolve() for f in args.files] or default_files(_root)

    changed_any = False
    for path in files:
        if path.suffix != ".py":
            print("error: %s is not a .py file" % path, file=sys.stderr)
            continue
        if not path.is_file():
            print("error: %s is not a file" % path, file=sys.stderr)
            continue
        if path == Path(__file__).resolve():
            continue
        changed, logs = process_file(path, args)
        changed_any = changed_any or changed
        if not args.quiet:
            for line in logs:
                print(line)

    if args.check and changed_any:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
