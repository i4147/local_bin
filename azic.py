#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: azic.py, an AST-based consolidator that merges a multi-file
Python package (directory of .py files, a single .py file, or a previously merged file with
"# File: <path>" section headers) into one self-contained module, rewriting local imports,
renaming cross-module collisions, and modernizing six / os.path / logging / executor usage.

PURPOSE & SCOPE
- Single-file CLI, description "Consolidate a multi-file Python package into one module.".
- All source analysis and rewriting must go through the ast module (parse, NodeVisitor /
  NodeTransformer, ast.unparse, ast.dump, ast.fix_missing_locations); no text munging.
- Runtime deps: loguru (imported lazily as "from loguru import logger" inside the functions that
  log) and the shared sibling helper module dh, from which MAX_WORKERS (int, pool size) and
  atomic_write(path, text, encoding=...) are imported at module level.
- Target Linux and Termux/Android, Python 3.11+; first line is the Termux env-python shebang.

FUNCTIONAL REQUIREMENTS - CLI
- Arguments: input (nargs="?", Path, default None; package directory or .py file, default =
  current directory); -f/--merged-file (Path, default None; read from a single merged file with
  '# File: <path>' section headers); -o/--output (Path, default None; help text: "output file
  (default: <current folder name>.py in cwd; never overwrites, adds _1, _2, ...)");
  -l/--log-file (Path, default Path("/data/data/com.termux/files/home/tmp/apps/consolidate.log")).
- Providing both a positional input and --merged-file is a usage error:
  parser.error("Provide either a positional INPUT or -f/--merged-file, not both").
- Output resolution: requested = --output if given else cwd / f"{cwd.name or 'merged'}.py";
  output = unique_path(requested) (append _1, _2, ... before the suffix until free); when they
  differ log "{} already exists; using {}".
- Logging: logger.remove() then logger.add(log_path, format=LOGURU_LOGFORMAT, level="DEBUG",
  encoding="utf-8") where log_path is the --log-file value (the argparse default, i.e. the fixed
  Termux path above); there is no stderr sink.
- Input loading: --merged-file path must exist ("{path} does not exist") and be a file
  ("{path} is not a file"), then sections are split on MERGED_FILE_HEADER_RE; otherwise the
  positional input (default Path()) must exist ("{path} does not exist") and is loaded as a
  directory or single file; when it is a directory, root_name = its resolved name (else "").
- On success writes the merged module and returns 0; every failure path calls fail(msg) which
  logs at error level and raises SystemExit(msg) (message printed by the interpreter, exit 1).

FUNCTIONAL REQUIREMENTS - LOADING
- collect_python_files: a file argument must end in .py (else fail "{root} is not a .py file");
  directories are scanned for *.py recursively via _scandir_glob, skipping any path containing a
  "__pycache__" component or a dot-prefixed component relative to the root; empty result fails
  with "No .py files found under {root}"; result sorted.
- Directory mode keys each file by its path relative to the scan base (the root for directories,
  the parent for a single file): make_info strips the .py suffix, drops ".", "..", "/", "\"
  components; a trailing "__init__" component makes the key the package path and package = key,
  otherwise package = key[:-1]; label is the posix relative path.
- Merged-file mode: each "# File: <path>" header starts a section whose body runs to the next
  header or EOF, with exactly one leading newline (\n or \r\n) stripped; each section is parsed
  with filename f"{path}:{header}" and keyed by the header path. No headers at all fails with
  "No '# File: <path>' headers found in {path}; use directory mode for loose .py files.".
- parse_source: ast.parse inside warnings.catch_warnings(record=True) with simplefilter("always");
  SyntaxError fails with "Syntax error in {filename}: {exc}"; each recorded warning is logged as
  "{filename}:{lineno} {message}".

FUNCTIONAL REQUIREMENTS - REWRITE PIPELINE (refactor)
- Per module, in order: apply LocalImportResolver; fix_empty_bodies; record
  defined = top_level_names(tree) and external = bound_import_names(tree). Log debug
  "Module {label} -> {dotted key or <root>}".
- plan_renames resolves cross-module name collisions (below), then apply_renames runs per module.
- A fresh ast.Module is built from merge_modules output, then these transformers run in order:
  SixImportRewriter, SixTransformer, LoggingTransformer, OsPathTransformer(bare_path=...),
  ExecutorTransformer. bare_path is True when the merged module contains a top-level
  "from os import path".
- Any pre-existing top-level "MAX_WORKERS = ..." assignments are removed, then
  "MAX_WORKERS = <dh.MAX_WORKERS>" is inserted at the head of the body.
- inject_standard_imports prepends the _STANDARD_HEADER statements: import sys;
  import multiprocessing as mp; from pathlib import Path; from loguru import logger.
- strip_docstrings removes the first body statement of Module/FunctionDef/AsyncFunctionDef/
  ClassDef when it is a plain string expression (empty bodies become [ast.Pass()]);
  ast.fix_missing_locations is then called.
- render_module produces the final source; it must be re-parseable - on SyntaxError the source
  is atomically written to unique_path(output.with_suffix(".check.py")) and the tool fails with
  "Generated code failed to parse: {exc}. Partial output written to {check_path}".
- The output file is created exclusively (open mode "x", utf-8); a pre-existing file fails with
  "Refusing to overwrite existing file {output}" (unique_path makes this near-impossible via the
  CLI). Success logs "Wrote {output} ({bytes} bytes) in {elapsed:.2f}s" at success level.

FUNCTIONAL REQUIREMENTS - TRANSFORMER SEMANTICS
- LocalImportResolver(info, index, root_name): locate(parts, relative) finds a module key in the
  index, also accepting an extra leading root_name component for absolute imports. ImportFrom:
  resolve relative levels against info.package (level beyond the package logs "relative import
  beyond top level" and drops the statement); for each alias bind local = asname or name to
  either info.modules[local] = submodule key (from-import of a submodule) or
  info.names[local] = (target module key, original name); star imports log "star import from
  local module dropped"; entirely-unresolved absolute imports are kept verbatim; everything else
  local is dropped from the tree. Import: aliases naming an indexed module bind
  info.modules[asname or name] unless dotted-without-asname, which logs "unsupported dotted local
  import kept" and stays; non-local aliases stay.
- plan_renames: group all top-level def/class nodes across modules by name; taken = union of all
  defined and external names; for each repeated name, the first occurrence is the reference and
  every later occurrence in a different module with a different ast.dump (and not already
  renamed) is renamed to unique_name(f"{module_prefix(info)}_{name stripped of leading _}"),
  re-prefixing a single leading "_" when the original had one; logs info
  "Renamed {label}: {name} -> {new}". module_prefix maps the last key component (or "root")
  via re.sub(r"\W+", "_", ...).strip("_") falling back to "mod". Identical duplicates are left
  alone (deduplicated later). unique_name appends _2, _3, ... and registers the result.
- resolve_name(infos, key, name, final, seen=None): follows (module key, name) through renames
  and re-exports: renamed names return their final name; names defined in or imported by the
  target module resolve transitively through info.names with a seen-set cycle guard; unknown
  returns None.
- apply_renames: rewrites top-level def/class names to their final names, resolves every bound
  imported name via resolve_name (unresolvable logs "cannot resolve imported name {alias}
  ({orig})"), builds a rewrite map, and applies NameRewriter when there is anything to rewrite.
  NameRewriter rewrites ast.Name ids via the map and rewrites "module_alias.attr" Loads (for
  aliases in info.modules) into plain Name of the resolved target, logging "cannot resolve
  {alias}.{attr}" when unresolvable.
- Six modernization: SixImportRewriter rewrites "from six.moves.X import ..." modules via
  SIX_MOVES_MAP (six.moves.urllib.request -> urllib.request, ...error -> urllib.error, ...
  parse -> urllib.parse, ...response -> urllib.response, six.moves.urllib -> urllib,
  six.moves.http_client -> http.client, six.moves.cPickle -> pickle, six.moves.copyreg ->
  copyreg, six.moves.queue -> queue, six.moves.range/map/zip/input and bare six.moves ->
  builtins, which drops the statement entirely); "from six import ..." and "import six" are
  dropped. SixTransformer rewrites six.PY2 -> False, six.PY3 -> True, six.text_type -> str,
  six.binary_type -> bytes, six.class_types -> type, six.integer_types -> int,
  six.string_types -> str, six.iter*(x) -> x.items()/keys()/values(), six.u(x) -> x,
  six.string_types() -> str.
- Logging -> loguru (LoggingTransformer): "x = logging.getLogger(...)" assignments are dropped;
  "logging.<UPPERCASE>" attributes become string constants; "logging.basicConfig(...)" becomes
  two statements - logger.remove() then logger.add(sys.stderr, format=fmt) where fmt is the
  call's format= keyword value if present else the LOGURU_LOGFORMAT constant
  "{time:YYYY-MM-DD HH:mm:ss.SSS} {level} {file.name}:{line} {message}"; "logger.setLevel(x)"
  becomes logger.add(sys.stderr, level=x).
- os.path -> pathlib (OsPathTransformer): os.path.join(a, ...) -> Path(a).joinpath(...) (single
  argument -> Path(a)); 1-arg os.path.exists/isdir/isfile/islink/dirname/basename ->
  Path(a).exists/is_dir/is_file/is_symlink/parent/name; 1-arg abspath/realpath/expanduser/
  remove/unlink/stat/mkdir -> Path(a).resolve/resolve/expanduser/unlink/unlink/stat/mkdir();
  os.makedirs(a) -> Path(a).mkdir(parents=True); os.path.getsize(a) -> Path(a).stat().st_size;
  os.path.splitext(a)[1] -> Path(a).suffix. When bare_path is set, a bare "path.xxx" name is
  treated like os.path.
- Executor -> Pool (ExecutorTransformer): a single-item "with ProcessPoolExecutor(...) as var:"
  (or ThreadPoolExecutor, by Name or Attribute) becomes "_pool = mp.Pool(MAX_WORKERS)" followed
  by try/.../finally with the body (its "var.map(...)" calls rewritten to
  "_pool.imap_unordered(...)") and the finally running _pool.close() then _pool.join().

FUNCTIONAL REQUIREMENTS - MERGE AND RENDER (render_module)
- merge_modules concatenates module bodies, skipping string-expression statements (docstrings),
  __future__ imports, six imports, logging imports, and "__all__ = ..." assignments.
- render_module first deduplicates identical statements (ast.dump equality, first wins).
  Statements are partitioned into: raw Import/ImportFrom nodes, import blocks (a Try whose body
  is all imports, or an If with no orelse whose body is all imports and whose test mentions
  TYPE_CHECKING), main guards ("if __name__ == '__main__':" exactly), classes, functions, and
  other simple statements. Simple statements referencing any class/function name are "late";
  remaining simple statements are "early", with constant assignments (Assign/AnnAssign whose
  targets are all-uppercase Names) sorted by constant name first. Classes and functions are
  each sorted by name. The whole sequence [early_others, early_consts, classes, funcs, late] is
  then topologically ordered by order_by_dependencies (DFS emitting each statement after the
  statements that define the names its signature/decorators/defaults load; cycle-safe).
- merge_imports rebuilds the raw imports as two groups (stdlib first, then third-party, using
  STDLIB_MODULES = frozenset(sys.stdlib_module_names)): within a group one ast.Import per
  module+asname (sorted), and one ast.ImportFrom per module with sorted (name, asname) pairs;
  any star import collapses that module's aliases to a single "*". Groups render as newline-
  joined text; import blocks render via ast.unparse.
- Separators between rendered chunks: nothing before the first; "\n\n\n" when either the
  previous or current chunk is a def/class/guard; "\n\n" right after the header; otherwise
  "\n". The file ends with exactly one trailing newline.

PUBLIC INTERFACE
- ModuleInfo (dataclass): key: ModuleKey; label: str; package: ModuleKey; tree: ast.Module;
  names: dict[str, tuple[ModuleKey, str]]; modules: dict[str, ModuleKey]; defined: set[str];
  external: set[str].
- Transformer classes (ast.NodeTransformer unless noted): LocalImportResolver(info: ModuleInfo,
  index: dict[ModuleKey, ModuleInfo], root_name: str) with locate(parts: ModuleKey, relative:
  bool) -> ModuleKey | None; NameRewriter(info, infos, final: Renames, rewrite: dict[str, str]);
  SixImportRewriter(); SixTransformer(); OsPathTransformer(bare_path: bool = False);
  ExecutorTransformer(); plus internal _ExecutorMethodRenamer(var: str).
- LoadNames(ast.NodeVisitor): collects ast.Name ids in Load context, visiting only decorators,
  default values and annotations of functions/lambdas (function bodies are not scanned).
- Top-level functions (exact signatures):
  - _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]
  - fail(msg: str) -> NoReturn
  - unique_path(path: Path) -> Path
  - parse_source(src: str, filename: str) -> ast.Module
  - make_info(rel: Path, tree: ast.Module) -> ModuleInfo
  - collect_python_files(root: Path) -> list[Path]
  - load_directory(root: Path) -> list[ModuleInfo]
  - load_merged(path: Path) -> list[ModuleInfo]
  - is_future_import(node: ast.AST) -> bool; is_six_import(node: ast.AST) -> bool;
    is_logging_import(node: ast.AST) -> bool; is_string_expr(node: ast.AST) -> bool
  - strip_docstrings(tree: ast.AST) -> None; inject_standard_imports(module: ast.Module) ->
    ast.Module; fix_empty_bodies(tree: ast.AST) -> None
  - defined_names(node: ast.stmt) -> list[str]; top_level_names(tree: ast.Module) -> set[str];
    bound_import_names(tree: ast.Module) -> set[str]
  - unique_name(base: str, taken: set[str]) -> str; module_prefix(info: ModuleInfo) -> str
  - plan_renames(modules: list[ModuleInfo]) -> Renames
  - resolve_name(infos: dict[ModuleKey, ModuleInfo], key: ModuleKey, name: str, final: Renames,
    seen: set[tuple[ModuleKey, str]] | None = None) -> str | None
  - apply_renames(info: ModuleInfo, infos: dict[ModuleKey, ModuleInfo], final: Renames) -> None
  - apply_transformer(transformer: ast.NodeTransformer, module: ast.Module) -> ast.Module
  - merge_modules(modules: list[ModuleInfo]) -> list[ast.stmt]
  - dependencies(node: ast.stmt) -> set[str]; constant_name(node: ast.stmt) -> str | None;
    is_main_guard(node: ast.stmt) -> bool; is_import_block(node: ast.stmt) -> bool;
    is_stdlib(module: str) -> bool; unique_nodes(body: list[ast.stmt]) -> list[ast.stmt]
  - merge_imports(nodes: Sequence[ast.stmt]) -> list[list[ast.stmt]]
  - order_by_dependencies(items: list[ast.stmt]) -> list[ast.stmt]
  - render_module(body: list[ast.stmt]) -> str
  - refactor(modules: list[ModuleInfo], output: Path, root_name: str) -> None
  - build_parser() -> argparse.ArgumentParser; main(argv: Sequence[str] | None = None) -> int
- Type aliases and constants: ModuleKey = tuple[str, ...]; Renames =
  dict[tuple[ModuleKey, str], str]; FuncNode = ast.FunctionDef | ast.AsyncFunctionDef; FUNC_NODES;
  DEFINITION_NODES; _DEF_NODES; _EXECUTOR_NAMES = {"ProcessPoolExecutor", "ThreadPoolExecutor"};
  _STANDARD_HEADER; SIX_ATTR_MAP; SIX_MOVES_MAP; OSPATH_PROPERTY_MAP; OSPATH_METHOD_MAP;
  OSPATH_MAKEDIRS = "makedirs"; OSPATH_GETSIZE = "getsize"; LOGURU_LOGFORMAT;
  MERGED_FILE_HEADER_RE = re.compile(r"^#\s*File:\s*(.+?)\s*$", re.MULTILINE); STDLIB_MODULES =
  frozenset(getattr(sys, "stdlib_module_names", ())).
- __main__ guard: raise SystemExit(main()).

EDGE CASES & ERROR HANDLING
- All fatal errors go through fail(): loguru error log then SystemExit with the same message.
- Relative imports above the package root, star imports from local modules, and unresolvable
  local imports are dropped with warnings rather than aborting.
- Dotted local "import pkg.mod" without an alias cannot be bound to a single name and is kept as
  a warning.
- Empty function/class bodies (possible after docstring stripping or transformations) get a
  Pass(); dependency cycles in ordering are tolerated (active-set guard).
- Duplicate statements across modules (identical ast.dump) collapse to the first occurrence;
  duplicate definitions with the same name but different bodies get module-prefixed renames.
- Output is never overwritten: unique_path for the target, exclusive "x" open, explicit refusal
  message if that race is lost.
- Fail-safety valve: if the rendered module does not reparse, the raw text is preserved next to
  the output as <stem>.check.py (itself uniquified) before failing.
- No .py inputs, non-.py file arguments, missing paths, and headerless merged files each produce
  their own fail() message listed above.

NON-FUNCTIONAL
- Deterministic: file discovery sorted; imports sorted within stdlib/third-party groups; classes
  and functions sorted by name; dependency traversal sorts dependency names.
- Single output write; all logging to the loguru file sink at DEBUG level with
  LOGURU_LOGFORMAT; progress messages at info, renames at info, per-module detail at debug,
  final result at success.
- Performance: whole trees are held in memory (ast objects per module); the pipeline is linear
  in module count with one full-tree transformer pass per stage.
- Portability: pure Python (ast) plus loguru and the dh helper; sys.stdlib_module_names used
  when available (empty frozenset fallback); the --log-file default and shebang are Termux
  specific."""

from __future__ import annotations
import argparse
import ast
from dataclasses import dataclass, field
from fnmatch import translate
import os
from pathlib import Path
import re
import sys
import time
from typing import TYPE_CHECKING, Any, NoReturn
import warnings

from dh import MAX_WORKERS, atomic_write


if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence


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


LOGURU_LOGFORMAT: str = "{time:YYYY-MM-DD HH:mm:ss.SSS} {level} {file.name}:{line} {message}"
MERGED_FILE_HEADER_RE: re.Pattern[str] = re.compile(r"^#\s*File:\s*(.+?)\s*$", re.MULTILINE)
STDLIB_MODULES: frozenset[str] = frozenset(getattr(sys, "stdlib_module_names", ()))
ModuleKey = tuple[str, ...]
Renames = dict[tuple[ModuleKey, str], str]
FuncNode = ast.FunctionDef | ast.AsyncFunctionDef
FUNC_NODES: tuple[Any, ...] = (ast.FunctionDef, ast.AsyncFunctionDef)
DEFINITION_NODES: tuple[Any, ...] = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_DEF_NODES: tuple[Any, ...] = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_EXECUTOR_NAMES: set[str] = {"ProcessPoolExecutor", "ThreadPoolExecutor"}
_STANDARD_HEADER: list[str] = [
    "import sys",
    "import multiprocessing as mp",
    "from pathlib import Path",
    "from loguru import logger",
]
SIX_ATTR_MAP: dict[str, str] = {
    "text_type": "str",
    "binary_type": "bytes",
    "class_types": "type",
    "integer_types": "int",
    "string_types": "str",
}
SIX_MOVES_MAP: dict[str, str] = {
    "six.moves.urllib.request": "urllib.request",
    "six.moves.urllib.error": "urllib.error",
    "six.moves.urllib.parse": "urllib.parse",
    "six.moves.urllib.response": "urllib.response",
    "six.moves.urllib": "urllib",
    "six.moves.http_client": "http.client",
    "six.moves.cPickle": "pickle",
    "six.moves.copyreg": "copyreg",
    "six.moves.queue": "queue",
    "six.moves.range": "builtins",
    "six.moves.map": "builtins",
    "six.moves.zip": "builtins",
    "six.moves.input": "builtins",
    "six.moves": "builtins",
}
OSPATH_PROPERTY_MAP: dict[str, str] = {
    "exists": "exists",
    "isdir": "is_dir",
    "isfile": "is_file",
    "islink": "is_symlink",
    "dirname": "parent",
    "basename": "name",
}
OSPATH_METHOD_MAP: dict[str, str] = {
    "abspath": "resolve",
    "realpath": "resolve",
    "expanduser": "expanduser",
    "remove": "unlink",
    "unlink": "unlink",
    "stat": "stat",
    "mkdir": "mkdir",
}
OSPATH_MAKEDIRS: str = "makedirs"
OSPATH_GETSIZE: str = "getsize"


@dataclass
class ModuleInfo:
    key: ModuleKey
    label: str
    package: ModuleKey
    tree: ast.Module
    names: dict[str, tuple[ModuleKey, str]] = field(default_factory=dict)
    modules: dict[str, ModuleKey] = field(default_factory=dict)
    defined: set[str] = field(default_factory=set)
    external: set[str] = field(default_factory=set)


class LoadNames(ast.NodeVisitor):
    def __init__(self) -> None:
        self.names: set[str] = set()

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self.names.add(node.id)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.scan_defaults(node.args)

    def visit_FunctionDef(self, node: FuncNode) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        self.scan_defaults(node.args)
        args = node.args
        for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
            if arg is not None and arg.annotation is not None:
                self.visit(arg.annotation)
        if node.returns is not None:
            self.visit(node.returns)

    visit_AsyncFunctionDef = visit_FunctionDef

    def scan_defaults(self, args: ast.arguments) -> None:
        for default in [*args.defaults, *args.kw_defaults]:
            if default is not None:
                self.visit(default)


class LocalImportResolver(ast.NodeTransformer):
    def __init__(self, info: ModuleInfo, index: dict[ModuleKey, ModuleInfo], root_name: str) -> None:
        super().__init__()
        self.info = info
        self.index = index
        self.root_name = root_name

    def locate(self, parts: ModuleKey, relative: bool) -> ModuleKey | None:
        if parts in self.index:
            return parts
        if not relative and self.root_name and parts[:1] == (self.root_name,) and parts[1:] in self.index:
            return parts[1:]
        return None

    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.AST | None:
        from loguru import logger

        tail: ModuleKey = tuple(node.module.split(".")) if node.module else ()
        relative = bool(node.level)
        if relative:
            package = self.info.package
            cut = node.level - 1
            if cut > len(package):
                logger.warning("{}: relative import beyond top level: {}", self.info.label, ast.unparse(node))
                return None
            base: ModuleKey = package[: len(package) - cut] + tail
        else:
            base = tail
        target = self.locate(base, relative)
        subs = {alias.name: self.locate(base + (alias.name,), relative) for alias in node.names}
        if not relative and target is None and all(value is None for value in subs.values()):
            return node
        for alias in node.names:
            local = alias.asname or alias.name
            sub = subs[alias.name]
            if alias.name == "*":
                logger.warning("{}: star import from local module dropped: {}", self.info.label, ast.unparse(node))
            elif sub is not None:
                self.info.modules[local] = sub
            elif target is not None:
                self.info.names[local] = (target, alias.name)
            else:
                logger.warning("{}: unresolved local import {}", self.info.label, ast.unparse(node))
        return None

    def visit_Import(self, node: ast.Import) -> ast.AST | None:
        from loguru import logger

        kept: list[ast.alias] = []
        for alias in node.names:
            parts: ModuleKey = tuple(alias.name.split("."))
            target = self.locate(parts, False)
            if target is None:
                kept.append(alias)
            elif alias.asname:
                self.info.modules[alias.asname] = target
            elif len(parts) == 1:
                self.info.modules[alias.name] = target
            else:
                logger.warning("{}: unsupported dotted local import kept: {}", self.info.label, alias.name)
                kept.append(alias)
        if not kept:
            return None
        node.names = kept
        return node


class NameRewriter(ast.NodeTransformer):
    def __init__(
        self, info: ModuleInfo, infos: dict[ModuleKey, ModuleInfo], final: Renames, rewrite: dict[str, str]
    ) -> None:
        super().__init__()
        self.info = info
        self.infos = infos
        self.final = final
        self.rewrite = rewrite

    def visit_Name(self, node: ast.Name) -> ast.AST:
        new = self.rewrite.get(node.id)
        if new is not None:
            node.id = new
        return node

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        from loguru import logger

        value = node.value
        if isinstance(value, ast.Name) and value.id in self.info.modules and isinstance(node.ctx, ast.Load):
            resolved = resolve_name(self.infos, self.info.modules[value.id], node.attr, self.final)
            if resolved is not None:
                return ast.copy_location(ast.Name(id=resolved, ctx=ast.Load()), node)
            logger.warning("{}: cannot resolve {}.{}", self.info.label, value.id, node.attr)
        self.generic_visit(node)
        return node


class SixImportRewriter(ast.NodeTransformer):
    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.AST | None:
        self.generic_visit(node)
        m = node.module or ""
        if m in SIX_MOVES_MAP:
            mapped = SIX_MOVES_MAP[m]
            if mapped == "builtins":
                return None
            node.module = mapped
            return node
        if m == "six":
            return None
        return node

    def visit_Import(self, node: ast.Import) -> ast.AST | None:
        self.generic_visit(node)
        kept = [a for a in node.names if a.name != "six"]
        if not kept:
            return None
        node.names = kept
        return node


class SixTransformer(ast.NodeTransformer):
    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.value, ast.Name) and node.value.id == "six":
            if node.attr == "PY2":
                return ast.Constant(value=False)
            if node.attr == "PY3":
                return ast.Constant(value=True)
            if node.attr in SIX_ATTR_MAP:
                return ast.Name(id=SIX_ATTR_MAP[node.attr], ctx=node.ctx)
        return node

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        func = node.func
        if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "six"):
            return node
        method = func.attr
        if method in ("iteritems", "iterkeys", "itervalues") and len(node.args) == 1:
            mapped = {"iteritems": "items", "iterkeys": "keys", "itervalues": "values"}[method]
            return ast.Call(func=ast.Attribute(value=node.args[0], attr=mapped, ctx=ast.Load()), args=[], keywords=[])
        if method == "u" and len(node.args) == 1:
            return node.args[0]
        if method == "string_types" and not node.args:
            return ast.Name(id="str", ctx=ast.Load())
        return node


class OsPathTransformer(ast.NodeTransformer):
    def __init__(self, bare_path: bool = False) -> None:
        super().__init__()
        self.bare_path = bare_path

    def _is_ospath(self, node: ast.expr) -> bool:
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id == "os" and node.attr == "path":
                return True
            if self.bare_path and node.value.id == "path":
                return True
        return False

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        func = node.func
        if not isinstance(func, ast.Attribute) or not self._is_ospath(func.value):
            return node
        method = func.attr
        args = node.args
        if method == "join" and len(args) >= 1:
            base = _wrap_path(args[0])
            if len(args) == 1:
                return base
            return ast.Call(
                func=ast.Attribute(value=base, attr="joinpath", ctx=ast.Load()), args=list(args[1:]), keywords=[]
            )
        if method in OSPATH_PROPERTY_MAP and len(args) == 1:
            return ast.Attribute(value=_wrap_path(args[0]), attr=OSPATH_PROPERTY_MAP[method], ctx=ast.Load())
        if method in OSPATH_METHOD_MAP and len(args) == 1:
            return ast.Call(
                func=ast.Attribute(value=_wrap_path(args[0]), attr=OSPATH_METHOD_MAP[method], ctx=ast.Load()),
                args=[],
                keywords=[],
            )
        if method == OSPATH_MAKEDIRS and len(args) == 1:
            return ast.Call(
                func=ast.Attribute(value=_wrap_path(args[0]), attr="mkdir", ctx=ast.Load()),
                args=[],
                keywords=[ast.keyword(arg="parents", value=ast.Constant(value=True))],
            )
        if method == OSPATH_GETSIZE and len(args) == 1:
            stat_call = ast.Call(
                func=ast.Attribute(value=_wrap_path(args[0]), attr="stat", ctx=ast.Load()), args=[], keywords=[]
            )
            return ast.Attribute(value=stat_call, attr="st_size", ctx=ast.Load())
        return node

    def visit_Subscript(self, node: ast.Subscript) -> ast.AST:
        self.generic_visit(node)
        slice_ = node.slice
        if not (isinstance(slice_, ast.Constant) and slice_.value == 1):
            return node
        call = node.value
        if not (isinstance(call, ast.Call) and len(call.args) == 1):
            return node
        if not (
            isinstance(call.func, ast.Attribute) and call.func.attr == "splitext" and self._is_ospath(call.func.value)
        ):
            return node
        return ast.Attribute(value=_wrap_path(call.args[0]), attr="suffix", ctx=ast.Load())


class _ExecutorMethodRenamer(ast.NodeTransformer):
    def __init__(self, var: str) -> None:
        super().__init__()
        self.var = var

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        f = node.func
        if (
            isinstance(f, ast.Attribute)
            and isinstance(f.value, ast.Name)
            and f.value.id == self.var
            and f.attr == "map"
        ):
            f.attr = "imap_unordered"
            f.value = ast.Name(id="_pool", ctx=ast.Load())
        return node


class ExecutorTransformer(ast.NodeTransformer):
    def visit_With(self, node: ast.With) -> ast.AST | list[ast.stmt]:
        self.generic_visit(node)
        if len(node.items) != 1:
            return node
        item = node.items[0]
        ctx = item.context_expr
        if not (isinstance(ctx, ast.Call) and _is_executor_ref(ctx.func)):
            return node
        var = item.optional_vars
        if not isinstance(var, ast.Name):
            return node
        pool_assign = ast.Assign(
            targets=[ast.Name(id="_pool", ctx=ast.Store())],
            value=ast.Call(
                func=ast.Attribute(value=ast.Name(id="mp", ctx=ast.Load()), attr="Pool", ctx=ast.Load()),
                args=[ast.Name(id="MAX_WORKERS", ctx=ast.Load())],
                keywords=[],
            ),
        )
        renamer = _ExecutorMethodRenamer(var.id)
        new_body = [renamer.visit(stmt) for stmt in node.body]
        cleanup: list[ast.stmt] = [
            ast.Expr(
                ast.Call(
                    func=ast.Attribute(value=ast.Name(id="_pool", ctx=ast.Load()), attr="close", ctx=ast.Load()),
                    args=[],
                    keywords=[],
                )
            ),
            ast.Expr(
                ast.Call(
                    func=ast.Attribute(value=ast.Name(id="_pool", ctx=ast.Load()), attr="join", ctx=ast.Load()),
                    args=[],
                    keywords=[],
                )
            ),
        ]
        try_node = ast.Try(body=new_body, handlers=[], orelse=[], finalbody=cleanup)
        return [pool_assign, try_node]


class LoggingTransformer(ast.NodeTransformer):
    def visit_Assign(self, node: ast.Assign) -> ast.AST | None:
        self.generic_visit(node)
        v = node.value
        if (
            isinstance(v, ast.Call)
            and isinstance(v.func, ast.Attribute)
            and isinstance(v.func.value, ast.Name)
            and v.func.value.id == "logging"
            and v.func.attr == "getLogger"
        ):
            return None
        return node

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.value, ast.Name) and node.value.id == "logging" and node.attr.isupper():
            return ast.Constant(value=node.attr)
        return node

    def visit_Expr(self, node: ast.Expr) -> ast.AST | list[ast.stmt]:
        self.generic_visit(node)
        call = node.value
        if not isinstance(call, ast.Call):
            return node
        f = call.func
        if (
            isinstance(f, ast.Attribute)
            and isinstance(f.value, ast.Name)
            and f.value.id == "logging"
            and f.attr == "basicConfig"
        ):
            fmt: ast.expr = ast.Constant(value=LOGURU_LOGFORMAT)
            for kw in call.keywords:
                if kw.arg == "format":
                    fmt = kw.value
                    break
            return [
                ast.Expr(
                    ast.Call(
                        func=ast.Attribute(value=ast.Name(id="logger", ctx=ast.Load()), attr="remove", ctx=ast.Load()),
                        args=[],
                        keywords=[],
                    )
                ),
                ast.Expr(
                    ast.Call(
                        func=ast.Attribute(value=ast.Name(id="logger", ctx=ast.Load()), attr="add", ctx=ast.Load()),
                        args=[ast.Attribute(value=ast.Name(id="sys", ctx=ast.Load()), attr="stderr", ctx=ast.Load())],
                        keywords=[ast.keyword(arg="format", value=fmt)],
                    )
                ),
            ]
        if (
            isinstance(f, ast.Attribute)
            and isinstance(f.value, ast.Name)
            and f.value.id == "logger"
            and f.attr == "setLevel"
            and call.args
        ):
            return ast.Expr(
                ast.Call(
                    func=ast.Attribute(value=ast.Name(id="logger", ctx=ast.Load()), attr="add", ctx=ast.Load()),
                    args=[ast.Attribute(value=ast.Name(id="sys", ctx=ast.Load()), attr="stderr", ctx=ast.Load())],
                    keywords=[ast.keyword(arg="level", value=call.args[0])],
                )
            )
        return node


def fail(msg: str) -> NoReturn:
    from loguru import logger

    logger.error(msg)
    raise SystemExit(msg)


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    counter = 1
    while True:
        candidate = path.with_name(f"{path.stem}_{counter}{path.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def parse_source(src: str, filename: str) -> ast.Module:
    from loguru import logger

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            tree = ast.parse(src, filename=filename)
        except SyntaxError as exc:
            fail(f"Syntax error in {filename}: {exc}")
    for item in caught:
        logger.warning("{}:{} {}", filename, item.lineno, item.message)
    return tree


def make_info(rel: Path, tree: ast.Module) -> ModuleInfo:
    parts = tuple(p for p in rel.with_suffix("").parts if p not in (".", "..", "/", "\\"))
    is_init = bool(parts) and parts[-1] == "__init__"
    key: ModuleKey = parts[:-1] if is_init else parts
    package: ModuleKey = key if is_init else key[:-1]
    return ModuleInfo(key=key, label=rel.as_posix(), package=package, tree=tree)


def collect_python_files(root: Path) -> list[Path]:
    if root.is_file():
        if root.suffix != ".py":
            fail(f"{root} is not a .py file")
        return [root]
    files = [
        p
        for p in _scandir_glob(root, "*.py", recursive=True)
        if "__pycache__" not in p.parts and not any(part.startswith(".") for part in p.relative_to(root).parts)
    ]
    if not files:
        fail(f"No .py files found under {root}")
    return sorted(files)


def load_directory(root: Path) -> list[ModuleInfo]:
    base = root if root.is_dir() else root.parent
    infos: list[ModuleInfo] = []
    for path in collect_python_files(root):
        tree = parse_source(path.read_text(encoding="utf-8"), str(path))
        infos.append(make_info(path.relative_to(base), tree))
    return infos


def load_merged(path: Path) -> list[ModuleInfo]:
    text = path.read_text(encoding="utf-8")
    matches = list(MERGED_FILE_HEADER_RE.finditer(text))
    if not matches:
        fail(f"No '# File: <path>' headers found in {path}; use directory mode for loose .py files.")
    infos: list[ModuleInfo] = []
    for i, m in enumerate(matches):
        header = m.group(1)
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[m.end() : end]
        if body.startswith("\r\n"):
            body = body[2:]
        elif body.startswith("\n"):
            body = body[1:]
        infos.append(make_info(Path(header), parse_source(body, f"{path}:{header}")))
    return infos


def is_future_import(node: ast.AST) -> bool:
    return isinstance(node, ast.ImportFrom) and node.module == "__future__"


def is_six_import(node: ast.AST) -> bool:
    if isinstance(node, ast.Import):
        return any(a.name == "six" or a.name.startswith("six.") for a in node.names)
    if isinstance(node, ast.ImportFrom):
        m = node.module or ""
        return m == "six" or m.startswith("six.")
    return False


def is_logging_import(node: ast.AST) -> bool:
    if isinstance(node, ast.Import):
        return any(a.name == "logging" for a in node.names)
    if isinstance(node, ast.ImportFrom):
        m = node.module or ""
        return m == "logging" or m.startswith("logging.")
    return False


def is_string_expr(node: ast.AST) -> bool:
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)


def _is_named_assign(node: ast.AST, name: str) -> bool:
    return (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == name
    )


def _make_assign(name: str, value: ast.expr) -> ast.Assign:
    return ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())], value=value)


def _wrap_path(arg: ast.expr) -> ast.Call:
    return ast.Call(func=ast.Name(id="Path", ctx=ast.Load()), args=[arg], keywords=[])


def _is_executor_ref(node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return node.id in _EXECUTOR_NAMES
    if isinstance(node, ast.Attribute):
        return node.attr in _EXECUTOR_NAMES
    return False


def _module_imports_path_bare(module: ast.Module) -> bool:
    for node in module.body:
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            for a in node.names:
                if a.name == "path":
                    return True
    return False


def strip_docstrings(tree: ast.AST) -> None:
    for node in ast.walk(tree):
        if isinstance(node, _DEF_NODES):
            body = getattr(node, "body", None)
            if not body:
                continue
            first = body[0]
            if is_string_expr(first):
                node.body = body[1:] or [ast.Pass()]


def inject_standard_imports(module: ast.Module) -> ast.Module:
    prefix: list[ast.stmt] = []
    for line in _STANDARD_HEADER:
        prefix.extend(ast.parse(line).body)
    module.body = prefix + module.body
    return module


def fix_empty_bodies(tree: ast.AST) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Module):
            continue
        body = getattr(node, "body", None)
        if isinstance(body, list) and not body:
            body.append(ast.Pass())


def defined_names(node: ast.stmt) -> list[str]:
    if isinstance(node, DEFINITION_NODES):
        return [node.name]
    names: list[str] = []
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
            names.append(child.id)
    return names


def top_level_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        names.update(defined_names(node))
    return names


def bound_import_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names.add(alias.asname or alias.name)
    return names


def unique_name(base: str, taken: set[str]) -> str:
    candidate = base
    counter = 2
    while candidate in taken:
        candidate = f"{base}_{counter}"
        counter += 1
    taken.add(candidate)
    return candidate


def module_prefix(info: ModuleInfo) -> str:
    raw = info.key[-1] if info.key else "root"
    return re.sub(r"\W+", "_", raw).strip("_") or "mod"


def plan_renames(modules: list[ModuleInfo]) -> Renames:
    from loguru import logger

    groups: dict[str, list[tuple[ModuleInfo, ast.stmt]]] = {}
    taken: set[str] = set()
    for info in modules:
        taken |= info.defined | info.external
        for node in info.tree.body:
            if isinstance(node, DEFINITION_NODES):
                groups.setdefault(node.name, []).append((info, node))
    final: Renames = {}
    for name, entries in groups.items():
        first_info, first_node = entries[0]
        first_dump = ast.dump(first_node)
        for info, node in entries[1:]:
            if info is first_info or ast.dump(node) == first_dump or (info.key, name) in final:
                continue
            base = f"{module_prefix(info)}_{name.lstrip('_')}"
            if name.startswith("_"):
                base = f"_{base}"
            new_name = unique_name(base, taken)
            final[(info.key, name)] = new_name
            logger.info("Renamed {}: {} -> {}", info.label, name, new_name)
    return final


def resolve_name(
    infos: dict[ModuleKey, ModuleInfo],
    key: ModuleKey,
    name: str,
    final: Renames,
    seen: set[tuple[ModuleKey, str]] | None = None,
) -> str | None:
    info = infos.get(key)
    if info is None:
        return None
    ident = (key, name)
    if ident in final:
        return final[ident]
    if name in info.defined or name in info.external:
        return name
    visited = seen if seen is not None else set()
    if ident in visited:
        return None
    visited.add(ident)
    target = info.names.get(name)
    if target is None:
        return None
    return resolve_name(infos, target[0], target[1], final, visited)


def apply_renames(info: ModuleInfo, infos: dict[ModuleKey, ModuleInfo], final: Renames) -> None:
    from loguru import logger

    rewrite: dict[str, str] = {}
    for node in info.tree.body:
        if isinstance(node, DEFINITION_NODES):
            new = final.get((info.key, node.name))
            if new is not None:
                rewrite[node.name] = new
                node.name = new
    for alias, (target_key, target_name) in info.names.items():
        resolved = resolve_name(infos, target_key, target_name, final)
        if resolved is None:
            logger.warning("{}: cannot resolve imported name {} ({})", info.label, alias, target_name)
        elif resolved != alias:
            rewrite[alias] = resolved
    if rewrite or info.modules:
        info.tree = apply_transformer(NameRewriter(info, infos, final, rewrite), info.tree)


def apply_transformer(transformer: ast.NodeTransformer, module: ast.Module) -> ast.Module:
    result = transformer.visit(module)
    if not isinstance(result, ast.Module):
        fail(f"{type(transformer).__name__} did not return a module")
    return result


def merge_modules(modules: list[ModuleInfo]) -> list[ast.stmt]:
    merged: list[ast.stmt] = []
    for info in modules:
        for node in info.tree.body:
            if (
                is_string_expr(node)
                or is_future_import(node)
                or is_six_import(node)
                or is_logging_import(node)
                or _is_named_assign(node, "__all__")
            ):
                continue
            merged.append(node)
    return merged


def dependencies(node: ast.stmt) -> set[str]:
    visitor = LoadNames()
    visitor.visit(node)
    return visitor.names


def constant_name(node: ast.stmt) -> str | None:
    if (
        isinstance(node, ast.Assign)
        and node.targets
        and all(isinstance(t, ast.Name) and t.id.isupper() for t in node.targets)
    ):
        first = node.targets[0]
        if isinstance(first, ast.Name):
            return first.id
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id.isupper():
        return node.target.id
    return None


def is_main_guard(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name)
        and node.test.left.id == "__name__"
        and len(node.test.ops) == 1
        and isinstance(node.test.ops[0], ast.Eq)
        and len(node.test.comparators) == 1
        and isinstance(node.test.comparators[0], ast.Constant)
        and node.test.comparators[0].value == "__main__"
    )


def is_import_block(node: ast.stmt) -> bool:
    if isinstance(node, ast.Try):
        return bool(node.body) and all(isinstance(n, (ast.Import, ast.ImportFrom)) for n in node.body)
    if isinstance(node, ast.If):
        return (
            bool(node.body)
            and not node.orelse
            and all(isinstance(n, (ast.Import, ast.ImportFrom)) for n in node.body)
            and "TYPE_CHECKING" in ast.dump(node.test)
        )
    return False


def is_stdlib(module: str) -> bool:
    return module.split(".", maxsplit=1)[0] in STDLIB_MODULES


def unique_nodes(body: list[ast.stmt]) -> list[ast.stmt]:
    seen: set[str] = set()
    result: list[ast.stmt] = []
    for node in body:
        signature = ast.dump(node)
        if signature in seen:
            continue
        seen.add(signature)
        result.append(node)
    return result


def merge_imports(nodes: Sequence[ast.stmt]) -> list[list[ast.stmt]]:
    plain: dict[str, set[str | None]] = {}
    froms: dict[str, set[tuple[str, str | None]]] = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                plain.setdefault(alias.name, set()).add(alias.asname)
        elif isinstance(node, ast.ImportFrom):
            froms.setdefault(node.module or "", set()).update((a.name, a.asname) for a in node.names)
    groups: list[list[ast.stmt]] = []
    for stdlib in (True, False):
        group: list[ast.stmt] = []
        for name in sorted(plain):
            if is_stdlib(name) is stdlib:
                for asname in sorted(plain[name], key=lambda value: value or ""):
                    group.append(ast.Import(names=[ast.alias(name=name, asname=asname)]))
        for module in sorted(froms):
            if is_stdlib(module) is stdlib:
                entries = froms[module]
                if any(entry_name == "*" for entry_name, _ in entries):
                    aliases = [ast.alias(name="*")]
                else:
                    aliases = [
                        ast.alias(name=entry_name, asname=entry_as)
                        for entry_name, entry_as in sorted(entries, key=lambda item: (item[0], item[1] or ""))
                    ]
                group.append(ast.ImportFrom(module=module, names=aliases, level=0))
        if group:
            groups.append(group)
    return groups


def order_by_dependencies(items: list[ast.stmt]) -> list[ast.stmt]:
    owners: dict[str, ast.stmt] = {}
    for item in items:
        for name in defined_names(item):
            owners.setdefault(name, item)
    deps = {id(item): dependencies(item) for item in items}
    done: set[int] = set()
    active: set[int] = set()
    ordered: list[ast.stmt] = []

    def emit(item: ast.stmt) -> None:
        if id(item) in done or id(item) in active:
            return
        active.add(id(item))
        for name in sorted(deps[id(item)]):
            owner = owners.get(name)
            if owner is not None and owner is not item:
                emit(owner)
        active.discard(id(item))
        done.add(id(item))
        ordered.append(item)

    for item in items:
        emit(item)
    return ordered


def render_module(body: list[ast.stmt]) -> str:
    unique = unique_nodes(body)
    import_nodes = [n for n in unique if isinstance(n, (ast.Import, ast.ImportFrom))]
    import_blocks = [n for n in unique if is_import_block(n)]
    guards = [n for n in unique if is_main_guard(n)]
    skipped = {id(n) for n in (*import_nodes, *import_blocks, *guards)}
    rest = [n for n in unique if id(n) not in skipped]
    classes = [n for n in rest if isinstance(n, ast.ClassDef)]
    funcs = [n for n in rest if isinstance(n, FUNC_NODES)]
    simple = [n for n in rest if not isinstance(n, DEFINITION_NODES)]
    callables = {n.name for n in (*classes, *funcs)}
    late_ids = {id(n) for n in simple if dependencies(n) & callables}
    late = [n for n in simple if id(n) in late_ids]
    early = [n for n in simple if id(n) not in late_ids]
    early_consts = sorted((n for n in early if constant_name(n) is not None), key=lambda n: constant_name(n) or "")
    early_others = [n for n in early if constant_name(n) is None]
    classes.sort(key=lambda n: n.name)
    funcs.sort(key=lambda n: n.name)
    ordered = order_by_dependencies([*early_others, *early_consts, *classes, *funcs, *late])
    header_parts = ["\n".join(ast.unparse(n) for n in group) for group in merge_imports(import_nodes)]
    header_parts.extend(ast.unparse(n) for n in import_blocks)
    chunks: list[tuple[str, str]] = []
    if header_parts:
        chunks.append(("header", "\n\n".join(header_parts)))
    for node in [*ordered, *guards]:
        kind = "def" if isinstance(node, DEFINITION_NODES) or is_main_guard(node) else "stmt"
        chunks.append((kind, ast.unparse(node)))
    out = ""
    previous: str | None = None
    for kind, text in chunks:
        if previous is None:
            separator = ""
        elif "def" in (previous, kind):
            separator = "\n\n\n"
        elif previous == "header":
            separator = "\n\n"
        else:
            separator = "\n"
        out += separator + text
        previous = kind
    return out + "\n"


def refactor(modules: list[ModuleInfo], output: Path, root_name: str) -> None:
    from loguru import logger

    started = time.perf_counter()
    logger.info("Merging {} module(s) into {}", len(modules), output)
    index: dict[ModuleKey, ModuleInfo] = {info.key: info for info in modules}
    for info in modules:
        logger.debug("Module {} -> {}", info.label, ".".join(info.key) or "<root>")
        info.tree = apply_transformer(LocalImportResolver(info, index, root_name), info.tree)
        fix_empty_bodies(info.tree)
        info.defined = top_level_names(info.tree)
        info.external = bound_import_names(info.tree)
    final = plan_renames(modules)
    for info in modules:
        apply_renames(info, index, final)
    module = ast.Module(body=merge_modules(modules), type_ignores=[])
    bare_path = _module_imports_path_bare(module)
    for transformer in (SixImportRewriter(), SixTransformer(), LoggingTransformer()):
        module = apply_transformer(transformer, module)
    module = apply_transformer(OsPathTransformer(bare_path=bare_path), module)
    module = apply_transformer(ExecutorTransformer(), module)
    module.body = [n for n in module.body if not _is_named_assign(n, "MAX_WORKERS")]
    module.body.insert(0, _make_assign("MAX_WORKERS", ast.Constant(value=MAX_WORKERS)))
    module = inject_standard_imports(module)
    strip_docstrings(module)
    ast.fix_missing_locations(module)
    src = render_module(module.body)
    try:
        ast.parse(src)
    except SyntaxError as exc:
        check_path = unique_path(output.with_suffix(".check.py"))
        atomic_write(check_path, src, encoding="utf-8")
        fail(f"Generated code failed to parse: {exc}. Partial output written to {check_path}")
    try:
        with output.open("x", encoding="utf-8") as handle:
            handle.write(src)
    except FileExistsError:
        fail(f"Refusing to overwrite existing file {output}")
    logger.success("Wrote {} ({} bytes) in {:.2f}s", output, output.stat().st_size, time.perf_counter() - started)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Consolidate a multi-file Python package into one module.")
    parser.add_argument(
        "input", nargs="?", type=Path, default=None, help="package directory or .py file (default: current directory)"
    )
    parser.add_argument(
        "-f",
        "--merged-file",
        type=Path,
        default=None,
        help="read source from a single merged file containing '# File: <path>' section headers",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="output file (default: <current folder name>.py in cwd; never overwrites, adds _1, _2, ...)",
    )
    parser.add_argument(
        "-l",
        "--log-file",
        type=Path,
        default=Path("/data/data/com.termux/files/home/tmp/apps/consolidate.log"),
        help="loguru log file (default: next to the output file with .log suffix)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    from loguru import logger

    parser = build_parser()
    args = parser.parse_args(argv)
    if args.merged_file is not None and args.input is not None:
        parser.error("Provide either a positional INPUT or -f/--merged-file, not both")
    cwd = Path.cwd()
    requested: Path = args.output if args.output is not None else cwd / f"{cwd.name or 'merged'}.py"
    output = unique_path(requested)
    log_path: Path = args.log_file if args.log_file is not None else output.with_suffix(".log")
    logger.remove()
    logger.add(log_path, format=LOGURU_LOGFORMAT, level="DEBUG", encoding="utf-8")
    if output != requested:
        logger.info("{} already exists; using {}", requested, output)
    root_name = ""
    if args.merged_file is not None:
        merged_path: Path = args.merged_file
        if not merged_path.exists():
            fail(f"{merged_path} does not exist")
        if not merged_path.is_file():
            fail(f"{merged_path} is not a file")
        modules = load_merged(merged_path)
    else:
        input_path: Path = args.input if args.input is not None else Path()
        if not input_path.exists():
            fail(f"{input_path} does not exist")
        modules = load_directory(input_path)
        if input_path.is_dir():
            root_name = input_path.resolve().name
    refactor(modules, output, root_name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
