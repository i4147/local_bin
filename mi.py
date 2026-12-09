#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
from pathlib import Path
import argparse
import ast
import enum
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

_TEMPLATE_STR_NODE: type[ast.AST] | None = getattr(ast, "TemplateStr", None)
_INTERPOLATION_NODE: type[ast.AST] | None = getattr(ast, "Interpolation", None)
_TYPE_ALIAS_NODE: type[ast.AST] | None = getattr(ast, "TypeAlias", None)
_TRY_STAR_NODE: type[ast.AST] | None = getattr(ast, "TryStar", None)
_MATCH_NODE: type[ast.AST] | None = getattr(ast, "Match", None)
_NEVER_MOVE_TO_LOCAL: frozenset[tuple[str, str, int]] = frozenset({("pathlib", "Path", 0)})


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
    def canonical_key(self) -> tuple[str | None, str, str | None, int]:
        return (self.module, self.name, self.asname, self.level)

    def format_single(self) -> str:
        if self.module is None and self.level == 0:
            if self.asname:
                return f"import {self.name} as {self.asname}"
            return f"import {self.name}"
        dots = "." * self.level
        mod = self.module or ""
        target = f"{dots}{mod}"
        if self.asname:
            return f"from {target} import {self.name} as {self.asname}"
        return f"from {target} import {self.name}"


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

    def nearest_def_scope(self) -> Scope:
        cur: Scope | None = self
        while cur is not None:
            if cur.kind in (
                ScopeKind.MODULE,
                ScopeKind.FUNCTION,
                ScopeKind.ASYNC_FUNCTION,
                ScopeKind.CLASS,
            ):
                return cur
            cur = cur.parent
        raise RuntimeError("Scope chain missing MODULE root")

    def is_descendant_of(self, ancestor: Scope) -> bool:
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


def _bound_name_for_alias(stmt: ast.Import | ast.ImportFrom, alias: ast.alias) -> str:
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
    specs: list[ImportAliasSpec] = []
    for alias in stmt.names:
        is_star = alias.name == "*"
        specs.append(
            ImportAliasSpec(
                module=module,
                name=alias.name,
                asname=alias.asname,
                level=level,
                bound_name="*" if is_star else _bound_name_for_alias(stmt, alias),
                is_star=is_star,
            )
        )
    return specs


def _is_type_checking_test(test: ast.expr) -> bool:
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    return False


def _is_docstring_stmt(stmt: ast.stmt) -> bool:
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)


def _is_future_import(stmt: ast.stmt) -> bool:
    return isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__"


def _format_alias_group(
    aliases: list[ImportAliasSpec],
    indent: str,
    trailing_comment: str | None = None,
    max_line_len: int = 88,
) -> list[str]:
    if not aliases:
        return []
    first = aliases[0]
    comment_suffix = f"  {trailing_comment}" if trailing_comment else ""
    if first.module is None and first.level == 0:
        parts = [f"{a.name} as {a.asname}" if a.asname else a.name for a in aliases]
        line = f"{indent}import {', '.join(parts)}{comment_suffix}"
        if len(line) <= max_line_len or len(parts) == 1:
            return [line]
        return [f"{indent}{a.format_single()}" for a in aliases]
    dots = "." * first.level
    mod = first.module or ""
    target = f"{dots}{mod}"
    parts = [f"{a.name} as {a.asname}" if a.asname else a.name for a in aliases]
    single_line = f"{indent}from {target} import {', '.join(parts)}{comment_suffix}"
    if len(single_line) <= max_line_len or len(parts) == 1:
        return [single_line]
    sub_indent = indent + ("    " if "\t" not in indent else "\t")
    out = [f"{indent}from {target} import ({comment_suffix}"]
    for p in parts:
        out.append(f"{sub_indent}{p},")
    out.append(f"{indent})")
    return out


class ScopeAnalyzer:
    def __init__(self, tree: ast.Module) -> None:
        self.tree = tree
        self.root = Scope(
            kind=ScopeKind.MODULE,
            node=tree,
            parent=None,
            depth=0,
        )
        self.all_refs: list[NameRef] = []
        self.dunder_all_names: set[str] = set()
        self.accessed_attr_names: set[str] = set()
        self.node_to_scope: dict[ast.AST, Scope] = {tree: self.root}
        self._analyze_module()

    def resolve_name(self, scope: Scope, name: str) -> Scope | None:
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

    def _new_scope(self, kind: ScopeKind, node: ast.AST, parent: Scope) -> Scope:
        s = Scope(
            kind=kind,
            node=node,
            parent=parent,
            depth=parent.depth + 1,
        )
        parent.children.append(s)
        self.node_to_scope[node] = s
        return s

    def _analyze_module(self) -> None:
        self._precollect_bindings(self.tree.body, self.root)
        self._visit_stmts(self.tree.body, self.root, RefContext.RUNTIME)

    def _precollect_bindings(self, stmts: list[ast.stmt], scope: Scope) -> None:
        for stmt in stmts:
            self._precollect_stmt(stmt, scope)

    def _precollect_stmt(self, stmt: ast.stmt, scope: Scope) -> None:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope.bound_names.add(stmt.name)
            scope.non_import_bound_names.add(stmt.name)
            for dec in stmt.decorator_list:
                self._precollect_walrus(dec, scope)
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in stmt.args.defaults:
                    self._precollect_walrus(d, scope)
                for d in stmt.args.kw_defaults:
                    if d is not None:
                        self._precollect_walrus(d, scope)
            elif isinstance(stmt, ast.ClassDef):
                for b in stmt.bases:
                    self._precollect_walrus(b, scope)
                for kw in stmt.keywords:
                    self._precollect_walrus(kw.value, scope)
            return
        if _TYPE_ALIAS_NODE is not None and isinstance(stmt, _TYPE_ALIAS_NODE):
            name_node = getattr(stmt, "name", None)
            if isinstance(name_node, ast.Name):
                scope.bound_names.add(name_node.id)
                scope.non_import_bound_names.add(name_node.id)
            return
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            for alias in stmt.names:
                if alias.name != "*":
                    bname = _bound_name_for_alias(stmt, alias)
                    scope.bound_names.add(bname)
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
        if isinstance(stmt, ast.If):
            self._precollect_walrus(stmt.test, scope)
            self._precollect_bindings(stmt.body, scope)
            self._precollect_bindings(stmt.orelse, scope)
            return
        if isinstance(stmt, ast.While):
            self._precollect_walrus(stmt.test, scope)
            self._precollect_bindings(stmt.body, scope)
            self._precollect_bindings(stmt.orelse, scope)
            return
        if isinstance(stmt, ast.Try) or (_TRY_STAR_NODE is not None and isinstance(stmt, _TRY_STAR_NODE)):
            self._precollect_bindings(stmt.body, scope)
            for handler in stmt.handlers:
                if handler.name:
                    scope.bound_names.add(handler.name)
                    scope.non_import_bound_names.add(handler.name)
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

    def _precollect_walrus(self, expr: ast.expr, scope: Scope) -> None:
        if isinstance(expr, (ast.Lambda,)):
            return
        if isinstance(expr, ast.NamedExpr):
            scope.bound_names.add(expr.target.id)
            scope.non_import_bound_names.add(expr.target.id)
            self._precollect_walrus(expr.value, scope)
            return
        if isinstance(expr, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            for child in ast.iter_child_nodes(expr):
                if isinstance(child, ast.expr):
                    self._precollect_walrus(child, scope)
                elif isinstance(child, ast.comprehension):
                    self._precollect_walrus(child.iter, scope)
                    for if_expr in child.ifs:
                        self._precollect_walrus(if_expr, scope)
            return
        for child in ast.iter_child_nodes(expr):
            if isinstance(child, ast.expr):
                self._precollect_walrus(child, scope)

    def _collect_target_names(self, target: ast.expr, scope: Scope) -> None:
        if isinstance(target, ast.Name):
            scope.bound_names.add(target.id)
            scope.non_import_bound_names.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._collect_target_names(elt, scope)
        elif isinstance(target, ast.Starred):
            self._collect_target_names(target.value, scope)

    def _collect_pattern_names(self, pattern: ast.AST, scope: Scope) -> None:
        match_as = getattr(ast, "MatchAs", None)
        match_star = getattr(ast, "MatchStar", None)
        match_mapping = getattr(ast, "MatchMapping", None)
        if match_as is not None and isinstance(pattern, match_as):
            name = getattr(pattern, "name", None)
            if name:
                scope.bound_names.add(name)
                scope.non_import_bound_names.add(name)
        elif match_star is not None and isinstance(pattern, match_star):
            name = getattr(pattern, "name", None)
            if name:
                scope.bound_names.add(name)
                scope.non_import_bound_names.add(name)
        elif match_mapping is not None and isinstance(pattern, match_mapping):
            rest = getattr(pattern, "rest", None)
            if rest:
                scope.bound_names.add(rest)
                scope.non_import_bound_names.add(rest)
        for child in ast.iter_child_nodes(pattern):
            self._collect_pattern_names(child, scope)

    def _extract_dunder_all(self, expr: ast.expr) -> None:
        if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
            for elt in expr.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    self.dunder_all_names.add(elt.value)

    def _record_ref(self, name: str, scope: Scope, ctx: RefContext, node: ast.AST) -> None:
        ref = NameRef(
            name=name,
            scope=scope,
            context=ctx,
            lineno=getattr(node, "lineno", 0),
            col_offset=getattr(node, "col_offset", 0),
        )
        scope.refs.append(ref)
        self.all_refs.append(ref)

    def _visit_stmts(self, stmts: list[ast.stmt], scope: Scope, ctx: RefContext) -> None:
        for stmt in stmts:
            self._visit_stmt(stmt, scope, ctx)

    def _visit_stmt(self, stmt: ast.stmt, scope: Scope, ctx: RefContext) -> None:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self._visit_function(stmt, scope, ctx)
            return
        if isinstance(stmt, ast.ClassDef):
            self._visit_class(stmt, scope, ctx)
            return
        if _TYPE_ALIAS_NODE is not None and isinstance(stmt, _TYPE_ALIAS_NODE):
            self._visit_type_alias(stmt, scope)
            return
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            return
        if isinstance(stmt, (ast.Global, ast.Nonlocal, ast.Pass, ast.Break, ast.Continue)):
            return
        if isinstance(stmt, ast.If):
            self._visit_expr(stmt.test, scope, ctx)
            if _is_type_checking_test(stmt.test):
                self._visit_stmts(stmt.body, scope, RefContext.TYPE_CHECKING)
            else:
                self._visit_stmts(stmt.body, scope, ctx)
            self._visit_stmts(stmt.orelse, scope, ctx)
            return
        if isinstance(stmt, ast.AnnAssign):
            if not isinstance(stmt.target, ast.Name):
                self._visit_expr(stmt.target, scope, ctx)
            ann_ctx = RefContext.TYPE_CHECKING if ctx == RefContext.TYPE_CHECKING else RefContext.ANNOTATION
            self._visit_expr(stmt.annotation, scope, ann_ctx)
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

    def _visit_pattern(self, pattern: ast.AST, scope: Scope, ctx: RefContext) -> None:
        match_class = getattr(ast, "MatchClass", None)
        match_value = getattr(ast, "MatchValue", None)
        if match_class is not None and isinstance(pattern, match_class):
            cls_expr = getattr(pattern, "cls", None)
            if isinstance(cls_expr, ast.expr):
                self._visit_expr(cls_expr, scope, ctx)
        elif match_value is not None and isinstance(pattern, match_value):
            val_expr = getattr(pattern, "value", None)
            if isinstance(val_expr, ast.expr):
                self._visit_expr(val_expr, scope, ctx)
        for child in ast.iter_child_nodes(pattern):
            self._visit_pattern(child, scope, ctx)

    def _visit_type_params(self, type_params: list[ast.AST], parent_scope: Scope) -> Scope:
        if not type_params:
            return parent_scope
        tp_scope = self._new_scope(ScopeKind.TYPE_PARAMS, type_params[0], parent_scope)
        for tp in type_params:
            tp_name = getattr(tp, "name", None)
            if isinstance(tp_name, str):
                tp_scope.bound_names.add(tp_name)
                tp_scope.non_import_bound_names.add(tp_name)
        for tp in type_params:
            bound = getattr(tp, "bound", None)
            if isinstance(bound, ast.expr):
                self._visit_expr(bound, tp_scope, RefContext.TYPE_PARAM)
            default_val = getattr(tp, "default_value", None)
            if isinstance(default_val, ast.expr):
                self._visit_expr(default_val, tp_scope, RefContext.TYPE_PARAM)
        return tp_scope

    def _visit_type_alias(self, stmt: ast.AST, parent_scope: Scope) -> None:
        type_params = getattr(stmt, "type_params", [])
        val_scope = self._visit_type_params(type_params, parent_scope)
        value = getattr(stmt, "value", None)
        if isinstance(value, ast.expr):
            self._visit_expr(value, val_scope, RefContext.TYPE_PARAM)

    def _visit_function(
        self,
        stmt: ast.FunctionDef | ast.AsyncFunctionDef,
        parent_scope: Scope,
        outer_ctx: RefContext,
    ) -> None:
        eager_ctx = RefContext.TYPE_CHECKING if outer_ctx == RefContext.TYPE_CHECKING else RefContext.EAGER_DEF
        ann_ctx = RefContext.TYPE_CHECKING if outer_ctx == RefContext.TYPE_CHECKING else RefContext.ANNOTATION
        body_ctx = RefContext.TYPE_CHECKING if outer_ctx == RefContext.TYPE_CHECKING else RefContext.RUNTIME
        for dec in stmt.decorator_list:
            self._visit_expr(dec, parent_scope, eager_ctx)
        for default in stmt.args.defaults:
            self._visit_expr(default, parent_scope, eager_ctx)
        for kw_def in stmt.args.kw_defaults:
            if kw_def is not None:
                self._visit_expr(kw_def, parent_scope, eager_ctx)
        type_params = getattr(stmt, "type_params", [])
        ann_scope = self._visit_type_params(type_params, parent_scope)
        all_args = (
            stmt.args.posonlyargs
            + stmt.args.args
            + ([stmt.args.vararg] if stmt.args.vararg else [])
            + stmt.args.kwonlyargs
            + ([stmt.args.kwarg] if stmt.args.kwarg else [])
        )
        for arg in all_args:
            if arg.annotation is not None:
                self._visit_expr(arg.annotation, ann_scope, ann_ctx)
        if stmt.returns is not None:
            self._visit_expr(stmt.returns, ann_scope, ann_ctx)
        kind = ScopeKind.ASYNC_FUNCTION if isinstance(stmt, ast.AsyncFunctionDef) else ScopeKind.FUNCTION
        fn_scope = self._new_scope(kind, stmt, ann_scope)
        for arg in all_args:
            fn_scope.bound_names.add(arg.arg)
            fn_scope.non_import_bound_names.add(arg.arg)
        self._precollect_bindings(stmt.body, fn_scope)
        self._visit_stmts(stmt.body, fn_scope, body_ctx)

    def _visit_class(
        self,
        stmt: ast.ClassDef,
        parent_scope: Scope,
        outer_ctx: RefContext,
    ) -> None:
        eager_ctx = RefContext.TYPE_CHECKING if outer_ctx == RefContext.TYPE_CHECKING else RefContext.EAGER_DEF
        body_ctx = RefContext.TYPE_CHECKING if outer_ctx == RefContext.TYPE_CHECKING else RefContext.RUNTIME
        for dec in stmt.decorator_list:
            self._visit_expr(dec, parent_scope, eager_ctx)
        type_params = getattr(stmt, "type_params", [])
        class_parent = self._visit_type_params(type_params, parent_scope)
        for base in stmt.bases:
            self._visit_expr(base, class_parent, eager_ctx)
        for kw in stmt.keywords:
            self._visit_expr(kw.value, class_parent, eager_ctx)
        cls_scope = self._new_scope(ScopeKind.CLASS, stmt, class_parent)
        self._precollect_bindings(stmt.body, cls_scope)
        self._visit_stmts(stmt.body, cls_scope, body_ctx)

    def _visit_expr(self, expr: ast.expr, scope: Scope, ctx: RefContext) -> None:
        if isinstance(expr, ast.Name):
            if isinstance(expr.ctx, ast.Load):
                self._record_ref(expr.id, scope, ctx, expr)
            return
        if isinstance(expr, ast.Attribute):
            self.accessed_attr_names.add(expr.attr)
            self._visit_expr(expr.value, scope, ctx)
            return
        if isinstance(expr, ast.Lambda):
            for default in expr.args.defaults:
                self._visit_expr(default, scope, ctx)
            for kw_def in expr.args.kw_defaults:
                if kw_def is not None:
                    self._visit_expr(kw_def, scope, ctx)
            lam_scope = self._new_scope(ScopeKind.LAMBDA, expr, scope)
            all_args = (
                expr.args.posonlyargs
                + expr.args.args
                + ([expr.args.vararg] if expr.args.vararg else [])
                + expr.args.kwonlyargs
                + ([expr.args.kwarg] if expr.args.kwarg else [])
            )
            for arg in all_args:
                lam_scope.bound_names.add(arg.arg)
                lam_scope.non_import_bound_names.add(arg.arg)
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
            elif _INTERPOLATION_NODE is not None and isinstance(child, _INTERPOLATION_NODE):
                val = getattr(child, "value", None)
                if isinstance(val, ast.expr):
                    self._visit_expr(val, scope, ctx)
                fmt = getattr(child, "format_spec", None)
                if isinstance(fmt, ast.expr):
                    self._visit_expr(fmt, scope, ctx)


def _detect_newline(source: str) -> str:
    if "\r\n" in source:
        return "\r\n"
    return "\n"


def _detect_indent_unit(source: str) -> str:
    import io
    import tokenize

    space_widths: list[int] = []
    indent_stack: list[str] = [""]
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.INDENT:
                cur = tok.string
                prev = indent_stack[-1]
                indent_stack.append(cur)
                if "\t" in cur:
                    return "\t"
                delta = len(cur) - len(prev)
                if delta > 0:
                    space_widths.append(delta)
            elif tok.type == tokenize.DEDENT:
                if len(indent_stack) > 1:
                    indent_stack.pop()
    except tokenize.TokenError:
        pass
    if space_widths:
        return " " * min(space_widths)
    return "    "


def _line_indent(line: str) -> str:
    import re

    m = re.match(r"^[ \t]*", line)
    return m.group(0) if m else ""


def _build_import_info(
    stmt: ast.Import | ast.ImportFrom,
    scope: Scope,
    lines: list[str],
) -> ImportStmtInfo:
    import re

    start_line = stmt.lineno
    end_line = stmt.end_lineno or stmt.lineno
    col_offset = stmt.col_offset
    end_col_offset = stmt.end_col_offset or 0
    first_line = lines[start_line - 1]
    last_line = lines[end_line - 1]
    prefix_text = first_line[:col_offset]
    suffix_text = last_line[end_col_offset:]
    trailing_comment: str | None = None
    shares_line = False
    if prefix_text.strip():
        shares_line = True
    stripped_suffix = suffix_text.strip()
    if stripped_suffix:
        if stripped_suffix.startswith("#"):
            trailing_comment = stripped_suffix
        else:
            shares_line = True
    raw_text = "\n".join(lines[start_line - 1 : end_line])
    aliases = _extract_import_aliases(stmt)
    skip_directive = bool(re.search(r"#\s*(keep-top|lazy-skip|keep-local)\b", raw_text))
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
        skip_directive=skip_directive,
    )


def _find_suite_colon(
    source: str,
    def_node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
) -> tuple[int, int] | None:
    import io
    import tokenize

    start_line = def_node.lineno
    body_start_line = def_node.body[0].lineno
    body_start_col = def_node.body[0].col_offset
    paren_depth = 0
    candidate_colon: tuple[int, int] | None = None
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            tok_line, tok_col = tok.start
            if tok_line < start_line:
                continue
            if (tok_line, tok_col) >= (body_start_line, body_start_col):
                break
            if tok.string in ("(", "[", "{"):
                paren_depth += 1
            elif tok.string in (")", "]", "}"):
                paren_depth = max(0, paren_depth - 1)
            elif tok.string == ":" and paren_depth == 0:
                candidate_colon = (tok_line, tok_col)
    except tokenize.TokenError:
        return None
    return candidate_colon


def _get_block_insertion_point(
    source: str,
    lines: list[str],
    def_node: ast.FunctionDef | ast.AsyncFunctionDef,
    indent_unit: str,
) -> tuple[int, str, bool]:
    colon_pos = _find_suite_colon(source, def_node)
    if colon_pos is not None and colon_pos[0] == def_node.body[0].lineno:
        def_indent = _line_indent(lines[def_node.lineno - 1])
        return colon_pos[0], def_indent + indent_unit, True
    body_indent = _line_indent(lines[def_node.body[0].lineno - 1])
    insert_after = colon_pos[0] if colon_pos is not None else def_node.body[0].lineno - 1
    idx = 0
    if def_node.body and _is_docstring_stmt(def_node.body[0]):
        insert_after = def_node.body[0].end_lineno or def_node.body[0].lineno
        idx = 1
    while idx < len(def_node.body) and isinstance(def_node.body[idx], (ast.Global, ast.Nonlocal)):
        insert_after = def_node.body[idx].end_lineno or def_node.body[idx].lineno
        idx += 1
    return insert_after, body_indent, False


def _minimal_covering_fn_scopes(scopes: set[Scope]) -> list[Scope]:
    ordered = sorted(scopes, key=lambda s: (s.depth, getattr(s.node, "lineno", 0)))
    chosen: list[Scope] = []
    for s in ordered:
        if any(s.is_descendant_of(c) for c in chosen):
            continue
        chosen.append(s)
    return chosen


def lazify_imports(
    source: str,
) -> tuple[str, RefactorDiagnostic]:
    tree = ast.parse(source, type_comments=True)
    analyzer = ScopeAnalyzer(tree)
    diag = RefactorDiagnostic()
    newline = _detect_newline(source)
    indent_unit = _detect_indent_unit(source)
    lines = source.splitlines()
    top_imports: list[ImportStmtInfo] = []
    top_import_bind_counts: dict[str, int] = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            info = _build_import_info(stmt, analyzer.root, lines)
            top_imports.append(info)
            for alias in info.aliases:
                if not alias.is_star:
                    top_import_bind_counts[alias.bound_name] = top_import_bind_counts.get(alias.bound_name, 0) + 1
    if not top_imports:
        return source, diag
    all_global_names: set[str] = set()
    stack: list[Scope] = [analyzer.root]
    while stack:
        sc = stack.pop()
        all_global_names.update(sc.globals_declared)
        stack.extend(sc.children)
    refs_by_name: dict[str, list[NameRef]] = {}
    for ref in analyzer.all_refs:
        resolved = analyzer.resolve_name(ref.scope, ref.name)
        if resolved is analyzer.root:
            refs_by_name.setdefault(ref.name, []).append(ref)
    insertions_by_fn: dict[Scope, list[tuple[ImportStmtInfo, ImportAliasSpec]]] = {}
    stmt_decisions: list[tuple[ImportStmtInfo, list[ImportAliasSpec], list[ImportAliasSpec]]] = []
    for info in top_imports:
        if info.is_future:
            diag.skipped.append(f"line {info.start_line}: kept __future__ import at top level")
            stmt_decisions.append((info, info.aliases, []))
            continue
        if info.has_star:
            diag.skipped.append(f"line {info.start_line}: kept star import at top level")
            stmt_decisions.append((info, info.aliases, []))
            continue
        if info.shares_line_with_other_stmt:
            diag.skipped.append(f"line {info.start_line}: kept semicolon-shared import line untouched")
            stmt_decisions.append((info, info.aliases, []))
            continue
        if info.skip_directive:
            diag.skipped.append(f"line {info.start_line}: skipped via directive comment")
            stmt_decisions.append((info, info.aliases, []))
            continue
        kept: list[ImportAliasSpec] = []
        moved: list[ImportAliasSpec] = []
        for alias in info.aliases:
            bname = alias.bound_name
            skip_reason: str | None = None
            if (alias.module, alias.name, alias.level) in _NEVER_MOVE_TO_LOCAL:
                skip_reason = f"'{bname}' stays at the top level (never move pathlib.Path into function/class scope)"
            elif bname in analyzer.dunder_all_names:
                skip_reason = f"'{bname}' is exported in __all__"
            elif bname in analyzer.root.non_import_bound_names:
                skip_reason = f"'{bname}' is rebound at module level"
            elif top_import_bind_counts.get(bname, 0) > 1:
                skip_reason = (
                    f"'{bname}' is bound by multiple top-level imports (preserving dotted/conditional binding)"
                )
            elif bname in all_global_names:
                skip_reason = f"'{bname}' is declared global in a function"
            else:
                refs = refs_by_name.get(bname, [])
                if not refs:
                    skip_reason = (
                        f"'{bname}' is unused at module level (preserving potential import side effect / re-export)"
                    )
                else:
                    target_fn_scopes: set[Scope] = set()
                    for ref in refs:
                        if ref.context != RefContext.RUNTIME:
                            skip_reason = f"'{bname}' is used in {ref.context.value} context (line {ref.lineno})"
                            break
                        stmt_scope = ref.scope.nearest_def_scope()
                        if stmt_scope.kind == ScopeKind.MODULE:
                            skip_reason = f"'{bname}' is used at module top level (line {ref.lineno})"
                            break
                        if stmt_scope.kind == ScopeKind.CLASS:
                            enclosing_fn = _nearest_enclosing_function(stmt_scope)
                            if enclosing_fn is None:
                                skip_reason = f"'{bname}' is used in top-level class body (line {ref.lineno})"
                                break
                            target_fn_scopes.add(enclosing_fn)
                        else:
                            target_fn_scopes.add(stmt_scope)
                    if skip_reason is None:
                        minimal_targets = _minimal_covering_fn_scopes(target_fn_scopes)
                        if not minimal_targets:
                            skip_reason = f"'{bname}' has no eligible target function"
                        else:
                            moved.append(alias)
                            for fn_scope in minimal_targets:
                                insertions_by_fn.setdefault(fn_scope, []).append((info, alias))
                            diag.moved.append(
                                f"{alias.format_single()} -> "
                                + ", ".join(getattr(t.node, "name", "<fn>") for t in minimal_targets)
                            )
            if skip_reason is not None:
                kept.append(alias)
                diag.skipped.append(f"line {info.start_line}: {skip_reason}")
        stmt_decisions.append((info, kept, moved))
    if not insertions_by_fn:
        return source, diag
    line_replacements: dict[tuple[int, int], list[str]] = {}
    for info, kept, moved in stmt_decisions:
        if not moved:
            continue
        if not kept:
            line_replacements[(info.start_line, info.end_line)] = []
        else:
            indent = _line_indent(lines[info.start_line - 1])
            new_lines = _format_alias_group(kept, indent, info.trailing_comment)
            line_replacements[(info.start_line, info.end_line)] = new_lines
    inline_expansions: dict[int, list[str]] = {}
    insert_after_map: dict[int, list[str]] = {}
    for fn_scope, items in insertions_by_fn.items():
        fn_node = fn_scope.node
        assert isinstance(fn_node, (ast.FunctionDef, ast.AsyncFunctionDef))
        seen_keys: set[tuple[str | None, str, str | None, int]] = set()
        grouped: list[tuple[ImportStmtInfo, list[ImportAliasSpec]]] = []
        for info, alias in items:
            if alias.canonical_key in seen_keys:
                continue
            seen_keys.add(alias.canonical_key)
            if grouped and grouped[-1][0] is info:
                grouped[-1][1].append(alias)
            else:
                grouped.append((info, [alias]))
        after_line, body_indent, is_inline = _get_block_insertion_point(source, lines, fn_node, indent_unit)
        rendered_imports: list[str] = []
        for info, group_aliases in grouped:
            if len(group_aliases) == len(info.aliases) and info.start_line != info.end_line:
                orig_indent = _line_indent(lines[info.start_line - 1])
                for raw_l in lines[info.start_line - 1 : info.end_line]:
                    stripped_prefix = (
                        raw_l[len(orig_indent) :] if raw_l.startswith(orig_indent) else raw_l.lstrip(" \t")
                    )
                    rendered_imports.append(f"{body_indent}{stripped_prefix}" if stripped_prefix else "")
            else:
                comment = info.trailing_comment if len(group_aliases) == len(info.aliases) else None
                rendered_imports.extend(_format_alias_group(group_aliases, body_indent, comment))
        if is_inline:
            colon_pos = _find_suite_colon(source, fn_node)
            assert colon_pos is not None
            colon_line_idx = colon_pos[0] - 1
            colon_col = colon_pos[1]
            header_part = lines[colon_line_idx][: colon_col + 1]
            rest_part = lines[colon_line_idx][colon_col + 1 :].strip()
            expanded = [header_part, *rendered_imports]
            if rest_part:
                expanded.append(f"{body_indent}{rest_part}")
            inline_expansions[colon_pos[0]] = expanded
        else:
            insert_after_map.setdefault(after_line, []).extend(rendered_imports)
    out_lines: list[str] = []
    rep_by_start = {s: (e, repl) for (s, e), repl in line_replacements.items()}
    i = 1
    total = len(lines)
    while i <= total:
        if i in rep_by_start:
            end_l, repl = rep_by_start[i]
            out_lines.extend(repl)
            i = end_l + 1
            if not repl and not any(l.strip() and not l.lstrip().startswith("#") for l in out_lines):
                while i <= total and lines[i - 1].strip() == "" and i not in rep_by_start:
                    i += 1
            continue
        if i in inline_expansions:
            out_lines.extend(inline_expansions[i])
        else:
            out_lines.append(lines[i - 1])
        if i in insert_after_map:
            out_lines.extend(insert_after_map[i])
        i += 1
    cleaned = _collapse_excess_blank_lines(out_lines)
    result = newline.join(cleaned)
    if source.endswith(("\n", "\r\n")):
        result += newline
    ast.parse(result)
    return result, diag


def _nearest_enclosing_function(scope: Scope) -> Scope | None:
    cur = scope.parent
    while cur is not None:
        if cur.kind in (ScopeKind.FUNCTION, ScopeKind.ASYNC_FUNCTION):
            return cur
        cur = cur.parent
    return None


def _collapse_excess_blank_lines(lines: list[str]) -> list[str]:
    out: list[str] = []
    blank_run = 0
    for line in lines:
        if line.strip() == "":
            blank_run += 1
            if blank_run <= 2:
                out.append(line)
        else:
            blank_run = 0
            out.append(line)
    while out and out[-1].strip() == "":
        out.pop()
    return out


def _preceding_path_or_env_mutation(stmts: list[ast.stmt], target_idx: int) -> bool:
    for stmt in stmts[:target_idx]:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Attribute):
                if (
                    isinstance(node.value, ast.Name)
                    and node.value.id == "sys"
                    and node.attr in ("path", "meta_path", "modules")
                ):
                    return True
                if isinstance(node.value, ast.Name) and node.value.id == "os" and node.attr == "environ":
                    return True
                if isinstance(node.value, ast.Name) and node.value.id == "importlib":
                    return True
    return False


def _find_top_level_insertion_line(tree: ast.Module) -> int:
    insert_after = 0
    idx = 0
    if tree.body and _is_docstring_stmt(tree.body[0]):
        insert_after = tree.body[0].end_lineno or tree.body[0].lineno
        idx = 1
    while idx < len(tree.body):
        stmt = tree.body[idx]
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            insert_after = stmt.end_lineno or stmt.lineno
            idx += 1
        else:
            break
    return insert_after


def hoist_imports(
    source: str,
) -> tuple[str, RefactorDiagnostic]:
    import re

    tree = ast.parse(source, type_comments=True)
    analyzer = ScopeAnalyzer(tree)
    diag = RefactorDiagnostic()
    newline = _detect_newline(source)
    indent_unit = _detect_indent_unit(source)
    lines = source.splitlines()
    existing_top_keys: set[tuple[str | None, str, str | None, int]] = set()
    top_bound_to_key: dict[str, set[tuple[str | None, str, str | None, int]]] = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            for a in _extract_import_aliases(stmt):
                if not a.is_star:
                    existing_top_keys.add(a.canonical_key)
                    top_bound_to_key.setdefault(a.bound_name, set()).add(a.canonical_key)
    candidate_stmts: list[tuple[ImportStmtInfo, list[ast.stmt], int]] = []

    def walk_scopes(scope: Scope) -> None:
        if scope.kind in (
            ScopeKind.FUNCTION,
            ScopeKind.ASYNC_FUNCTION,
            ScopeKind.CLASS,
        ):
            body: list[ast.stmt] = scope.node.body
            for idx, stmt in enumerate(body):
                if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                    info = _build_import_info(stmt, scope, lines)
                    candidate_stmts.append((info, body, idx))
        for child in scope.children:
            walk_scopes(child)

    walk_scopes(analyzer.root)
    if not candidate_stmts:
        return source, diag
    locally_eligible: list[tuple[ImportStmtInfo, ImportAliasSpec]] = []
    candidate_keys_by_name: dict[str, set[tuple[str | None, str, str | None, int]]] = {}
    unsafe_reasons: dict[tuple[int, str], str] = {}
    for info, parent_body, stmt_idx in candidate_stmts:
        if info.is_future or info.has_star:
            for a in info.aliases:
                unsafe_reasons[(id(info), a.bound_name)] = "future/star import"
            continue
        if info.shares_line_with_other_stmt:
            for a in info.aliases:
                unsafe_reasons[(id(info), a.bound_name)] = "shares line with another statement"
            continue
        if info.skip_directive:
            for a in info.aliases:
                unsafe_reasons[(id(info), a.bound_name)] = "directive comment"
            continue
        scope = info.scope
        if scope.kind in (ScopeKind.FUNCTION, ScopeKind.ASYNC_FUNCTION) and _preceding_path_or_env_mutation(
            parent_body, stmt_idx
        ):
            for a in info.aliases:
                unsafe_reasons[(id(info), a.bound_name)] = "preceded by sys.path / os.environ / importlib mutation"
            continue
        local_import_count: dict[str, int] = {}
        for s in parent_body:
            if isinstance(s, (ast.Import, ast.ImportFrom)):
                for al in _extract_import_aliases(s):
                    local_import_count[al.bound_name] = local_import_count.get(al.bound_name, 0) + 1
        for alias in info.aliases:
            bname = alias.bound_name
            reason: str | None = None
            if bname in scope.non_import_bound_names:
                reason = f"'{bname}' is also assigned/bound locally in the same scope (would cause UnboundLocalError)"
            elif local_import_count.get(bname, 0) > 1:
                reason = f"'{bname}' is imported multiple times in the same block"
            elif bname in scope.nonlocals_declared:
                reason = f"'{bname}' is declared nonlocal"
            elif scope.kind == ScopeKind.CLASS and bname in analyzer.accessed_attr_names:
                reason = f"'{bname}' is accessed as an attribute (.{bname}) and may be read from the class/instance"
            elif bname in analyzer.root.non_import_bound_names:
                reason = f"'{bname}' is already bound at module top level"
            elif _shadowed_in_enclosing_scope(scope, bname):
                reason = f"'{bname}' is bound in an enclosing function/type-param scope"
            elif bname in top_bound_to_key and alias.canonical_key not in top_bound_to_key[bname]:
                reason = f"'{bname}' conflicts with a different top-level import"
            if reason is not None:
                unsafe_reasons[(id(info), bname)] = reason
            else:
                locally_eligible.append((info, alias))
                candidate_keys_by_name.setdefault(bname, set()).add(alias.canonical_key)
    conflicting_names = {bname for bname, keys in candidate_keys_by_name.items() if len(keys) > 1}
    stmt_decisions: list[tuple[ImportStmtInfo, list[ast.stmt], list[ImportAliasSpec], list[ImportAliasSpec]]] = []
    hoisted_aliases: list[ImportAliasSpec] = []
    seen_hoisted_keys: set[tuple[str | None, str, str | None, int]] = set(existing_top_keys)
    for info, parent_body, _ in candidate_stmts:
        kept: list[ImportAliasSpec] = []
        hoisted: list[ImportAliasSpec] = []
        for alias in info.aliases:
            key_pair = (id(info), alias.bound_name)
            if key_pair in unsafe_reasons:
                kept.append(alias)
                diag.skipped.append(f"line {info.start_line}: {unsafe_reasons[key_pair]}")
            elif alias.bound_name in conflicting_names:
                kept.append(alias)
                diag.skipped.append(
                    f"line {info.start_line}: '{alias.bound_name}' has conflicting imports across different scopes"
                )
            else:
                hoisted.append(alias)
                if alias.canonical_key in seen_hoisted_keys:
                    diag.deduplicated.append(f"line {info.start_line}: deduplicated {alias.format_single()}")
                else:
                    seen_hoisted_keys.add(alias.canonical_key)
                    hoisted_aliases.append(alias)
                    diag.moved.append(f"line {info.start_line}: hoisted {alias.format_single()}")
        stmt_decisions.append((info, parent_body, kept, hoisted))
    if not any(hoisted for _, _, _, hoisted in stmt_decisions):
        return source, diag
    removed_stmt_ids_by_body: dict[int, set[int]] = {}
    body_owner_indent: dict[int, str] = {}
    line_replacements: dict[tuple[int, int], list[str]] = {}
    for info, parent_body, kept, hoisted in stmt_decisions:
        if not hoisted:
            continue
        if not kept:
            removed_stmt_ids_by_body.setdefault(id(parent_body), set()).add(id(info.node))
            body_owner_indent[id(parent_body)] = _line_indent(lines[info.start_line - 1])
            line_replacements[(info.start_line, info.end_line)] = []
        else:
            indent = _line_indent(lines[info.start_line - 1])
            line_replacements[(info.start_line, info.end_line)] = _format_alias_group(
                kept, indent, info.trailing_comment
            )
    for info, parent_body, kept, hoisted in stmt_decisions:
        if not hoisted or kept:
            continue
        removed_ids = removed_stmt_ids_by_body.get(id(parent_body), set())
        if len(removed_ids) == len(parent_body):
            first_stmt = parent_body[0]
            if id(info.node) == id(first_stmt):
                indent = body_owner_indent[id(parent_body)]
                line_replacements[(info.start_line, info.end_line)] = [f"{indent}pass"]
    grouped_hoisted: list[list[ImportAliasSpec]] = []
    for alias in hoisted_aliases:
        if (
            grouped_hoisted
            and grouped_hoisted[-1][0].module == alias.module
            and grouped_hoisted[-1][0].level == alias.level
            and alias.module is not None
        ):
            grouped_hoisted[-1].append(alias)
        else:
            grouped_hoisted.append([alias])
    rendered_top_imports: list[str] = []
    for grp in grouped_hoisted:
        rendered_top_imports.extend(_format_alias_group(grp, ""))
    insert_after_line = _find_top_level_insertion_line(tree)
    if insert_after_line == 0:
        idx = 0
        while idx < len(lines) and (lines[idx].startswith("#!") or re.match(r"^#.*coding[:=]", lines[idx])):
            insert_after_line = idx + 1
            idx += 1
    rep_by_start = {s: (e, repl) for (s, e), repl in line_replacements.items()}
    out_lines: list[str] = []
    if insert_after_line == 0 and rendered_top_imports:
        out_lines.extend(rendered_top_imports)
        if lines and lines[0].strip() != "":
            out_lines.append("")
    i = 1
    total = len(lines)
    while i <= total:
        if i in rep_by_start:
            end_l, repl = rep_by_start[i]
            out_lines.extend(repl)
            i = end_l + 1
            if not repl and i <= total and lines[i - 1].strip() == "":
                if out_lines and (out_lines[-1].rstrip().endswith((":", '"""', "'''")) or out_lines[-1].strip() == ""):
                    i += 1
            continue
        out_lines.append(lines[i - 1])
        if i == insert_after_line and rendered_top_imports:
            if tree.body and _is_docstring_stmt(tree.body[0]) and (tree.body[0].end_lineno or tree.body[0].lineno) == i:
                out_lines.append("")
            out_lines.extend(rendered_top_imports)
            if i < total and lines[i].strip() != "":
                out_lines.append("")
        i += 1
    _ = indent_unit
    cleaned = _collapse_excess_blank_lines(out_lines)
    result = newline.join(cleaned)
    if source.endswith(("\n", "\r\n")):
        result += newline
    ast.parse(result)
    return result, diag


def _shadowed_in_enclosing_scope(scope: Scope, name: str) -> bool:
    cur = scope.parent
    while cur is not None:
        if cur.kind == ScopeKind.MODULE:
            return False
        if cur.kind == ScopeKind.CLASS:
            cur = cur.parent
            continue
        if name in cur.bound_names and name not in cur.globals_declared:
            return True
        cur = cur.parent
    return False


_MAX_WORKERS = 4
_SKIP_DIR_NAMES: frozenset[str] = frozenset({"__pycache__", "node_modules", "venv", "build", "dist", "site-packages"})


def _iter_py_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for path in sorted(root.rglob("*.py")):
        parent_parts = path.relative_to(root).parts[:-1]
        if any(part.startswith(".") or part in _SKIP_DIR_NAMES for part in parent_parts):
            continue
        out.append(path)
    return out


def _collect_py_files(targets: list[str]) -> list[Path]:
    if not targets:
        print("No input paths given; recursing the current directory ('.')", file=sys.stderr)
    seen: set[Path] = set()
    files: list[Path] = []
    for raw in targets or ["."]:
        root = Path(raw)
        if root.is_dir():
            candidates: list[Path] = _iter_py_files(root)
        elif root.exists():
            candidates = [root]
        else:
            print(f"Warning: path does not exist, skipping: {root}", file=sys.stderr)
            continue
        for cand in candidates:
            key = cand.resolve()
            if key not in seen:
                seen.add(key)
                files.append(cand)
    return files


def _process_one_file(
    target: Path,
    *,
    reverse: bool,
    in_place: bool,
    verbose: bool,
) -> tuple[int, Path, str | None]:
    if target.suffix != ".py":
        print(f"Error: target file must have a .py extension: {target}", file=sys.stderr)
        return 1, target, None
    if not target.is_file():
        print(f"Error: path is not a regular file: {target}", file=sys.stderr)
        return 1, target, None
    try:
        source = target.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"Error reading {target}: {exc}", file=sys.stderr)
        return 1, target, None
    try:
        transformed, diag = hoist_imports(source) if reverse else lazify_imports(source)
    except SyntaxError as exc:
        print(f"SyntaxError in {target}: {exc}", file=sys.stderr)
        return 1, target, None
    except Exception as exc:
        print(f"Error processing {target}: {exc}", file=sys.stderr)
        return 1, target, None
    try:
        ast.parse(transformed)
    except SyntaxError as exc:
        print(
            f"Error: refactored code for {target} failed validation ({exc}); file left untouched",
            file=sys.stderr,
        )
        return 1, target, None
    if verbose:
        for msg in diag.moved:
            print(f"[moved] {msg}", file=sys.stderr)
        for msg in diag.deduplicated:
            print(f"[dedup] {msg}", file=sys.stderr)
        for msg in diag.skipped:
            print(f"[skipped] {msg}", file=sys.stderr)
    if in_place:
        try:
            target.write_text(transformed, encoding="utf-8")
        except OSError as exc:
            print(f"Error writing {target}: {exc}", file=sys.stderr)
            return 1, target, None
        return 0, target, None
    return 0, target, transformed


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="move_imports.py",
        description=(
            "Refactor top-level Python imports into lazy function-level imports, "
            "or hoist local imports back to module top level with --reverse. "
            "Accepts one or more .py files and/or directories (searched "
            "recursively); with no input the current directory ('.') is "
            "recursed. Multiple files are processed in parallel with 4 workers."
        ),
    )
    parser.add_argument(
        "targets",
        nargs="*",
        help=(
            "One or more input .py files and/or directories (searched "
            "recursively). Defaults to recursing '.' when omitted."
        ),
    )
    parser.add_argument(
        "--reverse",
        "-r",
        action="store_true",
        help="Move function/method/class-level imports up to module top level.",
    )
    parser.add_argument(
        "--in-place",
        "-i",
        action="store_true",
        help="Update the target .py file in place instead of printing to stdout.",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=None,
        help="Write refactored output to the specified file path.",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Print moved and conservatively skipped import diagnostics to stderr.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = sys.argv[1:] if argv is None else argv
    parser = _build_arg_parser()
    args = parser.parse_args(raw_argv)
    files = _collect_py_files(args.targets)
    if not files:
        print("Error: no .py files found to process.", file=sys.stderr)
        return 1
    if args.output is not None and len(files) > 1:
        print(
            f"Error: --output expects exactly one input file, got {len(files)}.",
            file=sys.stderr,
        )
        return 2
    single = len(files) == 1
    results: list[tuple[int, Path, str | None]] = []
    if single:
        results.append(_process_one_file(files[0], reverse=args.reverse, in_place=args.in_place, verbose=args.verbose))
    else:
        try:
            with ThreadPoolExecutor(max_workers=_MAX_WORKERS) as pool:
                futures = [
                    pool.submit(
                        _process_one_file,
                        path,
                        reverse=args.reverse,
                        in_place=args.in_place,
                        verbose=args.verbose,
                    )
                    for path in files
                ]
                for fut in futures:
                    results.append(fut.result())
        except KeyboardInterrupt:
            print("Interrupted; discarding batch results.", file=sys.stderr)
            return 130
    exit_code = 0
    for code, path, payload in results:
        if code != 0:
            exit_code = 1
            continue
        if args.in_place:
            continue
        if args.output is not None:
            try:
                args.output.write_text(payload or "", encoding="utf-8")
            except OSError as exc:
                print(f"Error writing {args.output}: {exc}", file=sys.stderr)
                return 1
        else:
            if not single:
                print(f"# ===== {path} =====")
            sys.stdout.write(payload or "")
            if payload and not payload.endswith(("\n", "\r\n")):
                sys.stdout.write("\n")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
