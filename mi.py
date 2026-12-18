#!/data/data/com.termux/files/usr/bin/env python
"""Lazify top-level imports into functions, or hoist local imports back up.

Termux-optimized. Requires Python 3.14+ (relies on deferred annotations).
Modules needed only by optional features are imported where they are used.
"""
from __future__ import annotations

import argparse
import ast
import codecs
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass, field
import difflib
import enum
import fnmatch
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tokenize


_TEMPLATE_STR_NODE: type[ast.AST] | None = getattr(ast, "TemplateStr", None)
_TYPE_ALIAS_NODE: type[ast.AST] | None = getattr(ast, "TypeAlias", None)
_TRY_STAR_NODE: type[ast.AST] | None = getattr(ast, "TryStar", None)
_MATCH_NODE: type[ast.AST] | None = getattr(ast, "Match", None)
_NEVER_MOVE_MODULES: frozenset[str] = frozenset({"os", "sys", "pathlib"})
_STRING_NODES: tuple[type[ast.AST], ...] = tuple(
    n for n in (ast.Constant, ast.JoinedStr, _TEMPLATE_STR_NODE) if n is not None
)
_SKIP_DIR_NAMES: frozenset[str] = frozenset({"__pycache__", "node_modules", "venv", "build", "dist", "site-packages"})
_PROJECT_MARKERS: tuple[str, ...] = (".git", "pyproject.toml", "setup.py", "setup.cfg")
_CLIPBOARD_CMD: str = "termux-clipboard-set"
_CLIPBOARD_WARN_BYTES: int = 500_000


class ScopeKind(enum.Enum):
    MODULE = "module"
    FUNCTION = "function"
    ASYNC_FUNCTION = "async_function"
    CLASS = "class"
    COMPREHENSION = "comprehension"
    LAMBDA = "lambda"
    TYPE_PARAMS = "type_params"


class RefContext(enum.Enum):
    RUNTIME = "runtime"
    EAGER_DEF = "eager_def"
    ANNOTATION = "annotation"
    TYPE_PARAM = "type_param"
    TYPE_CHECKING = "type_checking"


@dataclass(frozen=True)
class ImportAliasSpec:
    module: str | None
    name: str
    asname: str | None
    level: int
    bound_name: str
    is_star: bool

    @property
    def canonical_key(
        self,
    ) -> tuple[str | None, str, str | None, int]:
        return (self.module, self.name, self.asname, self.level)

    @property
    def top_module(
        self,
    ) -> str:
        """Top-level package name, or "" for relative imports."""
        if self.level:
            return ""
        return (self.module if self.module is not None else self.name).split(".", 1)[0]

    def format_single(
        self,
    ) -> str:
        suffix = f" as {self.asname}" if self.asname else ""
        if self.module is None and self.level == 0:
            return f"import {self.name}{suffix}"
        target = "." * self.level + (self.module or "")
        return f"from {target} import {self.name}{suffix}"


Selector = Callable[[ImportAliasSpec], bool]


def _select_all(
    spec: ImportAliasSpec,
) -> bool:
    return True


@dataclass
class ImportStmtInfo:
    node: ast.Import | ast.ImportFrom
    scope: Scope
    aliases: list[ImportAliasSpec]
    start_line: int
    end_line: int
    col_offset: int
    end_col_offset: int
    is_future: bool
    has_star: bool
    shares_line_with_other_stmt: bool
    raw_text: str
    trailing_comment: str | None = None
    skip_directive: bool = False


@dataclass
class NameRef:
    name: str
    scope: Scope
    context: RefContext
    lineno: int
    col_offset: int


@dataclass(eq=False)
class Scope:
    kind: ScopeKind
    node: ast.AST
    parent: Scope | None
    depth: int
    children: list[Scope] = field(default_factory=list)
    bound_names: set[str] = field(default_factory=set)
    non_import_bound_names: set[str] = field(default_factory=set)
    globals_declared: set[str] = field(default_factory=set)
    nonlocals_declared: set[str] = field(default_factory=set)
    refs: list[NameRef] = field(default_factory=list)

    def bind(
        self,
        name: str,
    ) -> None:
        self.bound_names.add(name)
        self.non_import_bound_names.add(name)

    def nearest_def_scope(
        self,
    ) -> Scope:
        cur: Scope | None = self
        while cur is not None:
            if cur.kind in (ScopeKind.MODULE, ScopeKind.FUNCTION, ScopeKind.ASYNC_FUNCTION, ScopeKind.CLASS):
                return cur
            cur = cur.parent
        raise RuntimeError("Scope chain missing MODULE root")

    def is_descendant_of(
        self,
        ancestor: Scope,
    ) -> bool:
        cur = self.parent
        while cur is not None:
            if cur is ancestor:
                return True
            cur = cur.parent
        return False


@dataclass
class RefactorDiagnostic:
    moved: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    deduplicated: list[str] = field(default_factory=list)


def _bound_name_for_alias(
    stmt: ast.Import | ast.ImportFrom,
    alias: ast.alias,
) -> str:
    if alias.asname:
        return alias.asname
    if isinstance(stmt, ast.Import):
        return alias.name.split(".", 1)[0]
    return alias.name


def _extract_import_aliases(
    stmt: ast.Import | ast.ImportFrom,
) -> list[ImportAliasSpec]:
    module = stmt.module if isinstance(stmt, ast.ImportFrom) else None
    level = stmt.level if isinstance(stmt, ast.ImportFrom) else 0
    return [
        ImportAliasSpec(
            module=module,
            name=a.name,
            asname=a.asname,
            level=level,
            bound_name="*" if a.name == "*" else _bound_name_for_alias(stmt, a),
            is_star=a.name == "*",
        )
        for a in stmt.names
    ]


def _is_type_checking_test(
    test: ast.expr,
) -> bool:
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _is_docstring_stmt(
    stmt: ast.stmt,
) -> bool:
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)


def _is_future_import(
    stmt: ast.stmt,
) -> bool:
    return isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__"


def _conditional_import_names(
    tree: ast.Module,
) -> set[str]:
    """Names imported inside module-level if/try/with/match blocks."""
    defs = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    names: set[str] = set()
    stack: list[ast.AST] = [
        child for stmt in tree.body if not isinstance(stmt, defs) for child in ast.iter_child_nodes(stmt)
    ]
    while stack:
        node = stack.pop()
        if isinstance(node, defs):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(a.bound_name for a in _extract_import_aliases(node))
        else:
            stack.extend(ast.iter_child_nodes(node))
    return names


def _format_alias_group(
    aliases: list[ImportAliasSpec],
    indent: str,
    trailing_comment: str | None = None,
    max_line_len: int = 88,
) -> list[str]:
    if not aliases:
        return []
    first = aliases[0]
    comment = f"  {trailing_comment}" if trailing_comment else ""
    parts = [f"{a.name} as {a.asname}" if a.asname else a.name for a in aliases]
    if first.module is None and first.level == 0:
        line = f"{indent}import {', '.join(parts)}{comment}"
        if len(line) <= max_line_len or len(parts) == 1:
            return [line]
        return [f"{indent}{a.format_single()}" for a in aliases]
    target = "." * first.level + (first.module or "")
    line = f"{indent}from {target} import {', '.join(parts)}{comment}"
    if len(line) <= max_line_len or len(parts) == 1:
        return [line]
    sub_indent = indent + ("\t" if "\t" in indent else "    ")
    return [f"{indent}from {target} import ({comment}", *(f"{sub_indent}{p}," for p in parts), f"{indent})"]


class ScopeAnalyzer:
    def __init__(
        self,
        tree: ast.Module,
    ) -> None:
        self.tree = tree
        self.root = Scope(kind=ScopeKind.MODULE, node=tree, parent=None, depth=0)
        self.all_refs: list[NameRef] = []
        self.dunder_all_names: set[str] = set()
        self.accessed_attr_names: set[str] = set()
        self.node_to_scope: dict[ast.AST, Scope] = {tree: self.root}
        self._analyze_module()

    def resolve_name(
        self,
        scope: Scope,
        name: str,
    ) -> Scope | None:
        if name in scope.globals_declared:
            return self.root if name in self.root.bound_names else None
        if name in scope.nonlocals_declared:
            cur = scope.parent
            while cur is not None:
                if cur.kind == ScopeKind.CLASS:
                    cur = cur.parent
                    continue
                if cur.kind == ScopeKind.MODULE:
                    return None
                if name in cur.bound_names and name not in cur.globals_declared:
                    return cur
                cur = cur.parent
            return None
        if name in scope.bound_names:
            return scope
        cur = scope.parent
        while cur is not None:
            if cur.kind == ScopeKind.CLASS:
                cur = cur.parent
                continue
            if cur.kind == ScopeKind.MODULE:
                return cur if name in cur.bound_names else None
            if name in cur.bound_names and name not in cur.globals_declared:
                return cur
            cur = cur.parent
        return None

    def _new_scope(
        self,
        kind: ScopeKind,
        node: ast.AST,
        parent: Scope,
    ) -> Scope:
        scope = Scope(kind=kind, node=node, parent=parent, depth=parent.depth + 1)
        parent.children.append(scope)
        self.node_to_scope[node] = scope
        return scope

    def _analyze_module(
        self,
    ) -> None:
        self._precollect_bindings(self.tree.body, self.root)
        self._visit_stmts(self.tree.body, self.root, RefContext.RUNTIME)

    def _precollect_bindings(
        self,
        stmts: list[ast.stmt],
        scope: Scope,
    ) -> None:
        for stmt in stmts:
            self._precollect_stmt(stmt, scope)

    def _precollect_stmt(
        self,
        stmt: ast.stmt,
        scope: Scope,
    ) -> None:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope.bind(stmt.name)
            for dec in stmt.decorator_list:
                self._precollect_walrus(dec, scope)
            if isinstance(stmt, ast.ClassDef):
                for base in stmt.bases:
                    self._precollect_walrus(base, scope)
                for kw in stmt.keywords:
                    self._precollect_walrus(kw.value, scope)
            else:
                for default in [*stmt.args.defaults, *stmt.args.kw_defaults]:
                    if default is not None:
                        self._precollect_walrus(default, scope)
            return
        if _TYPE_ALIAS_NODE is not None and isinstance(stmt, _TYPE_ALIAS_NODE):
            name_node = getattr(stmt, "name", None)
            if isinstance(name_node, ast.Name):
                scope.bind(name_node.id)
            return
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            for alias in stmt.names:
                if alias.name != "*":
                    scope.bound_names.add(_bound_name_for_alias(stmt, alias))
            return
        if isinstance(stmt, ast.Global):
            scope.globals_declared.update(stmt.names)
            return
        if isinstance(stmt, ast.Nonlocal):
            scope.nonlocals_declared.update(stmt.names)
            return
        if isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                self._collect_target_names(t, scope)
            self._precollect_walrus(stmt.value, scope)
            if (
                scope is self.root
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
                and stmt.targets[0].id == "__all__"
            ):
                self._extract_dunder_all(stmt.value)
            return
        if isinstance(stmt, ast.AugAssign):
            self._collect_target_names(stmt.target, scope)
            self._precollect_walrus(stmt.value, scope)
            if scope is self.root and isinstance(stmt.target, ast.Name) and stmt.target.id == "__all__":
                self._extract_dunder_all(stmt.value)
            return
        if isinstance(stmt, ast.AnnAssign):
            self._collect_target_names(stmt.target, scope)
            if stmt.value is not None:
                self._precollect_walrus(stmt.value, scope)
            return
        if isinstance(stmt, ast.Delete):
            for t in stmt.targets:
                self._collect_target_names(t, scope)
            return
        if isinstance(stmt, (ast.For, ast.AsyncFor)):
            self._collect_target_names(stmt.target, scope)
            self._precollect_walrus(stmt.iter, scope)
            self._precollect_bindings(stmt.body, scope)
            self._precollect_bindings(stmt.orelse, scope)
            return
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                self._precollect_walrus(item.context_expr, scope)
                if item.optional_vars is not None:
                    self._collect_target_names(item.optional_vars, scope)
            self._precollect_bindings(stmt.body, scope)
            return
        if isinstance(stmt, (ast.If, ast.While)):
            self._precollect_walrus(stmt.test, scope)
            self._precollect_bindings(stmt.body, scope)
            self._precollect_bindings(stmt.orelse, scope)
            return
        if isinstance(stmt, ast.Try) or (_TRY_STAR_NODE is not None and isinstance(stmt, _TRY_STAR_NODE)):
            self._precollect_bindings(stmt.body, scope)
            for handler in stmt.handlers:
                if handler.name:
                    scope.bind(handler.name)
                self._precollect_bindings(handler.body, scope)
            self._precollect_bindings(stmt.orelse, scope)
            self._precollect_bindings(stmt.finalbody, scope)
            return
        if _MATCH_NODE is not None and isinstance(stmt, _MATCH_NODE):
            self._precollect_walrus(stmt.subject, scope)
            for case in stmt.cases:
                self._collect_pattern_names(case.pattern, scope)
                if case.guard is not None:
                    self._precollect_walrus(case.guard, scope)
                self._precollect_bindings(case.body, scope)
            return
        for child in ast.iter_child_nodes(stmt):
            if isinstance(child, ast.expr):
                self._precollect_walrus(child, scope)

    def _precollect_walrus(
        self,
        expr: ast.expr,
        scope: Scope,
    ) -> None:
        if isinstance(expr, ast.Lambda):
            return
        if isinstance(expr, ast.NamedExpr):
            scope.bind(expr.target.id)
            self._precollect_walrus(expr.value, scope)
            return
        for child in ast.iter_child_nodes(expr):
            if isinstance(child, ast.expr):
                self._precollect_walrus(child, scope)
            elif isinstance(child, ast.keyword):
                self._precollect_walrus(child.value, scope)
            elif isinstance(child, ast.comprehension):
                self._precollect_walrus(child.iter, scope)
                for if_expr in child.ifs:
                    self._precollect_walrus(if_expr, scope)

    def _collect_target_names(
        self,
        target: ast.expr,
        scope: Scope,
    ) -> None:
        if isinstance(target, ast.Name):
            scope.bind(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._collect_target_names(elt, scope)
        elif isinstance(target, ast.Starred):
            self._collect_target_names(target.value, scope)

    def _collect_pattern_names(
        self,
        pattern: ast.AST,
        scope: Scope,
    ) -> None:
        if isinstance(pattern, (ast.MatchAs, ast.MatchStar)) and pattern.name:
            scope.bind(pattern.name)
        elif isinstance(pattern, ast.MatchMapping) and pattern.rest:
            scope.bind(pattern.rest)
        for child in ast.iter_child_nodes(pattern):
            self._collect_pattern_names(child, scope)

    def _extract_dunder_all(
        self,
        expr: ast.expr,
    ) -> None:
        if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
            for elt in expr.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    self.dunder_all_names.add(elt.value)

    def _record_ref(
        self,
        name: str,
        scope: Scope,
        ctx: RefContext,
        node: ast.AST,
    ) -> None:
        ref = NameRef(
            name=name,
            scope=scope,
            context=ctx,
            lineno=getattr(node, "lineno", 0),
            col_offset=getattr(node, "col_offset", 0),
        )
        scope.refs.append(ref)
        self.all_refs.append(ref)

    def _record_tree_refs(
        self,
        tree: ast.AST,
        scope: Scope,
        ctx: RefContext,
        origin: ast.AST,
    ) -> None:
        """Record names in a parsed type string, including nested strings."""
        for sub in ast.walk(tree):
            if isinstance(sub, ast.Name):
                self._record_ref(sub.id, scope, ctx, origin)
            elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                self._record_type_text(sub.value, scope, ctx, origin)

    def _record_type_text(
        self,
        text: str,
        scope: Scope,
        ctx: RefContext,
        origin: ast.AST,
        mode: str = "eval",
    ) -> None:
        try:
            parsed = ast.parse(text.strip(), mode=mode)
        except (SyntaxError, ValueError):
            return
        self._record_tree_refs(parsed, scope, ctx, origin)

    def _visit_annotation(
        self,
        expr: ast.expr,
        scope: Scope,
        ctx: RefContext,
    ) -> None:
        self._visit_expr(expr, scope, ctx)
        for sub in ast.walk(expr):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                self._record_type_text(sub.value, scope, ctx, sub)

    def _visit_stmts(
        self,
        stmts: list[ast.stmt],
        scope: Scope,
        ctx: RefContext,
    ) -> None:
        for stmt in stmts:
            self._visit_stmt(stmt, scope, ctx)

    def _visit_stmt(
        self,
        stmt: ast.stmt,
        scope: Scope,
        ctx: RefContext,
    ) -> None:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self._visit_function(stmt, scope, ctx)
            return
        if isinstance(stmt, ast.ClassDef):
            self._visit_class(stmt, scope, ctx)
            return
        if _TYPE_ALIAS_NODE is not None and isinstance(stmt, _TYPE_ALIAS_NODE):
            self._visit_type_alias(stmt, scope)
            return
        if isinstance(stmt, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.Pass, ast.Break, ast.Continue)):
            return
        if isinstance(stmt, ast.If):
            self._visit_expr(stmt.test, scope, ctx)
            body_ctx = RefContext.TYPE_CHECKING if _is_type_checking_test(stmt.test) else ctx
            self._visit_stmts(stmt.body, scope, body_ctx)
            self._visit_stmts(stmt.orelse, scope, ctx)
            return
        if isinstance(stmt, ast.AnnAssign):
            if not isinstance(stmt.target, ast.Name):
                self._visit_expr(stmt.target, scope, ctx)
            ann_ctx = RefContext.TYPE_CHECKING if ctx == RefContext.TYPE_CHECKING else RefContext.ANNOTATION
            self._visit_annotation(stmt.annotation, scope, ann_ctx)
            if stmt.value is not None:
                self._visit_expr(stmt.value, scope, ctx)
            return
        if isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                if not isinstance(t, ast.Name):
                    self._visit_expr(t, scope, ctx)
            self._visit_expr(stmt.value, scope, ctx)
            return
        if isinstance(stmt, ast.AugAssign):
            # "x += 1" reads x too, so an imported x counts as used here.
            if not isinstance(stmt.target, ast.Name):
                self._visit_expr(stmt.target, scope, ctx)
            self._visit_expr(stmt.value, scope, ctx)
            return
        if isinstance(stmt, ast.Delete):
            for t in stmt.targets:
                if not isinstance(t, ast.Name):
                    self._visit_expr(t, scope, ctx)
            return
        if isinstance(stmt, (ast.For, ast.AsyncFor)):
            if not isinstance(stmt.target, ast.Name):
                self._visit_expr(stmt.target, scope, ctx)
            self._visit_expr(stmt.iter, scope, ctx)
            self._visit_stmts(stmt.body, scope, ctx)
            self._visit_stmts(stmt.orelse, scope, ctx)
            return
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                self._visit_expr(item.context_expr, scope, ctx)
                if item.optional_vars is not None and not isinstance(item.optional_vars, ast.Name):
                    self._visit_expr(item.optional_vars, scope, ctx)
            self._visit_stmts(stmt.body, scope, ctx)
            return
        if isinstance(stmt, ast.Try) or (_TRY_STAR_NODE is not None and isinstance(stmt, _TRY_STAR_NODE)):
            self._visit_stmts(stmt.body, scope, ctx)
            for handler in stmt.handlers:
                if handler.type is not None:
                    self._visit_expr(handler.type, scope, ctx)
                self._visit_stmts(handler.body, scope, ctx)
            self._visit_stmts(stmt.orelse, scope, ctx)
            self._visit_stmts(stmt.finalbody, scope, ctx)
            return
        if _MATCH_NODE is not None and isinstance(stmt, _MATCH_NODE):
            self._visit_expr(stmt.subject, scope, ctx)
            for case in stmt.cases:
                self._visit_pattern(case.pattern, scope, ctx)
                if case.guard is not None:
                    self._visit_expr(case.guard, scope, ctx)
                self._visit_stmts(case.body, scope, ctx)
            return
        for child in ast.iter_child_nodes(stmt):
            if isinstance(child, ast.expr):
                self._visit_expr(child, scope, ctx)
            elif isinstance(child, ast.stmt):
                self._visit_stmt(child, scope, ctx)

    def _visit_pattern(
        self,
        pattern: ast.AST,
        scope: Scope,
        ctx: RefContext,
    ) -> None:
        if isinstance(pattern, ast.MatchClass):
            self._visit_expr(pattern.cls, scope, ctx)
        elif isinstance(pattern, ast.MatchValue):
            self._visit_expr(pattern.value, scope, ctx)
        elif isinstance(pattern, ast.MatchMapping):
            for key in pattern.keys:
                self._visit_expr(key, scope, ctx)
        for child in ast.iter_child_nodes(pattern):
            if isinstance(child, ast.pattern):
                self._visit_pattern(child, scope, ctx)

    def _visit_type_params(
        self,
        type_params: list[ast.AST],
        parent_scope: Scope,
    ) -> Scope:
        if not type_params:
            return parent_scope
        tp_scope = self._new_scope(ScopeKind.TYPE_PARAMS, type_params[0], parent_scope)
        for tp in type_params:
            name = getattr(tp, "name", None)
            if isinstance(name, str):
                tp_scope.bind(name)
        for tp in type_params:
            for attr in ("bound", "default_value"):
                value = getattr(tp, attr, None)
                if isinstance(value, ast.expr):
                    self._visit_annotation(value, tp_scope, RefContext.TYPE_PARAM)
        return tp_scope

    def _visit_type_alias(
        self,
        stmt: ast.AST,
        parent_scope: Scope,
    ) -> None:
        val_scope = self._visit_type_params(getattr(stmt, "type_params", []), parent_scope)
        value = getattr(stmt, "value", None)
        if isinstance(value, ast.expr):
            self._visit_annotation(value, val_scope, RefContext.TYPE_PARAM)

    def _visit_function(
        self,
        stmt: ast.FunctionDef | ast.AsyncFunctionDef,
        parent_scope: Scope,
        outer_ctx: RefContext,
    ) -> None:
        checking = outer_ctx == RefContext.TYPE_CHECKING
        eager_ctx = RefContext.TYPE_CHECKING if checking else RefContext.EAGER_DEF
        ann_ctx = RefContext.TYPE_CHECKING if checking else RefContext.ANNOTATION
        body_ctx = RefContext.TYPE_CHECKING if checking else RefContext.RUNTIME
        for dec in stmt.decorator_list:
            self._visit_expr(dec, parent_scope, eager_ctx)
        for default in [*stmt.args.defaults, *stmt.args.kw_defaults]:
            if default is not None:
                self._visit_expr(default, parent_scope, eager_ctx)
        ann_scope = self._visit_type_params(getattr(stmt, "type_params", []), parent_scope)
        all_args = (
            stmt.args.posonlyargs
            + stmt.args.args
            + ([stmt.args.vararg] if stmt.args.vararg else [])
            + stmt.args.kwonlyargs
            + ([stmt.args.kwarg] if stmt.args.kwarg else [])
        )
        for arg in all_args:
            if arg.annotation is not None:
                self._visit_annotation(arg.annotation, ann_scope, ann_ctx)
            if arg.type_comment:
                self._record_type_text(arg.type_comment, ann_scope, ann_ctx, arg)
        if stmt.returns is not None:
            self._visit_annotation(stmt.returns, ann_scope, ann_ctx)
        if stmt.type_comment:
            self._record_type_text(stmt.type_comment, ann_scope, ann_ctx, stmt, "func_type")
        kind = ScopeKind.ASYNC_FUNCTION if isinstance(stmt, ast.AsyncFunctionDef) else ScopeKind.FUNCTION
        fn_scope = self._new_scope(kind, stmt, ann_scope)
        for arg in all_args:
            fn_scope.bind(arg.arg)
        self._precollect_bindings(stmt.body, fn_scope)
        self._visit_stmts(stmt.body, fn_scope, body_ctx)

    def _visit_class(
        self,
        stmt: ast.ClassDef,
        parent_scope: Scope,
        outer_ctx: RefContext,
    ) -> None:
        checking = outer_ctx == RefContext.TYPE_CHECKING
        eager_ctx = RefContext.TYPE_CHECKING if checking else RefContext.EAGER_DEF
        body_ctx = RefContext.TYPE_CHECKING if checking else RefContext.RUNTIME
        for dec in stmt.decorator_list:
            self._visit_expr(dec, parent_scope, eager_ctx)
        class_parent = self._visit_type_params(getattr(stmt, "type_params", []), parent_scope)
        for base in stmt.bases:
            self._visit_expr(base, class_parent, eager_ctx)
        for kw in stmt.keywords:
            self._visit_expr(kw.value, class_parent, eager_ctx)
        cls_scope = self._new_scope(ScopeKind.CLASS, stmt, class_parent)
        self._precollect_bindings(stmt.body, cls_scope)
        self._visit_stmts(stmt.body, cls_scope, body_ctx)

    def _visit_expr(
        self,
        expr: ast.expr,
        scope: Scope,
        ctx: RefContext,
    ) -> None:
        if isinstance(expr, ast.Name):
            if isinstance(expr.ctx, ast.Load):
                self._record_ref(expr.id, scope, ctx, expr)
            return
        if isinstance(expr, ast.Attribute):
            self.accessed_attr_names.add(expr.attr)
            self._visit_expr(expr.value, scope, ctx)
            return
        if isinstance(expr, ast.Lambda):
            for default in [*expr.args.defaults, *expr.args.kw_defaults]:
                if default is not None:
                    self._visit_expr(default, scope, ctx)
            lam_scope = self._new_scope(ScopeKind.LAMBDA, expr, scope)
            all_args = (
                expr.args.posonlyargs
                + expr.args.args
                + ([expr.args.vararg] if expr.args.vararg else [])
                + expr.args.kwonlyargs
                + ([expr.args.kwarg] if expr.args.kwarg else [])
            )
            for arg in all_args:
                lam_scope.bind(arg.arg)
            self._precollect_walrus(expr.body, lam_scope)
            self._visit_expr(expr.body, lam_scope, ctx)
            return
        if isinstance(expr, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            comp_scope = self._new_scope(ScopeKind.COMPREHENSION, expr, scope)
            for idx, gen in enumerate(expr.generators):
                iter_scope = scope if idx == 0 else comp_scope
                self._visit_expr(gen.iter, iter_scope, ctx)
                self._collect_target_names(gen.target, comp_scope)
                if not isinstance(gen.target, ast.Name):
                    self._visit_expr(gen.target, comp_scope, ctx)
                for if_expr in gen.ifs:
                    self._visit_expr(if_expr, comp_scope, ctx)
            if isinstance(expr, ast.DictComp):
                self._visit_expr(expr.key, comp_scope, ctx)
                self._visit_expr(expr.value, comp_scope, ctx)
            else:
                self._visit_expr(expr.elt, comp_scope, ctx)
            return
        if isinstance(expr, ast.NamedExpr):
            self._visit_expr(expr.value, scope, ctx)
            return
        for child in ast.iter_child_nodes(expr):
            if isinstance(child, ast.expr):
                self._visit_expr(child, scope, ctx)
            elif isinstance(child, ast.keyword):
                self._visit_expr(child.value, scope, ctx)


def _detect_newline(
    source: str,
) -> str:
    return "\r\n" if "\r\n" in source else "\n"


def _split_lines(
    source: str,
) -> list[str]:
    """Split only where Python's parser does (not on form feeds etc.)."""
    lines = re.split(r"\r\n|\r|\n", source)
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _detect_indent_unit(
    source: str,
) -> str:
    widths: list[int] = []
    indent_stack: list[str] = [""]
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.INDENT:
                cur = tok.string
                delta = len(cur) - len(indent_stack[-1])
                indent_stack.append(cur)
                if "\t" in cur:
                    return "\t"
                if delta > 0:
                    widths.append(delta)
            elif tok.type == tokenize.DEDENT and len(indent_stack) > 1:
                indent_stack.pop()
    except tokenize.TokenError:
        pass
    return " " * min(widths) if widths else "    "


def _line_indent(
    line: str,
) -> str:
    return line[: len(line) - len(line.lstrip(" \t"))]


def _build_import_info(
    stmt: ast.Import | ast.ImportFrom,
    scope: Scope,
    lines: list[str],
) -> ImportStmtInfo:
    start_line = stmt.lineno
    end_line = stmt.end_lineno or stmt.lineno
    col_offset = stmt.col_offset
    end_col_offset = stmt.end_col_offset or 0
    prefix = lines[start_line - 1][:col_offset].strip()
    suffix = lines[end_line - 1][end_col_offset:].strip()
    trailing_comment = suffix if suffix.startswith("#") else None
    shares_line = bool(prefix) or bool(suffix and trailing_comment is None)
    raw_text = "\n".join(lines[start_line - 1 : end_line])
    aliases = _extract_import_aliases(stmt)
    return ImportStmtInfo(
        node=stmt,
        scope=scope,
        aliases=aliases,
        start_line=start_line,
        end_line=end_line,
        col_offset=col_offset,
        end_col_offset=end_col_offset,
        is_future=_is_future_import(stmt),
        has_star=any(a.is_star for a in aliases),
        shares_line_with_other_stmt=shares_line,
        raw_text=raw_text,
        trailing_comment=trailing_comment,
        skip_directive=bool(re.search(r"#\s*(keep-top|lazy-skip|keep-local)\b", raw_text)),
    )


def _find_suite_colon(
    source: str,
    def_node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
) -> tuple[int, int] | None:
    start_line = def_node.lineno
    body_start = (def_node.body[0].lineno, def_node.body[0].col_offset)
    depth = 0
    candidate: tuple[int, int] | None = None
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.start[0] < start_line:
                continue
            if tok.start >= body_start:
                break
            if tok.string in ("(", "[", "{"):
                depth += 1
            elif tok.string in (")", "]", "}"):
                depth = max(0, depth - 1)
            elif tok.string == ":" and depth == 0:
                candidate = tok.start
    except tokenize.TokenError:
        return None
    return candidate


def _get_block_insertion_point(
    source: str,
    lines: list[str],
    def_node: ast.FunctionDef | ast.AsyncFunctionDef,
    indent_unit: str,
) -> tuple[int, str, bool]:
    colon = _find_suite_colon(source, def_node)
    first = def_node.body[0]
    if colon is not None and colon[0] == first.lineno:
        return colon[0], _line_indent(lines[def_node.lineno - 1]) + indent_unit, True
    body_indent = _line_indent(lines[first.lineno - 1])
    insert_after = colon[0] if colon is not None else first.lineno - 1
    idx = 0
    if _is_docstring_stmt(first):
        insert_after = first.end_lineno or first.lineno
        idx = 1
    while idx < len(def_node.body) and isinstance(def_node.body[idx], (ast.Global, ast.Nonlocal)):
        insert_after = def_node.body[idx].end_lineno or def_node.body[idx].lineno
        idx += 1
    return insert_after, body_indent, False


def _minimal_covering_fn_scopes(
    scopes: set[Scope],
) -> list[Scope]:
    ordered = sorted(scopes, key=lambda s,: (s.depth, getattr(s.node, "lineno", 0)))
    chosen: list[Scope] = []
    for s in ordered:
        if not any(s.is_descendant_of(c) for c in chosen):
            chosen.append(s)
    return chosen


def _nearest_enclosing_function(
    scope: Scope,
) -> Scope | None:
    cur = scope.parent
    while cur is not None:
        if cur.kind in (ScopeKind.FUNCTION, ScopeKind.ASYNC_FUNCTION):
            return cur
        cur = cur.parent
    return None


def _string_interior_lines(
    lines: list[str],
) -> set[int]:
    """Line numbers that continue a multi-line string literal."""
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return set()
    protected: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, _STRING_NODES) and node.end_lineno > node.lineno:
            protected.update(range(node.lineno + 1, node.end_lineno + 1))
    return protected


def _collapse_excess_blank_lines(
    lines: list[str],
) -> list[str]:
    protected = _string_interior_lines(lines)
    out: list[str] = []
    blank_run = 0
    for lineno, line in enumerate(lines, 1):
        if line.strip() == "" and lineno not in protected:
            blank_run += 1
            if blank_run > 2:
                continue
        else:
            blank_run = 0
        out.append(line)
    while out and out[-1].strip() == "":
        out.pop()
    return out


def _assemble(
    source: str,
    out_lines: list[str],
) -> str:
    newline = _detect_newline(source)
    result = newline.join(_collapse_excess_blank_lines(out_lines))
    if source.endswith(("\n", "\r")):
        result += newline
    ast.parse(result)
    return result


def lazify_imports(
    source: str,
    select: Selector = _select_all,
    keep_modules: frozenset[str] = _NEVER_MOVE_MODULES,
) -> tuple[str, RefactorDiagnostic]:
    tree = ast.parse(source, type_comments=True)
    analyzer = ScopeAnalyzer(tree)
    diag = RefactorDiagnostic()
    indent_unit = _detect_indent_unit(source)
    lines = _split_lines(source)
    top_imports: list[ImportStmtInfo] = []
    bind_counts: dict[str, int] = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            info = _build_import_info(stmt, analyzer.root, lines)
            top_imports.append(info)
            for alias in info.aliases:
                if not alias.is_star:
                    bind_counts[alias.bound_name] = bind_counts.get(alias.bound_name, 0) + 1
    if not top_imports:
        return source, diag
    conditional_names = _conditional_import_names(tree)
    global_names: set[str] = set()
    stack: list[Scope] = [analyzer.root]
    while stack:
        sc = stack.pop()
        global_names.update(sc.globals_declared)
        stack.extend(sc.children)
    refs_by_name: dict[str, list[NameRef]] = {}
    for ref in analyzer.all_refs:
        if analyzer.resolve_name(ref.scope, ref.name) is analyzer.root:
            refs_by_name.setdefault(ref.name, []).append(ref)
    insertions: dict[Scope, list[tuple[ImportStmtInfo, ImportAliasSpec]]] = {}
    decisions: list[tuple[ImportStmtInfo, list[ImportAliasSpec], list[ImportAliasSpec]]] = []
    for info in top_imports:
        whole_reason: str | None = None
        if info.is_future:
            whole_reason = "kept __future__ import at top level"
        elif info.has_star:
            whole_reason = "kept star import at top level"
        elif info.shares_line_with_other_stmt:
            whole_reason = "kept semicolon-shared import line untouched"
        elif info.skip_directive:
            whole_reason = "skipped via directive comment"
        if whole_reason:
            diag.skipped.append(f"line {info.start_line}: {whole_reason}")
            decisions.append((info, info.aliases, []))
            continue
        kept: list[ImportAliasSpec] = []
        moved: list[ImportAliasSpec] = []
        for alias in info.aliases:
            bname = alias.bound_name
            reason: str | None = None
            if alias.top_module in keep_modules:
                reason = f"'{bname}' comes from a never-move module"
            elif not select(alias):
                reason = f"'{bname}' is excluded by the module-type filter"
            elif bname in analyzer.dunder_all_names:
                reason = f"'{bname}' is exported in __all__"
            elif bname in analyzer.root.non_import_bound_names:
                reason = f"'{bname}' is rebound at module level"
            elif bind_counts.get(bname, 0) > 1 or bname in conditional_names:
                reason = f"'{bname}' is bound by multiple or conditional imports"
            elif bname in global_names:
                reason = f"'{bname}' is declared global in a function"
            elif not (refs := refs_by_name.get(bname, [])):
                reason = f"'{bname}' is unused at module level (preserving potential side effect / re-export)"
            else:
                targets: set[Scope] = set()
                for ref in refs:
                    if ref.context != RefContext.RUNTIME:
                        reason = f"'{bname}' is used in {ref.context.value} context (line {ref.lineno})"
                        break
                    stmt_scope = ref.scope.nearest_def_scope()
                    if stmt_scope.kind == ScopeKind.MODULE:
                        reason = f"'{bname}' is used at module top level (line {ref.lineno})"
                        break
                    if stmt_scope.kind == ScopeKind.CLASS:
                        stmt_scope = _nearest_enclosing_function(stmt_scope)
                        if stmt_scope is None:
                            reason = f"'{bname}' is used in top-level class body (line {ref.lineno})"
                            break
                    targets.add(stmt_scope)
                if reason is None:
                    minimal = _minimal_covering_fn_scopes(targets)
                    if not minimal:
                        reason = f"'{bname}' has no eligible target function"
                    else:
                        moved.append(alias)
                        for fn_scope in minimal:
                            insertions.setdefault(fn_scope, []).append((info, alias))
                        names = ", ".join(getattr(t.node, "name", "<fn>") for t in minimal)
                        diag.moved.append(f"{alias.format_single()} -> {names}")
            if reason is not None:
                kept.append(alias)
                diag.skipped.append(f"line {info.start_line}: {reason}")
        decisions.append((info, kept, moved))
    if not insertions:
        return source, diag
    replacements: dict[int, tuple[int, list[str]]] = {}
    for info, kept, moved in decisions:
        if moved:
            indent = _line_indent(lines[info.start_line - 1])
            replacements[info.start_line] = (info.end_line, _format_alias_group(kept, indent, info.trailing_comment))
    inline_expansions: dict[int, list[str]] = {}
    insert_after_map: dict[int, list[str]] = {}
    for fn_scope, items in insertions.items():
        fn_node = fn_scope.node
        assert isinstance(fn_node, (ast.FunctionDef, ast.AsyncFunctionDef))
        seen: set[tuple[str | None, str, str | None, int]] = set()
        grouped: list[tuple[ImportStmtInfo, list[ImportAliasSpec]]] = []
        for info, alias in items:
            if alias.canonical_key in seen:
                continue
            seen.add(alias.canonical_key)
            if grouped and grouped[-1][0] is info:
                grouped[-1][1].append(alias)
            else:
                grouped.append((info, [alias]))
        after_line, body_indent, is_inline = _get_block_insertion_point(source, lines, fn_node, indent_unit)
        rendered: list[str] = []
        for info, group in grouped:
            whole = len(group) == len(info.aliases)
            if whole and info.start_line != info.end_line:
                orig_indent = _line_indent(lines[info.start_line - 1])
                for raw in lines[info.start_line - 1 : info.end_line]:
                    stripped = raw[len(orig_indent) :] if raw.startswith(orig_indent) else raw.lstrip(" \t")
                    rendered.append(f"{body_indent}{stripped}" if stripped else "")
            else:
                comment = info.trailing_comment if whole else None
                rendered.extend(_format_alias_group(group, body_indent, comment))
        if is_inline:
            colon = _find_suite_colon(source, fn_node)
            assert colon is not None
            line, col = lines[colon[0] - 1], colon[1]
            expanded = [line[: col + 1], *rendered]
            if rest := line[col + 1 :].strip():
                expanded.append(f"{body_indent}{rest}")
            inline_expansions[colon[0]] = expanded
        else:
            insert_after_map.setdefault(after_line, []).extend(rendered)
    out_lines: list[str] = []
    i, total = 1, len(lines)
    while i <= total:
        if i in replacements:
            end_line, repl = replacements[i]
            out_lines.extend(repl)
            i = end_line + 1
            if not repl and not any(ln.strip() and not ln.lstrip().startswith("#") for ln in out_lines):
                while i <= total and not lines[i - 1].strip() and i not in replacements:
                    i += 1
            continue
        if i in inline_expansions:
            out_lines.extend(inline_expansions[i])
        else:
            out_lines.append(lines[i - 1])
        out_lines.extend(insert_after_map.get(i, []))
        i += 1
    return _assemble(source, out_lines), diag


def _preceding_path_or_env_mutation(
    stmts: list[ast.stmt],
    target_idx: int,
) -> bool:
    for stmt in stmts[:target_idx]:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                owner = node.value.id
                if owner == "sys" and node.attr in ("path", "meta_path", "modules"):
                    return True
                if (owner == "os" and node.attr == "environ") or owner == "importlib":
                    return True
    return False


def _find_top_level_insertion_line(
    tree: ast.Module,
) -> int:
    insert_after = 0
    idx = 0
    if tree.body and _is_docstring_stmt(tree.body[0]):
        insert_after = tree.body[0].end_lineno or tree.body[0].lineno
        idx = 1
    while idx < len(tree.body):
        stmt = tree.body[idx]
        if not isinstance(stmt, (ast.Import, ast.ImportFrom)):
            break
        insert_after = stmt.end_lineno or stmt.lineno
        idx += 1
    return insert_after


def _shadowed_in_enclosing_scope(
    scope: Scope,
    name: str,
) -> bool:
    cur = scope.parent
    while cur is not None:
        if cur.kind == ScopeKind.MODULE:
            return False
        if cur.kind != ScopeKind.CLASS and name in cur.bound_names and name not in cur.globals_declared:
            return True
        cur = cur.parent
    return False


def hoist_imports(
    source: str,
    select: Selector = _select_all,
) -> tuple[str, RefactorDiagnostic]:
    tree = ast.parse(source, type_comments=True)
    analyzer = ScopeAnalyzer(tree)
    diag = RefactorDiagnostic()
    lines = _split_lines(source)
    existing_keys: set[tuple[str | None, str, str | None, int]] = set()
    top_bound: dict[str, set[tuple[str | None, str, str | None, int]]] = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            for a in _extract_import_aliases(stmt):
                if not a.is_star:
                    existing_keys.add(a.canonical_key)
                    top_bound.setdefault(a.bound_name, set()).add(a.canonical_key)
    candidates: list[tuple[ImportStmtInfo, list[ast.stmt], int]] = []

    def walk_scopes(
        scope: Scope,
    ) -> None:
        if scope.kind in (ScopeKind.FUNCTION, ScopeKind.ASYNC_FUNCTION, ScopeKind.CLASS):
            body: list[ast.stmt] = scope.node.body
            for idx, stmt in enumerate(body):
                if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                    info = _build_import_info(stmt, scope, lines)
                    candidates.append((info, body, idx))
        for child in scope.children:
            walk_scopes(child)

    walk_scopes(analyzer.root)
    if not candidates:
        return source, diag
    keys_by_name: dict[str, set[tuple[str | None, str, str | None, int]]] = {}
    unsafe: dict[tuple[int, str], str] = {}
    for info, parent_body, stmt_idx in candidates:
        scope = info.scope
        whole_reason: str | None = None
        if info.is_future or info.has_star:
            whole_reason = "future/star import"
        elif info.shares_line_with_other_stmt:
            whole_reason = "shares line with another statement"
        elif info.skip_directive:
            whole_reason = "directive comment"
        elif scope.kind in (ScopeKind.FUNCTION, ScopeKind.ASYNC_FUNCTION) and _preceding_path_or_env_mutation(
            parent_body, stmt_idx
        ):
            whole_reason = "preceded by sys.path / os.environ / importlib mutation"
        if whole_reason:
            for a in info.aliases:
                unsafe[(id(info), a.bound_name)] = whole_reason
            continue
        local_count: dict[str, int] = {}
        for s in parent_body:
            if isinstance(s, (ast.Import, ast.ImportFrom)):
                for al in _extract_import_aliases(s):
                    local_count[al.bound_name] = local_count.get(al.bound_name, 0) + 1
        for alias in info.aliases:
            bname = alias.bound_name
            reason: str | None = None
            if bname in scope.non_import_bound_names:
                reason = f"'{bname}' is also assigned in the same scope"
            elif local_count.get(bname, 0) > 1:
                reason = f"'{bname}' is imported multiple times in the same block"
            elif bname in scope.nonlocals_declared:
                reason = f"'{bname}' is declared nonlocal"
            elif scope.kind == ScopeKind.CLASS and bname in analyzer.accessed_attr_names:
                reason = f"'{bname}' may be read as a class/instance attribute"
            elif bname in analyzer.root.non_import_bound_names:
                reason = f"'{bname}' is already bound at module top level"
            elif _shadowed_in_enclosing_scope(scope, bname):
                reason = f"'{bname}' is bound in an enclosing scope"
            elif bname in top_bound and alias.canonical_key not in top_bound[bname]:
                reason = f"'{bname}' conflicts with a different top-level import"
            if reason is None:
                keys_by_name.setdefault(bname, set()).add(alias.canonical_key)
                if not select(alias):
                    reason = f"'{bname}' is excluded by the module-type filter"
            if reason is not None:
                unsafe[(id(info), bname)] = reason
    conflicting = {name for name, keys in keys_by_name.items() if len(keys) > 1}
    decisions: list[tuple[ImportStmtInfo, list[ast.stmt], list[ImportAliasSpec], list[ImportAliasSpec]]] = []
    new_aliases: list[ImportAliasSpec] = []
    seen_keys = set(existing_keys)
    for info, parent_body, _ in candidates:
        kept: list[ImportAliasSpec] = []
        hoisted: list[ImportAliasSpec] = []
        for alias in info.aliases:
            key = (id(info), alias.bound_name)
            if key in unsafe:
                kept.append(alias)
                diag.skipped.append(f"line {info.start_line}: {unsafe[key]}")
            elif alias.bound_name in conflicting:
                kept.append(alias)
                diag.skipped.append(
                    f"line {info.start_line}: '{alias.bound_name}' has conflicting imports across different scopes"
                )
            else:
                hoisted.append(alias)
                if alias.canonical_key in seen_keys:
                    diag.deduplicated.append(f"line {info.start_line}: deduplicated {alias.format_single()}")
                else:
                    seen_keys.add(alias.canonical_key)
                    new_aliases.append(alias)
                    diag.moved.append(f"line {info.start_line}: hoisted {alias.format_single()}")
        decisions.append((info, parent_body, kept, hoisted))
    if not any(hoisted for *_, hoisted in decisions):
        return source, diag
    removed: dict[int, set[int]] = {}
    replacements: dict[int, tuple[int, list[str]]] = {}
    for info, parent_body, kept, hoisted in decisions:
        if not hoisted:
            continue
        indent = _line_indent(lines[info.start_line - 1])
        if not kept:
            removed.setdefault(id(parent_body), set()).add(id(info.node))
        replacements[info.start_line] = (info.end_line, _format_alias_group(kept, indent, info.trailing_comment))
    for info, parent_body, kept, hoisted in decisions:
        if hoisted and not kept and len(removed[id(parent_body)]) == len(parent_body) and info.node is parent_body[0]:
            indent = _line_indent(lines[info.start_line - 1])
            replacements[info.start_line] = (info.end_line, [f"{indent}pass"])
    grouped: list[list[ImportAliasSpec]] = []
    for alias in new_aliases:
        if (
            grouped
            and alias.module is not None
            and grouped[-1][0].module == alias.module
            and grouped[-1][0].level == alias.level
        ):
            grouped[-1].append(alias)
        else:
            grouped.append([alias])
    top_lines: list[str] = []
    for group in grouped:
        top_lines.extend(_format_alias_group(group, ""))
    insert_after = _find_top_level_insertion_line(tree)
    if insert_after == 0:
        idx = 0
        while idx < len(lines) and (lines[idx].startswith("#!") or re.match(r"^#.*coding[:=]", lines[idx])):
            idx += 1
            insert_after = idx
    out_lines: list[str] = []
    if insert_after == 0 and top_lines:
        out_lines.extend(top_lines)
        if lines and lines[0].strip():
            out_lines.append("")
    i, total = 1, len(lines)
    while i <= total:
        if i in replacements:
            end_line, repl = replacements[i]
            out_lines.extend(repl)
            i = end_line + 1
            if not repl and i <= total and not lines[i - 1].strip():
                if out_lines and (out_lines[-1].rstrip().endswith((":", '"""', "'''")) or not out_lines[-1].strip()):
                    i += 1
            continue
        out_lines.append(lines[i - 1])
        if i == insert_after and top_lines:
            if tree.body and _is_docstring_stmt(tree.body[0]) and tree.body[0].end_lineno == i:
                out_lines.append("")
            out_lines.extend(top_lines)
            if i < total and lines[i].strip():
                out_lines.append("")
        i += 1
    return _assemble(source, out_lines), diag


@dataclass(frozen=True)
class Options:
    reverse: bool
    in_place: bool
    backup: bool
    undo: bool
    force: bool
    check: bool
    diff: bool
    output: Path | None
    copy: bool
    only: str | None
    keep: frozenset[str]


@dataclass
class Result:
    path: Path
    code: int = 0
    payload: str | None = None
    changed: bool = False
    diff: list[str] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)

    def fail(
        self,
        message: str,
    ) -> Result:
        self.code = 1
        self.messages.append(message)
        return self


def _read_source(
    path: Path,
) -> tuple[bytes, str]:
    data = path.read_bytes()
    return data, data.decode("utf-8-sig")


def _atomic_write(
    path: Path,
    data: bytes,
) -> None:
    """Replace a file safely, even if Android kills Termux mid-write."""

    real = path.resolve()
    fd, tmp = tempfile.mkstemp(dir=real.parent, prefix=f".{real.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        # Shared storage (/sdcard) does not support chmod.
        with contextlib.suppress(OSError):
            os.chmod(tmp, real.stat().st_mode if real.exists() else 0o644)
        os.replace(tmp, real)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _digest(
    data: bytes,
) -> str:

    return hashlib.sha256(data).hexdigest()


def _list_backups(
    path: Path,
) -> list[tuple[int, Path]]:
    prefix = f"{path.name}.bak."
    found: list[tuple[int, Path]] = []
    for item in path.parent.iterdir():
        number = item.name.removeprefix(prefix)
        if item.name.startswith(prefix) and number.isdecimal():
            found.append((int(number), item))
    return sorted(found)


def _hash_path(
    backup: Path,
) -> Path:
    return backup.with_name(f"{backup.name}.sha256")


def _make_backup(
    path: Path,
    old: bytes,
    new: bytes,
) -> Path:
    existing = _list_backups(path)
    number = existing[-1][0] + 1 if existing else 1
    backup = path.with_name(f"{path.name}.bak.{number}")
    backup.write_bytes(old)
    _hash_path(backup).write_text(_digest(new), encoding="ascii")
    return backup


def _diff_lines(
    old: str,
    new: str,
    path: Path,
) -> list[str]:

    return list(difflib.unified_diff(_split_lines(old), _split_lines(new), f"a/{path}", f"b/{path}", lineterm=""))


def _print_diff(
    diff: list[str],
    color: bool,
) -> None:
    styles = {"+": "32", "-": "31", "@": "36"}
    for index, line in enumerate(diff):
        code = "1" if index < 2 else styles.get(line[:1])
        print(f"\033[{code}m{line}\033[0m" if color and code else line)


def _project_dirs(
    target: Path,
) -> list[Path]:
    start = target.resolve().parent
    dirs = [start]
    for parent in (start, *start.parents):
        if any((parent / marker).exists() for marker in _PROJECT_MARKERS):
            dirs += [parent, parent / "src"]
            break
    return dirs


def _make_selector(
    target: Path,
    only: str | None,
) -> Selector:
    if only is None:
        return _select_all
    search = _project_dirs(target)

    def classify(
        spec: ImportAliasSpec,
    ) -> str:
        top = spec.top_module
        if not top:
            return "local"
        if top in sys.stdlib_module_names:
            return "stdlib"
        for base in search:
            if (base / f"{top}.py").is_file():
                return "local"
            if (base / top).is_dir() and any((base / top).glob("*.py")):
                return "local"
        return "third_party"

    return lambda spec,: classify(spec) == only


def _undo_one(
    target: Path,
    opts: Options,
    explicit: bool,
) -> Result:
    result = Result(target)
    try:
        backups = _list_backups(target)
        if not backups:
            if explicit:
                return result.fail(f"Error: no backup found for {target}")
            return result
        backup = backups[-1][1]
        current = target.read_bytes()
        original = backup.read_bytes()
        hash_file = _hash_path(backup)
        expected = hash_file.read_text(encoding="ascii") if hash_file.exists() else None
        if not opts.force and expected != _digest(current):
            return result.fail(f"Error: {target} changed since the backup; use --force to overwrite")
        if opts.diff:
            result.diff = _diff_lines(current.decode("utf-8-sig"), original.decode("utf-8-sig"), target)
        _atomic_write(target, original)
        backup.unlink()
        hash_file.unlink(missing_ok=True)
        result.changed = True
        result.messages.append(f"Restored {target} from {backup.name}")
    except (OSError, UnicodeError) as exc:
        return result.fail(f"Error restoring {target}: {exc}")
    return result


def _process_one_file(
    target: Path,
    opts: Options,
) -> Result:
    result = Result(target)
    if target.suffix != ".py":
        return result.fail(f"Error: target file must have a .py extension: {target}")
    if not target.is_file():
        return result.fail(f"Error: path is not a regular file: {target}")
    try:
        data, source = _read_source(target)
    except (OSError, UnicodeError) as exc:
        return result.fail(f"Error reading {target}: {exc}")
    try:
        select = _make_selector(target, opts.only)
        if opts.reverse:
            transformed, diag = hoist_imports(source, select)
        else:
            transformed, diag = lazify_imports(source, select, opts.keep)
        ast.parse(transformed)
    except SyntaxError as exc:
        return result.fail(f"SyntaxError in {target}: {exc}")
    except Exception as exc:
        return result.fail(f"Error processing {target}: {exc}")
    result.messages += [f"[moved] {m}" for m in diag.moved]
    result.messages += [f"[dedup] {m}" for m in diag.deduplicated]
    result.messages += [f"[skipped] {m}" for m in diag.skipped]
    result.payload = transformed
    result.changed = transformed != source
    if result.changed and opts.diff:
        result.diff = _diff_lines(source, transformed, target)
    if opts.in_place and result.changed and not opts.check:
        bom = codecs.BOM_UTF8 if data.startswith(codecs.BOM_UTF8) else b""
        new_data = bom + transformed.encode("utf-8")
        try:
            if opts.backup:
                backup = _make_backup(target, data, new_data)
                result.messages.append(f"[backup] {backup}")
            _atomic_write(target, new_data)
        except OSError as exc:
            return result.fail(f"Error writing {target}: {exc}")
    return result


def _excluded(
    relative: Path,
    patterns: list[str],
) -> bool:
    return any(fnmatch.fnmatch(relative.as_posix(), p) or fnmatch.fnmatch(relative.name, p) for p in patterns)


def _iter_py_files(
    root: Path,
    exclude: list[str],
) -> list[Path]:
    """Walk with pruning, so skipped trees are never read from slow storage."""
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        dirnames[:] = [
            d
            for d in dirnames
            if not d.startswith(".")
            and d not in _SKIP_DIR_NAMES
            and not _excluded((base / d).relative_to(root), exclude)
        ]
        for name in filenames:
            path = base / name
            if name.endswith(".py") and not _excluded(path.relative_to(root), exclude):
                out.append(path)
    return sorted(out)


def _collect_py_files(
    targets: list[str],
    exclude: list[str],
) -> list[Path]:
    if not targets:
        print("No input paths given; recursing the current directory ('.')", file=sys.stderr)
    seen: set[Path] = set()
    files: list[Path] = []
    for raw in targets or ["."]:
        root = Path(raw).expanduser()
        if root.is_dir():
            found = _iter_py_files(root, exclude)
        elif root.exists():
            found = [root]
        else:
            print(f"Warning: path does not exist, skipping: {root}", file=sys.stderr)
            continue
        for path in found:
            key = path.resolve()
            if key not in seen:
                seen.add(key)
                files.append(path)
    return files


def _copy_to_clipboard(
    text: str,
) -> bool:

    if not shutil.which(_CLIPBOARD_CMD):
        print("Error: run 'pkg install termux-api' first", file=sys.stderr)
        return False
    data = text.encode("utf-8")
    if len(data) > _CLIPBOARD_WARN_BYTES:
        print(f"Warning: {len(data) // 1024} KiB may exceed Android's clipboard limit", file=sys.stderr)
    try:
        subprocess.run([_CLIPBOARD_CMD], input=data, check=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Error: clipboard failed ({exc}); is the Termux:API app installed?", file=sys.stderr)
        return False
    print(f"Copied {len(data)} bytes to clipboard", file=sys.stderr)
    return True


def _positive_int(
    text: str,
) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="move_imports.py",
        description=(
            "Refactor top-level imports into lazy function-level imports, or hoist "
            "them back with --reverse. Imports of os, sys, pathlib and names used "
            "in signatures are never made local."
        ),
    )
    add = parser.add_argument
    add("targets", nargs="*", help=".py files or directories (default: '.')")
    add("-r", "--reverse", action="store_true", help="hoist local imports to the top")
    add("-i", "--in-place", action="store_true", help="rewrite files in place")
    add("-o", "--output", type=Path, help="write the result of one file here")
    add("-d", "--diff", action="store_true", help="show a unified diff")
    add("--check", action="store_true", help="exit 1 if anything would change")
    add("-b", "--backup", action="store_true", help="with -i, keep FILE.py.bak.N")
    add("-u", "--undo", action="store_true", help="restore the latest backup")
    add("-f", "--force", action="store_true", help="undo even if the file was edited")
    add("-c", "--copy", action="store_true", help="copy result to Android clipboard")
    only = parser.add_mutually_exclusive_group()
    only.add_argument(
        "-3",
        "--third-party",
        dest="only",
        action="store_const",
        const="third_party",
        help="move only third-party imports",
    )
    only.add_argument(
        "--stdlib", dest="only", action="store_const", const="stdlib", help="move only standard library imports"
    )
    add("--keep", action="append", default=[], metavar="MODULE", help="never lazify")
    add("--exclude", action="append", default=[], metavar="GLOB", help="skip paths")
    add("-j", "--jobs", type=_positive_int, default=1, help="threads (default: 1)")
    add("--color", choices=("auto", "always", "never"), default="auto")
    add("-v", "--verbose", action="store_true", help="explain each decision")
    return parser


def _validate(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> None:
    if args.backup and not args.in_place:
        parser.error("--backup requires --in-place")
    if args.force and not args.undo:
        parser.error("--force requires --undo")
    if args.in_place and args.output:
        parser.error("--in-place and --output cannot be combined")
    if args.check and (args.in_place or args.output or args.copy):
        parser.error("--check cannot be combined with -i, -o or --copy")
    if args.undo and any((args.reverse, args.in_place, args.output, args.check, args.copy, args.only, args.keep)):
        parser.error("--undo only accepts --diff, --force and file selection options")


def _run(
    files: list[Path],
    opts: Options,
    jobs: int,
    targets: list[str],
) -> list[Result]:
    if opts.undo:
        explicit = {Path(t).expanduser().resolve() for t in targets}
        return [_undo_one(f, opts, f.resolve() in explicit) for f in files]
    if jobs == 1 or len(files) == 1:
        return [_process_one_file(f, opts) for f in files]

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return list(pool.map(lambda f,: _process_one_file(f, opts), files))


def main(
    argv: list[str] | None = None,
) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    _validate(parser, args)
    files = _collect_py_files(args.targets, args.exclude)
    if not files:
        print("Error: no .py files found to process.", file=sys.stderr)
        return 2 if args.check else 1
    if args.output is not None and len(files) > 1:
        print(f"Error: --output expects exactly one input file, got {len(files)}.", file=sys.stderr)
        return 2
    opts = Options(
        reverse=args.reverse,
        in_place=args.in_place,
        backup=args.backup,
        undo=args.undo,
        force=args.force,
        check=args.check,
        diff=args.diff,
        output=args.output,
        copy=args.copy,
        only=args.only,
        keep=_NEVER_MOVE_MODULES | frozenset(args.keep),
    )
    try:
        results = _run(files, opts, args.jobs, args.targets)
    except KeyboardInterrupt:
        print("Interrupted; some files may already be updated.", file=sys.stderr)
        return 130
    color = args.color == "always" or (
        args.color == "auto"
        and sys.stdout.isatty()
        and "NO_COLOR" not in os.environ
        and os.environ.get("TERM") != "dumb"
    )
    single = len(files) == 1
    failed = changed = False
    clipboard: list[str] = []
    for res in results:
        for message in res.messages:
            important = res.code or opts.undo or message.startswith("[backup]")
            if args.verbose or important:
                print(message, file=sys.stderr)
        if res.code:
            failed = True
            continue
        changed |= res.changed
        _print_diff(res.diff, color)
        if opts.undo:
            continue
        payload = res.payload or ""
        if payload and not payload.endswith(("\n", "\r")):
            payload += "\n"
        header = "" if single else f"# ===== {res.path} =====\n"
        if opts.check:
            if res.changed:
                print(f"would change: {res.path}", file=sys.stderr)
            continue
        if opts.copy:
            clipboard.append(header + payload)
        if opts.output is not None:
            try:
                opts.output.write_bytes((res.payload or "").encode("utf-8"))
            except OSError as exc:
                print(f"Error writing {opts.output}: {exc}", file=sys.stderr)
                failed = True
        elif not (opts.in_place or opts.diff or opts.copy):
            sys.stdout.write(header + payload)
    if clipboard and not _copy_to_clipboard("".join(clipboard)):
        failed = True
    if args.verbose:
        total = sum(r.changed for r in results)
        print(f"{total} of {len(results)} file(s) changed", file=sys.stderr)
    if opts.check:
        return 2 if failed else int(changed)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
