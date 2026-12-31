#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: cannot.py - LibCST CLI adding inferred type hints to .py files.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ CLI with shebang '#!/data/data/com.termux/files/usr/bin/env
  python' (Termux env path) and 'from __future__ import annotations'.
- It loads Python sources with LibCST, conservatively infers types from literal defaults and
  simple expressions, inserts parameter/return/variable annotations, and rewrites files in place
  only after an ast-based check proves nothing but annotations changed.
- Hard third-party dependency: libcst (import libcst as cst; from libcst.codemod import
  CodemodContext; import AddImportsVisitor lazily from libcst.codemod.visitors). No fallback.
- Everything else is stdlib: argparse, ast, contextlib, dataclasses, difflib, functools, os,
  pathlib.Path, re, shutil, sys, typing (Any, Iterable, Iterator, Optional, Sequence);
  tempfile and multiprocessing are imported lazily inside the functions using them.

CLI SURFACE (built by build_parser(); the parser description is the literal string
'Add simple type hints to Python files in place (LibCST).', not the docstring)
- paths: positional, nargs='*', type=Path; files and/or directories (default: recurse '.').
- -j/--workers/--worker (dest='workers', type=int, default=None, metavar='N'): parallel worker
  processes (default: min(CPUs, 8)).
- -b/--backup: store_true; write FILE.py.bak before modifying a file.
- Mutually exclusive group: -n/--dry-run (report what would change, write nothing) and
  -w/--write (modify files in place; the default behavior).
- -d/--diff: store_true; show a (colored) unified diff.
- -c/--color: choices ('auto', 'always', 'never'), default 'auto'; colorize diff output.
- -N/--no-returns: skip return-type annotations.
- -o/--no-vars: skip annotating variables entirely (module, class and local).
- -C/--class-vars: also annotate class-body variables (skips decorated classes and
  Enum/NamedTuple/TypedDict/Protocol/pydantic-like classes).
- -l/--local-vars: also annotate local variables inside functions (only names bound exactly
  once in the function and never global/nonlocal).
- -B/--bare-containers: emit bare 'list'/'dict'/... instead of 'list[str]'/'dict[Any, Any]'...
  (use for Python < 3.9 without `from __future__ import annotations`).

FUNCTIONAL REQUIREMENTS
- Discovery (collect_files): default input list is [Path()]. A file argument must have suffix
  .py, else print '[skip] {path}: not a .py file' to stderr; a directory is walked with os.walk
  topdown, pruning dirnames in SKIP_DIRS or ending '.egg-info', then sorting dirnames and
  filenames; any other argument prints '[skip] {path}: not found' to stderr. Deduplicate by
  resolved path keeping first-seen order.
- SKIP_DIRS = {'.git', '.hg', '.svn', '.tox', '.nox', '.venv', 'venv', 'env', 'node_modules',
  '__pycache__', '.mypy_cache', '.pytest_cache', '.ruff_cache', 'build', 'dist',
  'site-packages'}.
- No .py files found: print 'No .py files found.' to stderr and exit 1.
- Per changed file print '{tag} {path}: {verb} {params} param + {returns} return + {variables}
  variable hints' on stdout, where tag is '[done]' when applying and '[dry] ' (trailing space)
  otherwise, verb is 'added' or 'would add'. Unchanged files print nothing.
- Per failing file print '[FAIL] {path}: {error}' to stderr.
- With -d, print the file's unified diff (colored, see below) then one blank line.
- Final summary on stdout after a blank line: 'Summary: files={n} changed={c} unchanged={u}
  errors={e} | {verb} {tp} param + {tr} return + {tv} variable hints' plus ' (dry run, nothing
  written)' when not applying.
- Exit code 1 if any file errored, else 0.
- Colors: BOLD, RED, GREEN, CYAN, RESET are chr(27) followed by '[1m', '[31m', '[32m', '[36m',
  '[0m'. In print_diff: lines starting '---' or '+++' bold, '@@' cyan, '+' green, '-' red,
  others plain; without color print raw lines. Color enabled when --color always, or auto AND
  stdout is a tty AND env NO_COLOR is unset.

TYPE INFERENCE (class Inferer)
- Inferer.__init__(self, generics: bool = True) -> None; generics toggles subscripted vs bare
  container types.
- infer(self, node: cst.BaseExpression) -> Optional[str] returns None when unknown:
  Integer 'int'; Float 'float'; Imaginary 'complex'; SimpleString 'bytes' if its prefix has 'b'
  (case-insensitive) else 'str'; FormattedString 'str'; ConcatenatedString recurses on .left;
  Name True/False 'bool', None 'None'.
- List/Set/Tuple: bare kind when not generics; else inner type is 'Any' when empty or any
  element is not a plain cst.Element, otherwise the common type of element values; render
  'tuple[{inner}, ...]' for tuple, '{kind}[{inner}]' otherwise.
- Dict: 'dict' bare when not generics; 'dict[Any, Any]' when empty or any element is not a
  cst.DictElement; else 'dict[{common keys}, {common values}]'. ListComp/SetComp/DictComp map
  to container forms of list/set/dict.
- Comparison 'bool'. UnaryOperation: Not 'bool'; Minus/Plus propagate operand type only when it
  is int/float/complex. BinaryOperation: Modulo with str/bytes left keeps that type; Multiply
  of str and int (either order) 'str'; Add/Subtract/Multiply/FloorDivide/Modulo with equal left
  and right types from _PLAIN {'int','float','str','bytes'} keeps the type; else None.
- IfExp returns body type when equal to orelse type and not None. Call of a bare Name:
  len/hash/id 'int'; repr/ascii 'str'; isinstance/issubclass/callable/any/all 'bool'; the
  scalar ctors int/float/str/bool/bytes/bytearray/complex return themselves; the container
  ctors list/dict/set/frozenset/tuple and sorted return container forms; else None.
- _common: infer each expr with None becoming 'Any'; the single distinct value if all equal,
  else 'Any'. _GENERIC_FORMS: list 'list[Any]', dict 'dict[Any, Any]', set 'set[Any]',
  frozenset 'frozenset[Any]', tuple 'tuple[Any, ...]'.

RETURN-TYPE INFERENCE (infer_return_type(func: cst.FunctionDef, inferer: Inferer) -> Optional[str])
- Return None (skip) when: an annotation already exists; a decorator named overload or
  abstractmethod is present (Name, Attribute, or Call-wrapped); the body contains a Yield
  (detected by _BodyScan, which does not descend into nested defs/classes/lambdas); the body is
  a stub (only simple statements, docstrings ignored, exactly one Expr(Ellipsis)); there are no
  returns and the body cannot fall off the end; or any return value fails to infer.
- __init__ whose return statements are all value-less (or absent) gets 'None'.
- _exits control-flow analysis: a SimpleStatementLine/Suite containing Return or Raise; an
  IndentedBlock when any child exits; If only when both body and orelse exit (False without
  else; elif chains recurse); With when body exits; Try when finalbody exits, else when (body
  or orelse exits) and every handler exits; all other nodes False.
- Collect return types ('None' for bare returns); add 'None' when control can fall off the end;
  no non-None types -> 'None'; exactly one non-None type -> that type, wrapped 'Optional[...]'
  when 'None' is present; more than one non-None type -> None.

VARIABLE ANNOTATION RULES
- Candidates are Assign statements with exactly one target that is a plain Name; conversion to
  AnnAssign preserves the original '=' spacing and any semicolon; parameter annotations use an
  AssignEqual with single spaces on both sides (module constant _EQ).
- Bindings are counted on the ORIGINAL tree by _BindingCounter (cst.CSTVisitor): function and
  class definition names (no descent into nested defs/classes/lambdas); targets of
  AssignTarget, AnnAssign, AugAssign, For, CompFor, NamedExpr; AsName aliases; ImportAlias
  without asname reduced to its leftmost dotted Name. _target_names recurses through
  Tuple/List elements and StarredElement.
- Annotate only names with count exactly 1; names declared global/nonlocal (collected by
  _ScopeDecls) get +2 so they are never annotated; in the local pass all parameters count as
  bindings; the class pass skips dunder names; values inferring to None or failing to infer are
  skipped; type imports Optional/Any are registered via AddImportsVisitor when a word-boundary
  regex finds them in the type string.
- SimpleStatementLines whose trailing comment is a type comment (regex: '#' optional spaces
  'type' optional spaces ':') are left untouched.
- Only cst.IndentedBlock suites are processed. Recursion into compound statements covers If,
  For, While (body plus else/elif chains), With, Try and TryStar, and Match cases; TryStar and
  Match are used only when present in the installed libcst (getattr guards).

TRANSFORMER (class Annotator(cst.CSTTransformer))
- __init__(self, context: CodemodContext, *, add_returns: bool = True, variables: bool = True,
  class_vars: bool = False, local_vars: bool = False, generics: bool = True) -> None; counts
  n_params, n_returns, n_vars.
- leave_FunctionDef annotates posonly/regular/kwonly params that have a default and no
  annotation with the type inferred from the default, then the return annotation when enabled
  and missing, then (variables and local_vars) annotates the body suites recursively.
- visit_Module computes module-level counts (global/nonlocal +2); leave_Module annotates
  top-level simple statements non-recursively when variables is on.
- leave_ClassDef annotates class-body statements when variables and class_vars are on and the
  class is 'plain': no decorators, no keywords, and every base name (Name value, Attribute
  attr, Subscript root) outside _UNSAFE_BASES {Enum, IntEnum, StrEnum, Flag, IntFlag,
  NamedTuple, TypedDict, Protocol, BaseModel, Struct, Model, Schema}; dunders skipped.

VALIDATION (safety gate)
- validate(original: bytes, new: bytes, filename: str) -> None parses the NEW bytes first; a
  SyntaxError raises ValueError('generated code does not parse: {exc}').
- Both trees are normalized by _StripAnnotations (ast.NodeTransformer): clear arg annotations
  and function/async-function return annotations; AnnAssign with a value becomes a plain
  Assign; drop every 'from typing import ...' statement. After ast.fix_missing_locations,
  compare ast.dump(tree, include_attributes=False); mismatch raises ValueError('generated code
  differs from the original beyond annotations'). Normalization affects only the comparison.

PUBLIC INTERFACE (exact signatures)
- def infer_return_type(func: cst.FunctionDef, inferer: Inferer) -> Optional[str]
- def validate(original: bytes, new: bytes, filename: str) -> None
- def process_file(path: Path, opts: Options) -> Result
- def collect_files(inputs: Sequence[Path]) -> list[Path]
- def print_diff(diff: str, color: bool) -> None
- def build_parser() -> argparse.ArgumentParser
- def main(argv: Optional[Sequence[str]] = None) -> int
- @dataclass(frozen=True) Options: apply: bool = True; backup: bool = False; diff: bool = False;
  add_returns: bool = True; variables: bool = True; class_vars: bool = False; local_vars:
  bool = False; generics: bool = True.
- @dataclass Result: path: Path; status: str; params: int = 0; returns: int = 0; variables:
  int = 0; diff: str = ''; error: str = ''. Statuses: 'changed', 'unchanged', 'error'.
- Private but load-bearing: _walk(root: Path) -> Iterator[Path]; _atomic_write_bytes(path:
  Path, data: bytes) -> None; classes _BodyScan, _BindingCounter, _ScopeDecls (CSTVisitor
  subclasses), _StripAnnotations (NodeTransformer); helpers _exits, _is_stub_body,
  _has_decorator, _target_names, _count_bindings, _declared_names, _base_name, _class_is_plain,
  _normalized_dump.

PROCESSING PIPELINE (process_file)
- Read bytes; OSError -> Result(path, 'error', error='read failed: {exc}').
- cst.parse_module(raw); any Exception -> error 'cannot parse with libcst: {exc}'.
- Transform with Annotator(CodemodContext(filename=str(path))) then
  AddImportsVisitor(context).transform_module; any Exception -> error 'transform failed:
  {exc!r}'.
- Output bytes equal input -> Result(path, 'unchanged').
- validate(raw, new_raw, str(path)); ValueError/SyntaxError -> error '{exc} - file NOT
  modified' (the file is untouched).
- Diff when requested: ''.join(difflib.unified_diff(old.code.splitlines(keepends=True),
  new.code.splitlines(keepends=True), fromfile='a/{path}', tofile='b/{path}')).
- Apply: optional shutil.copy2(path, path.with_name(path.name + '.bak')); then atomic write;
  OSError -> error 'write failed: {exc}'. Success returns Result(path, 'changed',
  n_params, n_returns, n_vars, diff).
- _atomic_write_bytes: tempfile.mkstemp(dir=parent, prefix='.{name}.', suffix='.tmp'); write,
  flush, os.fsync; shutil.copymode(target, tmp); os.replace(tmp, target); on any exception
  unlink tmp (suppressing OSError) and re-raise.

ORCHESTRATION (main)
- Options: apply = not dry_run; add_returns = not no_returns; variables = not no_vars;
  generics = not bare_containers.
- workers = args.workers if given else min(os.cpu_count() or 1, 8), clamped to
  max(1, min(workers, len(files))). workers > 1 uses multiprocessing.Pool(processes=workers)
  with pool.imap(functools.partial(process_file, opts=opts), files, chunksize=max(1,
  len(files) // (workers * 4))); otherwise plain map. The pool is closed and joined in finally.
- __main__ guard: raise SystemExit(main()).

EDGE CASES & ERROR HANDLING
- Parse/transform/validation failures never modify the file; processing continues.
- Non-.py or nonexistent arguments are skipped with '[skip]' stderr notes.
- Empty or already-fully-annotated files come back 'unchanged'.
- 'from typing import' statements are only dropped inside the validator's AST comparison; the
  written output keeps existing imports and gains typing.Optional/typing.Any as needed.

NON-FUNCTIONAL
- Deterministic pure tree transforms; comments and formatting preserved except added
  annotations (LibCST round-trip).
- Safety: mkstemp+fsync+os.replace atomic writes preserving file mode; validation gate before
  any write; optional .bak backups; -n dry run.
- Performance: process pool with chunked imap for multi-file batches; single-process path for
  one file or workers=1.
- Portability: Termux shebang, POSIX-only operations, no GNU tooling."""

from __future__ import annotations
import argparse
import ast
import contextlib
from dataclasses import dataclass
import difflib
import functools
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Any, Iterable, Iterator, Optional, Sequence

import libcst as cst
from libcst.codemod import CodemodContext


SKIP_DIRS: set[str] = {
    ".git",
    ".hg",
    ".svn",
    ".tox",
    ".nox",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "build",
    "dist",
    "site-packages",
}
_SCALAR_CTORS: set[str] = {"int", "float", "str", "bool", "bytes", "bytearray", "complex"}
_CONTAINER_CTORS: set[str] = {"list", "dict", "set", "frozenset", "tuple"}
_CALL_RESULTS: dict[str, str] = {
    "len": "int",
    "hash": "int",
    "id": "int",
    "repr": "str",
    "ascii": "str",
    "isinstance": "bool",
    "issubclass": "bool",
    "callable": "bool",
    "any": "bool",
    "all": "bool",
}
_GENERIC_FORMS: dict[str, str] = {
    "list": "list[Any]",
    "dict": "dict[Any, Any]",
    "set": "set[Any]",
    "frozenset": "frozenset[Any]",
    "tuple": "tuple[Any, ...]",
}
_PLAIN: set[str] = {"int", "float", "str", "bytes"}
_ARITH_OPS: tuple[Any, ...] = (cst.Add, cst.Subtract, cst.Multiply, cst.FloorDivide, cst.Modulo)


class Inferer:
    def __init__(self, generics: bool = True) -> None:
        self.generics = generics

    def _container(self, kind: str) -> str:
        return _GENERIC_FORMS[kind] if self.generics else kind

    def _common(self, exprs: Sequence[cst.BaseExpression]) -> str:
        types = {self.infer(e) or "Any" for e in exprs}
        return types.pop() if len(types) == 1 else "Any"

    def _elements(self, elements: Sequence[cst.BaseElement]) -> str:
        if not elements or not all(isinstance(e, cst.Element) for e in elements):
            return "Any"
        return self._common([e.value for e in elements])

    def _sequence(self, kind: str, elements: Sequence[cst.BaseElement]) -> str:
        if not self.generics:
            return kind
        inner = self._elements(elements)
        return f"tuple[{inner}, ...]" if kind == "tuple" else f"{kind}[{inner}]"

    def infer(self, node: cst.BaseExpression) -> Optional[str]:
        if isinstance(node, cst.Integer):
            return "int"
        if isinstance(node, cst.Float):
            return "float"
        if isinstance(node, cst.Imaginary):
            return "complex"
        if isinstance(node, cst.SimpleString):
            return "bytes" if "b" in node.prefix.lower() else "str"
        if isinstance(node, cst.FormattedString):
            return "str"
        if isinstance(node, cst.ConcatenatedString):
            return self.infer(node.left)
        if isinstance(node, cst.Name):
            return {"True": "bool", "False": "bool", "None": "None"}.get(node.value)
        if isinstance(node, cst.List):
            return self._sequence("list", node.elements)
        if isinstance(node, cst.Set):
            return self._sequence("set", node.elements)
        if isinstance(node, cst.Tuple):
            return self._sequence("tuple", node.elements)
        if isinstance(node, cst.Dict):
            if not self.generics:
                return "dict"
            els = node.elements
            if not els or not all(isinstance(e, cst.DictElement) for e in els):
                return "dict[Any, Any]"
            keys = self._common([e.key for e in els])
            vals = self._common([e.value for e in els])
            return f"dict[{keys}, {vals}]"
        if isinstance(node, cst.ListComp):
            return self._container("list")
        if isinstance(node, cst.SetComp):
            return self._container("set")
        if isinstance(node, cst.DictComp):
            return self._container("dict")
        if isinstance(node, cst.Comparison):
            return "bool"
        if isinstance(node, cst.UnaryOperation):
            if isinstance(node.operator, cst.Not):
                return "bool"
            if isinstance(node.operator, (cst.Minus, cst.Plus)):
                t = self.infer(node.expression)
                return t if t in ("int", "float", "complex") else None
            return None
        if isinstance(node, cst.BinaryOperation):
            left, right = self.infer(node.left), self.infer(node.right)
            op = node.operator
            if isinstance(op, cst.Modulo) and left in ("str", "bytes"):
                return left
            if isinstance(op, cst.Multiply) and {left, right} == {"str", "int"}:
                return "str"
            if isinstance(op, _ARITH_OPS) and left is not None and left == right and left in _PLAIN:
                return left
            return None
        if isinstance(node, cst.IfExp):
            a, b = self.infer(node.body), self.infer(node.orelse)
            return a if a is not None and a == b else None
        if isinstance(node, cst.Call) and isinstance(node.func, cst.Name):
            name = node.func.value
            if name in _CALL_RESULTS:
                return _CALL_RESULTS[name]
            if name in _SCALAR_CTORS:
                return name
            if name in _CONTAINER_CTORS:
                return self._container(name)
            if name == "sorted":
                return self._container("list")
        return None


class _BodyScan(cst.CSTVisitor):
    def __init__(self) -> None:
        super().__init__()
        self.returns: list[Optional[cst.BaseExpression]] = []
        self.is_generator = False

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        return False

    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        return False

    def visit_Lambda(self, node: cst.Lambda) -> bool:
        return False

    def visit_Yield(self, node: cst.Yield) -> None:
        self.is_generator = True

    def visit_Return(self, node: cst.Return) -> None:
        self.returns.append(node.value)


def _exits(node: cst.CSTNode) -> bool:
    if isinstance(node, (cst.SimpleStatementLine, cst.SimpleStatementSuite)):
        return any(isinstance(s, (cst.Return, cst.Raise)) for s in node.body)
    if isinstance(node, cst.IndentedBlock):
        return any(_exits(s) for s in node.body)
    if isinstance(node, cst.If):
        if node.orelse is None:
            return False
        orelse = node.orelse.body if isinstance(node.orelse, cst.Else) else node.orelse
        return _exits(node.body) and _exits(orelse)
    if isinstance(node, cst.With):
        return _exits(node.body)
    if isinstance(node, cst.Try):
        if node.finalbody is not None and _exits(node.finalbody.body):
            return True
        body_ok = _exits(node.body) or (node.orelse is not None and _exits(node.orelse.body))
        return body_ok and all(_exits(h.body) for h in node.handlers)
    return False


def _is_stub_body(func: cst.FunctionDef) -> bool:
    stmts: list[cst.CSTNode] = []
    body = func.body
    if isinstance(body, cst.IndentedBlock):
        for s in body.body:
            if not isinstance(s, cst.SimpleStatementLine):
                return False
            stmts.extend(s.body)
    else:
        stmts.extend(body.body)
    stmts = [
        s
        for s in stmts
        if not (isinstance(s, cst.Expr) and isinstance(s.value, (cst.SimpleString, cst.ConcatenatedString)))
    ]
    return len(stmts) == 1 and isinstance(stmts[0], cst.Expr) and isinstance(stmts[0].value, cst.Ellipsis)


def _has_decorator(func: cst.FunctionDef, names: set[str]) -> bool:
    for d in func.decorators:
        e = d.decorator
        if isinstance(e, cst.Call):
            e = e.func
        if isinstance(e, cst.Name) and e.value in names:
            return True
        if isinstance(e, cst.Attribute) and e.attr.value in names:
            return True
    return False


def infer_return_type(func: cst.FunctionDef, inferer: Inferer) -> Optional[str]:
    if func.returns is not None:
        return None
    if _has_decorator(func, {"overload", "abstractmethod"}):
        return None
    scan = _BodyScan()
    func.body.visit(scan)
    if scan.is_generator:
        return None
    if func.name.value == "__init__" and all(v is None for v in scan.returns):
        return "None"
    if _is_stub_body(func):
        return None
    falls_off = not _exits(func.body)
    if not scan.returns and not falls_off:
        return None
    types: set[str] = set()
    for value in scan.returns:
        if value is None:
            types.add("None")
            continue
        t = inferer.infer(value)
        if t is None:
            return None
        types.add(t)
    if falls_off:
        types.add("None")
    non_none = types - {"None"}
    if not non_none:
        return "None"
    if len(non_none) != 1:
        return None
    (only,) = non_none
    return f"Optional[{only}]" if "None" in types else only


def _target_names(node: cst.CSTNode) -> list[str]:
    if isinstance(node, cst.Name):
        return [node.value]
    if isinstance(node, (cst.Tuple, cst.List)):
        out: list[str] = []
        for el in node.elements:
            out.extend(_target_names(el.value))
        return out
    if isinstance(node, cst.StarredElement):
        return _target_names(node.value)
    return []


class _BindingCounter(cst.CSTVisitor):
    def __init__(self) -> None:
        super().__init__()
        self.counts: dict[str, int] = {}

    def _add(self, name: str) -> None:
        self.counts[name] = self.counts.get(name, 0) + 1

    def _bind(self, target: cst.CSTNode) -> None:
        for n in _target_names(target):
            self._add(n)

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        self._add(node.name.value)
        return False

    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        self._add(node.name.value)
        return False

    def visit_Lambda(self, node: cst.Lambda) -> bool:
        return False

    def visit_AssignTarget(self, node: cst.AssignTarget) -> None:
        self._bind(node.target)

    def visit_AnnAssign(self, node: cst.AnnAssign) -> None:
        self._bind(node.target)

    def visit_AugAssign(self, node: cst.AugAssign) -> None:
        self._bind(node.target)

    def visit_For(self, node: cst.For) -> None:
        self._bind(node.target)

    def visit_CompFor(self, node: cst.CompFor) -> None:
        self._bind(node.target)

    def visit_NamedExpr(self, node: cst.NamedExpr) -> None:
        self._bind(node.target)

    def visit_AsName(self, node: cst.AsName) -> None:
        self._bind(node.name)

    def visit_ImportAlias(self, node: cst.ImportAlias) -> None:
        if node.asname is None:
            n: cst.CSTNode = node.name
            while isinstance(n, cst.Attribute):
                n = n.value
            if isinstance(n, cst.Name):
                self._add(n.value)


class _ScopeDecls(cst.CSTVisitor):
    def __init__(self) -> None:
        super().__init__()
        self.names: set[str] = set()

    def visit_Global(self, node: cst.Global) -> None:
        for item in node.names:
            self.names.add(item.name.value)

    def visit_Nonlocal(self, node: cst.Nonlocal) -> None:
        for item in node.names:
            self.names.add(item.name.value)


def _count_bindings(node: cst.CSTNode) -> dict[str, int]:
    counter = _BindingCounter()
    node.visit(counter)
    return counter.counts


def _declared_names(node: cst.CSTNode) -> set[str]:
    decls = _ScopeDecls()
    node.visit(decls)
    return decls.names


_TYPE_COMMENT_RE = re.compile(r"#\s*type\s*:")
_UNSAFE_BASES: set[str] = {
    "Enum",
    "IntEnum",
    "StrEnum",
    "Flag",
    "IntFlag",
    "NamedTuple",
    "TypedDict",
    "Protocol",
    "BaseModel",
    "Struct",
    "Model",
    "Schema",
}
_TRY_TYPES: tuple[type, ...] = tuple(t for t in (cst.Try, getattr(cst, "TryStar", None)) if t is not None)
_MATCH_TYPE = getattr(cst, "Match", None)


def _base_name(expr: cst.BaseExpression) -> str:
    if isinstance(expr, cst.Name):
        return expr.value
    if isinstance(expr, cst.Attribute):
        return expr.attr.value
    if isinstance(expr, cst.Subscript):
        return _base_name(expr.value)
    return ""


def _class_is_plain(node: cst.ClassDef) -> bool:
    if node.decorators or node.keywords:
        return False
    return all(_base_name(a.value) not in _UNSAFE_BASES for a in node.bases)


_EQ = cst.AssignEqual(whitespace_before=cst.SimpleWhitespace(" "), whitespace_after=cst.SimpleWhitespace(" "))


class Annotator(cst.CSTTransformer):
    def __init__(
        self,
        context: CodemodContext,
        *,
        add_returns: bool = True,
        variables: bool = True,
        class_vars: bool = False,
        local_vars: bool = False,
        generics: bool = True,
    ) -> None:
        super().__init__()
        self.context = context
        self.add_returns = add_returns
        self.variables = variables
        self.class_vars = class_vars
        self.local_vars = local_vars
        self.inferer = Inferer(generics)
        self.n_params = 0
        self.n_returns = 0
        self.n_vars = 0
        self._module_counts: dict[str, int] = {}

    def _need_imports(self, type_str: str) -> None:
        from libcst.codemod.visitors import AddImportsVisitor

        for name in ("Optional", "Any"):
            if re.search(rf"\b{name}\b", type_str):
                AddImportsVisitor.add_needed_import(self.context, "typing", name)

    def _annotate_params(self, params: Sequence[cst.Param]) -> list[cst.Param]:
        out: list[cst.Param] = []
        for p in params:
            if p.annotation is None and p.default is not None:
                t = self.inferer.infer(p.default)
                if t is not None and t != "None":
                    self._need_imports(t)
                    p = p.with_changes(annotation=cst.Annotation(annotation=cst.parse_expression(t)), equal=_EQ)
                    self.n_params += 1
            out.append(p)
        return out

    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.FunctionDef:
        p = updated_node.params
        updated_node = updated_node.with_changes(
            params=p.with_changes(
                posonly_params=self._annotate_params(p.posonly_params),
                params=self._annotate_params(p.params),
                kwonly_params=self._annotate_params(p.kwonly_params),
            )
        )
        if self.add_returns and updated_node.returns is None:
            ret = infer_return_type(updated_node, self.inferer)
            if ret is not None:
                self._need_imports(ret)
                updated_node = updated_node.with_changes(returns=cst.Annotation(annotation=cst.parse_expression(ret)))
                self.n_returns += 1
        if self.variables and self.local_vars:
            updated_node = self._annotate_locals(original_node, updated_node)
        return updated_node

    def _annotate_locals(self, original: cst.FunctionDef, updated: cst.FunctionDef) -> cst.FunctionDef:
        counts = _count_bindings(original.body)
        params = original.params
        all_params: list[cst.Param] = [*params.posonly_params, *params.params, *params.kwonly_params]
        if isinstance(params.star_arg, cst.Param):
            all_params.append(params.star_arg)
        if params.star_kwarg is not None:
            all_params.append(params.star_kwarg)
        for prm in all_params:
            counts[prm.name.value] = counts.get(prm.name.value, 0) + 1
        for name in _declared_names(original.body):
            counts[name] = counts.get(name, 0) + 2
        body = self._annotate_suite(updated.body, counts, recurse=True)
        return updated.with_changes(body=body)

    def _to_annassign(
        self, small: cst.BaseSmallStatement, counts: dict[str, int], skip_dunder: bool
    ) -> cst.BaseSmallStatement:
        if not isinstance(small, cst.Assign) or len(small.targets) != 1:
            return small
        target = small.targets[0]
        if not isinstance(target.target, cst.Name):
            return small
        name = target.target.value
        if counts.get(name) != 1:
            return small
        if skip_dunder and name.startswith("__") and name.endswith("__"):
            return small
        t = self.inferer.infer(small.value)
        if t is None or t == "None":
            return small
        self._need_imports(t)
        self.n_vars += 1
        return cst.AnnAssign(
            target=target.target,
            annotation=cst.Annotation(annotation=cst.parse_expression(t)),
            value=small.value,
            equal=cst.AssignEqual(
                whitespace_before=target.whitespace_before_equal, whitespace_after=target.whitespace_after_equal
            ),
            semicolon=small.semicolon,
        )

    def _annotate_suite(
        self, suite: cst.BaseSuite, counts: dict[str, int], recurse: bool, skip_dunder: bool = False
    ) -> cst.BaseSuite:
        if isinstance(suite, cst.IndentedBlock):
            return suite.with_changes(body=self._annotate_stmts(suite.body, counts, skip_dunder, recurse))
        return suite

    def _annotate_else(self, node: Optional[cst.CSTNode], counts: dict[str, int]) -> Optional[cst.CSTNode]:
        if node is None:
            return None
        if isinstance(node, cst.If):
            return self._recurse_stmt(node, counts)
        return node.with_changes(body=self._annotate_suite(node.body, counts, recurse=True))

    def _recurse_stmt(self, stmt: cst.BaseStatement, counts: dict[str, int]) -> cst.BaseStatement:
        suite = lambda s: self._annotate_suite(s, counts, recurse=True)
        if isinstance(stmt, cst.If):
            return stmt.with_changes(body=suite(stmt.body), orelse=self._annotate_else(stmt.orelse, counts))
        if isinstance(stmt, (cst.For, cst.While)):
            return stmt.with_changes(body=suite(stmt.body), orelse=self._annotate_else(stmt.orelse, counts))
        if isinstance(stmt, cst.With):
            return stmt.with_changes(body=suite(stmt.body))
        if isinstance(stmt, _TRY_TYPES):
            return stmt.with_changes(
                body=suite(stmt.body),
                handlers=[h.with_changes(body=suite(h.body)) for h in stmt.handlers],
                orelse=self._annotate_else(stmt.orelse, counts),
                finalbody=self._annotate_else(stmt.finalbody, counts),
            )
        if _MATCH_TYPE is not None and isinstance(stmt, _MATCH_TYPE):
            return stmt.with_changes(cases=[c.with_changes(body=suite(c.body)) for c in stmt.cases])
        return stmt

    def _annotate_stmts(
        self,
        stmts: Sequence[cst.BaseStatement],
        counts: dict[str, int],
        skip_dunder: bool = False,
        recurse: bool = False,
    ) -> list[cst.BaseStatement]:
        out: list[cst.BaseStatement] = []
        for stmt in stmts:
            if isinstance(stmt, cst.SimpleStatementLine):
                comment = stmt.trailing_whitespace.comment
                if not (comment is not None and _TYPE_COMMENT_RE.match(comment.value)):
                    stmt = stmt.with_changes(body=[self._to_annassign(s, counts, skip_dunder) for s in stmt.body])
            elif recurse:
                stmt = self._recurse_stmt(stmt, counts)
            out.append(stmt)
        return out

    def visit_Module(self, node: cst.Module) -> Optional[bool]:
        if self.variables:
            counts = _count_bindings(node)
            for name in _declared_names(node):
                counts[name] = counts.get(name, 0) + 2
            self._module_counts = counts
        return None

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        if not self.variables:
            return updated_node
        return updated_node.with_changes(body=self._annotate_stmts(updated_node.body, self._module_counts))

    def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef) -> cst.ClassDef:
        if (
            self.variables
            and self.class_vars
            and _class_is_plain(updated_node)
            and isinstance(updated_node.body, cst.IndentedBlock)
        ):
            counts = _count_bindings(original_node.body)
            block = updated_node.body
            updated_node = updated_node.with_changes(
                body=block.with_changes(body=self._annotate_stmts(block.body, counts, skip_dunder=True))
            )
        return updated_node


class _StripAnnotations(ast.NodeTransformer):
    def visit_arg(self, node: ast.arg) -> ast.AST:
        node.annotation = None
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        self.generic_visit(node)
        node.returns = None
        return node

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST:
        self.generic_visit(node)
        if node.value is None:
            return node
        new = ast.Assign(targets=[node.target], value=node.value, type_comment=None)
        return ast.copy_location(new, node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> Optional[ast.AST]:
        return None if node.module == "typing" else node


def _normalized_dump(tree: ast.AST) -> str:
    tree = _StripAnnotations().visit(tree)
    ast.fix_missing_locations(tree)
    return ast.dump(tree, include_attributes=False)


def validate(original: bytes, new: bytes, filename: str) -> None:
    try:
        new_tree = ast.parse(new, filename=filename)
    except SyntaxError as exc:
        msg = f"generated code does not parse: {exc}"
        raise ValueError(msg) from exc
    old_tree = ast.parse(original, filename=filename)
    if _normalized_dump(old_tree) != _normalized_dump(new_tree):
        msg = "generated code differs from the original beyond annotations"
        raise ValueError(msg)


@dataclass(frozen=True)
class Options:
    apply: bool = True
    backup: bool = False
    diff: bool = False
    add_returns: bool = True
    variables: bool = True
    class_vars: bool = False
    local_vars: bool = False
    generics: bool = True


@dataclass
class Result:
    path: Path
    status: str
    params: int = 0
    returns: int = 0
    variables: int = 0
    diff: str = ""
    error: str = ""


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    import tempfile

    target = path.resolve()
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        shutil.copymode(target, tmp)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def process_file(path: Path, opts: Options) -> Result:
    from libcst.codemod.visitors import AddImportsVisitor

    try:
        raw = path.read_bytes()
    except OSError as exc:
        return Result(path, "error", error=f"read failed: {exc}")
    try:
        module = cst.parse_module(raw)
    except Exception as exc:
        return Result(path, "error", error=f"cannot parse with libcst: {exc}")
    try:
        context = CodemodContext(filename=str(path))
        transformer = Annotator(
            context,
            add_returns=opts.add_returns,
            variables=opts.variables,
            class_vars=opts.class_vars,
            local_vars=opts.local_vars,
            generics=opts.generics,
        )
        new_module = module.visit(transformer)
        new_module = AddImportsVisitor(context).transform_module(new_module)
        new_raw = new_module.bytes
    except Exception as exc:
        return Result(path, "error", error=f"transform failed: {exc!r}")
    if new_raw == raw:
        return Result(path, "unchanged")
    try:
        validate(raw, new_raw, str(path))
    except (ValueError, SyntaxError) as exc:
        return Result(path, "error", error=f"{exc} - file NOT modified")
    diff = ""
    if opts.diff:
        diff = "".join(
            difflib.unified_diff(
                module.code.splitlines(keepends=True),
                new_module.code.splitlines(keepends=True),
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
            )
        )
    if opts.apply:
        try:
            if opts.backup:
                shutil.copy2(path, path.with_name(path.name + ".bak"))
            _atomic_write_bytes(path, new_raw)
        except OSError as exc:
            return Result(path, "error", error=f"write failed: {exc}")
    return Result(path, "changed", transformer.n_params, transformer.n_returns, transformer.n_vars, diff)


def _walk(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.endswith(".egg-info"))
        for name in sorted(filenames):
            if name.endswith(".py"):
                yield Path(dirpath) / name


def collect_files(inputs: Sequence[Path]) -> list[Path]:
    roots = list(inputs) or [Path()]
    seen: set[Path] = set()
    files: list[Path] = []
    for root in roots:
        candidates: Iterable[Path]
        if root.is_file():
            if root.suffix != ".py":
                print(f"[skip] {root}: not a .py file", file=sys.stderr)
                continue
            candidates = [root]
        elif root.is_dir():
            candidates = _walk(root)
        else:
            print(f"[skip] {root}: not found", file=sys.stderr)
            continue
        for p in candidates:
            key = p.resolve()
            if key not in seen:
                seen.add(key)
                files.append(p)
    return files


BOLD, RED, GREEN, CYAN, RESET = "\033[1m", "\033[31m", "\033[32m", "\033[36m", "\033[0m"


def print_diff(diff: str, color: bool) -> None:
    for raw in diff.splitlines():
        if not color:
            print(raw)
        elif raw.startswith(("---", "+++")):
            print(f"{BOLD}{raw}{RESET}")
        elif raw.startswith("@@"):
            print(f"{CYAN}{raw}{RESET}")
        elif raw.startswith("+"):
            print(f"{GREEN}{raw}{RESET}")
        elif raw.startswith("-"):
            print(f"{RED}{raw}{RESET}")
        else:
            print(raw)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Add simple type hints to Python files in place (LibCST).")
    ap.add_argument("paths", nargs="*", type=Path, help="files and/or directories (default: recurse '.')")
    ap.add_argument(
        "-j",
        "--workers",
        "--worker",
        dest="workers",
        type=int,
        default=None,
        metavar="N",
        help="parallel worker processes (default: min(CPUs, 8))",
    )
    ap.add_argument("-b", "--backup", action="store_true", help="write FILE.py.bak before modifying a file")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("-n", "--dry-run", action="store_true", help="report what would change, write nothing")
    mode.add_argument("-w", "--write", action="store_true", help="modify files in place (default)")
    ap.add_argument("-d", "--diff", action="store_true", help="show a (colored) unified diff")
    ap.add_argument(
        "-c",
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="colorize diff output (default: auto)",
    )
    ap.add_argument("-N", "--no-returns", action="store_true", help="skip return-type annotations")
    ap.add_argument(
        "-o", "--no-vars", action="store_true", help="skip annotating variables entirely (module, class and local)"
    )
    ap.add_argument(
        "-C",
        "--class-vars",
        action="store_true",
        help="also annotate class-body variables (skips decorated classes, "
        "Enum/NamedTuple/TypedDict/Protocol/pydantic-like classes)",
    )
    ap.add_argument(
        "-l",
        "--local-vars",
        action="store_true",
        help="also annotate local variables inside functions (only names bound "
        "exactly once in the function and never global/nonlocal)",
    )
    ap.add_argument(
        "-B",
        "--bare-containers",
        action="store_true",
        help="emit bare 'list'/'dict'/... instead of 'list[str]'/'dict[Any, Any]'... "
        "(use for Python < 3.9 without `from __future__ import annotations`)",
    )
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    import multiprocessing as mp

    args = build_parser().parse_args(argv)
    files = collect_files(args.paths)
    if not files:
        print("No .py files found.", file=sys.stderr)
        return 1
    opts = Options(
        apply=not args.dry_run,
        backup=args.backup,
        diff=args.diff,
        add_returns=not args.no_returns,
        variables=not args.no_vars,
        class_vars=args.class_vars,
        local_vars=args.local_vars,
        generics=not args.bare_containers,
    )
    color = args.color == "always" or (args.color == "auto" and sys.stdout.isatty() and "NO_COLOR" not in os.environ)
    workers = args.workers if args.workers is not None else min(os.cpu_count() or 1, 8)
    workers = max(1, min(workers, len(files)))
    work = functools.partial(process_file, opts=opts)
    if workers > 1:
        pool = mp.Pool(processes=workers)
        results: Iterable[Result] = pool.imap(work, files, chunksize=max(1, len(files) // (workers * 4)))
    else:
        pool = None
        results = map(work, files)
    n_changed = n_unchanged = n_errors = 0
    tot_params = tot_returns = tot_vars = 0
    tag = "[done]" if opts.apply else "[dry] "
    verb = "added" if opts.apply else "would add"
    try:
        for r in results:
            if r.status == "error":
                n_errors += 1
                print(f"[FAIL] {r.path}: {r.error}", file=sys.stderr)
            elif r.status == "unchanged":
                n_unchanged += 1
            else:
                n_changed += 1
                tot_params += r.params
                tot_returns += r.returns
                tot_vars += r.variables
                print(f"{tag} {r.path}: {verb} {r.params} param + {r.returns} return + {r.variables} variable hints")
                if r.diff:
                    print_diff(r.diff, color)
                    print()
    finally:
        if pool is not None:
            pool.close()
            pool.join()
    print(
        f"\nSummary: files={len(files)} changed={n_changed} unchanged={n_unchanged} "
        f"errors={n_errors} | {verb} {tot_params} param + {tot_returns} return "
        f"+ {tot_vars} variable hints"
        f"{' (dry run, nothing written)' if not opts.apply else ''}"
    )
    return 1 if n_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
