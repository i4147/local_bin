#!/data/data/com.termux/files/usr/bin/env python
# use libcst for altering python code
# verify result code before writing to file
# add support for saving progress when interrupted with ctrl+c, and continue prev job based on saved progress
# add cache support
# add other functionalities,features & flags that you recommend,
# by preserving script's orig behaviour & functionality, and return the full refactored & type-annotated code, in one markdown block.
import argparse
import ast
import difflib
import hashlib
import os
import re
import sys
import tempfile
import tokenize
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Dict,
    FrozenSet,
    Iterable,
    List,
    Literal,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

import libcst as cst
from libcst.metadata import BuiltinAssignment, GlobalScope, MetadataWrapper, ParentNodeProvider, Scope, ScopeProvider
from loguru import logger

# ---------------------------------------------------------------------------
# Constants & Exit Codes
# ---------------------------------------------------------------------------

EXIT_OK: int = 0
EXIT_CHANGES_NEEDED: int = 1
EXIT_ERROR: int = 2

DEFAULT_EXCLUDE_DIRS: frozenset[str] = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".bzr",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    ".venv",
    "venv",
    "env",
    ".env",
    "build",
    "dist",
    "node_modules",
    ".eggs",
    "site-packages",
})

PY_EXTENSIONS: frozenset[str] = frozenset({".py", ".pyw"})

# Set of standard-library top-level module names, used by `--third-party-only`
# to distinguish stdlib imports from third-party imports.
if hasattr(sys, "stdlib_module_names"):
    STDLIB_MODULES: frozenset[str] = frozenset(sys.stdlib_module_names)
else:  # pragma: no cover -- fallback for Python < 3.10
    STDLIB_MODULES = frozenset({
        "__future__",
        "_abc",
        "_ast",
        "_asyncio",
        "_bisect",
        "_blake2",
        "_bootlocale",
        "_bz2",
        "_codecs",
        "_collections",
        "_collections_abc",
        "_compat_pickle",
        "_compression",
        "_contextvars",
        "_csv",
        "_ctypes",
        "_curses",
        "_datetime",
        "_dbm",
        "_decimal",
        "_elementtree",
        "_frozen_importlib",
        "_frozen_importlib_external",
        "_functools",
        "_gdbm",
        "_hashlib",
        "_heapq",
        "_imp",
        "_io",
        "_json",
        "_locale",
        "_lsprof",
        "_lzma",
        "_markupbase",
        "_md5",
        "_msi",
        "_multibytecodec",
        "_multiprocessing",
        "_opcode",
        "_operator",
        "_osx_support",
        "_overlapped",
        "_pickle",
        "_posixshmem",
        "_posixsubprocess",
        "_py_abc",
        "_pydecimal",
        "_pyio",
        "_queue",
        "_random",
        "_sha1",
        "_sha256",
        "_sha3",
        "_sha512",
        "_signal",
        "_sitebuiltins",
        "_socket",
        "_sqlite3",
        "_sre",
        "_ssl",
        "_stat",
        "_statistics",
        "_string",
        "_strptime",
        "_struct",
        "_symtable",
        "_thread",
        "_threading_local",
        "_tkinter",
        "_tracemalloc",
        "_uuid",
        "_warnings",
        "_weakref",
        "_weakrefset",
        "_winapi",
        "abc",
        "aifc",
        "antigravity",
        "argparse",
        "array",
        "ast",
        "asynchat",
        "asyncio",
        "asyncore",
        "atexit",
        "audioop",
        "base64",
        "bdb",
        "binascii",
        "binhex",
        "bisect",
        "builtins",
        "bz2",
        "cProfile",
        "calendar",
        "cgi",
        "cgitb",
        "chunk",
        "cmath",
        "cmd",
        "code",
        "codecs",
        "codeop",
        "collections",
        "colorsys",
        "compileall",
        "concurrent",
        "configparser",
        "contextlib",
        "contextvars",
        "copy",
        "copyreg",
        "crypt",
        "csv",
        "ctypes",
        "curses",
        "dataclasses",
        "datetime",
        "dbm",
        "decimal",
        "difflib",
        "dis",
        "distutils",
        "doctest",
        "dummy_threading",
        "email",
        "encodings",
        "ensurepip",
        "enum",
        "errno",
        "faulthandler",
        "fcntl",
        "filecmp",
        "fileinput",
        "fnmatch",
        "formatter",
        "fpectl",
        "fractions",
        "ftplib",
        "functools",
        "gc",
        "genericpath",
        "getopt",
        "getpass",
        "gettext",
        "glob",
        "graphlib",
        "grp",
        "gzip",
        "hashlib",
        "heapq",
        "hmac",
        "html",
        "http",
        "idlelib",
        "imaplib",
        "imghdr",
        "imp",
        "importlib",
        "inspect",
        "io",
        "ipaddress",
        "itertools",
        "json",
        "keyword",
        "lib2to3",
        "linecache",
        "locale",
        "logging",
        "lzma",
        "macpath",
        "mailbox",
        "mailcap",
        "marshal",
        "math",
        "mimetypes",
        "mmap",
        "modulefinder",
        "msilib",
        "msvcrt",
        "multiprocessing",
        "netrc",
        "nis",
        "nntplib",
        "nt",
        "ntpath",
        "nturl2path",
        "numbers",
        "opcode",
        "operator",
        "optparse",
        "os",
        "ossaudiodev",
        "parser",
        "pathlib",
        "pdb",
        "pickle",
        "pickletools",
        "pipes",
        "pkgutil",
        "platform",
        "plistlib",
        "poplib",
        "posix",
        "posixpath",
        "pprint",
        "profile",
        "pstats",
        "pty",
        "pwd",
        "py_compile",
        "pyclbr",
        "pydoc",
        "pydoc_data",
        "pyexpat",
        "queue",
        "quopri",
        "random",
        "re",
        "readline",
        "reprlib",
        "resource",
        "rlcompleter",
        "runpy",
        "sched",
        "secrets",
        "select",
        "selectors",
        "shelve",
        "shlex",
        "shutil",
        "signal",
        "site",
        "smtpd",
        "smtplib",
        "sndhdr",
        "socket",
        "socketserver",
        "spwd",
        "sqlite3",
        "sre_compile",
        "sre_constants",
        "sre_parse",
        "ssl",
        "stat",
        "statistics",
        "string",
        "stringprep",
        "struct",
        "subprocess",
        "sunau",
        "symbol",
        "symtable",
        "sys",
        "sysconfig",
        "syslog",
        "tabnanny",
        "tarfile",
        "telnetlib",
        "tempfile",
        "termios",
        "test",
        "textwrap",
        "this",
        "threading",
        "time",
        "timeit",
        "tkinter",
        "token",
        "tokenize",
        "trace",
        "traceback",
        "tracemalloc",
        "tty",
        "turtle",
        "turtledemo",
        "types",
        "typing",
        "unicodedata",
        "unittest",
        "urllib",
        "uu",
        "uuid",
        "venv",
        "warnings",
        "wave",
        "weakref",
        "webbrowser",
        "winreg",
        "winsound",
        "wsgiref",
        "xdrlib",
        "xml",
        "xmlrpc",
        "zipapp",
        "zipfile",
        "zipimport",
        "zlib",
        "zoneinfo",
    })

# ---------------------------------------------------------------------------
# Data Structures
# ---------------------------------------------------------------------------

ImportKind = Literal["stdlib", "third_party", "local"]


@dataclass(frozen=True)
class ImportedBinding:
    """Represents a single bound symbol introduced by a top-level import."""

    bound_name: str
    statement_node: cst.Import | cst.ImportFrom
    alias_node: cst.ImportAlias
    is_from_import: bool
    module_node: Optional[cst.Attribute | cst.Name]
    relative_dots: tuple[cst.Dot, ...]
    original_name: cst.Attribute | cst.Name
    asname: Optional[cst.AsName]


@dataclass
class RefactorResult:
    """Outcome of analyzing/transforming a single Python file."""

    path: Path
    changed: bool
    diff: str = ""
    moved_count: int = 0
    error: Optional[str] = None
    skipped_reason: Optional[str] = None


@dataclass(frozen=True)
class FileSnapshot:
    """Fingerprint of a file at read-time to detect concurrent external edits."""

    inode: int
    dev: int
    mtime_ns: int
    size: int
    sha256: str


# ---------------------------------------------------------------------------
# Import Classification (stdlib / third-party / local)
# ---------------------------------------------------------------------------


def _get_import_root_module(binding: ImportedBinding) -> Optional[str]:
    """
    Return the top-level module name introduced by a binding, or ``None`` for
    relative (i.e. local) imports or unrecognized forms.

    Examples:
        ``import os.path``            -> ``"os"``
        ``import os.path as osp``     -> ``"os"``
        ``from os.path import join``  -> ``"os"``
        ``from . import sibling``     -> ``None``
    """
    if binding.relative_dots:
        return None

    if binding.is_from_import:
        node = binding.module_node
        if node is None:
            return None
        root: cst.CSTNode = node
        while isinstance(root, cst.Attribute):
            root = root.value
        return root.value if isinstance(root, cst.Name) else None

    root = binding.original_name
    while isinstance(root, cst.Attribute):
        root = root.value
    return root.value if isinstance(root, cst.Name) else None


def classify_import(binding: ImportedBinding) -> ImportKind:
    """
    Classify an import binding as ``"stdlib"``, ``"third_party"``, or
    ``"local"``.

    Notes:
        * Relative imports are always considered local.
        * Non-relative imports whose root module appears in
          :data:`STDLIB_MODULES` are stdlib.
        * Everything else is treated as third-party. Without a project-aware
          resolver we cannot reliably distinguish a first-party package from
          a third-party one, so this mirrors the heuristic used by tools like
          ``isort`` and ``pylint`` (in their default, unconfigured mode).
    """
    root = _get_import_root_module(binding)
    if root is None:
        return "local"
    if root in STDLIB_MODULES:
        return "stdlib"
    return "third_party"


# ---------------------------------------------------------------------------
# Scope & Safety Analyzer
# ---------------------------------------------------------------------------


class ImportSafetyAnalyzer:
    """
    Analyzes a LibCST MetadataWrapper to identify top-level imports that can
    safely be relocated into function or class scopes.
    """

    def __init__(self, wrapper: MetadataWrapper, *, third_party_only: bool = False) -> None:
        self.wrapper = wrapper
        self.module = wrapper.module
        self.scopes: dict[cst.CSTNode, Scope] = wrapper.resolve(ScopeProvider)
        self.parents: dict[cst.CSTNode, cst.CSTNode] = wrapper.resolve(ParentNodeProvider)
        self.module_scope: Optional[Scope] = self.scopes.get(self.module)
        self.third_party_only = third_party_only

    def analyze(
        self,
    ) -> tuple[
        dict[cst.Import | cst.ImportFrom, set[str]],
        dict[cst.FunctionDef | cst.ClassDef, list[ImportedBinding]],
    ]:
        """
        Returns:
          1. removals: mapping from top-level import node -> set of bound names to remove from it
          2. insertions: mapping from target FunctionDef/ClassDef -> list of ImportedBinding to insert
        """
        if self.module_scope is None:
            return {}, {}

        has_future_annotations = self._detect_future_annotations()
        exported_names = self._extract_dunder_all()
        top_level_bindings = self._collect_top_level_bindings()

        if not top_level_bindings:
            return {}, {}

        # Map each symbol name in module scope to its assignments and accesses
        removals: dict[cst.Import | cst.ImportFrom, set[str]] = defaultdict(set)
        insertions: dict[cst.FunctionDef | cst.ClassDef, list[ImportedBinding]] = defaultdict(list)

        for bound_name, binding in top_level_bindings.items():
            # Optional restriction: only relocate third-party imports
            if self.third_party_only and classify_import(binding) != "third_party":
                continue

            if not self._is_binding_safe_to_move(
                bound_name=bound_name,
                binding=binding,
                has_future_annotations=has_future_annotations,
                exported_names=exported_names,
            ):
                continue

            target_defs = self._find_target_scopes(bound_name, binding)
            if not target_defs:
                continue

            removals[binding.statement_node].add(bound_name)
            for target_def in target_defs:
                insertions[target_def].append(binding)

        return dict(removals), dict(insertions)

    def _detect_future_annotations(self) -> bool:
        """Check if `from __future__ import annotations` is active in the module."""
        for stmt in self.module.body:
            if isinstance(stmt, cst.SimpleStatementLine):
                for item in stmt.body:
                    if isinstance(item, cst.ImportFrom) and isinstance(item.module, cst.Name):
                        if item.module.value == "__future__" and not isinstance(item.names, cst.ImportStar):
                            for alias in item.names:
                                if isinstance(alias.name, cst.Name) and alias.name.value == "annotations":
                                    return True
        return False

    def _extract_dunder_all(self) -> Optional[set[str]]:
        """
        Extract static string names from `__all__`.
        Returns None if `__all__` is dynamically constructed or augmented (e.g. `+=`),
        signaling that we should conservatively preserve top-level bindings.
        """
        exported: set[str] = set()
        found_all = False

        for stmt in self.module.body:
            if not isinstance(stmt, cst.SimpleStatementLine):
                continue
            for item in stmt.body:
                if isinstance(item, cst.Assign):
                    for target in item.targets:
                        if isinstance(target.target, cst.Name) and target.target.value == "__all__":
                            found_all = True
                            names = self._eval_static_str_sequence(item.value)
                            if names is None:
                                return None
                            exported.update(names)
                elif isinstance(item, cst.AnnAssign):
                    if isinstance(item.target, cst.Name) and item.target.value == "__all__":
                        found_all = True
                        if item.value is None:
                            return None
                        names = self._eval_static_str_sequence(item.value)
                        if names is None:
                            return None
                        exported.update(names)
                elif isinstance(item, cst.AugAssign):
                    if isinstance(item.target, cst.Name) and item.target.value == "__all__":
                        return None

        return exported if found_all else set()

    @staticmethod
    def _eval_static_str_sequence(node: cst.BaseExpression) -> Optional[set[str]]:
        if not isinstance(node, (cst.List, cst.Tuple, cst.Set)):
            return None
        result: set[str] = set()
        for el in node.elements:
            if isinstance(el, cst.Element) and isinstance(el.value, cst.SimpleString):
                try:
                    val = ast.literal_eval(el.value.value)
                except (SyntaxError, ValueError):
                    return None
                if isinstance(val, str):
                    result.add(val)
                else:
                    return None
            else:
                return None
        return result

    def _collect_top_level_bindings(self) -> dict[str, ImportedBinding]:
        """
        Collect direct module-body `import` and `from ... import ...` bindings.
        Skips imports inside `try/except`, `if TYPE_CHECKING:`, functions, or classes.
        """
        bindings: dict[str, ImportedBinding] = {}
        duplicate_names: set[str] = set()

        for stmt in self.module.body:
            if not isinstance(stmt, cst.SimpleStatementLine):
                continue
            for item in stmt.body:
                if isinstance(item, cst.Import):
                    for alias in item.names:
                        bound = alias.evaluated_name
                        if not bound:
                            continue
                        if bound in bindings:
                            duplicate_names.add(bound)
                        bindings[bound] = ImportedBinding(
                            bound_name=bound,
                            statement_node=item,
                            alias_node=alias,
                            is_from_import=False,
                            module_node=None,
                            relative_dots=(),
                            original_name=alias.name,
                            asname=alias.asname,
                        )
                elif isinstance(item, cst.ImportFrom):
                    if isinstance(item.names, cst.ImportStar):
                        continue
                    if isinstance(item.module, cst.Name) and item.module.value == "__future__":
                        continue
                    for alias in item.names:
                        bound = alias.evaluated_name
                        if not bound:
                            continue
                        if bound in bindings:
                            duplicate_names.add(bound)
                        bindings[bound] = ImportedBinding(
                            bound_name=bound,
                            statement_node=item,
                            alias_node=alias,
                            is_from_import=True,
                            module_node=item.module,
                            relative_dots=tuple(item.relative),
                            original_name=alias.name,
                            asname=alias.asname,
                        )

        # Do not touch names imported multiple times at module level
        for dup in duplicate_names:
            bindings.pop(dup, None)

        return bindings

    def _is_binding_safe_to_move(
        self,
        bound_name: str,
        binding: ImportedBinding,
        has_future_annotations: bool,
        exported_names: Optional[set[str]],
    ) -> bool:
        assert self.module_scope is not None

        # 1. Re-exported via __all__
        if exported_names is None or bound_name in exported_names:
            return False

        # 2. Check all assignments to this name in module scope
        assignments = [a for a in self.module_scope.assignments[bound_name] if not isinstance(a, BuiltinAssignment)]
        # Must be assigned exactly once (by this import statement)
        if len(assignments) != 1:
            return False
        if assignments[0].node is not binding.alias_node and assignments[0].node is not binding.statement_node:
            # Verify the assignment node belongs to this import
            if not self._is_descendant_of(assignments[0].node, binding.statement_node):
                return False

        # 3. Check all accesses to this symbol from module scope
        accesses = list(self.module_scope.accesses[bound_name])
        if not accesses:
            # Unused import: leave untouched (that's a linter's job, not localization)
            return False

        # 4. Check for `global <bound_name>` anywhere in the module
        if self._has_global_declaration(bound_name):
            return False

        # 5. Check stringified annotations if `from __future__ import annotations` or string annotations exist
        if self._used_in_string_annotation(bound_name, has_future_annotations):
            return False

        # 6. Inspect every access
        for access in accesses:
            access_scope = access.scope
            access_node = access.node

            # If accessed directly in GlobalScope, it cannot be moved
            if isinstance(access_scope, GlobalScope):
                return False

            # Must not be used in decorators, default argument values, or class base lists
            # (which execute in the enclosing scope when defining the function/class)
            if self._is_in_definition_header(access_node, access_scope):
                return False

            # If `from __future__ import annotations` is active, annotations are lazy
            # and evaluated at module/class lookup time by typing.get_type_hints()
            if has_future_annotations and self._is_inside_annotation(access_node):
                return False

            # Ensure the name is not shadowed or reassigned inside the target scope
            if self._is_shadowed_in_scope(bound_name, access_scope):
                return False

        return True

    def _find_target_scopes(self, bound_name: str, binding: ImportedBinding) -> list[cst.FunctionDef | cst.ClassDef]:
        """
        Determine the outermost FunctionDef or ClassDef nodes (top-level or nested)
        into which the import should be placed.
        """
        assert self.module_scope is not None
        target_nodes: set[cst.FunctionDef | cst.ClassDef] = set()

        for access in self.module_scope.accesses[bound_name]:
            scope = access.scope
            # Walk up scope chain until the parent scope is GlobalScope
            while scope is not None and not isinstance(scope.parent, GlobalScope):
                scope = scope.parent

            if scope is None or not isinstance(scope.node, (cst.FunctionDef, cst.ClassDef)):
                return []

            # Do not move imports into async/sync functions if the binding itself is a module-level
            # side-effect or if a class body relies on comprehension scopes
            target_nodes.add(scope.node)

        # Preserve deterministic document order
        ordered_targets: list[cst.FunctionDef | cst.ClassDef] = []
        for stmt in self.module.body:
            if stmt in target_nodes:
                ordered_targets.append(stmt)  # type: ignore[arg-type]

        # If any target wasn't a direct child of module.body, abort safely
        if len(ordered_targets) != len(target_nodes):
            return []

        return ordered_targets

    def _is_descendant_of(self, node: cst.CSTNode, ancestor: cst.CSTNode) -> bool:
        curr: Optional[cst.CSTNode] = node
        while curr is not None:
            if curr is ancestor:
                return True
            curr = self.parents.get(curr)
        return False

    def _has_global_declaration(self, name: str) -> bool:
        for node in self.parents:
            if isinstance(node, cst.Global):
                for item in node.names:
                    if item.name.value == name:
                        return True
        return False

    def _is_in_definition_header(self, access_node: cst.CSTNode, access_scope: Scope) -> bool:
        """
        Returns True if `access_node` is evaluated at definition time of the enclosing
        function/class (decorators, parameter defaults, parameter/return annotations on
        functions when evaluated eagerly, class bases/keywords).
        """
        curr: Optional[cst.CSTNode] = access_node
        while curr is not None:
            parent = self.parents.get(curr)
            if isinstance(parent, cst.FunctionDef):
                # Body is safe; decorators, params (defaults/annotations), and returns are in enclosing scope
                if curr is not parent.body:
                    return True
            elif isinstance(parent, cst.ClassDef):
                # Body is safe; bases, keywords, and decorators execute in enclosing scope
                if curr is not parent.body:
                    return True
            curr = parent
        return False

    def _is_inside_annotation(self, node: cst.CSTNode) -> bool:
        curr: Optional[cst.CSTNode] = node
        while curr is not None:
            if isinstance(curr, cst.Annotation):
                return True
            curr = self.parents.get(curr)
        return False

    def _is_shadowed_in_scope(self, name: str, scope: Scope) -> bool:
        """
        Check whether `name` is assigned, imported, or used as a parameter inside `scope`
        or any intermediate scope between `scope` and `GlobalScope`.
        """
        curr: Optional[Scope] = scope
        while curr is not None and not isinstance(curr, GlobalScope):
            if name in curr.assignments and len(curr.assignments[name]) > 0:
                return True
            curr = curr.parent
        return False

    def _used_in_string_annotation(self, bound_name: str, has_future_annotations: bool) -> bool:
        """
        Detect whether `bound_name` appears inside a string literal used as a type annotation
        (e.g., `def f(x: "Optional[Foo]"): ...`), which LibCST scope analysis treats as a string.
        """
        pattern = re.compile(rf"\b{re.escape(bound_name)}\b")
        for node in self.parents:
            if isinstance(node, cst.Annotation):
                for sub in self._iter_subnodes(node.annotation):
                    if isinstance(sub, cst.SimpleString):
                        if pattern.search(sub.value):
                            return True
        return False

    def _iter_subnodes(self, root: cst.CSTNode) -> Iterable[cst.CSTNode]:
        stack = [root]
        while stack:
            curr = stack.pop()
            yield curr
            stack.extend(curr.children)


# ---------------------------------------------------------------------------
# CST Code Transformer
# ---------------------------------------------------------------------------


class ImportLocalizerTransformer(cst.CSTTransformer):
    """
    Rewrites the CST by:
      1. Removing or subsetting relocated top-level import aliases/statements.
      2. Inserting localized import statements at the top of target FunctionDef/ClassDef bodies
         (immediately after any docstring), preserving formatting and avoiding duplicates.
    """

    def __init__(
        self,
        removals: dict[cst.Import | cst.ImportFrom, set[str]],
        insertions: dict[cst.FunctionDef | cst.ClassDef, list[ImportedBinding]],
    ) -> None:
        super().__init__()
        self.removals = removals
        self.insertions = insertions
        self.moved_bindings_count = sum(len(names) for names in removals.values())

    def leave_SimpleStatementLine(
        self, original_node: cst.SimpleStatementLine, updated_node: cst.SimpleStatementLine
    ) -> cst.SimpleStatementLine | cst.RemovalSentinel:
        new_body: list[cst.BaseSmallStatement] = []
        modified = False

        for orig_stmt, upd_stmt in zip(original_node.body, updated_node.body):
            if orig_stmt in self.removals and isinstance(orig_stmt, (cst.Import, cst.ImportFrom)):
                modified = True
                names_to_remove = self.removals[orig_stmt]
                pruned = self._prune_import_statement(upd_stmt, names_to_remove)
                if pruned is not None:
                    new_body.append(pruned)
            else:
                new_body.append(upd_stmt)

        if not modified:
            return updated_node

        if not new_body:
            return cst.RemoveFromParent()

        # Clean trailing semicolons if multi-statement line was reduced to one statement
        cleaned_body: list[cst.BaseSmallStatement] = []
        for idx, stmt in enumerate(new_body):
            if idx == len(new_body) - 1:
                stmt = stmt.with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
            cleaned_body.append(stmt)

        return updated_node.with_changes(body=cleaned_body)

    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.FunctionDef:
        if original_node not in self.insertions:
            return updated_node
        bindings = self.insertions[original_node]
        new_body = self._inject_imports_into_suite(updated_node.body, bindings)
        return updated_node.with_changes(body=new_body)

    def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef) -> cst.ClassDef:
        if original_node not in self.insertions:
            return updated_node
        bindings = self.insertions[original_node]
        new_body = self._inject_imports_into_suite(updated_node.body, bindings)
        return updated_node.with_changes(body=new_body)

    @staticmethod
    def _prune_import_statement(
        stmt: cst.BaseSmallStatement, names_to_remove: set[str]
    ) -> Optional[cst.Import | cst.ImportFrom]:
        if not isinstance(stmt, (cst.Import, cst.ImportFrom)):
            return None
        if isinstance(stmt.names, cst.ImportStar):
            return stmt

        remaining_aliases: list[cst.ImportAlias] = []
        for alias in stmt.names:
            bound = alias.evaluated_name
            if bound not in names_to_remove:
                remaining_aliases.append(alias)

        if not remaining_aliases:
            return None

        # Strip trailing comma from the new final alias
        last_alias = remaining_aliases[-1].with_changes(comma=cst.MaybeSentinel.DEFAULT)
        remaining_aliases[-1] = last_alias

        return stmt.with_changes(names=remaining_aliases)

    def _inject_imports_into_suite(self, suite: cst.BaseSuite, bindings: list[ImportedBinding]) -> cst.BaseSuite:
        import_stmts = self._build_import_statements(bindings)
        if not import_stmts:
            return suite

        # Case 1: One-liner suite (e.g., `def foo(): return json.dumps(x)`)
        if isinstance(suite, cst.SimpleStatementSuite):
            existing_line = cst.SimpleStatementLine(body=list(suite.body))
            new_body: list[cst.BaseStatement] = [*import_stmts, existing_line]
            return cst.IndentedBlock(body=new_body)

        # Case 2: Standard IndentedBlock
        if isinstance(suite, cst.IndentedBlock):
            body_stmts = list(suite.body)
            insert_idx = 0

            # Preserve leading docstring at index 0
            if body_stmts and self._is_docstring_statement(body_stmts[0]):
                insert_idx = 1

            # Carry any leading blank lines from the statement immediately after docstring
            # onto the first inserted import so spacing stays natural
            if insert_idx < len(body_stmts):
                target_stmt = body_stmts[insert_idx]
                if getattr(target_stmt, "leading_lines", None):
                    first_import = import_stmts[0].with_changes(leading_lines=target_stmt.leading_lines)
                    import_stmts[0] = first_import
                    body_stmts[insert_idx] = target_stmt.with_changes(leading_lines=())

            updated_body = body_stmts[:insert_idx] + import_stmts + body_stmts[insert_idx:]
            return suite.with_changes(body=updated_body)

        return suite

    @staticmethod
    def _is_docstring_statement(stmt: cst.BaseStatement) -> bool:
        if isinstance(stmt, cst.SimpleStatementLine) and len(stmt.body) == 1:
            expr = stmt.body[0]
            if isinstance(expr, cst.Expr) and isinstance(expr.value, cst.SimpleString):
                return True
        return False

    @staticmethod
    def _build_import_statements(bindings: list[ImportedBinding]) -> list[cst.SimpleStatementLine]:
        """
        Group bindings cleanly:
          - Plain `import x` statements stay individual or grouped cleanly
          - `from mod import a, b` bindings from the same module/relative level are grouped together
        """
        # Deduplicate preserving order
        seen: set[str] = set()
        unique_bindings: list[ImportedBinding] = []
        for b in bindings:
            if b.bound_name not in seen:
                seen.add(b.bound_name)
                unique_bindings.append(b)

        lines: list[cst.SimpleStatementLine] = []
        from_groups: dict[tuple[tuple[str, ...], str], list[ImportedBinding]] = defaultdict(list)
        group_order: list[ImportedBinding | tuple[tuple[str, ...], str]] = []

        for b in unique_bindings:
            if not b.is_from_import:
                group_order.append(b)
            else:
                dots_key = tuple("." for _ in b.relative_dots)
                mod_key = cst.Module([]).code_for_node(b.module_node) if b.module_node else ""
                key = (dots_key, mod_key)
                if key not in from_groups:
                    group_order.append(key)
                from_groups[key].append(b)

        for entry in group_order:
            if isinstance(entry, ImportedBinding):
                clean_alias = cst.ImportAlias(
                    name=entry.original_name,
                    asname=entry.asname,
                )
                imp = cst.Import(names=[clean_alias])
                lines.append(cst.SimpleStatementLine(body=[imp]))
            else:
                grouped = from_groups[entry]
                first = grouped[0]
                aliases: list[cst.ImportAlias] = []
                for idx, item in enumerate(grouped):
                    comma = (
                        cst.Comma(whitespace_after=cst.SimpleWhitespace(" "))
                        if idx < len(grouped) - 1
                        else cst.MaybeSentinel.DEFAULT
                    )
                    aliases.append(
                        cst.ImportAlias(
                            name=item.original_name,
                            asname=item.asname,
                            comma=comma,
                        )
                    )
                imp_from = cst.ImportFrom(
                    module=first.module_node,
                    relative=list(first.relative_dots),
                    names=aliases,
                )
                lines.append(cst.SimpleStatementLine(body=[imp_from]))

        return lines


# ---------------------------------------------------------------------------
# File I/O, Encoding, Atomic Write & Validation
# ---------------------------------------------------------------------------


def read_python_source(path: Path) -> tuple[str, str, bool, FileSnapshot]:
    """
    Read file bytes, capture atomic snapshot metadata, detect PEP 263 encoding
    and UTF-8 BOM, and decode to string.
    """
    st = os.stat(path, follow_symlinks=False)
    raw_bytes = path.read_bytes()
    digest = hashlib.sha256(raw_bytes).hexdigest()
    snapshot = FileSnapshot(
        inode=st.st_ino,
        dev=st.st_dev,
        mtime_ns=st.st_mtime_ns,
        size=st.st_size,
        sha256=digest,
    )

    has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
    with path.open("rb") as f:
        encoding, _ = tokenize.detect_encoding(f.readline)

    text = raw_bytes.decode(encoding)
    return text, encoding, has_bom, snapshot


def encode_python_source(text: str, encoding: str, has_bom: bool) -> bytes:
    """Re-encode modified source preserving original encoding and BOM."""
    if has_bom and encoding.lower().replace("_", "-") in ("utf-8", "utf-8-sig"):
        return text.encode("utf-8-sig")
    return text.encode(encoding)


def validate_python_code(source: str, filename: str) -> None:
    """
    Validate generated code via Python's built-in `ast.parse` and `compile`
    so syntactically invalid code can never be written to disk.
    """
    tree = ast.parse(source, filename=filename)
    compile(tree, filename=filename, mode="exec")


def atomic_write_verified(
    path: Path,
    payload: bytes,
    expected_snapshot: FileSnapshot,
) -> None:
    """
    Atomically write `payload` to `path` via a sibling temp file + `os.replace`,
    guarding against:
      - Concurrent external file modifications (comparing inode, mtime_ns, size, sha256)
      - Hard-linked files (`st_nlink > 1`), which would silently diverge or mutate shared inodes
    """
    st_now = os.stat(path, follow_symlinks=False)

    if st_now.st_nlink > 1:
        raise RuntimeError(f"Refusing to modify hard-linked file ({st_now.st_nlink} links): {path}")

    if (
        st_now.st_ino != expected_snapshot.inode
        or st_now.st_dev != expected_snapshot.dev
        or st_now.st_mtime_ns != expected_snapshot.mtime_ns
        or st_now.st_size != expected_snapshot.size
    ):
        raise RuntimeError(f"Concurrent modification detected before writing: {path}")

    current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    if current_hash != expected_snapshot.sha256:
        raise RuntimeError(f"File content changed concurrently before writing: {path}")

    parent_dir = path.parent
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=parent_dir)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as tmp_file:
            tmp_file.write(payload)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())

        # Preserve original file permissions
        os.chmod(tmp_path, st_now.st_mode & 0o7777)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Single-File Refactoring Pipeline
# ---------------------------------------------------------------------------


def refactor_file(
    path: Path,
    write: bool,
    compute_diff: bool,
    third_party_only: bool = False,
) -> RefactorResult:
    """Parse, analyze, transform, validate, and optionally persist a single Python file."""
    try:
        source, encoding, has_bom, snapshot = read_python_source(path)
    except (OSError, UnicodeDecodeError, SyntaxError) as exc:
        return RefactorResult(path=path, changed=False, error=f"Read/decode error: {exc}")

    if not source.strip():
        return RefactorResult(path=path, changed=False, skipped_reason="empty")

    try:
        cst_module = cst.parse_module(source)
        wrapper = MetadataWrapper(cst_module)
        analyzer = ImportSafetyAnalyzer(wrapper, third_party_only=third_party_only)
        removals, insertions = analyzer.analyze()
    except cst.ParserSyntaxError as exc:
        return RefactorResult(path=path, changed=False, error=f"CST parse error: {exc}")
    except Exception as exc:
        return RefactorResult(path=path, changed=False, error=f"Analysis error: {exc}")

    if not removals:
        return RefactorResult(path=path, changed=False)

    try:
        transformer = ImportLocalizerTransformer(removals=removals, insertions=insertions)
        new_module = cst_module.visit(transformer)
        new_source = new_module.code
    except Exception as exc:
        return RefactorResult(path=path, changed=False, error=f"Transformation error: {exc}")

    if new_source == source:
        return RefactorResult(path=path, changed=False)

    # Strict validation before any write or diff output
    try:
        validate_python_code(new_source, str(path))
        encoded_payload = encode_python_source(new_source, encoding, has_bom)
    except Exception as exc:
        return RefactorResult(
            path=path,
            changed=False,
            error=f"Generated code failed validation (aborted): {exc}",
        )

    diff_text = ""
    if compute_diff:
        diff_lines = difflib.unified_diff(
            source.splitlines(keepends=True),
            new_source.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
        diff_text = "".join(diff_lines)

    if write:
        try:
            atomic_write_verified(path, encoded_payload, snapshot)
        except Exception as exc:
            return RefactorResult(path=path, changed=False, error=f"Write error: {exc}")

    return RefactorResult(
        path=path,
        changed=True,
        diff=diff_text,
        moved_count=transformer.moved_bindings_count,
    )


# ---------------------------------------------------------------------------
# File Discovery & Worker Pool Sizing
# ---------------------------------------------------------------------------


def discover_python_files(
    targets: Sequence[Path],
    exclude_names: frozenset[str],
) -> tuple[list[Path], list[str]]:
    """
    Recursively discover `.py` and `.pyw` files without following symlinks,
    skipping excluded directory/file names and deduplicating by `(st_dev, st_ino)`.
    """
    discovered: list[Path] = []
    errors: list[str] = []
    seen_inodes: set[tuple[int, int]] = set()

    def _register_file(file_path: Path, st: os.stat_result) -> None:
        if file_path.suffix not in PY_EXTENSIONS:
            return
        if file_path.name in exclude_names:
            return
        key = (st.st_dev, st.st_ino)
        if key not in seen_inodes:
            seen_inodes.add(key)
            discovered.append(file_path)

    for target in targets:
        try:
            st = os.stat(target, follow_symlinks=False)
        except OSError as exc:
            errors.append(f"Cannot access '{target}': {exc}")
            continue

        if os.path.islink(target):
            continue

        if os.path.isfile(target):
            _register_file(target, st)
            continue

        if os.path.isdir(target):
            for root, dirs, files in os.walk(target, followlinks=False):
                # Prune excluded directories and symlinks in-place
                kept_dirs: list[str] = []
                for d in dirs:
                    if d in exclude_names:
                        continue
                    full_d = os.path.join(root, d)
                    if not os.path.islink(full_d):
                        kept_dirs.append(d)
                dirs[:] = sorted(kept_dirs)

                for fname in sorted(files):
                    if fname in exclude_names:
                        continue
                    fpath = Path(root) / fname
                    if fpath.suffix not in PY_EXTENSIONS:
                        continue
                    try:
                        fst = os.stat(fpath, follow_symlinks=False)
                        if not os.path.islink(fpath) and os.path.isfile(fpath):
                            _register_file(fpath, fst)
                    except OSError as exc:
                        errors.append(f"Cannot stat '{fpath}': {exc}")

    return discovered, errors


def resolve_worker_count(jobs_arg: str) -> int:
    """
    Determine worker pool size from `--jobs` (`auto` or positive integer),
    capping sensibly on mobile/Termux or resource-constrained environments.
    """
    is_termux = bool(
        os.environ.get("TERMUX_VERSION")
        or "com.termux" in os.environ.get("PREFIX", "")
        or Path("/data/data/com.termux").exists()
    )

    # Check cgroup / affinity limits if available
    try:
        cpu_count = len(os.sched_getaffinity(0))  # type: ignore[attr-defined]
    except AttributeError:
        cpu_count = os.cpu_count() or 1

    if jobs_arg != "auto":
        try:
            val = int(jobs_arg)
            if val < 1:
                raise ValueError
        except ValueError:
            raise argparse.ArgumentTypeError(f"--jobs must be 'auto' or a positive integer, got: {jobs_arg!r}")
        return min(val, 4) if is_termux else val

    if is_termux:
        return max(1, min(cpu_count, 2))
    return max(1, min(cpu_count, 8))


# ---------------------------------------------------------------------------
# Color Formatting & Logging Setup
# ---------------------------------------------------------------------------


def should_use_color(color_mode: str) -> bool:
    if color_mode == "always":
        return True
    if color_mode == "never":
        return False
    if os.environ.get("NO_COLOR") is not None:
        return False
    return sys.stdout.isatty()


def colorize_diff(diff_text: str, use_color: bool) -> str:
    if not use_color or not diff_text:
        return diff_text
    out: list[str] = []
    for line in diff_text.splitlines(keepends=True):
        if line.startswith(("+++", "---")):
            out.append(f"\033[1m{line}\033[0m")
        elif line.startswith("@@"):
            out.append(f"\033[36m{line}\033[0m")
        elif line.startswith("+"):
            out.append(f"\033[32m{line}\033[0m")
        elif line.startswith("-"):
            out.append(f"\033[31m{line}\033[0m")
        else:
            out.append(line)
    return "".join(out)


def configure_logging(use_color: bool, verbose: bool) -> None:
    logger.remove()
    level = "DEBUG" if verbose else "INFO"
    fmt = "<level>{level: <7}</level> | {message}" if use_color else "{level: <7} | {message}"
    logger.add(
        sys.stderr,
        level=level,
        format=fmt,
        colorize=use_color,
    )


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="import-localizer",
        description=(
            "Move module-level Python imports into the functions and classes "
            "that exclusively use them, powered by LibCST."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        help="Files or directories to inspect (default: current directory).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check whether files would be reformatted without writing; exit 1 if changes are needed.",
    )
    parser.add_argument(
        "--diff",
        action="store_true",
        help="Print unified diff of proposed changes without modifying files.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report intended changes without writing files to disk.",
    )
    parser.add_argument(
        "--third-party-only",
        action="store_true",
        help=(
            "Only localize imports from third-party packages; stdlib and relative "
            "imports are left untouched. Without this flag all safely-relocatable "
            "imports are localized (default behaviour)."
        ),
    )
    parser.add_argument(
        "-j",
        "--jobs",
        default="auto",
        help="Number of worker processes ('auto' or positive integer; default: auto).",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="NAME",
        help="Additional directory or file basename to exclude (can be passed multiple times).",
    )
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="Control ANSI color output (default: auto).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose diagnostic logging.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    use_color = should_use_color(args.color)
    configure_logging(use_color=use_color, verbose=args.verbose)

    try:
        workers = resolve_worker_count(args.jobs)
    except argparse.ArgumentTypeError as exc:
        logger.error(str(exc))
        return EXIT_ERROR

    read_only_mode = args.check or args.diff or args.dry_run
    write_changes = not read_only_mode
    compute_diff = args.diff
    third_party_only = args.third_party_only

    excludes = DEFAULT_EXCLUDE_DIRS | frozenset(args.exclude)
    target_paths = [Path(p) for p in args.paths]

    files, discovery_errors = discover_python_files(target_paths, excludes)
    for err in discovery_errors:
        logger.error(err)

    if not files:
        if discovery_errors:
            return EXIT_ERROR
        logger.info("No Python files found.")
        return EXIT_OK

    if third_party_only:
        logger.debug(f"Scanning {len(files)} file(s) using {workers} worker(s) (third-party imports only)...")
    else:
        logger.debug(f"Scanning {len(files)} file(s) using {workers} worker(s)...")

    results: list[RefactorResult] = []
    if workers == 1 or len(files) == 1:
        for fpath in files:
            results.append(
                refactor_file(
                    fpath,
                    write=write_changes,
                    compute_diff=compute_diff,
                    third_party_only=third_party_only,
                )
            )
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            future_map = {
                pool.submit(refactor_file, fpath, write_changes, compute_diff, third_party_only): fpath
                for fpath in files
            }
            for future in as_completed(future_map):
                fpath = future_map[future]
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append(RefactorResult(path=fpath, changed=False, error=f"Worker failure: {exc}"))

    # Sort results deterministically by path for clean reporting
    results.sort(key=lambda r: str(r.path))

    changed_files = 0
    total_moved = 0
    error_count = len(discovery_errors)

    for res in results:
        if res.error:
            error_count += 1
            logger.error(f"{res.path}: {res.error}")
            continue

        if res.changed:
            changed_files += 1
            total_moved += res.moved_count
            if args.diff and res.diff:
                sys.stdout.write(colorize_diff(res.diff, use_color))
                if not res.diff.endswith("\n"):
                    sys.stdout.write("\n")
            elif read_only_mode:
                logger.info(f"Would localize {res.moved_count} import(s) in {res.path}")
            else:
                logger.info(f"Localized {res.moved_count} import(s) in {res.path}")

    if error_count > 0:
        logger.error(
            f"Completed with {error_count} error(s); {changed_files} file(s) "
            f"{'would change' if read_only_mode else 'updated'}."
        )
        return EXIT_ERROR

    if changed_files > 0:
        action_verb = "would be updated" if read_only_mode else "updated"
        logger.info(f"{changed_files} file(s) {action_verb} ({total_moved} import binding(s) localized).")
        return EXIT_CHANGES_NEEDED if args.check else EXIT_OK

    logger.info("All files clean; no imports needed localization.")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
