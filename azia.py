#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: azia.py - pkgsingle, flatten a Python package into one .py file.

PURPOSE & SCOPE
- Implement azia.py, a stdlib-only Python 3.11+ tool published under the prog name
  "pkgsingle" (description "Consolidate a Python package into one .py file.",
  __version__ = "1.0.0") that consolidates a multi-module package directory into a
  single importable .py file. Two strategies: flatten (default; real AST merge into
  one namespace with scope-aware collision renaming, import-execution-order
  emission, hoisted external imports, embedded data files, lazy sys.modules
  proxies) and bundle (verbatim embed of every file plus a tiny extractor that
  unpacks to a temp dir). Extras: merged-file input, docstring stripping, six and
  os.path modernization passes, and a subprocess-based verify mode.

FUNCTIONAL REQUIREMENTS - CLI
- main(argv: list[str] | None = None) -> int builds the parser:
  - package: nargs="?", type=Path, help "package directory (contains __init__.py)".
  - -f/--merged-file (type=Path, "read '# File: <path>' sectioned dump instead");
    -o/--output (type=Path, "output file (default: ./output/<pkg>.py)"); -b/
    --bundle ("verbatim embed + extractor instead of flattening"); -s/--strip
    ("(bundle) re-emit sources through ast (drops comments)"); -n/--no-docstrings;
    -m/--modernize (metavar="PASSES", "comma list: six,ospath"); -e/
    --exclude-tests; -N/--no-data ("do not embed non-.py files"); -v/--verify
    ("import original and result in fresh processes and compare"); -F/--force
    ("overwrite an existing output file"); -S/--stdout; -q/--quiet; -V/--version
    (action="version", version=f"pkgsingle {__version__}").
- warn(msg) collects into a list and prints "warning: {msg}" to stderr unless
  --quiet; all diagnostics go to stderr, generated code to stdout/file.
- Root selection: -f wins (load_merged), else package.resolve(); neither ->
  ap.error("give a PACKAGE directory or -f MERGED_FILE"). The root must contain
  __init__.py; otherwise, when it is a directory containing exactly one non-hidden
  non-SKIP_DIRS child package, descend into that child, else raise Error f"{root}
  is not a package (no __init__.py); pass the package directory itself". The final
  directory name must be an identifier (Error f"package directory name {name!r}
  is not a valid identifier").
- discover(root, args.exclude_tests, warn); --no-data drops embedded data;
  root.name missing from mods -> Error "no __init__.py module found".
- opts dict: {"strip": args.strip, "strip_docstrings": args.no_docstrings};
  --modernize adds opts["transform"] = make_modernizer(args.modernize).
- Output text: --bundle -> build_bundle(...), else Flattener(...).build(); always
  syntax-checked with compile(text, f"{root.name}.py", "exec") before anything is
  written. Error -> "error: {exc}" on stderr, exit 2.
- --stdout writes the text and exits 0. Otherwise out = (args.output or
  Path("output") / f"{root.name}.py").resolve(); an existing target without
  --force -> "error: {out} exists (use --force)" and 2; write atomically (tmp
  sibling named out.name + ".tmp", then os.replace) after mkdir(parents=True);
  print f"wrote {out} ({len(text):,} bytes, {len(mods)} modules, {len(data)} data
  files, {len(warnings)} warnings)" to stderr.
- --verify runs verify(root, out): False or Error -> "verify failed: {exc}" and 1.
  Success returns 0. Guard: if __name__ == "__main__": raise SystemExit(main()).

PUBLIC INTERFACE - DISCOVERY AND INPUT
- try-import tomllib at module import (None on ImportError); STDLIB =
  frozenset(getattr(sys, "stdlib_module_names", ()))); BUILTINS =
  frozenset(dir(builtins)); SKIP_DIRS = {__pycache__, .git, .hg, .svn, .tox, .nox,
  .venv, venv, env, build, dist, node_modules, .mypy_cache, .pytest_cache,
  .ruff_cache, .eggs}; TEST_DIRS = {tests, test}; class Error(Exception).
- @dataclass class Mod: name: str; rel: str; is_pkg: bool; src: str; tree:
  ast.Module | None = None.
- def read_py(path: Path) -> str: tokenize.open (PEP 263 encoding aware) + read.
- def discover(root: Path, exclude_tests: bool, warn) -> tuple[dict[str, Mod],
  dict[str, bytes]]: walk root recursively (sorted), keeping regular non-symlink
  files; skip paths whose parent components are in SKIP_DIRS, end with .egg-info/
  .dist-info, or start with "."; with exclude_tests also skip TEST_DIRS parents,
  test_* names and conftest.py; never take .pyc/.pyo/.pyi, dotfiles or py.typed;
  .py files become modules named pkg + dotted stem (__init__.py means the package
  itself; non-identifier stems warn "skipping non-importable file {rel}"); every
  other file becomes a data blob keyed by its /-joined relative path.
- def load_merged(path: Path) -> Path: split a merged dump on headers matching the
  regex ^#[ \t]*File:[ \t]*(.+?)[ \t]*$ (MULTILINE); no headers -> Error "no
  '# File: <path>' headers found in merged file"; each section body loses one
  leading newline and is written under a mkdtemp(prefix="pkgsingle_merged_")
  directory; when all entries share one top directory that contains __init__.py
  the package root is tmp/top, else tmp/<ident(stem) or "merged">; return the
  package root path.
- def console_scripts(root: Path, pkg: str) -> list[tuple[str, str, str]]: scan
  root.parent and root.parent.parent for pyproject.toml (project.scripts and
  tool.poetry.scripts via tomllib when importable) and setup.cfg
  ([options.entry_points] console_scripts); keep (name, module, func) triples
  whose module is the package or a submodule and whose func (":" target, "[...]"
  and attribute suffixes stripped) is non-empty.

PUBLIC INTERFACE - AST HELPERS AND REWRITER
- def ident(text: str) -> str: \W runs to "_", fallback "x", "_" prefix when it
  starts with a digit.
- def is_docstring(st) -> bool (Expr of str Constant); def is_main_guard(st) ->
  bool (If comparing __name__ == "__main__" in either order).
- def all_arg_names(a: ast.arguments) -> set[str]: posonly + args + kwonly +
  vararg + kwarg names.
- def alias_locals(imp) -> set[str]: asname or first dotted segment, "*" skipped.
- def walk_scope(stmts) -> (names, imps, glob, nonl): names bound directly in one
  scope - Name Store/Del, def/class names, except-handler names, match
  capture/rest names, walrus targets inside comprehensions - while skipping
  nested function/class/lambda scopes; imports returned separately; global and
  nonlocal declarations collected.
- def imports_outside_functions(stmt): all Import/ImportFrom nodes not nested in
  function/async-function/lambda bodies, in source order.
- def fix_empty(tree): append ast.Pass() to every empty body list; def norm(res):
  None -> [], list passthrough, single value wrapped; def name_node(n, store=False)
  -> ast.Name.
- class Rewriter(ast.NodeTransformer), constructed Rewriter(C: "Flattener", mk:
  str): rewrites one module's statements into the flat namespace. Scope stack of
  (kind, names) covering functions (bindings + args + nonlocals minus globals),
  classes (bindings only), lambdas (args) and comprehensions (targets); shadowed()
  consults it (class scopes invisible except the innermost). Top-level def/class
  and module-level except names are renamed through C.final; global statements are
  rewritten through C.final. visit_Name: shadowed names untouched; Store/Del
  renamed via final; __name__ becomes the module-key constant unless keep_name or
  the root module; __file__ becomes a call _module_file(<rel>) when data files are
  embedded, else warns once f"{mk}: uses __file__, which now points at the
  consolidated file (try --bundle)"; internal references resolve to flattened
  variables ("def" targets) or module proxies; external renames via C.ext_rename.
  visit_Attribute rewrites pkg.sub.attr chains whose base resolves to an internal
  module. visit_Import/visit_ImportFrom drop top-level imports (they are hoisted
  into the header), convert nested internal imports into assignments from module
  proxy variables, keep nested external imports (renaming unaliased first
  segments), drop __future__ imports, and warn once on nested star imports
  ("star import inside a function/class cannot be flattened").
- def strip_docstrings(tree): drop the first statement of every function/class
  body when it is a docstring (module docstrings handled elsewhere).

PUBLIC INTERFACE - FLATTENER
- @dataclass class Info: mod: Mod; defs: dict; imports: dict; stars: list; hoist:
  list; top_ids: set; future: set (field defaults via field(default_factory=...)).
- class Flattener with __init__(self, root: Path, mods, data, opts, warn): pkg =
  root = root.name; main_key = f"{pkg}.__main__"; state dicts info/final/
  ext_rename/ns_var/owner/used plus root_all, root_all_bad, entry, items,
  _warned. Key methods:
  - warn_once(msg); is_internal(dotted); from_base(mk, node) (relative import
    level resolution against the module path; absolute imports flagged internal
    when the module is the package or a submodule); short(mk) (identifier built
    from the sub-package path with __main__ -> main, "root" for the package);
    unique(base) (suffix _2, _3, ... on collision).
  - analyze(): ast.parse every module (SyntaxError -> Error f"syntax error in
    {m.rel}: {exc}"); record top-level bindings, import registrations and hoists.
  - resolve(m, name, seen=None, allow_sub=False) -> ("def", flat_name) | ("mod",
    module_key) | None: transitive resolution through import chains (cycle-safe
    via seen), star imports, and optional submodule lookup.
  - allocate(): reserve the runtime names (sys, types, _LazyModule, get_resource,
    list_resources, resource_path, _module_file, _materialize, _RES_TEXT, _RES_BIN,
    _ROOT_CHILDREN, _NS_ALL, _res_dir, _b64, _os); allocate hoisted external
    imports (identical imports shared, conflicts renamed via ext_rename to unique
    f"{local}_{short(mk)}"); then per module, keep each top-level name when it is
    free and not a non-root dunder and not a builtin, else rename to
    f"{lead}{short(mk)}_{name.lstrip('_')}" (leading underscores preserved);
    finally ns_var[mk] = unique("_m_" + ("root" for the package else short(mk))).
  - process(): per module, drop the leading docstring, rewrite statements; __all__
    statements (is_all_stmt: assignments/augments to __all__ or __all__.
    extend/append calls) are captured (capture_all literal-evaluates string
    lists on the root module, marking dynamic ones bad); if __name__ == "__main__"
    guards and executable statements of the __main__ module are routed to the
    entry list with __name__ preserved; everything else becomes (deps, nodes)
    items where stmt_deps extracts internal import dependencies.
  - emission_order(): depth-first walk from the package module (parents before
    children, dependency modules emitted before the statements needing them),
    then any remaining modules alphabetically with __main__ last, producing
    (module_key, statements) chunks.
  - header_imports(): the merged hoisted external imports as three sorted groups
    - from __future__ import ..., stdlib, third-party - with star imports kept
    verbatim ("from X import *") and renamed aliases rendered with " as ".
  - resources_code(): when data files exist, emit the runtime helpers - imports
    base64 as _b64 and os as _os, dicts _RES_TEXT (utf-8 text without NUL bytes)
    and _RES_BIN (base64), _res_dir = None, list_resources() (sorted union),
    get_resource(name, encoding=None) (str for text, bytes for binary, encoding
    converts), _materialize() (mkdtemp(prefix="pkgsingle_"), atexit rmtree,
    writes every resource), _module_file(rel) and resource_path(name).
  - ns_code(): the _LazyModule(types.ModuleType) proxy class (__getattr__ over a
    name map and child-module map, __dir__, __path__ = [] for packages) plus one
    assignment per module binding its proxy variable.
  - tail_code(): public API - exports from the root __all__ when statically
    known, else public_names(root) plus star-import publics; unresolved entries
    are dropped with a warning unless they are hoisted imports; renamed exports
    get alias assignments; emit "__all__ = " + repr(exports), a _ROOT_CHILDREN
    map of direct submodules, module-level __getattr__/__dir__, and an
    "if __name__ == <pkg>:" block registering every proxy in sys.modules via
    setdefault.
  - entry_text() -> (banner, nodes) | None: prefer the __main__ module's entry
    statements, then the root module's, then a console script (emitted as
    "raise SystemExit(<flat func>())"), then other modules' guards (warning
    "several modules have '__main__' guards; using {first}"); the nodes are
    wrapped in an if __name__ == "__main__" test; banner is the line
    "# entry point: {pick}".
  - build() -> str: analyze, allocate, process, emission_order, entry_text; keeps
    the root module docstring; warns "some modules use __future__ imports and
    some do not; applied to the whole file now" on mixed usage; assembles via
    _assemble.
  - _assemble: unparse each part through ast.unparse after applying optional
    docstring stripping and the transform, fix_empty and fix_missing_locations;
    parts in order: root docstring (or the fallback docstring text "Single-file
    build of ``{pkg}`` (generated by pkgsingle)."), import header groups, a
    "# ---- runtime helpers ----" banner plus ns_code, optionally a
    "# ---- embedded data files ----" banner plus resources_code, one
    "# ---- {pkg}/{rel} ----" banner per chunk, a "# ---- public API ----" banner
    plus tail_code, and the entry block; join non-empty parts with blank-line
    runs of three newlines and end with one newline. When a transform introduced
    Path( usages but no "from pathlib import ... Path" line exists, insert
    "from pathlib import Path" before the first "import sys" line.

PUBLIC INTERFACE - MODERNIZERS, BUNDLE, VERIFY
- def make_modernizer(passes: str) -> Callable[..., Any]: comma-separated pass
  names restricted to "six" and "ospath" (unknown -> Error f"unknown modernize
  pass {bad}; valid: six, ospath"); the returned transform runs OsPath first,
  then SixUse after SixImports.
- class SixImports(ast.NodeTransformer): rewrites six.moves.* imports per
  SIX_MOVES (six.moves.urllib.request -> urllib.request, ... , builtins-valued
  targets dropped); drops "import six" and "from six import ...".
- class SixUse(ast.NodeTransformer): six.PY2/six.PY3 -> bool constants; six.
  text_type/binary_type/class_types/integer_types/string_types -> str/bytes/type/
  int/str; six.iteritems/iterkeys/itervalues(x) -> x.items()/keys()/values();
  six.u(x) -> x.
- class OsPath(ast.NodeTransformer): os.path.join(a, b, ...) -> Path(a).
  joinpath(b, ...); single-argument os.path.X(a) rewritten per OSP_PROP
  {dirname -> parent, basename -> name} and OSP_METH {exists, isdir -> is_dir,
  isfile -> is_file, islink -> is_symlink, abspath/realpath -> resolve,
  expanduser, remove/unlink -> unlink, stat, mkdir}; os.makedirs(a) ->
  Path(a).mkdir(parents=True); os.path.getsize(a) -> Path(a).stat().st_size;
  calls with keywords or starred arguments are left alone.
- BUNDLE_TEMPLATE: a module-level template string (placeholders @@NAME@@,
  @@ENTRY@@, @@FILES@@) whose runtime extracts the embedded files into a
  mkdtemp(prefix="pkgsingle-") directory (atexit rmtree), loads the package via
  importlib.util.spec_from_file_location on its __init__.py; run as __main__ (or
  __mp_main__) it inserts the temp root on sys.path and either runpy-runs the
  package (entry ("main",)), calls the console-script function (entry ("func",
  module, func)), or raises SystemExit("package " + name + " has no __main__.py
  or console script"); imported under its own name it loads into sys.modules
  (with an alias when imported under a different name).
- def build_bundle(root: Path, mods, data, opts, warn) -> str: files dict maps
  each module's relative path to ("t", src) - re-emitted through ast.unparse
  when opts["strip"] (applying strip_docstrings and the transform first) - and
  each data file to ("t", utf-8 text without NULs) or ("b", base64); missing
  __init__.py -> Error "package has no __init__.py"; entry ("main",) when
  __main__.py is embedded, else the first console script as ("func", module,
  func), else None; the output is repr(root docstring) or the fallback text
  "Bundle of package.", a comment line "# Generated by pkgsingle --bundle
  (verbatim embed of {n} modules, {m} data files)", then the template with the
  placeholders substituted (files rendered as sorted repr pairs).
- PROBE: a constant probe script executed as "python -c PROBE <pkg> [names...]":
  imports the module and prints a JSON object mapping each requested (or all
  public) name to "module", the value's type name, "MISSING" (AttributeError) or
  "ERR:" + exception type name.
- def verify(root: Path, out: Path) -> bool: stage out as {pkg}.py inside a
  TemporaryDirectory; run the probe twice via subprocess (sys.executable,
  PYTHONPATH set, cwd the temp dir, capture_output, text, timeout 120) - once
  against the original package parent, once against the stage dir passing the
  original's names; import failure -> Error f"import of {pkg} failed from
  {path}:\n{last 1500 chars of stderr}"; compare the kind dicts; print
  "verify: {n} public names compared", per-mismatch "verify: MISMATCH {k}:
  original={a} consolidated={b}" and the all-clear "verify: OK (all public names
  present with the same kinds)" to stderr; return whether all kinds matched.
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: os.scandir-based drop-in for Path.glob/rglob with identical
  pattern semantics (*, ?, [...], whole-component **, dotfiles matched, no
  descent into symlinked dirs); NotImplementedError for patterns starting with
  "/", ValueError for an empty non-recursive pattern or "**" inside a component;
  yields nothing when root is not a directory.

ARCHITECTURE & ALGORITHMS
- Imports: argparse, ast, base64, builtins, configparser, json, os, re, sys,
  tokenize, dataclasses (dataclass, field), fnmatch.translate, pathlib.Path,
  typing (TYPE_CHECKING, Any, Callable, Iterable, Sequence), plus the guarded
  tomllib import. Subprocess/tempfile/importlib are imported lazily where used.
- Flatten pipeline: discover -> parse (analyze) -> allocate names -> rewrite
  (process) -> order (dependency-aware DFS) -> assemble (unparse). Circular and
  partially-initialized imports keep working because modules are emitted in true
  import-execution order with statement-level dependency splitting.
- The generated file: module docstring, __future__/stdlib/third-party import
  groups, lazy-module proxies, optional embedded resources, per-module code
  blocks, the public API tail and the __main__ entry, so "import pkg" and "import
  pkg.sub" both keep working.
- Collision policy: names stay when globally unique; otherwise they get a
  module-derived prefix; reserved runtime names never collide.
- Bundle pipeline: verbatim embed (optionally ast re-emitted) + extractor; keeps
  comments, dynamic imports, __file__ and plugin discovery intact.

EDGE CASES & ERROR HANDLING
- Syntax errors in any module raise Error "syntax error in {rel}: {exc}" (exit 2).
- Non-identifier file stems, relative imports beyond the package, unresolvable
  names/imports and dynamic __all__ each produce one-shot warnings and are
  skipped/handled gracefully; only structural problems raise Error.
- Output collision without --force is a hard error; writes are atomic (tmp +
  os.replace).
- --verify runs in isolated subprocesses with a 120 s timeout; any mismatch or
  import failure exits 1.
- Data files that are not utf-8 (or contain NUL) are embedded base64; text files
  are embedded as plain strings.
- Only Error is caught by main; unexpected exceptions surface as tracebacks.

NON-FUNCTIONAL
- Deterministic output: sorted discovery, deterministic emission and naming.
- Comments are not preserved in flatten mode (ast.unparse); docstrings are,
  unless --no-docstrings.
- Stdlib-only implementation; tomllib used when present (Python 3.11+ has it).
- Exit codes: 0 success, 2 usage/package errors, 1 verification failure."""

from __future__ import annotations
import argparse
import ast
import base64
import builtins
import configparser
from dataclasses import dataclass, field
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import sys
import tokenize
from typing import TYPE_CHECKING, Any, Callable, Iterable, Sequence


if TYPE_CHECKING:
    from collections.abc import Iterator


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


try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None

__version__: str = "1.0.0"
STDLIB = frozenset(getattr(sys, "stdlib_module_names", ()))
BUILTINS = frozenset(dir(builtins))
SKIP_DIRS: set[str] = {
    "__pycache__",
    ".git",
    ".hg",
    ".svn",
    ".tox",
    ".nox",
    ".venv",
    "venv",
    "env",
    "build",
    "dist",
    "node_modules",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".eggs",
}
TEST_DIRS: set[str] = {"tests", "test"}


class Error(Exception):
    pass


# --------------------------------------------------------------------------- discovery


@dataclass
class Mod:
    name: str
    rel: str
    is_pkg: bool
    src: str
    tree: ast.Module | None = None


def read_py(path: Path) -> str:
    with tokenize.open(path) as fh:
        return fh.read()


def discover(root: Path, exclude_tests: bool, warn: Any) -> tuple[dict[str, Mod], dict[str, bytes]]:
    pkg = root.name
    mods: dict[str, Mod] = {}
    data: dict[str, bytes] = {}
    for p in sorted(_scandir_glob(root, "*", recursive=True)):
        if not p.is_file() or p.is_symlink():
            continue
        parts = p.relative_to(root).parts
        if any(d in SKIP_DIRS or d.endswith((".egg-info", ".dist-info")) or d.startswith(".") for d in parts[:-1]):
            continue
        if exclude_tests and (
            any(d in TEST_DIRS for d in parts[:-1]) or p.name.startswith("test_") or p.name == "conftest.py"
        ):
            continue
        if p.suffix in (".pyc", ".pyo", ".pyi") or p.name.startswith(".") or p.name == "py.typed":
            continue
        rel = "/".join(parts)
        if p.suffix == ".py":
            stem = list(parts)
            is_pkg = stem[-1] == "__init__.py"
            if is_pkg:
                stem = stem[:-1]
            else:
                stem[-1] = stem[-1][:-3]
            if not all(s.isidentifier() for s in stem):
                warn(f"skipping non-importable file {rel}")
                continue
            name = ".".join([pkg, *stem])
            mods[name] = Mod(name, rel, is_pkg, read_py(p))
        else:
            data[rel] = p.read_bytes()
    return mods, data


def load_merged(path: Path) -> Path:
    """Stage a '# File: <relpath>' dump into a temp package directory."""
    import tempfile

    text = path.read_text(encoding="utf-8")
    heads = list(re.finditer(r"^#[ \t]*File:[ \t]*(.+?)[ \t]*$", text, re.MULTILINE))
    if not heads:
        msg = "no '# File: <path>' headers found in merged file"
        raise Error(msg)
    items = []
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        body = text[m.end() : end]
        body = body[2:] if body.startswith("\r\n") else body.removeprefix("\n")
        items.append((m.group(1).replace("\\", "/").lstrip("./"), body))
    tops = {r.split("/")[0] for r, _ in items if "/" in r}
    top_is_pkg = len(tops) == 1 and all("/" in r for r, _ in items) and f"{next(iter(tops))}/__init__.py" in dict(items)
    tmp = Path(tempfile.mkdtemp(prefix="pkgsingle_merged_"))
    name = next(iter(tops)) if top_is_pkg else re.sub(r"\W", "_", path.stem) or "merged"
    for rel, body in items:
        sub = rel.split("/", 1)[1] if top_is_pkg else rel
        target = tmp / name / sub
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    return tmp / name


def console_scripts(root: Path, pkg: str) -> list[tuple[str, str, str]]:
    out = []

    def add(name: str, target: Path) -> None:
        mod, _, func = str(target).partition(":")
        func = func.split("[")[0].strip().split(".")[0]
        mod = mod.strip()
        if func and (mod == pkg or mod.startswith(pkg + ".")):
            out.append((name, mod, func))

    for d in (root.parent, root.parent.parent):
        pp = d / "pyproject.toml"
        if tomllib and pp.is_file():
            try:
                data = tomllib.loads(pp.read_text("utf-8"))
            except Exception:
                data = {}
            for sect in (data.get("project", {}).get("scripts"), data.get("tool", {}).get("poetry", {}).get("scripts")):
                for n, t in (sect or {}).items():
                    add(n, t)
        cfg = d / "setup.cfg"
        if cfg.is_file():
            cp = configparser.ConfigParser()
            try:
                cp.read(cfg, encoding="utf-8")
                for line in cp.get("options.entry_points", "console_scripts", fallback="").splitlines():
                    if "=" in line:
                        n, t = line.split("=", 1)
                        add(n.strip(), t.strip())
            except Exception:
                pass
    return out


# --------------------------------------------------------------------------- AST helpers


def ident(text: str) -> str:
    out = re.sub(r"\W", "_", text) or "x"
    return "_" + out if out[0].isdigit() else out


def is_docstring(st: Any) -> bool:
    return isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant) and isinstance(st.value.value, str)


def is_main_guard(st: Any) -> bool:
    if not (isinstance(st, ast.If) and isinstance(st.test, ast.Compare)):
        return False
    t = st.test
    if len(t.ops) != 1 or not isinstance(t.ops[0], ast.Eq):
        return False
    pair = [t.left, t.comparators[0]]
    names = [n for n in pair if isinstance(n, ast.Name) and n.id == "__name__"]
    consts = [n for n in pair if isinstance(n, ast.Constant) and n.value == "__main__"]
    return bool(names and consts)


def all_arg_names(a: ast.arguments) -> set[str]:
    names = {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)}
    for x in (a.vararg, a.kwarg):
        if x is not None:
            names.add(x.arg)
    return names


def alias_locals(imp: Any) -> set[str]:
    return {(a.asname or a.name.split(".")[0]) for a in imp.names if a.name != "*"}


def walk_scope(stmts: Iterable[Any]):
    """Names bound directly in a scope (not in nested scopes), its imports, globals, nonlocals."""
    names, imps, glob, nonl = set(), [], set(), set()
    stack = list(stmts)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
            continue
        if isinstance(n, ast.Lambda):
            continue
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            for sub in ast.walk(n):
                if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                    names.add(sub.target.id)
            continue
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            imps.append(n)
            continue
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            names.add(n.id)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            names.add(n.name)
        elif isinstance(n, (ast.MatchAs, ast.MatchStar)) and n.name:
            names.add(n.name)
        elif isinstance(n, ast.MatchMapping) and n.rest:
            names.add(n.rest)
        elif isinstance(n, ast.Global):
            glob.update(n.names)
        elif isinstance(n, ast.Nonlocal):
            nonl.update(n.names)
        stack.extend(ast.iter_child_nodes(n))
    return names, imps, glob, nonl


def imports_outside_functions(stmt: ast.stmt):
    out, stack = [], [stmt]
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            out.append(n)
            continue
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        stack.extend(ast.iter_child_nodes(n))
    return out[::-1]


def fix_empty(tree: ast.AST) -> None:
    for n in ast.walk(tree):
        if isinstance(n, ast.Module):
            continue
        b = getattr(n, "body", None)
        if isinstance(b, list) and not b:
            b.append(ast.Pass())


def norm(res: Iterable[Any]) -> list:
    if res is None:
        return []
    return list(res) if isinstance(res, list) else [res]


def name_node(n: str, store: bool = False):
    return ast.Name(id=n, ctx=ast.Store() if store else ast.Load())


# --------------------------------------------------------------------------- rewriter


class Rewriter(ast.NodeTransformer):
    """Scope-aware rewrite of one module's statements into the flat namespace."""

    def __init__(self, C: "Flattener", mk: str) -> None:
        self.C, self.mk = C, mk
        self.info = C.info[mk]
        self.scopes: list[tuple[str, set]] = []
        self.keep_name = False

    def shadowed(self, n: str) -> bool:
        last = len(self.scopes) - 1
        for i in range(last, -1, -1):
            kind, names = self.scopes[i]
            if kind == "class" and i != last:
                continue
            if n in names:
                return True
        return False

    def visit_list(self, stmts: Iterable[Any]):
        out = []
        for s in stmts:
            out.extend(norm(self.visit(s)))
        return out

    # -- scopes
    def _func(self, node: ast.AST) -> ast.AST:
        a = node.args
        node.decorator_list = [self.visit(d) for d in node.decorator_list]
        a.defaults = [self.visit(d) for d in a.defaults]
        a.kw_defaults = [self.visit(d) if d is not None else None for d in a.kw_defaults]
        for x in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg):
            if x is not None and x.annotation is not None:
                x.annotation = self.visit(x.annotation)
        if node.returns is not None:
            node.returns = self.visit(node.returns)
        if not self.scopes:
            node.name = self.C.final.get((self.mk, node.name), node.name)
        names, imps, glob, nonl = walk_scope(node.body)
        for imp in imps:
            names |= alias_locals(imp)
        self.scopes.append(("func", (names | all_arg_names(a) | nonl) - glob))
        node.body = self.visit_list(node.body)
        self.scopes.pop()
        return node

    visit_FunctionDef = visit_AsyncFunctionDef = _func

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.ClassDef:
        node.decorator_list = [self.visit(d) for d in node.decorator_list]
        node.bases = [self.visit(b) for b in node.bases]
        for kw in node.keywords:
            kw.value = self.visit(kw.value)
        if not self.scopes:
            node.name = self.C.final.get((self.mk, node.name), node.name)
        names, imps, _g, _n = walk_scope(node.body)
        for imp in imps:
            names |= alias_locals(imp)
        self.scopes.append(("class", names))
        node.body = self.visit_list(node.body)
        self.scopes.pop()
        return node

    def visit_Lambda(self, node: ast.Lambda) -> ast.Lambda:
        a = node.args
        a.defaults = [self.visit(d) for d in a.defaults]
        a.kw_defaults = [self.visit(d) if d is not None else None for d in a.kw_defaults]
        self.scopes.append(("func", all_arg_names(a)))
        node.body = self.visit(node.body)
        self.scopes.pop()
        return node

    def _comp(self, node: ast.AST) -> ast.AST:
        names = set()
        for g in node.generators:
            names |= {n.id for n in ast.walk(g.target) if isinstance(n, ast.Name)}
        self.scopes.append(("func", names))
        self.generic_visit(node)
        self.scopes.pop()
        return node

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _comp

    def visit_Global(self, node: ast.Global) -> ast.Global:
        node.names = [self.C.final.get((self.mk, n), n) for n in node.names]
        return node

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> ast.ExceptHandler:
        if not self.scopes and node.name:
            node.name = self.C.final.get((self.mk, node.name), node.name)
        self.generic_visit(node)
        return node

    # -- names
    def _target(self, res: Sequence[Any], node: ast.AST):
        if res[0] == "def":
            return res[1]
        return self.C.ns_var.get(res[1])

    def visit_Name(self, node: ast.Name):
        n = node.id
        if self.shadowed(n):
            return node
        C = self.C
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            f = C.final.get((self.mk, n))
            if f and f != n:
                return ast.copy_location(ast.Name(id=f, ctx=node.ctx), node)
            return node
        if n == "__name__" and not self.keep_name and self.mk != C.root:
            return ast.copy_location(ast.Constant(self.mk), node)
        if n == "__file__":
            if C.data:
                return ast.copy_location(
                    ast.Call(name_node("_module_file"), [ast.Constant(C.mods[self.mk].rel)], []), node
                )
            C.warn_once(f"{self.mk}: uses __file__, which now points at the consolidated file (try --bundle)")
            return node
        res = C.resolve(self.mk, n)
        if res:
            new = self._target(res, node)
            if new is None:
                C.warn_once(f"{self.mk}: cannot resolve internal name {n!r}")
            elif new != n:
                return ast.copy_location(name_node(new), node)
            return node
        e = C.ext_rename.get((self.mk, n))
        if e:
            return ast.copy_location(name_node(e), node)
        return node

    def module_of(self, expr: ast.expr) -> None:
        C = self.C
        if isinstance(expr, ast.Name):
            if self.shadowed(expr.id):
                return None
            r = C.resolve(self.mk, expr.id)
            return r[1] if r and r[0] == "mod" else None
        if isinstance(expr, ast.Attribute):
            k = self.module_of(expr.value)
            if k:
                r = C.resolve(k, expr.attr, allow_sub=True)
                return r[1] if r and r[0] == "mod" else None
        return None

    def visit_Attribute(self, node: ast.Attribute):
        if isinstance(node.ctx, ast.Load):
            k = self.module_of(node.value)
            if k:
                r = self.C.resolve(k, node.attr, allow_sub=True)
                if r:
                    new = self._target(r, node)
                    if new:
                        return ast.copy_location(name_node(new), node)
        self.generic_visit(node)
        return node

    # -- imports
    def visit_Import(self, node: ast.Import) -> None:
        C = self.C
        if id(node) in self.info.top_ids:
            return None
        keep, extra = [], []
        for a in node.names:
            if C.is_internal(a.name):
                if self.scopes:
                    if a.asname:
                        tgt, local = a.name, a.asname
                    else:
                        tgt = local = C.pkg
                    if tgt in C.mods:
                        extra.append(ast.Assign([name_node(local, True)], name_node(C.ns_var[tgt]), lineno=0))
            else:
                local = a.asname or a.name.split(".")[0]
                f = C.final.get((self.mk, local)) if not self.scopes else None
                if f and f != local and (a.asname or "." not in a.name):
                    a = ast.alias(name=a.name, asname=f)
                keep.append(a)
        res = []
        if keep:
            node.names = keep
            res.append(node)
        return (res + extra) or None

    def visit_ImportFrom(self, node: ast.ImportFrom):
        C = self.C
        if id(node) in self.info.top_ids:
            return None
        base, internal = C.from_base(self.mk, node)
        if not internal:
            if base == "__future__":
                return None
            if not self.scopes:
                names = []
                for a in node.names:
                    local = a.asname or a.name
                    f = C.final.get((self.mk, local))
                    names.append(ast.alias(name=a.name, asname=f) if f and f != local else a)
                node.names = names
            return node
        if not self.scopes:
            return None
        res = []
        for a in node.names:
            if a.name == "*":
                C.warn_once(f"{self.mk}: star import inside a function/class cannot be flattened")
                continue
            r = C.resolve_from(base, a.name)
            new = self._target(r, node) if r else None
            if new is None:
                C.warn_once(f"{self.mk}: cannot resolve import of {a.name!r} from {base!r}")
                continue
            res.append(ast.Assign([name_node(a.asname or a.name, True)], name_node(new), lineno=0))
        return res or None


# --------------------------------------------------------------------------- flattener


@dataclass
class Info:
    mod: Mod
    defs: dict = field(default_factory=dict)
    imports: dict = field(default_factory=dict)
    stars: list = field(default_factory=list)
    hoist: list = field(default_factory=list)
    top_ids: set = field(default_factory=set)
    future: set = field(default_factory=set)


class Flattener:
    def __init__(self, root: Path, mods: Any, data: Any, opts: Any, warn: Any) -> None:
        self.root_dir, self.mods, self.data = root, mods, data
        self.pkg = self.root = root.name
        self.opts, self.warn = opts, warn
        self.info: dict[str, Info] = {}
        self.final: dict[tuple, str] = {}
        self.ext_rename: dict[tuple, str] = {}
        self.ns_var: dict[str, str] = {}
        self.owner: dict[str, tuple] = {}
        self.used: set[str] = set()
        self._warned: set[str] = set()
        self.root_all = None
        self.root_all_bad = False
        self.entry: dict[str, list] = {}
        self.items: dict[str, list] = {}
        self.main_key = f"{self.pkg}.__main__"

    def warn_once(self, msg: str) -> None:
        if msg not in self._warned:
            self._warned.add(msg)
            self.warn(msg)

    def is_internal(self, dotted: str) -> bool:
        return dotted == self.pkg or dotted.startswith(self.pkg + ".")

    def from_base(self, mk: str, node: ast.AST):
        if node.level:
            m = self.mods[mk]
            base = mk.split(".") if m.is_pkg else mk.split(".")[:-1]
            cut = node.level - 1
            if cut >= len(base):
                return None, True
            base = base[: len(base) - cut]
            if node.module:
                base += node.module.split(".")
            return ".".join(base), True
        mod = node.module or ""
        return mod, self.is_internal(mod)

    def short(self, mk: str) -> str:
        parts = mk.split(".")[1:]
        return ident("_".join(parts).replace("__main__", "main") or "root")

    def unique(self, base: str) -> str:
        cand, n = base, 2
        while cand in self.used:
            cand, n = f"{base}_{n}", n + 1
        self.used.add(cand)
        return cand

    # -- analysis
    def analyze(self) -> None:
        for mk, m in self.mods.items():
            try:
                m.tree = ast.parse(m.src, filename=m.rel)
            except SyntaxError as exc:
                msg = f"syntax error in {m.rel}: {exc}"
                raise Error(msg) from exc
            self.info[mk] = info = Info(m)
            names, imps, glob, _ = walk_scope(m.tree.body)
            for n in ast.walk(m.tree):
                if isinstance(n, ast.Global):
                    glob.update(n.names)
            info.defs = dict.fromkeys(names | glob, "var")
            info.top_ids = {id(s) for s in m.tree.body if isinstance(s, (ast.Import, ast.ImportFrom))}
            for imp in imps:
                self._register(mk, info, imp, id(imp) in info.top_ids)

    def _register(self, mk: str, info: Any, imp: Any, top: Any) -> None:
        if isinstance(imp, ast.ImportFrom):
            base, internal = self.from_base(mk, imp)
            if base is None:
                self.warn_once(f"{mk}: relative import beyond top-level package")
                return
            if internal:
                for a in imp.names:
                    if a.name == "*":
                        info.stars.append(base)
                    else:
                        info.imports.setdefault(a.asname or a.name, ("from", base, a.name))
            elif base == "__future__":
                info.future.update(a.name for a in imp.names)
            else:
                for a in imp.names:
                    if a.name == "*":
                        if top:
                            info.hoist.append(("star", base))
                        else:
                            self.warn_once(f"{mk}: nested external star import kept in place")
                    elif top:
                        info.hoist.append(("from", base, a.name, a.asname))
                    else:
                        info.defs[a.asname or a.name] = "extimp"
            return
        for a in imp.names:
            local = a.asname or a.name.split(".")[0]
            if self.is_internal(a.name):
                if a.asname:
                    info.imports.setdefault(a.asname, ("mod", a.name))
                else:
                    info.imports.setdefault(self.pkg, ("mod", self.pkg))
            elif top:
                info.hoist.append(("imp", a.name, a.asname))
            else:
                info.defs[local] = "extimp"

    # -- name resolution
    def resolve(self, m: str, name: str, seen: None | None = None, allow_sub: bool = False):
        info = self.info.get(m)
        if info is None:
            return None
        if name in info.defs and (m, name) in self.final:
            return ("def", self.final[(m, name)])
        seen = seen if seen is not None else set()
        if (m, name) in seen:
            return None
        seen.add((m, name))
        imp = info.imports.get(name)
        if imp:
            if imp[0] == "mod":
                return ("mod", imp[1]) if imp[1] in self.mods else None
            _, base, orig = imp
            r = self.resolve(base, orig, seen) if base in self.mods else None
            if r:
                return r
            sub = f"{base}.{orig}"
            return ("mod", sub) if sub in self.mods else None
        for s in info.stars:
            r = self.resolve(s, name, seen)
            if r:
                return r
        if allow_sub and f"{m}.{name}" in self.mods:
            return ("mod", f"{m}.{name}")
        return None

    def resolve_from(self, base: Path, orig: str) -> Path | None:
        r = self.resolve(base, orig)
        if r:
            return r
        sub = f"{base}.{orig}"
        return ("mod", sub) if sub in self.mods else None

    def public_names(self, mk: Any):
        info = self.info[mk]
        names = [n for n in info.defs if not n.startswith("_")]
        names += [n for n in info.imports if not n.startswith("_") and n not in info.defs]
        return names

    # -- name allocation
    def allocate(self) -> None:
        order = [self.root] + [k for k in sorted(self.mods) if k != self.root]
        self.owner = {"sys": ("mod", "sys"), "types": ("mod", "types")}
        self.used = set(self.owner) | {
            "_LazyModule",
            "get_resource",
            "list_resources",
            "resource_path",
            "_module_file",
            "_materialize",
            "_RES_TEXT",
            "_RES_BIN",
            "_ROOT_CHILDREN",
            "_NS_ALL",
            "_res_dir",
            "_b64",
            "_os",
        }
        alias_for: dict[tuple, str] = {}
        for mk in order:
            for it in self.info[mk].hoist:
                if it[0] == "star":
                    continue
                if it[0] == "from":
                    local, idt = it[3] or it[2], ("from", it[1], it[2])
                else:
                    local = it[2] or it[1].split(".")[0]
                    idt = ("as", it[1]) if it[2] else ("mod", local)
                cur = self.owner.get(local)
                if cur is None or cur == idt:
                    self.owner[local] = idt
                    self.used.add(local)
                elif idt[0] == "mod":
                    self.warn_once(f"{mk}: import name {local!r} conflicts with another import")
                elif idt in alias_for:
                    self.ext_rename[(mk, local)] = alias_for[idt]
                else:
                    new = self.unique(f"{local}_{self.short(mk)}")
                    alias_for[idt] = new
                    self.ext_rename[(mk, local)] = new
        for mk in order:
            for name in self.info[mk].defs:
                if name == "__all__":
                    continue
                dunder = name.startswith("__") and name.endswith("__")
                if name not in self.used and not (dunder and mk != self.root) and not (name in BUILTINS and not dunder):
                    self.used.add(name)
                    self.final[(mk, name)] = name
                    continue
                lead = name[: len(name) - len(name.lstrip("_"))]
                cand = self.unique(f"{lead}{self.short(mk)}_{name.lstrip('_')}")
                self.final[(mk, name)] = cand
        for mk in sorted(self.mods):
            self.ns_var[mk] = self.unique("_m_" + (self.short(mk) if mk != self.root else "root"))

    # -- statements
    def capture_all(self, mk: Any, st: Any) -> None:
        if mk != self.root:
            return
        vals = None
        node = st.value if isinstance(st, (ast.Assign, ast.AnnAssign, ast.AugAssign)) else None
        if isinstance(st, ast.Expr):
            call = st.value
            node = call.args[0] if call.args else None
        try:
            vals = [ast.literal_eval(e) for e in node.elts] if isinstance(node, (ast.List, ast.Tuple)) else None
        except Exception:
            vals = None
        if vals is None or not all(isinstance(v, str) for v in vals):
            self.root_all_bad = True
            return
        if self.root_all is None or isinstance(st, ast.Assign):
            self.root_all = [] if isinstance(st, (ast.Assign, ast.AnnAssign)) else (self.root_all or [])
        self.root_all.extend(vals)

    @staticmethod
    def is_all_stmt(st: Any) -> bool:

        def isall(t: Any) -> bool:
            return isinstance(t, ast.Name) and t.id == "__all__"

        if isinstance(st, ast.Assign):
            return any(isall(t) for t in st.targets)
        if isinstance(st, (ast.AnnAssign, ast.AugAssign)):
            return isall(st.target)
        if isinstance(st, ast.Expr) and isinstance(st.value, ast.Call):
            f = st.value.func
            return isinstance(f, ast.Attribute) and isall(f.value) and f.attr in ("extend", "append")
        return False

    def stmt_deps(self, mk: Any, st: Any):
        out = []
        for imp in imports_outside_functions(st):
            if isinstance(imp, ast.ImportFrom):
                base, internal = self.from_base(mk, imp)
                if not internal or base not in self.mods:
                    continue
                out.append(base)
                for a in imp.names:
                    if a.name == "*":
                        continue
                    sub = f"{base}.{a.name}"
                    if sub in self.mods:
                        r = self.resolve(base, a.name)
                        if r is None or r[0] == "mod":
                            out.append(sub)
            else:
                for a in imp.names:
                    if self.is_internal(a.name):
                        parts = a.name.split(".")
                        out += [k for k in (".".join(parts[: i + 1]) for i in range(len(parts))) if k in self.mods]
        return out

    def is_exec_stmt(self, st: Any) -> bool:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom, ast.Pass)):
            return False
        if isinstance(st, (ast.Assign, ast.AnnAssign)):
            return any(isinstance(n, ast.Call) for n in ast.walk(st))
        return True

    def process(self) -> None:
        for mk, m in self.mods.items():
            body = list(m.tree.body)
            if body and is_docstring(body[0]):
                body = body[1:]
            rw = Rewriter(self, mk)
            is_main = mk == self.main_key
            items, entry = [], []
            for st in body:
                if self.is_all_stmt(st):
                    self.capture_all(mk, st)
                    continue
                if isinstance(st, ast.If) and is_main_guard(st):
                    rw.keep_name = True
                    entry.extend(rw.visit_list(st.body))
                    rw.keep_name = False
                    continue
                if is_main and self.is_exec_stmt(st):
                    rw.keep_name = True
                    entry.extend(norm(rw.visit(st)))
                    rw.keep_name = False
                    continue
                items.append((self.stmt_deps(mk, st), norm(rw.visit(st))))
            for _d, outs in items:
                for o in outs:
                    fix_empty(o)
            for o in entry:
                fix_empty(o)
            self.items[mk] = items
            if entry:
                self.entry[mk] = entry

    def emission_order(self):
        visited, chunks = set(), []

        def run(mk: str) -> None:
            if mk in visited or mk not in self.mods:
                return
            visited.add(mk)
            parent = mk.rpartition(".")[0]
            if parent:
                run(parent)
            cur = []
            for deps, outs in self.items[mk]:
                pending = [d for d in deps if d not in visited]
                if pending:
                    if cur:
                        chunks.append((mk, cur))
                        cur = []
                    for d in pending:
                        run(d)
                cur.extend(outs)
            if cur:
                chunks.append((mk, cur))

        run(self.root)
        for k in sorted(self.mods, key=lambda k: (k == self.main_key, k)):
            run(k)
        return chunks

    # -- assembly
    def header_imports(self):
        future, lines = set(), set()
        for mk, info in self.info.items():
            future |= info.future
            for it in info.hoist:
                if it[0] == "star":
                    lines.add((it[1], f"from {it[1]} import *"))
                elif it[0] == "from":
                    local = it[3] or it[2]
                    f = self.ext_rename.get((mk, local), local)
                    lines.add((it[1], f"from {it[1]} import {it[2]}" + (f" as {f}" if f != it[2] else "")))
                else:
                    f = self.ext_rename.get((mk, it[2]), it[2]) if it[2] else None
                    lines.add((it[1], f"import {it[1]}" + (f" as {f}" if f else "")))
        lines |= {("sys", "import sys"), ("types", "import types")}
        std = sorted((x for x in lines if x[0].split(".")[0] in STDLIB), key=lambda x: (x[0].lower(), x[1]))
        third = sorted((x for x in lines if x[0].split(".")[0] not in STDLIB), key=lambda x: (x[0].lower(), x[1]))
        groups = []
        if future:
            groups.append(["from __future__ import " + ", ".join(sorted(future))])
        for g in (std, third):
            if g:
                groups.append([x[1] for x in g])
        return groups

    def resources_code(self) -> str:
        if not self.data:
            return ""
        text, binary = {}, {}
        for name, raw in sorted(self.data.items()):
            try:
                s = raw.decode("utf-8")
                if "\x00" in s:
                    msg = "utf-8"
                    raise UnicodeDecodeError(msg, b"", 0, 1, "nul")
                text[name] = s
            except UnicodeDecodeError:
                binary[name] = base64.b64encode(raw).decode("ascii")

        def fmt(d: dict[str, Any]) -> str:
            return "{\n" + "".join(f"    {k!r}: {v!r},\n" for k, v in d.items()) + "}"

        return f'''import base64 as _b64
import os as _os

_RES_TEXT = {fmt(text)}
_RES_BIN = {fmt(binary)}
_res_dir = None


def list_resources():
    return sorted(set(_RES_TEXT) | set(_RES_BIN))


def get_resource(name, encoding=None):
    """Embedded data file: str for text files, bytes for binary (encoding= converts)."""
    if name in _RES_TEXT:
        s = _RES_TEXT[name]
        return s.encode(encoding) if encoding else s
    if name in _RES_BIN:
        b = _b64.b64decode(_RES_BIN[name])
        return b.decode(encoding) if encoding else b
    raise KeyError(name)


def _materialize():
    global _res_dir
    if _res_dir is None:
        import atexit
        import shutil
        import tempfile

        d = tempfile.mkdtemp(prefix="pkgsingle_")
        atexit.register(shutil.rmtree, d, True)
        for n in list_resources():
            data = get_resource(n)
            data = data.encode("utf-8") if isinstance(data, str) else data
            p = _os.path.join(d, *n.split("/"))
            _os.makedirs(_os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as fh:
                fh.write(data)
        _res_dir = d
    return _res_dir


def _module_file(rel):
    return _os.path.join(_materialize(), *rel.split("/"))


def resource_path(name):
    return _module_file(name)
'''

    def ns_code(self) -> str:
        lines = [
            "class _LazyModule(types.ModuleType):",
            "    def __init__(self, name, names, children, is_pkg):",
            "        super().__init__(name)",
            "        self.__dict__['_n'] = names",
            "        self.__dict__['_c'] = children",
            "        if is_pkg:",
            "            self.__dict__['__path__'] = []",
            "",
            "    def __getattr__(self, attr):",
            "        d = self.__dict__",
            "        if attr in d['_n']:",
            "            return globals()[d['_n'][attr]]",
            "        if attr in d['_c']:",
            "            return globals()[d['_c'][attr]]",
            "        raise AttributeError(f'module {self.__name__!r} has no attribute {attr!r}')",
            "",
            "    def __dir__(self):",
            "        return sorted(set(self.__dict__['_n']) | set(self.__dict__['_c']))",
            "",
            "",
        ]
        for k in sorted(self.mods):
            info = self.info[k]
            names, children = {}, {}
            for n in info.defs:
                f = self.final.get((k, n))
                if f and n != "__all__":
                    names[n] = f
            locs = list(info.imports) + [x for s in info.stars for x in self.public_names(s)]
            for local in locs:
                if local in info.defs:
                    continue
                r = self.resolve(k, local)
                if r and r[0] == "def":
                    names[local] = r[1]
                elif r:
                    children[local] = self.ns_var[r[1]]
            for ck in self.mods:
                if ck.rpartition(".")[0] == k:
                    children.setdefault(ck.rpartition(".")[2], self.ns_var[ck])
            lines.append(
                f"{self.ns_var[k]} = _LazyModule({k!r}, {dict(sorted(names.items()))!r}, "
                f"{dict(sorted(children.items()))!r}, {self.mods[k].is_pkg})"
            )
        return "\n".join(lines)

    def tail_code(self) -> str:
        root = self.info[self.root]
        lines = []
        # public API
        exports = []
        if self.root_all is not None and not self.root_all_bad:
            cand = list(dict.fromkeys(self.root_all))
        else:
            if self.root_all_bad:
                self.warn("root __all__ is not a static list; recomputing exports")
            cand = list(self.public_names(self.root))
            for s in root.stars:
                cand += self.public_names(s)
            cand = list(dict.fromkeys(cand))
        hoisted_locals = set(self.owner) - {"sys", "types"}
        for p in cand:
            r = self.resolve(self.root, p, allow_sub=True)
            if r is None:
                if p in hoisted_locals:
                    exports.append(p)
                else:
                    self.warn_once(f"__all__ entry {p!r} could not be resolved; dropped")
                continue
            target = r[1] if r[0] == "def" else self.ns_var[r[1]]
            if target == p:
                exports.append(p)
            elif p not in self.used and p not in BUILTINS:
                lines.append(f"{p} = {target}")
                self.used.add(p)
                exports.append(p)
            else:
                self.warn_once(f"export {p!r} is stored as {target!r} (name taken)")
                exports.append(target)
        out = []
        if lines:
            out.append("\n".join(lines))
        out.append("__all__ = " + repr(exports))
        children = {ck.split(".")[1]: self.ns_var[ck] for ck in self.mods if ck.count(".") == 1}
        out.append(
            f"_ROOT_CHILDREN = {children!r}\n\n\n"
            "def __getattr__(name):\n"
            "    v = _ROOT_CHILDREN.get(name)\n"
            "    if v is None:\n"
            "        raise AttributeError(f'module {__name__!r} has no attribute {name!r}')\n"
            "    return globals()[v]\n\n\n"
            "def __dir__():\n"
            "    return sorted(set(globals()) | set(_ROOT_CHILDREN))\n\n\n"
            f"if __name__ == {self.pkg!r}:\n"
            "    __path__ = []\n"
            f"    for _k, _v in ((k, globals()[v]) for k, v in {self._ns_pairs()!r}.items() if k != {self.pkg!r}):\n"
            "        sys.modules.setdefault(_k, _v)"
        )
        return "\n\n\n".join(out)

    def _ns_pairs(self):
        return dict(self.ns_var.items())

    def entry_text(self) -> tuple[str, list[Any]] | None:
        pick = body = None
        for key in (self.main_key, self.root):
            if self.entry.get(key):
                pick, body = key, self.entry[key]
                break
        if body is None:
            for name, mod, func in console_scripts(self.root_dir, self.pkg):
                r = self.resolve(mod, func)
                if r and r[0] == "def":
                    pick, body = f"console script {name}", ast.parse(f"raise SystemExit({r[1]}())").body
                    break
        if body is None:
            others = [k for k in self.entry if k not in (self.root, self.main_key)]
            if others:
                if len(others) > 1:
                    self.warn("several modules have '__main__' guards; using " + others[0])
                pick, body = others[0], self.entry[others[0]]
        if not body:
            return None
        test = ast.parse('__name__ == "__main__"', mode="eval").body
        return f"# entry point: {pick}\n", [ast.If(test=test, body=body, orelse=[])]

    def build(self) -> str:
        self.analyze()
        self.allocate()
        self.process()
        chunks = self.emission_order()
        entry = self.entry_text()
        root_doc = ast.get_docstring(self.mods[self.root].tree, clean=False)
        futs = [bool(i.future) for i in self.info.values()]
        if any(futs) and not all(futs):
            self.warn("some modules use __future__ imports and some do not; applied to the whole file now")
        return self._assemble(root_doc, chunks, entry)

    def _assemble(self, root_doc: None, chunks: Iterable[Any], entry: Any) -> str:
        mod_fn = self.opts.get("transform")
        strip_doc = self.opts.get("strip_docstrings")

        def unparse(nodes: Iterable[Any]):
            tree = ast.Module(body=list(nodes), type_ignores=[])
            if strip_doc:
                strip_docstrings(tree)
            if mod_fn:
                tree = mod_fn(tree)
            fix_empty(tree)
            ast.fix_missing_locations(tree)
            return ast.unparse(tree)

        parts = []
        if root_doc is not None and not strip_doc:
            parts.append(ast.unparse(ast.Expr(ast.Constant(root_doc))))
        else:
            parts.append(f'"""Single-file build of ``{self.pkg}`` (generated by pkgsingle)."""')
        hdr = []
        for g in self.header_imports():
            hdr.append(unparse(ast.parse("\n".join(g)).body))
        header_text = "\n\n".join(hdr)
        parts.append(header_text)
        parts.append("# ---- runtime helpers ----\n" + self.ns_code())
        res = self.resources_code()
        if res:
            parts.append("# ---- embedded data files ----\n" + res)
        for mk, nodes in chunks:
            text = unparse(nodes)
            if text.strip():
                parts.append(f"# ---- {self.pkg}/{self.mods[mk].rel} ----\n{text}")
        tail = self.tail_code()
        parts.append("# ---- public API ----\n" + tail)
        if entry:
            banner, nodes = entry
            parts.append(banner + unparse(nodes))
        text = "\n\n\n".join(p for p in parts if p.strip()) + "\n"
        if "Path(" in text and mod_fn and not re.search(r"^from pathlib import .*\bPath\b", text, re.MULTILINE):
            text = re.sub(r"(\nimport sys\n)", "\nfrom pathlib import Path\\1", text, count=1)
        return text


def strip_docstrings(tree: ast.AST) -> None:
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body and is_docstring(n.body[0]):
            n.body = n.body[1:] or [ast.Pass()]


# --------------------------------------------------------------------------- modernize (six, os.path)

SIX_ATTR: dict[str, str] = {
    "text_type": "str",
    "binary_type": "bytes",
    "class_types": "type",
    "integer_types": "int",
    "string_types": "str",
}
SIX_MOVES: dict[str, str] = {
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
OSP_PROP: dict[str, str] = {"dirname": "parent", "basename": "name"}
OSP_METH: dict[str, str] = {
    "exists": "exists",
    "isdir": "is_dir",
    "isfile": "is_file",
    "islink": "is_symlink",
    "abspath": "resolve",
    "realpath": "resolve",
    "expanduser": "expanduser",
    "remove": "unlink",
    "unlink": "unlink",
    "stat": "stat",
    "mkdir": "mkdir",
}


class SixImports(ast.NodeTransformer):
    def visit_ImportFrom(self, node: ast.ImportFrom):
        m = node.module or ""
        if node.level:
            return node
        if m in SIX_MOVES:
            if SIX_MOVES[m] == "builtins":
                return None
            node.module = SIX_MOVES[m]
            return node
        return None if m == "six" else node

    def visit_Import(self, node: ast.Import) -> ast.Import | None:
        kept = [a for a in node.names if a.name != "six"]
        if not kept:
            return None
        node.names = kept
        return node


class SixUse(ast.NodeTransformer):
    def visit_Attribute(self, node: ast.Attribute):
        self.generic_visit(node)
        if isinstance(node.value, ast.Name) and node.value.id == "six":
            if node.attr in ("PY2", "PY3"):
                return ast.Constant(node.attr == "PY3")
            if node.attr in SIX_ATTR:
                return ast.Name(SIX_ATTR[node.attr], node.ctx)
        return node

    def visit_Call(self, node: ast.Call):
        self.generic_visit(node)
        f = node.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "six":
            if f.attr in ("iteritems", "iterkeys", "itervalues") and len(node.args) == 1:
                m = {"iteritems": "items", "iterkeys": "keys", "itervalues": "values"}[f.attr]
                return ast.Call(ast.Attribute(node.args[0], m, ast.Load()), [], [])
            if f.attr == "u" and len(node.args) == 1:
                return node.args[0]
        return node


class OsPath(ast.NodeTransformer):
    @staticmethod
    def _isp(n: int) -> bool:
        return (
            isinstance(n, ast.Attribute) and n.attr == "path" and isinstance(n.value, ast.Name) and n.value.id == "os"
        )

    @staticmethod
    def _p(a: Any):
        return ast.Call(ast.Name("Path", ast.Load()), [a], [])

    def visit_Call(self, node: ast.Call):
        self.generic_visit(node)
        f = node.func
        if not (isinstance(f, ast.Attribute) and self._isp(f.value)) or node.keywords:
            return node
        a, m = node.args, f.attr
        if any(isinstance(x, ast.Starred) for x in a):
            return node
        if m == "join" and a:
            b = self._p(a[0])
            return b if len(a) == 1 else ast.Call(ast.Attribute(b, "joinpath", ast.Load()), list(a[1:]), [])
        if len(a) == 1:
            if m in OSP_PROP:
                return ast.Attribute(self._p(a[0]), OSP_PROP[m], ast.Load())
            if m in OSP_METH:
                return ast.Call(ast.Attribute(self._p(a[0]), OSP_METH[m], ast.Load()), [], [])
            if m == "makedirs":
                return ast.Call(
                    ast.Attribute(self._p(a[0]), "mkdir", ast.Load()), [], [ast.keyword("parents", ast.Constant(True))]
                )
            if m == "getsize":
                return ast.Attribute(
                    ast.Call(ast.Attribute(self._p(a[0]), "stat", ast.Load()), [], []), "st_size", ast.Load()
                )
        return node


def make_modernizer(passes: str) -> Callable[..., Any]:
    wanted = [p.strip() for p in passes.split(",") if p.strip()]
    bad = [p for p in wanted if p not in ("six", "ospath")]
    if bad:
        msg = f"unknown modernize pass {bad}; valid: six, ospath"
        raise Error(msg)

    def run(tree: ast.AST) -> ast.AST:
        if "ospath" in wanted:
            tree = OsPath().visit(tree)
        if "six" in wanted:
            tree = SixUse().visit(SixImports().visit(tree))
        return tree

    return run


# --------------------------------------------------------------------------- bundle mode

BUNDLE_TEMPLATE: str = """\
import atexit as _atexit
import base64 as _base64
import importlib as _importlib
import importlib.util as _iutil
import os as _os
import shutil as _shutil
import sys as _sys
import tempfile as _tempfile

_NAME = @@NAME@@
_ENTRY = @@ENTRY@@
_FILES = {
@@FILES@@
}


def _extract():
    root = _tempfile.mkdtemp(prefix="pkgsingle-")
    _atexit.register(_shutil.rmtree, root, True)
    for rel, (kind, payload) in _FILES.items():
        target = _os.path.join(root, _NAME, *rel.split("/"))
        _os.makedirs(_os.path.dirname(target), exist_ok=True)
        data = _base64.b64decode(payload) if kind == "b" else payload.encode("utf-8")
        with open(target, "wb") as fh:
            fh.write(data)
    return root


def _load(root, alias):
    pkg_dir = _os.path.join(root, _NAME)
    spec = _iutil.spec_from_file_location(
        _NAME, _os.path.join(pkg_dir, "__init__.py"), submodule_search_locations=[pkg_dir]
    )
    module = _iutil.module_from_spec(spec)
    _sys.modules[_NAME] = module
    if alias:
        _sys.modules[alias] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        _sys.modules.pop(_NAME, None)
        if alias:
            _sys.modules.pop(alias, None)
        raise
    return module


if __name__ in ("__main__", "__mp_main__"):
    _root = _extract()
    _sys.path.insert(0, _root)
    if __name__ == "__main__":
        if _ENTRY and _ENTRY[0] == "main":
            import runpy as _runpy

            _runpy.run_module(_NAME, run_name="__main__", alter_sys=True)
        elif _ENTRY:
            raise SystemExit(getattr(_importlib.import_module(_ENTRY[1]), _ENTRY[2])())
        else:
            raise SystemExit("package " + _NAME + " has no __main__.py or console script")
else:
    _load(_extract(), None if __name__ == _NAME else __name__)
"""


def build_bundle(root: Path, mods: dict[str, Any], data: dict[str, Any], opts: dict[str, Any], warn: Any) -> str:
    files = {}
    for m in mods.values():
        src = m.src
        try:
            tree = ast.parse(src, filename=m.rel)
        except SyntaxError as exc:
            msg = f"syntax error in {m.rel}: {exc}"
            raise Error(msg) from exc
        if opts.get("strip"):
            if opts.get("strip_docstrings"):
                strip_docstrings(tree)
            fn = opts.get("transform")
            if fn:
                tree = fn(tree)
            fix_empty(tree)
            ast.fix_missing_locations(tree)
            src = ast.unparse(tree) + "\n"
        files[m.rel] = ("t", src)
    for rel, raw in data.items():
        try:
            s = raw.decode("utf-8")
            if "\x00" in s:
                msg = "utf-8"
                raise UnicodeDecodeError(msg, b"", 0, 1, "nul")
            files[rel] = ("t", s)
        except UnicodeDecodeError:
            files[rel] = ("b", base64.b64encode(raw).decode("ascii"))
    pkg = root.name
    if "__init__.py" not in files:
        msg = "package has no __init__.py"
        raise Error(msg)
    entry = None
    if "__main__.py" in files:
        entry = ("main",)
    else:
        cs = console_scripts(root, pkg)
        if cs:
            entry = ("func", cs[0][1], cs[0][2])
    body = "\n".join(f"    {k!r}: {v!r}," for k, v in sorted(files.items()))
    doc = ast.get_docstring(ast.parse(mods[pkg].src), clean=False)
    head = repr(doc) if doc else '"""Bundle of package."""'
    text = BUNDLE_TEMPLATE.replace("@@NAME@@", repr(pkg)).replace("@@ENTRY@@", repr(entry)).replace("@@FILES@@", body)
    return f"{head}\n# Generated by pkgsingle --bundle (verbatim embed of {len(mods)} modules, {len(data)} data files)\n{text}"


# --------------------------------------------------------------------------- verify

PROBE: str = r"""
import importlib, json, sys, types
name = sys.argv[1]
m = importlib.import_module(name)
want = sys.argv[2:]
names = want or sorted(n for n in dir(m) if not n.startswith("_"))
kinds = {}
for n in names:
    try:
        v = getattr(m, n)
    except AttributeError:
        kinds[n] = "MISSING"
        continue
    except Exception as e:
        kinds[n] = "ERR:" + type(e).__name__
        continue
    kinds[n] = "module" if isinstance(v, types.ModuleType) else type(v).__name__
print(json.dumps(kinds))
"""


def verify(root: Path, out: Path) -> bool:
    import subprocess
    import tempfile

    pkg = root.name
    with tempfile.TemporaryDirectory(prefix="pkgsingle_verify_") as td:
        stage = Path(td) / "stage"
        stage.mkdir()
        (stage / f"{pkg}.py").write_bytes(out.read_bytes())

        def run(path: Path, *args: Any):
            env = dict(os.environ, PYTHONPATH=str(path))
            p = subprocess.run(
                [sys.executable, "-c", PROBE, pkg, *args], cwd=td, env=env, capture_output=True, text=True, timeout=120
            )
            if p.returncode:
                msg = f"import of {pkg} failed from {path}:\n{p.stderr.strip()[-1500:]}"
                raise Error(msg)
            return json.loads(p.stdout.strip().splitlines()[-1])

        orig = run(root.parent)
        cons = run(stage, *orig)
    bad = {k: (orig[k], cons[k]) for k in orig if cons[k] != orig[k]}
    print(f"verify: {len(orig)} public names compared", file=sys.stderr)
    if bad:
        for k, (a, b) in sorted(bad.items()):
            print(f"verify: MISMATCH {k}: original={a} consolidated={b}", file=sys.stderr)
        return False
    print("verify: OK (all public names present with the same kinds)", file=sys.stderr)
    return True


# --------------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pkgsingle", description="Consolidate a Python package into one .py file.")
    ap.add_argument("package", nargs="?", type=Path, help="package directory (contains __init__.py)")
    ap.add_argument("-f", "--merged-file", type=Path, help="read '# File: <path>' sectioned dump instead")
    ap.add_argument("-o", "--output", type=Path, help="output file (default: ./output/<pkg>.py)")
    ap.add_argument("-b", "--bundle", action="store_true", help="verbatim embed + extractor instead of flattening")
    ap.add_argument("-s", "--strip", action="store_true", help="(bundle) re-emit sources through ast (drops comments)")
    ap.add_argument("-n", "--no-docstrings", action="store_true", help="drop function/class/module docstrings")
    ap.add_argument("-m", "--modernize", metavar="PASSES", help="comma list: six,ospath")
    ap.add_argument("-e", "--exclude-tests", action="store_true")
    ap.add_argument("-N", "--no-data", action="store_true", help="do not embed non-.py files")
    ap.add_argument(
        "-v", "--verify", action="store_true", help="import original and result in fresh processes and compare"
    )
    ap.add_argument("-F", "--force", action="store_true", help="overwrite an existing output file")
    ap.add_argument("-S", "--stdout", action="store_true")
    ap.add_argument("-q", "--quiet", action="store_true")
    ap.add_argument("-V", "--version", action="version", version=f"pkgsingle {__version__}")
    args = ap.parse_args(argv)

    warnings: list[str] = []

    def warn(msg: str) -> None:
        warnings.append(msg)
        if not args.quiet:
            print(f"warning: {msg}", file=sys.stderr)

    try:
        if args.merged_file:
            root = load_merged(args.merged_file)
        elif args.package:
            root = args.package.resolve()
        else:
            ap.error("give a PACKAGE directory or -f MERGED_FILE")
        if not (root / "__init__.py").is_file():
            cands = (
                [
                    c
                    for c in root.iterdir()
                    if (c / "__init__.py").is_file() and c.name not in SKIP_DIRS and not c.name.startswith(".")
                ]
                if root.is_dir()
                else []
            )
            if len(cands) == 1:
                root = cands[0]
            else:
                msg = f"{root} is not a package (no __init__.py); pass the package directory itself"
                raise Error(msg)
        if not root.name.isidentifier():
            msg = f"package directory name {root.name!r} is not a valid identifier"
            raise Error(msg)
        mods, data = discover(root, args.exclude_tests, warn)
        if args.no_data:
            data = {}
        if root.name not in mods:
            msg = "no __init__.py module found"
            raise Error(msg)
        opts = {"strip": args.strip, "strip_docstrings": args.no_docstrings}
        if args.modernize:
            opts["transform"] = make_modernizer(args.modernize)
        if args.bundle:
            text = build_bundle(root, mods, data, opts, warn)
        else:
            text = Flattener(root, mods, data, opts, warn).build()
        compile(text, f"{root.name}.py", "exec")
    except Error as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.stdout:
        sys.stdout.write(text)
        return 0
    out = (args.output or Path("output") / f"{root.name}.py").resolve()
    if out.exists() and not args.force:
        print(f"error: {out} exists (use --force)", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, out)
    print(
        f"wrote {out} ({len(text):,} bytes, {len(mods)} modules, {len(data)} data files, {len(warnings)} warnings)",
        file=sys.stderr,
    )
    if args.verify:
        try:
            if not verify(root, out):
                return 1
        except Error as exc:
            print(f"verify failed: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
