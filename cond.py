#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: cond.py bundles a Python package into a portable single file.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ CLI that consolidates a regular Python package
  directory (one containing __init__.py) into one portable .py file: every submodule's
  source is embedded in a separate namespace dict, relative imports are rewritten to
  absolute imports with LibCST (preserving comments/formatting), package data files are
  embedded base64, and an embedded runtime materializes everything into a temp directory
  with a custom meta-path finder so imports keep their original semantics and execution
  points.
- Shebang "#!/data/data/com.termux/files/usr/bin/env python" (Linux/Termux).
- Stdlib: argparse, base64, fnmatch.translate, os, pathlib.Path, re, shutil, sys,
  tokenize, typing (TYPE_CHECKING, Any); under TYPE_CHECKING import Iterator from
  collections.abc; concurrent.futures.ProcessPoolExecutor and subprocess/tempfile are
  imported lazily inside the functions that use them.
- Third-party: loguru (module-level logger.remove() then logger.add(sys.stderr,
  level=os.environ.get("LOGURU_LEVEL", "INFO"), format= the single-line template
  "<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}
  </level>"; the logger is configured but never used for messages) and libcst (imported
  at module level as cst; on ImportError raise SystemExit("libcst is required; install
  it with: python -m pip install libcst")).
- IMPORTANT: argparse uses description=__doc__ with RawDescriptionHelpFormatter, so this
  module docstring is also the parser help text; keep it self-describing.

PUBLIC INTERFACE (exact)
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: drop-in scandir-based replacement for Path.glob()/Path.rglob() with
  identical pattern semantics (*, ?, [...], whole-component **; dotfiles matched; no
  descent through symlinked directories); recursive=True mirrors root.rglob(pattern).
  Leading "/" raises NotImplementedError("Non-relative patterns are unsupported");
  empty pattern without recursive raises ValueError(f"Unacceptable pattern:
  {pattern!r}"); "**" inside a partial component raises ValueError("Invalid pattern:
  '**' can only be an entire path component"); non-dir root yields nothing; matching
  via re.compile(fnmatch.translate(part)).match per component; "" (trailing slash)
  matches the directory itself; ".." components traverse upward.
- class RewriteRelativeImports(cst.CSTTransformer): __init__(self, package: str,
  filename: str) -> None; leave_ImportFrom(self, original_node: cst.ImportFrom,
  updated_node: cst.ImportFrom) -> cst.CSTNode: count the import's dots (level =
  len(updated_node.relative)); non-relative imports pass through; split the current
  package dotted name into parts (empty list for a top-level module); level beyond the
  package depth raises ValueError(f"{filename}: relative import beyond top-level
  package"); otherwise build the absolute prefix parts[: len(parts) - level + 1], append
  the textual module name when present (via cst.Module([]).code_for_node), and return
  the node with module=cst.parse_expression(".".join(prefix)) and relative=().
- def process_module(task: Any) -> tuple[dict[str, str],]: task is (path_string,
  relative_path, name, is_package); package = name for packages else the parent dotted
  path (name.rpartition(".")[0]); read via tokenize.open; cst.parse_module; rewrite
  relative imports with RewriteRelativeImports(package, path); compile(text, path,
  "exec", dont_inherit=True) as a syntax gate; SyntaxError/UnicodeError/ValueError/
  cst.ParserSyntaxError re-raise as ValueError(f"Cannot process {path}: {exc}").
  Returns (name, {"path": relative_path, "package": is_package, "source": text}).
  Runs in worker processes, so it must stay module-level and picklable.
- def collect(root: Path, output: Path) -> tuple[dict[str, Any], dict[str, Any]]:
  require root/__init__.py (else ValueError("Input must be a regular package directory
  containing __init__.py")) and root.name.isidentifier() (else ValueError("Package
  directory name must be a Python identifier")). Walk sorted(_scandir_glob(root, "*",
  recursive=True)), skipping the output file itself and any path under an excluded build
  directory (root/"output", plus output.parent when it lies inside root but is not root
  itself); any symlink raises ValueError(f"Symlinks are not supported: {path}"); skip
  non-files and paths containing __pycache__ or .git components; .so/.pyd/.dll/.dylib
  raise ValueError(f"Native libraries cannot be bundled: {path}"); .py files map to
  dotted module names "{root.name}.{relative path minus .py}" (dropping the __init__
  component for packages), every component must be an identifier (else ValueError
  "Invalid module path: {rel}"), duplicate names raise ValueError("A module and package
  have the same name: {name}"); all other files except .pyc/.pyo are embedded as
  base64 in the data dict keyed by the POSIX relative path. Process the .py tasks with
  ProcessPoolExecutor(max_workers=4).map(process_module, tasks). Returns (modules,
  data).
- RUNTIME: str = a module-level raw string literal (delimited with a triple-quoted raw
  string in the source) containing the embedded bundle runtime source. Its required
  contents: import base64, hashlib, importlib.abc, importlib.machinery, importlib.util,
  os, pathlib, sys, tempfile, threading under names prefixed "_bundle_"; a threading.RLock
  and a module-global temp-dir handle; _bundle_materialize() that, under the lock, on
  first call creates tempfile.TemporaryDirectory(prefix="pybundle-"), writes each
  module's source (utf-8) and each base64 data file under <tempdir>/_bundle_name/<path>,
  and returns that root Path; class _BundleLoader(importlib.abc.SourceLoader) with
  get_filename (raises ImportError for foreign names), get_data, get_source,
  is_package, exec_module (compile with dont_inherit=True into module.__dict__), and
  get_resource_reader returning importlib.readers.FileReader for packages (None
  otherwise); class _BundleFinder(importlib.abc.MetaPathFinder) whose find_spec builds a
  spec via importlib.util.spec_from_file_location with the loader and
  submodule_search_locations for packages; insert the finder at sys.meta_path[0];
  materialize the root; build the root package spec; then two branches: when run as
  __main__ (mirror python -m package): create and exec the package __init__ via the
  spec, register it in sys.modules, and runpy.run_module("<name>.__main__",
  run_name="__main__", alter_sys=True), raising SystemExit("This package has no
  __main__.py") when absent; otherwise (imported): execute the original initializer in
  an isolated module from the spec, publish it as sys.modules[_bundle_name], and remove
  it on any BaseException during execution. Runtime helpers must stay out of the
  package namespace.
- def render(name: str, modules: dict[str, Any], data: str) -> str: parse the root
  module source with cst to extract its docstring. Output lines: the original docstring
  via repr() when present, else a triple-double-quoted docstring containing the text
  "Single-file package bundle."; the comment "# Generated by consolidate.py; do not
  edit embedded sources."; f"_bundle_name = {name!r}"; "_bundle_modules = {}"; then for
  each module (blank line, f"# ===== {mod} =====", f"_bundle_modules[{mod!r}] =
  {entry!r}"); then a blank line, "# ===== package data (base64) =====",
  f"_bundle_data = {data!r}", and RUNTIME. Join with "\n" plus a trailing newline.
- def verify(root: Path, output: Path) -> None: differential smoke test. Probe script:
  import importlib, json, sys; import the package named by sys.argv[1]; print
  json.dumps of {"name", "doc", "public": sorted non-underscore dir() entries, "all":
  getattr(m, "__all__", None)} with sort_keys=True, default=repr. In a
  tempfile.TemporaryDirectory(prefix="bundle-check-"): copy the bundle to
  <td>/{root.name}.py; run [sys.executable, "-c", probe, root.name] with cwd=td and
  PYTHONPATH set first to root.parent, then to td (subprocess.run, capture_output,
  text=True, timeout=60); a non-zero exit raises RuntimeError("Verification import
  failed for {location}:\n{stderr}"); differing stdout raises RuntimeError(
  "Verification mismatch:\noriginal: {first}\nbundle: {second}"). On success print to
  stderr "Verification passed: initializer import and public-name smoke test." and
  "Run the package{chr(0x2019)}s own test suite against the bundle for stronger
  verification." (chr(0x2019) is a right single quotation mark).
- def main(argv: list[str] | None = None) -> int: see CLI. Entry guard:
  raise SystemExit(main()).

CLI SURFACE
- argparse.ArgumentParser(description=__doc__, formatter_class=
  argparse.RawDescriptionHelpFormatter, epilog= the exact text "Limitations: no native
  extensions/shared libraries; distribution metadata, entry-point registration,
  namespace root packages, external files and dynamic relative imports are not bundled.
  Import timing is preserved rather than hoisted. LibCST preserves source comments and
  formatting when rewriting imports. Uses four worker processes. Resource files are
  extracted to a temporary directory. Verification is a smoke test only.").
- "package": type=Path, nargs="*", default=[Path()], metavar="PACKAGE", help "path(s)
  to the regular package director(y/ies) (default: current directory)".
- -o/--output: type=Path, help "output file, named <package>.py (default:
  ./output/<package>.py)".
- -v/--verify: store_true, help "compare root import and public names in subprocesses".

MAIN FLOW
- packages = args.package or [Path()]; --output with more than one package prints
  "error: --output cannot be combined with multiple packages" to stderr and returns 1.
- Per package: root = package.resolve(strict=True); output = (args.output when given,
  else Path("output") / (root.name + ".py")).resolve(); root must be a directory
  (ValueError "Package path must be a directory"); output.name must equal root.name +
  ".py" (ValueError f"Output must be named {root.name}.py so imports resolve
  correctly"); collect, render, compile(content, str(output), "exec") as a gate,
  mkdir output.parent, write_text(content, encoding="utf-8"); optional verify; print
  "Wrote {output} ({n} modules, {m} data files)" to stdout.
- OSError/ValueError/RuntimeError/subprocess.TimeoutExpired per package print
  "error: {exc}" to stderr and set exit code 1; other packages still process. Return 0
  when all succeeded.

EDGE CASES & ERROR HANDLING
- Missing libcst: immediate SystemExit with the install hint (exit code 1).
- Non-package directories, non-identifier names, symlinks, native libraries, invalid
  module paths, name collisions, unparseable sources: per-package ValueError, message
  on stderr, exit 1, nothing written for that package.
- Build artifacts under root/output (or the actual output parent) are excluded from
  the bundle so reruns do not embed previous output.
- __pycache__, .git, .pyc, .pyo are always excluded; everything else non-.py is data.
- Verification failures raise RuntimeError (caught in main); import of either copy
  failing is an error, not a pass.

NON-FUNCTIONAL
- Four worker processes for module rewriting (ProcessPoolExecutor max_workers=4); the
  parent only assembles. Output file is written once after a successful compile gate;
  no atomic rename is required.
- The bundle preserves per-module namespaces, import ordering, comments, and formatting
  (LibCST); resource files extract lazily on first import into a per-process temp dir.
- Deterministic: files walked sorted; module dicts keyed by dotted names."""

from __future__ import annotations
import argparse
import base64
from fnmatch import translate
import os
from pathlib import Path
import re
import shutil
import sys
import tokenize
from typing import TYPE_CHECKING, Any

from loguru import logger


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
        msg_0 = "Non-relative patterns are unsupported"
        raise NotImplementedError(msg_0)
    parts = [part for part in pattern.split("/") if part and part != "."]
    if pattern and pattern.endswith("/"):
        parts.append("")
    if recursive:
        parts.insert(0, "**")
    elif not pattern:
        msg_0 = f"Unacceptable pattern: {pattern!r}"
        raise ValueError(msg_0)
    for part in parts:
        if part not in ("", "**") and "**" in part:
            msg_0 = "Invalid pattern: '**' can only be an entire path component"
            raise ValueError(msg_0)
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


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

try:
    import libcst as cst
except ImportError:
    msg = "libcst is required; install it with: python -m pip install libcst"
    raise SystemExit(msg)


class RewriteRelativeImports(cst.CSTTransformer):
    def __init__(self, package: str, filename: str) -> None:
        self.package = package
        self.filename = filename

    def leave_ImportFrom(self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom) -> cst.CSTNode:
        level = len(updated_node.relative)
        if not level:
            return updated_node
        parts = self.package.split(".") if self.package else []
        if level > len(parts):
            msg = f"{self.filename}: relative import beyond top-level package"
            raise ValueError(msg)
        prefix = parts[: len(parts) - level + 1]
        if updated_node.module is not None:
            prefix.append(cst.Module([]).code_for_node(updated_node.module))
        return updated_node.with_changes(module=cst.parse_expression(".".join(prefix)), relative=())


def process_module(task: Any) -> tuple[dict[str, str],]:
    path_string, relative_path, name, is_package = task
    path = Path(path_string)
    package = name if is_package else name.rpartition(".")[0]
    try:
        with tokenize.open(path) as f:
            text = f.read()
        tree = cst.parse_module(text)
        text = tree.visit(RewriteRelativeImports(package, str(path))).code
        compile(text, str(path), "exec", dont_inherit=True)
    except (SyntaxError, UnicodeError, ValueError, cst.ParserSyntaxError) as exc:
        msg = f"Cannot process {path}: {exc}"
        raise ValueError(msg) from exc
    return name, {"path": relative_path, "package": is_package, "source": text}


def collect(root: Path, output: Path) -> tuple[dict[str, Any], dict[str, Any]]:

    from concurrent.futures import ProcessPoolExecutor

    if not (root / "__init__.py").is_file():
        msg = "Input must be a regular package directory containing __init__.py"
        raise ValueError(msg)
    if not root.name.isidentifier():
        msg = "Package directory name must be a Python identifier"
        raise ValueError(msg)
    modules = {}
    data = {}
    tasks = []
    seen = set()
    # An output directory inside the package is a build artifact, not input.
    excluded_dirs = {root / "output"}
    if output.parent != root and output.parent.is_relative_to(root):
        excluded_dirs.add(output.parent)
    for path in sorted(_scandir_glob(root, "*", recursive=True)):
        if path == output or any(path.is_relative_to(d) for d in excluded_dirs):
            continue
        if path.is_symlink():
            msg = f"Symlinks are not supported: {path}"
            raise ValueError(msg)
        if not path.is_file() or "__pycache__" in path.parts or ".git" in path.parts:
            continue
        rel = path.relative_to(root)
        if path.suffix in (".so", ".pyd", ".dll", ".dylib"):
            msg = f"Native libraries cannot be bundled: {path}"
            raise ValueError(msg)
        if path.suffix == ".py":
            pieces = list(rel.parts)
            is_package = pieces[-1] == "__init__.py"
            pieces[-1] = pieces[-1][:-3]
            if is_package:
                pieces.pop()
            if not all(p.isidentifier() for p in pieces):
                msg = f"Invalid module path: {rel}"
                raise ValueError(msg)
            name = ".".join([root.name, *pieces])
            if name in seen:
                msg = f"A module and package have the same name: {name}"
                raise ValueError(msg)
            seen.add(name)
            tasks.append((str(path), rel.as_posix(), name, is_package))
        elif path.suffix not in (".pyc", ".pyo"):
            data[rel.as_posix()] = base64.b64encode(path.read_bytes()).decode("ascii")
    with ProcessPoolExecutor(max_workers=4) as pool:
        modules = dict(pool.map(process_module, tasks))
    return modules, data


RUNTIME: str = r"""
# ===== bundle runtime =====
import base64 as _bundle_base64
import hashlib as _bundle_hashlib
import importlib.abc as _bundle_abc
import importlib.machinery as _bundle_machinery
import importlib.util as _bundle_util
import os as _bundle_os
import pathlib as _bundle_pathlib
import sys as _bundle_sys
import tempfile as _bundle_tempfile
import threading as _bundle_threading

_bundle_lock = _bundle_threading.RLock()
_bundle_temp = None

def _bundle_materialize():
    global _bundle_temp
    with _bundle_lock:
        if _bundle_temp is None:
            # Keep the TemporaryDirectory alive for the life of the interpreter.
            _bundle_temp = _bundle_tempfile.TemporaryDirectory(prefix='pybundle-')
            root = _bundle_pathlib.Path(_bundle_temp.name) / _bundle_name
            root.mkdir()
            for item in _bundle_modules.values():
                target = root / item['path']
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(item['source'], encoding='utf-8')
            for name, value in _bundle_data.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(_bundle_base64.b64decode(value))
        return _bundle_pathlib.Path(_bundle_temp.name) / _bundle_name

class _BundleLoader(_bundle_abc.SourceLoader):
    def __init__(self, name):
        self.name = name
    def get_filename(self, fullname):
        if fullname != self.name:
            raise ImportError(fullname)
        return str(_bundle_materialize() / _bundle_modules[fullname]['path'])
    def get_data(self, path):
        return _bundle_pathlib.Path(path).read_bytes()
    def get_source(self, fullname):
        if fullname != self.name:
            raise ImportError(fullname)
        return _bundle_modules[fullname]['source']
    def is_package(self, fullname):
        return _bundle_modules[fullname]['package']
    def exec_module(self, module):
        source = self.get_source(module.__spec__.name)
        exec(compile(source, self.get_filename(module.__spec__.name), 'exec', dont_inherit=True), module.__dict__)
    def get_resource_reader(self, fullname):
        if not self.is_package(fullname):
            return None
        # Standard reader supports both legacy APIs and importlib.resources.files.
        from importlib.readers import FileReader
        return FileReader(self)

class _BundleFinder(_bundle_abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        item = _bundle_modules.get(fullname)
        if item is None:
            return None
        loader = _BundleLoader(fullname)
        return _bundle_util.spec_from_file_location(fullname, loader.get_filename(fullname), loader=loader,
            submodule_search_locations=[str(_bundle_pathlib.Path(loader.get_filename(fullname)).parent)] if item['package'] else None)

# Register before running __init__: it can import its own submodules.
_bundle_finder = _BundleFinder()
_bundle_sys.meta_path.insert(0, _bundle_finder)
_bundle_root = _bundle_materialize()
_bundle_root_spec = _bundle_util.spec_from_file_location(
    _bundle_name, str(_bundle_root / '__init__.py'), loader=_BundleLoader(_bundle_name),
    submodule_search_locations=[str(_bundle_root)])

if __name__ == '__main__':
    # Match python -m package: initialize the package, then run package.__main__.
    import importlib as _bundle_importlib
    import runpy as _bundle_runpy
    _bundle_pkg = _bundle_util.module_from_spec(_bundle_root_spec)
    _bundle_sys.modules[_bundle_name] = _bundle_pkg
    _bundle_root_spec.loader.exec_module(_bundle_pkg)
    if _bundle_name + '.__main__' not in _bundle_modules:
        raise SystemExit('This package has no __main__.py')
    _bundle_runpy.run_module(_bundle_name + '.__main__', run_name='__main__', alter_sys=True)
else:
    # Execute the original initializer in an isolated dictionary, then publish it.
    # Runtime helpers remain in the loader's globals, not the package namespace.
    _bundle_real = _bundle_util.module_from_spec(_bundle_root_spec)
    _bundle_sys.modules[_bundle_name] = _bundle_real
    try:
        _bundle_root_spec.loader.exec_module(_bundle_real)
    except BaseException:
        _bundle_sys.modules.pop(_bundle_name, None)
        raise
"""


def render(name: str, modules: dict[str, Any], data: str) -> str:
    # Independent module dictionaries prevent collisions even for private names.
    root_tree = cst.parse_module(modules[name]["source"])
    doc = root_tree.get_docstring()
    lines = [
        (repr(doc) if doc else '"""Single-file package bundle."""'),
        "# Generated by consolidate.py; do not edit embedded sources.",
        f"_bundle_name = {name!r}",
        "_bundle_modules = {}",
    ]
    for mod, entry in modules.items():
        lines.extend(["", f"# ===== {mod} =====", f"_bundle_modules[{mod!r}] = {entry!r}"])
    lines += ["", "# ===== package data (base64) =====", f"_bundle_data = {data!r}", RUNTIME]
    return "\n".join(lines) + "\n"


def verify(root: Path, output: Path) -> None:

    # A differential smoke test, not proof of full behavioral equivalence.
    import subprocess
    import tempfile

    probe = r"""import importlib, json, sys
m=importlib.import_module(sys.argv[1])
print(json.dumps({'name':m.__name__,'doc':m.__doc__,'public':sorted(x for x in dir(m) if not x.startswith('_')), 'all':getattr(m,'__all__',None)}, sort_keys=True, default=repr))"""
    with tempfile.TemporaryDirectory(prefix="bundle-check-") as td:
        target = Path(td) / (root.name + ".py")
        shutil.copy2(output, target)
        results = []
        for location in (root.parent, Path(td)):
            env = os.environ.copy()
            env["PYTHONPATH"] = str(location)
            p = subprocess.run(
                [sys.executable, "-c", probe, root.name], cwd=td, env=env, capture_output=True, text=True, timeout=60
            )
            if p.returncode:
                msg = f"Verification import failed for {location}:\n{p.stderr}"
                raise RuntimeError(msg)
            results.append(p.stdout)
        if results[0] != results[1]:
            msg = f"Verification mismatch:\noriginal: {results[0]}\nbundle: {results[1]}"
            raise RuntimeError(msg)
    print("Verification passed: initializer import and public-name smoke test.", file=sys.stderr)
    print("Run the package’s own test suite against the bundle for stronger verification.", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:

    import subprocess

    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Limitations: no native extensions/shared libraries; distribution metadata, entry-point registration, namespace root packages, external files and dynamic relative imports are not bundled. Import timing is preserved rather than hoisted. LibCST preserves source comments and formatting when rewriting imports. Uses four worker processes. Resource files are extracted to a temporary directory. Verification is a smoke test only.",
    )
    parser.add_argument(
        "package",
        type=Path,
        nargs="*",
        default=[Path()],
        metavar="PACKAGE",
        help="path(s) to the regular package director(y/ies) (default: current directory)",
    )
    parser.add_argument(
        "-o", "--output", type=Path, help="output file, named <package>.py (default: ./output/<package>.py)"
    )
    parser.add_argument(
        "-v", "--verify", action="store_true", help="compare root import and public names in subprocesses"
    )
    args = parser.parse_args(argv)
    packages = args.package or [Path()]
    if args.output is not None and len(packages) > 1:
        print("error: --output cannot be combined with multiple packages", file=sys.stderr)
        return 1
    exit_code = 0
    for package in packages:
        try:
            root = package.resolve(strict=True)
            output = (args.output if args.output is not None else Path("output") / (root.name + ".py")).resolve()
            if not root.is_dir():
                msg = "Package path must be a directory"
                raise ValueError(msg)
            if output.name != root.name + ".py":
                msg = f"Output must be named {root.name}.py so imports resolve correctly"
                raise ValueError(msg)
            modules, data = collect(root, output)
            content = render(root.name, modules, data)
            compile(content, str(output), "exec")
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(content, encoding="utf-8")
            if args.verify:
                verify(root, output)
            print(f"Wrote {output} ({len(modules)} modules, {len(data)} data files)")
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            print(f"error: {exc}", file=sys.stderr)
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
