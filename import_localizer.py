#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: import_localizer.py, a conservative LibCST-based CLI that
moves module-level imports into the functions and classes that use them, with atomic safety
checks, parallel processing, diff/check/dry-run modes, and Termux-aware worker limits.

PURPOSE & SCOPE
- Implement "import-localizer": for each Python file, determine which top-level import
  bindings are used ONLY inside specific function/class scopes and are safe to localize, then
  rewrite the file so those imports are removed from module level and inserted at the top of
  each owning scope (after its docstring). The tool is deliberately conservative: imports used
  by module-level code, annotations (including string annotations), __all__ exports,
  conditional/duplicate/star imports, global-declared names, shadowed scopes, or statements
  carrying comments are left untouched.
- Dependencies: libcst (cst, MetadataWrapper, ScopeProvider, and the internal
  libcst.metadata.scope_provider classes GlobalScope, FunctionScope, ClassScope,
  AnnotationScope, BuiltinAssignment, ImportAssignment imported lazily inside the helpers
  that need them); the sibling utility module "dh" providing MAX_WORKERS (the default --jobs
  value string) and SKIP_DIRS (baseline directory names excluded from discovery). Stdlib:
  argparse, ast, collections.defaultdict, dataclasses, difflib, hashlib, io, logging, os,
  pathlib, re, stat, sys, tokenize, typing, concurrent.futures (lazy), tempfile (lazy).
- Constants: LOG = logging.getLogger("import-localizer"); EXIT_OK = 0; EXIT_CHANGES = 1;
  EXIT_ERROR = 2; PY_EXTENSIONS = frozenset({".py", ".pyw"}).

PUBLIC INTERFACE (exact signatures)
- @dataclass(frozen=True, slots=True) Binding: name: str; statement:
  cst.BaseSmallStatement; alias: cst.ImportAlias; is_from: bool; module:
  cst.BaseExpression | None; relative: tuple[cst.Dot, ...]; imported_name: cst.BaseExpression;
  asname: cst.AsName | None.
- @dataclass(slots=True) FileResult: path: Path; changed: bool = False; diff: str = "";
  moved: int = 0; error: str | None = None.
- class GlobalDeclarations(cst.CSTVisitor): __init__(self, scopes: dict[Any, Any]);
  visit_Global(self, node: cst.Global) -> None - records names declared global per scope.
- class ImportTransformer(cst.CSTTransformer): __init__(self, removals:
  dict[cst.BaseSmallStatement, set[str]], insertions: dict[cst.CSTNode, list[Binding]]);
  _insert(self, suite: cst.BaseSuite, bindings: list[Binding]) -> cst.BaseSuite;
  leave_FunctionDef / leave_ClassDef / leave_SimpleStatementLine.
- _root_name(node: cst.CSTNode) -> str | None; _binding_name(alias: cst.ImportAlias)
  -> str | None; _is_future(stmt: cst.BaseSmallStatement) -> bool;
  _has_future_annotations(module: cst.Module) -> bool; _static_all(module: cst.Module)
  -> set[str] | None; _owner_for_access(scope: Any) -> cst.FunctionDef | cst.ClassDef | None;
  _is_shadowed(name: str, scope: Any) -> bool; _has_global(module: cst.Module, scopes:
  dict[Any, Any], name: str) -> bool; _inside_annotation(node: cst.CSTNode, parents:
  dict[Any, Any]) -> bool; _has_string_annotation_reference(module: cst.Module, name: str)
  -> bool; _has_comment(node: cst.CSTNode) -> bool; _import_bindings(module: cst.Module)
  -> list[Binding]; _analyze(module: cst.Module, wrapper: MetadataWrapper, third_party_only:
  bool) -> tuple[dict[cst.BaseSmallStatement, set[str]], dict[cst.CSTNode, list[Binding]]];
  _docstring_line(line: cst.BaseStatement) -> bool; _make_import_line(bindings: list[Binding])
  -> list[cst.SimpleStatementLine]; _read_source(path: Path) -> tuple[str, str, bool,
  os.stat_result, str]; _encode_source(source: str, encoding: str, had_bom: bool) -> bytes;
  _atomic_write(path: Path, payload: bytes, original_stat: os.stat_result, original_hash:
  str) -> None; _make_diff(path: Path, before: str, after: str) -> str; process_file(path:
  Path, *, dry_run: bool, want_diff: bool, third_party_only: bool) -> FileResult;
  discover_files(targets: list[Path], excluded: set[str]) -> tuple[list[Path], list[str]];
  _is_termux() -> bool; _worker_count(value: str) -> int; _color_enabled(mode: str) -> bool;
  _color_diff(diff: str, enabled: bool) -> str; build_parser() -> argparse.ArgumentParser;
  main(argv: list[str] | None = None) -> int.

ANALYSIS RULES (_analyze)
- Only top-level SimpleStatementLine import statements are candidates; star imports and
  __future__ imports are never bindings. A binding name is the asname if present, else the
  imported Name, else the root Name of a dotted name.
- Skip a binding when: its name is bound more than once at module level; __all__ is dynamic
  (None); the name appears in the static __all__ (a literal-only list/tuple/set of strings;
  any non-literal element or augmented assignment makes it dynamic); any global statement
  declares the name; the name appears inside any string within an Annotation node (regex
  \bname\b over SimpleString values); or, with --third-party-only, the import is relative or
  its root module is in sys.stdlib_module_names (root = module of a from-import, else root of
  the imported dotted name).
- The name must have exactly one non-builtin assignment in the global scope, that assignment
  must be an ImportAssignment whose node is the binding's alias or statement, and it must have
  at least one reference.
- Every reference must be safe: not in the global scope, not an annotation reference, not
  inside an Annotation node when "from __future__ import annotations" is active, owned by a
  FunctionDef or ClassDef scope (class scopes only count for direct or annotation-scope
  access), the owner's scope must not declare the name global, and the name must not be
  shadowed by any assignment in the reference's scope chain up to (excluding) the global
  scope. Any unsafe reference (or none at all) leaves the import alone.
- Statements carrying comments are never split. Safe bindings are recorded as removals
  (statement -> set of names) and insertions (owner node -> list of bindings), one entry per
  distinct owner.

TRANSFORM (ImportTransformer + _make_import_line)
- Removed aliases are stripped from their import statement (star imports untouched); a
  statement left with no aliases is removed entirely; trailing commas/semicolons are fixed.
- Inserted imports are built by grouping from-imports sharing the same (dot-count, module)
  key into one statement with ", "-joined aliases; plain imports get one statement each;
  original relative dots, imported names, and asnames are preserved; insertion order follows
  first appearance.
- Insertion point: for an IndentedBlock suite, after the docstring line when the first body
  statement is a single string expression, else at the top; leading comments attached to the
  original first statement move onto the first inserted import. A SimpleStatementSuite
  (single-line body) becomes an IndentedBlock with the imports followed by the original
  statements.

FILE PROCESSING (process_file)
- Read with stat(follow_symlinks=False) (non-regular -> error), hash the raw bytes with
  sha256, detect the encoding via tokenize, remember a UTF-8 BOM. Files whose text is blank or
  lacks the substring "import" short-circuit unchanged.
- The original source must ast.parse; build cst module + MetadataWrapper; run _analyze; no
  removals -> unchanged; apply ImportTransformer; identical output -> unchanged; the result
  must ast.parse and compile(updated, str(path), "exec", dont_inherit=True) or the file is
  reported as an error and left untouched.
- With want_diff, produce a unified diff (fromfile f"a/{path}", tofile f"b/{path}"). Unless
  dry_run, write via _atomic_write. moved = total removed names. Any exception becomes
  FileResult(path, error=f"{type(exc).__name__}: {exc}").
- _atomic_write: refuse when st_nlink > 1 (hard-linked file) or when dev/ino/size/mtime_ns
  or the sha256 of the current bytes differ from the originals ("file changed while
  processing; refusing to overwrite"); otherwise write a mkstemp temp file in the same
  directory, flush + fsync, chmod to the original mode, os.replace over the target, best-effort
  fsync of the parent directory, and unlink the temp in a finally. _encode_source re-adds the
  BOM via utf-8-sig when the original had one and the encoding was utf-8/utf-8-sig.

DISCOVERY AND CLI
- discover_files(targets, excluded): only non-symlinked regular files with suffix .py/.pyw,
  deduplicated by (st_dev, st_ino); directories are walked with os.walk(followlinks=False)
  pruning excluded basenames, dot-directories, and symlinked directories, visiting names
  sorted; non-dot files not in the exclusion set are added; errors are collected as
  "{path}: {exc}" (and "{target}: not a file or directory"); returns (sorted paths, errors).
- _is_termux: TERMUX_VERSION set, or "com.termux" in PREFIX, or /data/data/com.termux
  exists. _worker_count: "auto" -> max(1, min(cpus, 2 on Termux else 4)) using
  os.sched_getaffinity with cpu_count fallback; a positive integer (capped at 4 on Termux);
  anything else raises argparse.ArgumentTypeError "--jobs must be 'auto' or a positive
  integer".
- build_parser (prog "import-localizer", description "Safely move module-level imports into
  the scopes that use them."): paths (nargs="*", type=Path, default [Path()], "Python
  files/directories (default: current directory)"); -n/--dry-run; -c/--check ("exit 1 if
  changes would be made; never write"); -d/--diff ("print unified diff; never write");
  -t/--third-party-only; -j/--jobs (default MAX_WORKERS, "worker processes: auto or positive
  integer"); -e/--exclude (append, metavar "NAME", "extra directory/file basename to
  exclude"); --color (choices auto|always|never, default "auto", "diff color mode");
  -v/--verbose; -q/--quiet.
- main: resolve workers (bad value -> log error, EXIT_ERROR); dry_run is any of dry-run /
  check / diff; discovery over args.paths or [Path()] with excluded = set(SKIP_DIRS) |
  set(args.exclude); discovery errors are logged; with no files print "No Python files
  found." (unless errors or quiet) and return EXIT_ERROR on discovery errors else EXIT_OK.
- Execution: sequential when workers == 1 or a single file, else
  ProcessPoolExecutor(max_workers=min(workers, len(files))) with as_completed; worker
  exceptions become FileResult(path, error="worker failure: {exc}"). Results sorted by path.
- Output: per-file errors logged ("{path}: {error}"); unchanged files print
  "unchanged: {path}" only with --verbose and not --quiet; changed files print their colored
  diff under --diff (---/+++ bold, @@ cyan, + green, - red via \033[...m when color is
  enabled; NO_COLOR or non-tty disables it) or "{would update|updated}: {path} ({n} import
  binding(s))" otherwise. Summary line (unless quiet, or when errors exist):
  "{changed} file(s) {would change|changed}, {moved} import binding(s) localized, {errors}
  error(s)".
- Exit codes: EXIT_ERROR (2) when any errors; EXIT_CHANGES (1) when --check and files would
  change; EXIT_OK (0) otherwise.
- __main__ guard: logging.basicConfig(level=DEBUG when "-v" or "--verbose" appears in
  sys.argv else WARNING, format="%(levelname)s: %(message)s") then SystemExit(main()).

EDGE CASES & ERROR HANDLING
- All per-file failures are captured as FileResult errors; a run never aborts on one bad
  file. Worker crashes are attributed to their file.
- Encoding and BOM preserved; permissions preserved; hard links and concurrent modifications
  detected and refused.
- Files whose new text would not compile are never written.
- Hidden files/directories and symlinks are skipped during discovery.

NON-FUNCTIONAL
- Deterministic output (results sorted by path; sorted directory iteration).
- Parallelism capped for Termux/Android (2 workers auto, 4 max explicit); process pool only
  when more than one file and workers > 1.
- Atomic, fsync'd, permission-preserving writes with same-directory temp files."""

from __future__ import annotations
import argparse
import ast
from collections import defaultdict
from dataclasses import dataclass
import difflib
import hashlib
import io
import logging
import os
from pathlib import Path
import re
import stat
import sys
import tokenize
from typing import Any

from dh import MAX_WORKERS, SKIP_DIRS
import libcst as cst
from libcst.metadata import MetadataWrapper, ScopeProvider


LOG = logging.getLogger("import-localizer")
EXIT_OK = 0
EXIT_CHANGES = 1
EXIT_ERROR = 2

PY_EXTENSIONS = frozenset({".py", ".pyw"})


@dataclass(frozen=True, slots=True)
class Binding:
    name: str
    statement: cst.BaseSmallStatement
    alias: cst.ImportAlias
    is_from: bool
    module: cst.BaseExpression | None
    relative: tuple[cst.Dot, ...]
    imported_name: cst.BaseExpression
    asname: cst.AsName | None


@dataclass(slots=True)
class FileResult:
    path: Path
    changed: bool = False
    diff: str = ""
    moved: int = 0
    error: str | None = None


def _root_name(node: cst.CSTNode) -> str | None:
    while isinstance(node, cst.Attribute):
        node = node.value
    return node.value if isinstance(node, cst.Name) else None


def _binding_name(alias: cst.ImportAlias) -> str | None:
    if alias.asname is not None:
        return alias.asname.name.value
    if isinstance(alias.name, cst.Name):
        return alias.name.value
    return _root_name(alias.name)


def _is_future(stmt: cst.BaseSmallStatement) -> bool:
    return (
        isinstance(stmt, cst.ImportFrom)
        and isinstance(stmt.module, cst.Name)
        and stmt.module.value == "__future__"
        and not stmt.relative
    )


def _has_future_annotations(module: cst.Module) -> bool:
    for line in module.body:
        if not isinstance(line, cst.SimpleStatementLine):
            continue
        for small in line.body:
            if (
                _is_future(small)
                and isinstance(small, cst.ImportFrom)
                and not isinstance(small.names, cst.ImportStar)
                and any(isinstance(a.name, cst.Name) and a.name.value == "annotations" for a in small.names)
            ):
                return True
    return False


def _static_all(module: cst.Module) -> set[str] | None:
    """Return statically known __all__; None means dynamic/ambiguous."""
    result: set[str] = set()
    found = False
    for line in module.body:
        if not isinstance(line, cst.SimpleStatementLine):
            continue
        for small in line.body:
            if isinstance(small, cst.Assign):
                targets = [t.target for t in small.targets]
                value = small.value
            elif isinstance(small, cst.AnnAssign):
                targets = [small.target]
                value = small.value
            elif isinstance(small, cst.AugAssign):
                if isinstance(small.target, cst.Name) and small.target.value == "__all__":
                    return None
                continue
            else:
                continue
            if not any(isinstance(t, cst.Name) and t.value == "__all__" for t in targets):
                continue
            found = True
            if not isinstance(value, (cst.List, cst.Tuple, cst.Set)):
                return None
            for element in value.elements:
                if not isinstance(element, cst.Element):
                    return None
                try:
                    value = (
                        ast.literal_eval(element.value.value) if isinstance(element.value, cst.SimpleString) else None
                    )
                except (SyntaxError, ValueError):
                    return None
                if not isinstance(value, str):
                    return None
                result.add(value)
    return result if found else set()


class GlobalDeclarations(cst.CSTVisitor):
    def __init__(self, scopes: dict[Any, Any]):
        self.scopes = scopes
        self.names: dict[Any, set[str]] = defaultdict(set)

    def visit_Global(self, node: cst.Global) -> None:
        scope = self.scopes.get(node)
        if scope is not None:
            self.names[scope].update(item.name.value for item in node.names)


def _owner_for_access(scope: Any) -> cst.FunctionDef | cst.ClassDef | None:
    """Find the nearest function/class owning a reference."""
    from libcst.metadata.scope_provider import (
        AnnotationScope,
        BuiltinAssignment,
        ClassScope,
        FunctionScope,
        GlobalScope,
        ImportAssignment,
    )

    original = scope
    while scope is not None and not isinstance(scope, GlobalScope):
        node = getattr(scope, "node", None)
        if isinstance(scope, FunctionScope) and isinstance(node, cst.FunctionDef):
            return node
        if isinstance(scope, ClassScope) and isinstance(node, cst.ClassDef):
            if scope is original or (isinstance(original, AnnotationScope) and original.parent is scope):
                return node
        scope = scope.parent
    return None


def _is_shadowed(name: str, scope: Any) -> bool:
    from libcst.metadata.scope_provider import (
        AnnotationScope,
        BuiltinAssignment,
        ClassScope,
        FunctionScope,
        GlobalScope,
        ImportAssignment,
    )

    while scope is not None and not isinstance(scope, GlobalScope):
        assignments = getattr(scope, "assignments", {})
        if assignments.get(name):
            return True
        scope = scope.parent
    return False


def _has_global(module: cst.Module, scopes: dict[Any, Any], name: str) -> bool:
    visitor = GlobalDeclarations(scopes)
    module.visit(visitor)
    return any(name in names for names in visitor.names.values())


def _inside_annotation(node: cst.CSTNode, parents: dict[Any, Any]) -> bool:
    current: cst.CSTNode | None = node
    while current is not None:
        if isinstance(current, cst.Annotation):
            return True
        current = parents.get(current)
    return False


def _has_string_annotation_reference(module: cst.Module, name: str) -> bool:
    """Conservatively preserve imports referenced inside string annotations."""

    pattern = re.compile(rf"\b{re.escape(name)}\b")
    for node in module.deep_children:
        if isinstance(node, cst.Annotation):
            stack = [node.annotation]
            while stack:
                item = stack.pop()
                if isinstance(item, cst.SimpleString) and pattern.search(item.value):
                    return True
                stack.extend(item.children)
    return False


def _has_comment(node: cst.CSTNode) -> bool:
    class Finder(cst.CSTVisitor):
        found = False

        def visit_Comment(self, _node: cst.Comment) -> None:
            self.found = True

    finder = Finder()
    node.visit(finder)
    return finder.found


def _import_bindings(module: cst.Module) -> list[Binding]:
    result: list[Binding] = []
    for line in module.body:
        if not isinstance(line, cst.SimpleStatementLine):
            continue
        for small in line.body:
            if isinstance(small, cst.Import):
                for alias in small.names:
                    name = _binding_name(alias)
                    if name:
                        result.append(Binding(name, small, alias, False, None, (), alias.name, alias.asname))
            elif isinstance(small, cst.ImportFrom):
                if isinstance(small.names, cst.ImportStar) or _is_future(small):
                    continue
                for alias in small.names:
                    name = _binding_name(alias)
                    if name:
                        result.append(
                            Binding(
                                name, small, alias, True, small.module, tuple(small.relative), alias.name, alias.asname
                            )
                        )
    return result


def _analyze(
    module: cst.Module, wrapper: MetadataWrapper, third_party_only: bool
) -> tuple[dict[cst.BaseSmallStatement, set[str]], dict[cst.CSTNode, list[Binding]]]:
    from libcst.metadata.scope_provider import (
        AnnotationScope,
        BuiltinAssignment,
        ClassScope,
        FunctionScope,
        GlobalScope,
        ImportAssignment,
    )

    scopes = wrapper.resolve(ScopeProvider)
    global_scope = scopes.get(module)
    if not isinstance(global_scope, GlobalScope):
        return {}, {}

    parents: dict[Any, Any] = {}
    for parent in module.deep_children:
        for child in parent.children:
            parents[child] = parent

    declarations = GlobalDeclarations(scopes)
    module.visit(declarations)
    exported = _static_all(module)
    future_annotations = _has_future_annotations(module)

    # Count duplicate top-level bindings. Ambiguous names are never moved.
    bindings = _import_bindings(module)
    counts: dict[str, int] = defaultdict(int)
    for binding in bindings:
        counts[binding.name] += 1

    removals: dict[cst.BaseSmallStatement, set[str]] = defaultdict(set)
    insertions: dict[cst.CSTNode, list[Binding]] = defaultdict(list)

    for binding in bindings:
        name = binding.name
        if counts[name] != 1 or exported is None or name in exported:
            continue
        if _has_global(module, scopes, name) or _has_string_annotation_reference(module, name):
            continue
        if third_party_only:
            root = (
                _root_name(binding.module)
                if binding.is_from and binding.module
                else (_root_name(binding.imported_name))
            )
            if binding.relative or root is None:
                continue
            stdlib = getattr(sys, "stdlib_module_names", frozenset())
            if root in stdlib:
                continue

        assignments = [item for item in global_scope.assignments[name] if not isinstance(item, BuiltinAssignment)]
        if len(assignments) != 1 or not isinstance(assignments[0], ImportAssignment):
            continue
        assignment = assignments[0]
        if assignment.node is not binding.alias and assignment.node is not binding.statement:
            continue

        references = list(assignment.references)
        if not references:
            continue

        owners: dict[int, cst.CSTNode] = {}
        unsafe = False
        for reference in references:
            scope = reference.scope
            if isinstance(scope, GlobalScope):
                unsafe = True
                break
            if getattr(reference, "is_annotation", False):
                unsafe = True
                break
            if future_annotations and _inside_annotation(reference.node, parents):
                unsafe = True
                break
            owner = _owner_for_access(scope)
            if owner is None:
                unsafe = True
                break

            owner_scope = scopes.get(owner)
            if owner_scope is None:
                unsafe = True
                break
            if name in declarations.names.get(owner_scope, set()):
                unsafe = True
                break
            if _is_shadowed(name, scope):
                # Ignore the module import assignment if the provider exposes it
                # in the nested scope; any actual local binding is ambiguous.
                unsafe = True
                break
            owners[id(owner)] = owner

        if unsafe or not owners:
            continue

        # Do not split statements carrying comments: their attachment is
        # ambiguous after splitting aliases across multiple destinations.
        if _has_comment(binding.statement):
            continue

        removals[binding.statement].add(name)
        for owner in owners.values():
            insertions[owner].append(binding)

    return dict(removals), dict(insertions)


def _docstring_line(line: cst.BaseStatement) -> bool:
    return (
        isinstance(line, cst.SimpleStatementLine)
        and len(line.body) == 1
        and isinstance(line.body[0], cst.Expr)
        and isinstance(line.body[0].value, (cst.SimpleString, cst.ConcatenatedString))
    )


def _make_import_line(bindings: list[Binding]) -> list[cst.SimpleStatementLine]:
    """Build import statements, grouping compatible from-import aliases."""
    output: list[cst.SimpleStatementLine] = []
    groups: dict[tuple[str, str], list[Binding]] = {}
    order: list[tuple[str, str] | Binding] = []

    for binding in bindings:
        if not binding.is_from:
            order.append(binding)
            continue
        module_code = cst.Module([]).code_for_node(binding.module) if binding.module else ""
        key = ("." * len(binding.relative), module_code)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(binding)

    for item in order:
        if isinstance(item, Binding):
            alias = cst.ImportAlias(name=item.imported_name, asname=item.asname)
            output.append(cst.SimpleStatementLine(body=[cst.Import(names=[alias])]))
        else:
            group = groups[item]
            aliases = [
                cst.ImportAlias(
                    name=b.imported_name,
                    asname=b.asname,
                    comma=(
                        cst.Comma(whitespace_after=cst.SimpleWhitespace(" "))
                        if i < len(group) - 1
                        else cst.MaybeSentinel.DEFAULT
                    ),
                )
                for i, b in enumerate(group)
            ]
            first = group[0]
            statement = cst.ImportFrom(module=first.module, relative=list(first.relative), names=aliases)
            output.append(cst.SimpleStatementLine(body=[statement]))
    return output


class ImportTransformer(cst.CSTTransformer):
    def __init__(self, removals: dict[cst.BaseSmallStatement, set[str]], insertions: dict[cst.CSTNode, list[Binding]]):
        self.removals = removals
        self.insertions = insertions
        self.moved_count = sum(len(names) for names in removals.values())

    def _insert(self, suite: cst.BaseSuite, bindings: list[Binding]) -> cst.BaseSuite:
        lines = _make_import_line(bindings)
        if isinstance(suite, cst.SimpleStatementSuite):
            existing = cst.SimpleStatementLine(body=list(suite.body), trailing_whitespace=suite.trailing_whitespace)
            return cst.IndentedBlock(body=[*lines, existing])
        if not isinstance(suite, cst.IndentedBlock):
            return suite
        body = list(suite.body)
        index = 1 if body and _docstring_line(body[0]) else 0
        # Move comments attached to the original first statement with the
        # first inserted import, rather than detaching them.
        if index < len(body) and body[index].leading_lines:
            lines[0] = lines[0].with_changes(leading_lines=body[index].leading_lines)
            body[index] = body[index].with_changes(leading_lines=())
        body[index:index] = lines
        return suite.with_changes(body=body)

    def leave_FunctionDef(self, original_node, updated_node):
        bindings = self.insertions.get(original_node)
        if not bindings:
            return updated_node
        return updated_node.with_changes(body=self._insert(updated_node.body, bindings))

    def leave_ClassDef(self, original_node, updated_node):
        bindings = self.insertions.get(original_node)
        if not bindings:
            return updated_node
        return updated_node.with_changes(body=self._insert(updated_node.body, bindings))

    def leave_SimpleStatementLine(self, original_node, updated_node):
        new_body = []
        changed = False
        for old, new in zip(original_node.body, updated_node.body):
            names = self.removals.get(old)
            if not names or not isinstance(new, (cst.Import, cst.ImportFrom)):
                new_body.append(new)
                continue
            changed = True
            if isinstance(new.names, cst.ImportStar):
                new_body.append(new)
                continue
            remaining = [alias for alias in new.names if _binding_name(alias) not in names]
            if remaining:
                remaining[-1] = remaining[-1].with_changes(comma=cst.MaybeSentinel.DEFAULT)
                new_body.append(new.with_changes(names=remaining))
        if not changed:
            return updated_node
        if not new_body:
            return cst.RemoveFromParent()
        new_body[-1] = new_body[-1].with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
        return updated_node.with_changes(body=new_body)


def _read_source(path: Path) -> tuple[str, str, bool, os.stat_result, str]:
    before = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode):
        msg = "not a regular file"
        raise OSError(msg)
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    encoding = tokenize.detect_encoding(io.BytesIO(raw).readline)[0]
    return raw.decode(encoding), encoding, raw.startswith(b"\xef\xbb\xbf"), before, digest


def _encode_source(source: str, encoding: str, had_bom: bool) -> bytes:
    if had_bom and encoding.lower().replace("_", "-") in {"utf-8", "utf-8-sig"}:
        return source.encode("utf-8-sig")
    return source.encode(encoding)


def _atomic_write(path: Path, payload: bytes, original_stat: os.stat_result, original_hash: str) -> None:
    import tempfile

    current = path.stat(follow_symlinks=False)
    if current.st_nlink > 1:
        msg = f"refusing to replace hard-linked file ({current.st_nlink} links)"
        raise OSError(msg)
    if (
        current.st_dev != original_stat.st_dev
        or current.st_ino != original_stat.st_ino
        or current.st_size != original_stat.st_size
        or current.st_mtime_ns != original_stat.st_mtime_ns
        or hashlib.sha256(path.read_bytes()).hexdigest() != original_hash
    ):
        msg = "file changed while processing; refusing to overwrite"
        raise OSError(msg)

    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, stat.S_IMODE(original_stat.st_mode))
        os.replace(temp, path)
        try:
            dir_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        temp.unlink(missing_ok=True)


def _make_diff(path: Path, before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True), after.splitlines(keepends=True), fromfile=f"a/{path}", tofile=f"b/{path}"
        )
    )


def process_file(path: Path, *, dry_run: bool, want_diff: bool, third_party_only: bool) -> FileResult:
    try:
        source, encoding, had_bom, original_stat, original_hash = _read_source(path)
        if not source.strip() or "import" not in source:
            return FileResult(path)
        # Parse and validate the original source before doing any analysis.
        ast.parse(source, filename=str(path))
        module = cst.parse_module(source)
        wrapper = MetadataWrapper(module)
        removals, insertions = _analyze(wrapper.module, wrapper, third_party_only)
        if not removals:
            return FileResult(path)
        transformed = wrapper.module.visit(ImportTransformer(removals, insertions))
        updated = transformed.code
        if updated == source:
            return FileResult(path)
        ast.parse(updated, filename=str(path))
        compile(updated, str(path), "exec", dont_inherit=True)
        diff = _make_diff(path, source, updated) if want_diff else ""
        if not dry_run:
            _atomic_write(path, _encode_source(updated, encoding, had_bom), original_stat, original_hash)
        return FileResult(path, True, diff, sum(len(v) for v in removals.values()))
    except Exception as exc:
        return FileResult(path, error=f"{type(exc).__name__}: {exc}")


def discover_files(targets: list[Path], excluded: set[str]) -> tuple[list[Path], list[str]]:
    found: list[Path] = []
    errors: list[str] = []
    seen: set[tuple[int, int]] = set()

    def add(path: Path) -> None:
        try:
            if path.is_symlink() or path.suffix not in PY_EXTENSIONS:
                return
            info = path.stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                return
            key = (info.st_dev, info.st_ino)
            if key not in seen:
                seen.add(key)
                found.append(path)
        except OSError as exc:
            errors.append(f"{path}: {exc}")

    for target in targets:
        try:
            if target.is_symlink():
                continue
            if target.is_file():
                add(target)
            elif target.is_dir():
                for root, dirs, files in os.walk(target, followlinks=False):
                    dirs[:] = sorted(
                        d
                        for d in dirs
                        if d not in excluded and not d.startswith(".") and not (Path(root) / d).is_symlink()
                    )
                    for filename in sorted(files):
                        if filename not in excluded and not filename.startswith("."):
                            add(Path(root) / filename)
            else:
                errors.append(f"{target}: not a file or directory")
        except OSError as exc:
            errors.append(f"{target}: {exc}")
    return sorted(found), errors


def _is_termux() -> bool:
    return bool(
        os.environ.get("TERMUX_VERSION")
        or "com.termux" in os.environ.get("PREFIX", "")
        or Path("/data/data/com.termux").exists()
    )


def _worker_count(value: str) -> int:
    if value != "auto":
        try:
            count = int(value)
            if count < 1:
                raise ValueError
        except ValueError:
            msg = "--jobs must be 'auto' or a positive integer"
            raise argparse.ArgumentTypeError(msg)
        return min(count, 4) if _is_termux() else count
    try:
        cpus = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cpus = os.cpu_count() or 1
    return max(1, min(cpus, 2 if _is_termux() else 4))


def _color_enabled(mode: str) -> bool:
    if mode == "always":
        return True
    if mode == "never" or os.environ.get("NO_COLOR") is not None:
        return False
    return sys.stdout.isatty()


def _color_diff(diff: str, enabled: bool) -> str:
    if not enabled:
        return diff
    output = []
    for line in diff.splitlines(keepends=True):
        if line.startswith(("---", "+++")):
            code = "1"
        elif line.startswith("@@"):
            code = "36"
        elif line.startswith("+"):
            code = "32"
        elif line.startswith("-"):
            code = "31"
        else:
            output.append(line)
            continue
        output.append(f"\033[{code}m{line}\033[0m")
    return "".join(output)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="import-localizer", description="Safely move module-level imports into the scopes that use them."
    )
    parser.add_argument(
        "paths", nargs="*", type=Path, default=[Path()], help="Python files/directories (default: current directory)"
    )
    parser.add_argument("-n", "--dry-run", action="store_true", help="report changes without writing")
    parser.add_argument("-c", "--check", action="store_true", help="exit 1 if changes would be made; never write")
    parser.add_argument("-d", "--diff", action="store_true", help="print unified diff; never write")
    parser.add_argument("-t", "--third-party-only", action="store_true", help="move third-party imports only")
    parser.add_argument("-j", "--jobs", default=MAX_WORKERS, help="worker processes: auto or positive integer")
    parser.add_argument(
        "-e", "--exclude", action="append", default=[], metavar="NAME", help="extra directory/file basename to exclude"
    )
    parser.add_argument("--color", choices=("auto", "always", "never"), default="auto", help="diff color mode")
    parser.add_argument("-v", "--verbose", action="store_true", help="show per-file diagnostics")
    parser.add_argument("-q", "--quiet", action="store_true", help="suppress normal status output")
    return parser


def main(argv: list[str] | None = None) -> int:
    from concurrent.futures import ProcessPoolExecutor, as_completed

    args = build_parser().parse_args(argv)
    try:
        workers = _worker_count(args.jobs)
    except argparse.ArgumentTypeError as exc:
        LOG.error("%s", exc)
        return EXIT_ERROR

    dry_run = args.dry_run or args.check or args.diff
    use_color = _color_enabled(args.color)
    files, discovery_errors = discover_files(args.paths or [Path()], set(SKIP_DIRS) | set(args.exclude))
    for error in discovery_errors:
        LOG.error("%s", error)
    if not files:
        if not discovery_errors and not args.quiet:
            print("No Python files found.")
        return EXIT_ERROR if discovery_errors else EXIT_OK

    worker_args = {"dry_run": dry_run, "want_diff": args.diff, "third_party_only": args.third_party_only}
    results: list[FileResult] = []
    if workers == 1 or len(files) == 1:
        results = [process_file(path, **worker_args) for path in files]
    else:
        with ProcessPoolExecutor(max_workers=min(workers, len(files))) as pool:
            future_map = {pool.submit(process_file, path, **worker_args): path for path in files}
            for future in as_completed(future_map):
                path = future_map[future]
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append(FileResult(path, error=f"worker failure: {exc}"))

    results.sort(key=lambda result: str(result.path))
    changed = moved = errors = 0
    for result in results:
        if result.error:
            errors += 1
            LOG.error("%s: %s", result.path, result.error)
            continue
        if not result.changed:
            if args.verbose and not args.quiet:
                print(f"unchanged: {result.path}")
            continue
        changed += 1
        moved += result.moved
        if args.diff:
            sys.stdout.write(_color_diff(result.diff, use_color))
        elif not args.quiet:
            action = "would update" if dry_run else "updated"
            print(f"{action}: {result.path} ({result.moved} import binding(s))")

    errors += len(discovery_errors)
    if not args.quiet or errors:
        action = "would change" if dry_run else "changed"
        print(f"{changed} file(s) {action}, {moved} import binding(s) localized, {errors} error(s)")
    if errors:
        return EXIT_ERROR
    if args.check and changed:
        return EXIT_CHANGES
    return EXIT_OK


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.DEBUG if "-v" in sys.argv or "--verbose" in sys.argv else logging.WARNING,
        format="%(levelname)s: %(message)s",
    )
    raise SystemExit(main())
