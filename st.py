#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: st.py, tapes a pure-Python package into one runnable .py bundle.

PURPOSE & SCOPE
- Single-file CLI "st" for Linux and Termux/Android; shebang
  "#!/data/data/com.termux/files/usr/bin/env python"; __version__ = "0.1.0";
  __all__ = ["BuildError", "__version__", "main", "tape"].
- Bundles a pure-Python package or module (plus optional data files) into one self-contained .py
  file: the file embeds every module source and data file and carries a stdlib-only runtime shim
  that installs an import hook serving them from the virtual directory /st_vfs (VFS_PREFIX).
- No third-party dependencies anywhere; generated bundles require only the Python 3.12+ stdlib.

FUNCTIONAL REQUIREMENTS
- CLI "st [SOURCE ...]": each SOURCE is a package directory, a .py file, or an importable module
  name (default ["."]); writes <name>_bundle.py by default; -o - writes the bundle to stdout.
- Exit codes: 0 success (stdout output returns 0 immediately); 1 on BuildError (stderr line
  "error: {exc}"); argparse failures exit 2 as usual.
- Bundle layout, in order: shebang "#!/usr/bin/env python3" (omitted with --no-shebang); comment
  banner; runtime shim with the embedded payload; single trailing newline.
- Generated bundle behavior: importable as a module (installs the meta-path finder at import);
  runnable via "python <bundle>" which executes the entry point; exposes helper functions
  data_bytes, data_text, extract_data, embedded_modules, embedded_data_files.
- Entry resolution: module bundle -> the module name; package bundle -> the package name when
  {top}.__main__ is embedded, else no entry; --entry overrides with MOD or MOD:FUNC. MOD must be
  embedded; the FUNC part must be a valid identifier. Running with no entry prints to stderr
  "st: this bundle has no entry point (the source package has no __main__.py); import it from
  Python instead" and raises SystemExit(2).
- CLI validation: parser.error("--no-data and --data are mutually exclusive");
  parser.error("--output cannot be used with multiple sources").
- Data embedding: --data PATTERN... embeds only matching files; --no-data embeds none; default
  embeds all non-code files for package targets; for single-module targets data files are
  embedded only when --data patterns are given (siblings of the module file, basename-keyed).
- Output: "[st] wrote {path} ({size}); run it with: python {name} ..." per source on stdout
  (size via a B/KiB/MiB human formatter); warnings raised during taping are captured
  (warnings.catch_warnings + simplefilter("always")) and re-printed to stderr as
  "[st] warning: {message}".
- Warning texts (UserWarning): "namespace package support: synthesized an empty __init__ for:
  {names} (PEP 420 namespace packages are converted to regular packages in bundles)" where names
  is the synthesized list joined by ", " or the top name; "skipped native extension artifact(s)
  {names}: st builds pure-Python bundles only (C extensions are not embedded)"; "package name
  {top!r} shadows a standard-library module: inside the generated bundle the embedded copy takes
  precedence over the standard library for the whole process" when the top name is in
  sys.stdlib_module_names; "output file {name!r} has the same name as the embedded package
  {top!r}: importing the bundle under this name will shadow the embedded package -- pick a
  different file name" when the output stem equals the top name.

PUBLIC INTERFACE
- class BuildError(Exception): all build failures raise this with the exact messages pinned
  throughout this spec.
- def tape(target: str | os.PathLike[str], output: str | os.PathLike[str] | None = None, *,
  entry: str | None = None, include_data: list[str] | tuple[str, ...] | None = None,
  exclude: list[str] | tuple[str, ...] = (), search_paths: list[str] | tuple[str, ...] = (),
  shebang: bool = True, compress: bool = False, validate: bool = True,
  header: str | None = None) -> Path | None: build and write one bundle; output "-" streams to
  stdout and returns None; parent dirs are created; mode gets 0o755 OR-ed in when shebang.
- def main(argv: list[str] | tuple[str, ...] | None = None) -> int: CLI driver; guard
  "if __name__ == '__main__': raise SystemExit(main())".
- Dataclasses: _Target(kind: str, name: str, path: Path, namespace: bool); _Bundle(top: str,
  kind: str, root: Path, namespace: bool, modules: dict[str, str] = {}, packages: set[str] = {},
  data: dict[str, bytes] = {}, synthesized: list[str] = [], skipped_native: list[str] = [])
  with dataclass field(default_factory=...) for the mutables.
- Constants: VFS_PREFIX = "/st_vfs"; _SYNTH_INIT =
  "# synthesized by st: namespace package without __init__.py\n"; _RUNTIME_TEMPLATE (the runtime
  shim source with @@TOKEN@@ placeholders); _NATIVE_SUFFIXES = (".so", ".pyd");
  _DENIED_DIR_PATTERNS and _DENIED_FILE_PATTERNS (values in ARCHITECTURE).
- argparse (prog "st", description "Tape a pure-Python package (and its data files) into a
  single self-contained .py bundle."): sources nargs="*" default ["."] metavar SOURCE;
  -o/--output metavar FILE (default <name>_bundle.py; "-" for stdout); --entry metavar
  "MOD|MOD:FUNC"; --data nargs="+" metavar PATTERN default None; --no-data store_true;
  --exclude nargs="+" metavar PATTERN default []; --search-path action="append" dest
  search_paths metavar DIR default []; --compress store_true; --no-shebang store_true;
  --no-validate store_true; --header metavar TEXT default None; --version -> "st {__version__}".
- Internal helpers (exact signatures): _pattern_variants(pattern: str) -> list[list[str]];
  _full_match(pat: list[str], segs: list[str]) -> bool; _matches(pattern: str,
  segments: list[str]) -> bool; _any_match(patterns: tuple[str, ...], segments: list[str]) ->
  bool; _denied(parts: tuple[str, ...]) -> bool; _read_source(path: Path) -> str;
  _validate_top_name(name: str) -> None; _resolve(target: Any,
  search_paths: tuple[Path, ...]) -> _Target; _check_module_name(name: str, origin: Path) ->
  None; _collect_package(target: _Target, include_data: tuple[str, ...] | None, exclude:
  tuple[str, ...]) -> _Bundle; _collect_module(target: _Target, include_data:
  tuple[str, ...] | None, exclude: tuple[str, ...]) -> _Bundle; _collect(target: Any,
  include_data: tuple[str, ...] | None, exclude: tuple[str, ...], search_paths:
  tuple[Path, ...]) -> _Bundle; _b64_literal(data: bytes, width: int = 88) -> str;
  _emit_mapping(mapping: dict[str, bytes]) -> str; _human(n: int) -> str; _banner(bundle:
  _Bundle, entry: str | None, compress: bool, header_lines: list[str]) -> str; _render(bundle:
  _Bundle, entry: str | None, *, compress: bool, shebang: bool, header: str | None) -> str;
  _resolve_entry(bundle: _Bundle, entry: str | None) -> str | None; _validate_modules(bundle:
  _Bundle) -> None; _build_parser() -> argparse.ArgumentParser.

ARCHITECTURE & ALGORITHMS
- Pattern language (--data/--exclude): a pattern is slash-separated segments; a bare token is
  also tried as dot-separated segments; an empty pattern raises BuildError("empty pattern"). A
  pattern matches a path when any variant fully matches any contiguous run of one or more
  segments; a "**" segment matches zero or more segments; other segments use
  fnmatch.fnmatchcase.
- Denylist applied to every collected path regardless of options: reject when any segment starts
  with "." or matches __pycache__, .pytest_cache, .mypy_cache, .ruff_cache, .tox, .git, .hg,
  .svn, .idea, .vscode, *.egg-info, *.dist-info, node_modules, .venv, venv; reject when the
  final segment matches *.pyc, *.pyo, *.so, *.pyd, *.pth, *.egg, .DS_Store, Thumbs.db; .so/.pyd
  hits are recorded in bundle.skipped_native.
- Target resolution (_resolve): directory -> package named by its basename (identifier and not a
  keyword, else BuildError "{name!r} is not a valid Python module name (identifiers only; rename
  the package/module or point st at a correctly named directory)"); a directory with no .py file
  anywhere raises BuildError "directory {p} contains no .py files; st only builds pure-Python
  packages (C extensions are not embedded)"; namespace=True when __init__.py is absent. A file:
  suffix must be ".py"; "__init__.py" raises BuildError "{p}: point st at the package directory,
  not its __init__.py"; stem validated like a package name. Otherwise the string is a module
  name: dotted names raise BuildError "dotted names are not supported: {raw!r} (tape the
  top-level package; submodules resolve automatically; if you meant a file path, check that it
  exists)"; invalid identifiers raise BuildError "target {raw!r} is neither an existing path nor
  a valid Python module name"; the name is searched under expanduser'd --search-path entries
  then sys.path: package dir containing __init__.py, then <name>.py, then any directory holding
  a .py somewhere (namespace package); exhausted -> BuildError "could not find module or package
  named {name!r} (searched --search-path entries and sys.path)".
- _read_source: read_bytes, tokenize.detect_encoding on the raw bytes (SyntaxError ->
  BuildError "{path}: cannot detect encoding ({exc})"), decode (UnicodeDecodeError ->
  BuildError "{path}: cannot decode as {encoding!r} ({exc})"), OSError -> BuildError
  "{path}: cannot read file ({exc})".
- Package collection: walk sorted(_scandir_glob(root, "*", recursive=True)); files only; denied
  paths skipped. .py files: module name = top + subpackage segments + stem, with "__init__"
  mapping to the package name itself; every dot segment must be a valid non-keyword identifier
  (BuildError "{origin.name!r} does not form a valid importable module name ({name!r}): segment
  {seg!r} is not a valid identifier"); --exclude matches the dotted name segments; sources
  stored in bundle.modules. Every ancestor directory of a .py file becomes a package; packages
  without an embedded __init__ get the synthesized _SYNTH_INIT source and are listed in
  bundle.synthesized. Non-.py files: embedded as data under key top + "/" + posix rel path when
  include_data is None or a pattern matches the rel segments, minus excludes. Empty module set
  -> BuildError "no modules collected from {root} (everything excluded?)".
- Module collection: one module; BuildError "the only module {name!r} is excluded by pattern"
  when excluded; data only when include_data is a non-empty tuple: non-denied sibling files
  (basename key) matching include_data and not exclude.
- Rendering (_render): uncompressed payload = _emit_mapping of {module: base64(source bytes)},
  repr(sorted(packages)), _emit_mapping of {data key: base64(bytes)}, BLOB literal "None".
  Compressed (--compress): json.dumps({"m": {module: b64}, "p": sorted(packages), "d": {key:
  b64}}, sort_keys=True).encode("utf-8") -> zlib.compress(payload, 9) -> base64 literal; module
  and data literals become "None", packages literal "[]". Placeholders @@VERSION@@, @@GENERATED@@
  (UTC "%Y-%m-%d %H:%M:%S UTC"), @@VFS@@, @@ENTRY@@ (repr of entry), @@MODULES@@, @@PACKAGES@@,
  @@DATA@@, @@TOPS@@ (repr of sorted top-level module names), @@BLOB@@ are substituted into
  _RUNTIME_TEMPLATE with re.sub(r"@@[A-Z0-9_]+@@", lambda m: subs[m.group(0)], ...).
- _b64_literal(data, width=88): base64 text; "" -> "''"; one chunk -> repr(chunk); several
  chunks -> parenthesized literal with each chunk repr on its own line indented 8 spaces,
  closing paren at 4 spaces. _emit_mapping: "{}" when empty, else lines "    {key!r}:
  {literal}," sorted by key. _human(n): "%d B" for < 1024, else divide by 1024 into KiB/MiB
  with "%.1f %s", capped at MiB.
- Banner (every line prefixed "# "): 74 "="; "st bundle  |  generated by st v{__version__}"; 74
  "-"; "source package : {top}  ({root})"; "modules        : {n} embedded ({p} package(s), {s}
  synthesized)"; "data files     : {n} embedded ({human} or 'none')"; "entry point    : {entry
  line}" where no entry -> "none  (import-only bundle: no __main__ was found)", MOD -> "{MOD}
  (python <file> [args...] runs {MOD} as __main__)", MOD:FUNC -> "{MOD:FUNC}   (python <file>
  [args...] calls {MOD:FUNC})"; "source size    : {human}" plus "  (payload zlib-compressed)"
  when compress; "generated      : {UTC}"; 74 "-"; static lines "Self-contained: requires only
  the Python 3.12+ standard library.", "Import this file as a module to use the embedded
  package, or run it", "directly to execute the entry point.  Embedded data files are served",
  "from the virtual directory /st_vfs via importlib.resources / pkgutil."; 74 "="; then any
  --header lines as "# " comments (blank lines dropped).
- Runtime shim (module-level constant _RUNTIME_TEMPLATE, a raw string; all internal names
  prefixed _st_): imports base64, importlib(.abc/.machinery/.resources.abc), io, sys, warnings
  under aliased names; module constants _ST_VERSION, _ST_GENERATED, _ST_VFS, _ST_ENTRY,
  _ST_MODULES, _ST_PACKAGES (frozenset), _ST_DATA, _ST_TOPS (frozenset), _ST_BLOB; a non-None
  blob is inflated at import (zlib.decompress + json.loads) to fill modules/packages/data.
- Shim import machinery: _StLoader(importlib.abc.Loader): create_module -> None; exec_module
  exec's get_code into the module dict; is_package; get_filename -> virtual path
  (/st_vfs/<dotted>.py, or .../<pkg>/__init__.py for packages); get_source decodes base64 with a
  cache and raises ImportError("module %r is not embedded in this bundle", name=name) on a miss;
  get_code compiles with dont_inherit=True; get_data serves virtual paths from _ST_DATA
  (FileNotFoundError "no embedded data file for virtual path %r"); get_resource_reader returns a
  _StResources for embedded names else None.
- _StFinder(importlib.abc.MetaPathFinder): find_spec returns None for unknown names, else a
  ModuleSpec(origin=virtual path, is_package=..., has_location=True, submodule_search_locations
  =[virtual dir] for packages). _st_install() runs at import: idempotent (no-op when a
  _StFinder is already on sys.meta_path), otherwise inserts at index 0; it also evicts
  previously imported real modules whose top-level name is in _ST_TOPS (except the bundle module
  itself) from sys.modules, warning RuntimeWarning "st: replaced {n} previously imported
  module(s) ({preview}) with the embedded copies from this bundle" with up to 6 sorted names
  plus " ..." when there are more.
- Shim virtual filesystem for importlib.resources: _StDir/_StFile/_StMissing implement
  importlib.resources.abc.Traversable (is_dir/is_file/iterdir/read_bytes/read_text/open/
  joinpath//); missing nodes report not-dir/not-file and raise FileNotFoundError on reads;
  files are read-only (open supports "r"/"rt"/"tr" via StringIO and "rb" via BytesIO, other
  modes raise OSError "embedded data files are read-only"); descending from a file raises
  NotADirectoryError. A lazily built directory tree derives from the _ST_DATA keys;
  _StResources(TraversableResources).files() maps a module to its parent package directory (a
  package maps to itself, a top-level module to the root, others to their parent).
- Shim public helpers: data_bytes(key) -> bytes (KeyError "no embedded data file %r (%d file(s)
  embedded)"); data_text(key, encoding="utf-8"); extract_data(target_dir=None) -> Path (default
  tempfile.mkdtemp(prefix="st_data_"); writes every data file under the target preserving key
  paths, mkdirs as needed); embedded_modules() -> sorted tuple; embedded_data_files() -> sorted
  tuple.
- Entry execution (_st_run_entry, called from the shim's __main__ guard): no entry -> stderr
  message above + SystemExit(2); "MOD:FUNC" -> importlib.import_module(MOD), sys.argv[0] = the
  module's virtual path, resolve FUNC (missing or not callable -> stderr "st: entry point
  {entry!r} is not a callable attribute of {module!r}" + SystemExit(1)), call it, and
  SystemExit(result) when the return value is not None; plain "MOD" -> runpy.run_module(MOD,
  run_name="__main__", alter_sys=True).

EDGE CASES & ERROR HANDLING
- Source encodings honored via tokenize.detect_encoding (PEP 263); undecodable sources fail the
  build with a path-qualified BuildError.
- Validation (default on): every module compiles at its virtual path (BuildError "module
  {name!r} does not compile: {exc}") and the final bundle text compiles at "<st bundle>"
  (BuildError "generated bundle does not compile: {exc}"); --no-validate skips both checks.
- Entry "--entry mod:attr" with a bad module raises BuildError "entry module {mod!r} is not
  embedded (bundle has {n} module(s) rooted at {top!r})"; a non-identifier attr raises
  BuildError "entry point attribute {attr!r} is not a valid identifier".
- stdout output ("-") writes the text via sys.stdout.write and skips the per-source success
  print; main returns 0 right after the first such source.
- Multiple sources build one bundle each, in order, stopping at the first error or stdout
  output; --output is refused with multiple sources.
- C extensions are never embedded; directories that only hold native code fail the "no .py
  files" check for directory targets.

NON-FUNCTIONAL
- Deterministic output apart from the generated timestamp: sorted directory walks, sorted mapping
  keys, json sort_keys=True.
- Zero third-party imports; the tool and generated bundles use only the standard library.
- Plain write_text for the bundle (UTF-8); executable bit applied via chmod(mode | 0o755) only
  when the shebang is kept; portable to Termux (no platform-specific APIs)."""

from __future__ import annotations
import argparse
import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fnmatch
from fnmatch import translate
import io
import json
import keyword
import os
from pathlib import Path
import re
import sys
import tokenize
from typing import TYPE_CHECKING, Any
import warnings
import zlib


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


__version__: str = "0.1.0"

__all__: list[str] = ["BuildError", "__version__", "main", "tape"]

VFS_PREFIX: str = "/st_vfs"


class BuildError(Exception):
    pass


def _pattern_variants(pattern: str) -> list[list[str]]:
    pattern = pattern.strip()
    if not pattern:
        msg = "empty pattern"
        raise BuildError(msg)
    variants: list[list[str]] = []
    if "/" in pattern:
        variants.append([s for s in pattern.split("/") if s not in ("", ".")])
    else:
        variants.append([pattern])
        dotted = [s for s in pattern.split(".") if s not in ("", ".")]
        if len(dotted) > 1:
            variants.append(dotted)
    return [v for v in variants if v]


def _full_match(pat: list[str], segs: list[str]) -> bool:
    if not pat:
        return not segs
    if pat[0] == "**":
        return any(_full_match(pat[1:], segs[i:]) for i in range(len(segs) + 1))
    if not segs:
        return False
    return fnmatch.fnmatchcase(segs[0], pat[0]) and _full_match(pat[1:], segs[1:])


def _matches(pattern: str, segments: list[str]) -> bool:
    n = len(segments)
    for pat in _pattern_variants(pattern):
        for i in range(n):
            for j in range(i + 1, n + 1):
                if _full_match(pat, segments[i:j]):
                    return True
    return False


def _any_match(patterns: tuple[str, ...], segments: list[str]) -> bool:
    return any(_matches(p, segments) for p in patterns)


_DENIED_DIR_PATTERNS: tuple[str, ...] = (
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".git",
    ".hg",
    ".svn",
    ".idea",
    ".vscode",
    "*.egg-info",
    "*.dist-info",
    "node_modules",
    ".venv",
    "venv",
)

_DENIED_FILE_PATTERNS: tuple[str, ...] = ("*.pyc", "*.pyo", "*.so", "*.pyd", "*.pth", "*.egg", ".DS_Store", "Thumbs.db")

_NATIVE_SUFFIXES: tuple[str, str] = (".so", ".pyd")


def _denied(parts: tuple[str, ...]) -> bool:
    for seg in parts:
        if seg.startswith("."):
            return True
        if any(fnmatch.fnmatchcase(seg, pat) for pat in _DENIED_DIR_PATTERNS):
            return True
    if parts:
        last = parts[-1]
        return any(fnmatch.fnmatchcase(last, pat) for pat in _DENIED_FILE_PATTERNS)
    return False


def _read_source(path: Path) -> str:
    raw = path.read_bytes()
    encoding = "utf-8"
    try:
        with io.BytesIO(raw) as bio:
            try:
                encoding, _ = tokenize.detect_encoding(bio.readline)
            except SyntaxError as exc:
                msg = f"{path}: cannot detect encoding ({exc})"
                raise BuildError(msg) from exc
        return raw.decode(encoding)
    except UnicodeDecodeError as exc:
        msg = f"{path}: cannot decode as {encoding!r} ({exc})"
        raise BuildError(msg) from exc
    except OSError as exc:
        msg = f"{path}: cannot read file ({exc})"
        raise BuildError(msg) from exc


@dataclass
class _Target:
    kind: str
    name: str
    path: Path
    namespace: bool


def _validate_top_name(name: str) -> None:
    if not name.isidentifier() or keyword.iskeyword(name):
        msg = (
            f"{name!r} is not a valid Python module name "
            f"(identifiers only; rename the package/module or point st "
            f"at a correctly named directory)"
        )
        raise BuildError(msg)


def _resolve(target: Any, search_paths: tuple[Path, ...]) -> _Target:
    raw = os.fspath(target) if isinstance(target, (str, os.PathLike)) else target
    if not isinstance(raw, str):
        msg = f"target must be a path or module name, got {type(target).__name__}"
        raise BuildError(msg)

    p = Path(raw).expanduser()

    if p.is_dir():
        _validate_top_name(p.name)
        if not any(_scandir_glob(p, "*.py", recursive=True)):
            msg = (
                f"directory {p} contains no .py files; st only builds "
                f"pure-Python packages (C extensions are not embedded)"
            )
            raise BuildError(msg)
        return _Target("package", p.name, p, namespace=not (p / "__init__.py").is_file())

    if p.is_file():
        if p.suffix != ".py":
            msg = f"{p}: only .py files can be taped (suffix {p.suffix!r})"
            raise BuildError(msg)
        if p.name == "__init__.py":
            msg = f"{p}: point st at the package directory, not its __init__.py"
            raise BuildError(msg)
        _validate_top_name(p.stem)
        return _Target("module", p.stem, p, namespace=False)

    name = raw
    if "." in name:
        msg = (
            f"dotted names are not supported: {raw!r} "
            f"(tape the top-level package; submodules resolve automatically; "
            f"if you meant a file path, check that it exists)"
        )
        raise BuildError(msg)
    if not name.isidentifier() or keyword.iskeyword(name):
        msg = f"target {raw!r} is neither an existing path nor a valid Python module name"
        raise BuildError(msg)
    bases: list[Path] = [Path(sp).expanduser() for sp in search_paths]
    bases += [Path(sp) for sp in sys.path]
    for base in bases:
        pkg_dir = base / name
        if (pkg_dir / "__init__.py").is_file():
            return _Target("package", name, pkg_dir.resolve(), namespace=False)
        mod_file = base / f"{name}.py"
        if mod_file.is_file():
            return _Target("module", name, mod_file.resolve(), namespace=False)
        if pkg_dir.is_dir() and any(_scandir_glob(pkg_dir, "*.py", recursive=True)):
            return _Target("package", name, pkg_dir.resolve(), namespace=True)
    msg = f"could not find module or package named {name!r} (searched --search-path entries and sys.path)"
    raise BuildError(msg)


_SYNTH_INIT: str = "# synthesized by st: namespace package without __init__.py\n"


@dataclass
class _Bundle:
    top: str
    kind: str
    root: Path
    namespace: bool
    modules: dict[str, str] = field(default_factory=dict)
    packages: set[str] = field(default_factory=set)
    data: dict[str, bytes] = field(default_factory=dict)
    synthesized: list[str] = field(default_factory=list)
    skipped_native: list[str] = field(default_factory=list)


def _check_module_name(name: str, origin: Path) -> None:
    for seg in name.split("."):
        if not seg.isidentifier() or keyword.iskeyword(seg):
            msg = (
                f"{origin.name!r} does not form a valid importable module name "
                f"({name!r}): segment {seg!r} is not a valid identifier"
            )
            raise BuildError(msg)


def _collect_package(target: _Target, include_data: tuple[str, ...] | None, exclude: tuple[str, ...]) -> _Bundle:
    root, top = target.path, target.name
    bundle = _Bundle(top=top, kind="package", root=root, namespace=target.namespace)

    dirs_with_py: set[Path] = set()

    for path in sorted(_scandir_glob(root, "*", recursive=True)):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        parts = rel.parts
        if _denied(parts):
            if path.suffix in _NATIVE_SUFFIXES:
                bundle.skipped_native.append(str(rel))
            continue

        if path.suffix == ".py":
            stem = path.stem
            pkg_parts = parts[:-1]
            name = ".".join((top, *pkg_parts, stem))
            if stem == "__init__":
                name = ".".join((top, *pkg_parts))
            _check_module_name(name, path)
            segments = name.split(".")
            if _any_match(exclude, segments):
                continue
            bundle.modules[name] = _read_source(path)
            if stem == "__init__":
                bundle.packages.add(name)
            d = path.parent
            while True:
                dirs_with_py.add(d)
                if d == root:
                    break
                d = d.parent
        elif include_data is None or _any_match(include_data, list(parts)):
            if not _any_match(exclude, list(parts)):
                bundle.data["/".join((top, *parts))] = path.read_bytes()

    for d in sorted(dirs_with_py, key=lambda x: len(x.parts)):
        rel = d.relative_to(root).parts
        name = ".".join((top, *rel)) if rel else top
        if name not in bundle.modules:
            bundle.modules[name] = _SYNTH_INIT
            bundle.synthesized.append(name)
        bundle.packages.add(name)

    if not bundle.modules:
        msg = f"no modules collected from {root} (everything excluded?)"
        raise BuildError(msg)
    return bundle


def _collect_module(target: _Target, include_data: tuple[str, ...] | None, exclude: tuple[str, ...]) -> _Bundle:
    bundle = _Bundle(top=target.name, kind="module", root=target.path.parent, namespace=False)
    if _any_match(exclude, [target.name]):
        msg = f"the only module {target.name!r} is excluded by pattern"
        raise BuildError(msg)
    bundle.modules[target.name] = _read_source(target.path)

    if include_data:
        for path in sorted(target.path.parent.iterdir()):
            if not path.is_file():
                continue
            parts = (path.name,)
            if _denied(parts):
                continue
            if path.name == target.path.name:
                continue
            if _any_match(include_data, list(parts)) and not _any_match(exclude, list(parts)):
                bundle.data[path.name] = path.read_bytes()
    return bundle


def _collect(
    target: Any, include_data: tuple[str, ...] | None, exclude: tuple[str, ...], search_paths: tuple[Path, ...]
) -> _Bundle:
    resolved = _resolve(target, search_paths)
    bundle = (
        _collect_module(resolved, include_data, exclude)
        if resolved.kind == "module"
        else _collect_package(resolved, include_data, exclude)
    )
    if resolved.namespace or bundle.synthesized:
        names = ", ".join(bundle.synthesized) or bundle.top
        warnings.warn(
            f"namespace package support: synthesized an empty __init__ for: {names} "
            f"(PEP 420 namespace packages are converted to regular packages in bundles)",
            UserWarning,
            stacklevel=3,
        )
    if bundle.skipped_native:
        names = ", ".join(bundle.skipped_native)
        warnings.warn(
            f"skipped native extension artifact(s) {names}: st builds "
            f"pure-Python bundles only (C extensions are not embedded)",
            UserWarning,
            stacklevel=3,
        )
    if bundle.top in sys.stdlib_module_names:
        warnings.warn(
            f"package name {bundle.top!r} shadows a standard-library module: inside "
            f"the generated bundle the embedded copy takes precedence over the "
            f"standard library for the whole process",
            UserWarning,
            stacklevel=3,
        )
    return bundle


def _b64_literal(data: bytes, width: int = 88) -> str:
    text = base64.b64encode(data).decode("ascii")
    if not text:
        return "''"
    chunks = [text[i : i + width] for i in range(0, len(text), width)]
    if len(chunks) == 1:
        return repr(chunks[0])
    body = "\n        ".join(repr(chunk) for chunk in chunks)
    return "(\n        %s\n    )" % body


def _emit_mapping(mapping: dict[str, bytes]) -> str:
    if not mapping:
        return "{}"
    lines = ["{"]
    for key in sorted(mapping):
        lines.append("    %r: %s," % (key, _b64_literal(mapping[key])))
    lines.append("}")
    return "\n".join(lines)


def _human(n: int) -> str:
    value = float(n)
    for unit in ("B", "KiB", "MiB"):
        if value < 1024 or unit == "MiB":
            return ("%.1f %s" if unit != "B" else "%d %s") % (value, unit)
        value /= 1024
    return "%d B" % n


def _banner(bundle: _Bundle, entry: str | None, compress: bool, header_lines: list[str]) -> str:
    src_bytes = sum(len(s.encode("utf-8")) for s in bundle.modules.values())
    data_bytes = sum(len(v) for v in bundle.data.values())
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    if entry and ":" in entry:
        entry_txt = "%s   (python <file> [args...] calls %s)" % (entry, entry)
    elif entry:
        entry_txt = "%s   (python <file> [args...] runs %s as __main__)" % (entry, entry)
    else:
        entry_txt = "none  (import-only bundle: no __main__ was found)"
    lines = [
        "=" * 74,
        "st bundle  |  generated by st v%s" % __version__,
        "-" * 74,
        "source package : %s  (%s)" % (bundle.top, bundle.root),
        "modules        : %d embedded (%d package(s), %d synthesized)"
        % (len(bundle.modules), len(bundle.packages), len(bundle.synthesized)),
        "data files     : %d embedded (%s)" % (len(bundle.data), _human(data_bytes) if bundle.data else "none"),
        "entry point    : %s" % entry_txt,
        "source size    : %s%s" % (_human(src_bytes), "  (payload zlib-compressed)" if compress else ""),
        "generated      : %s" % generated,
        "-" * 74,
        "Self-contained: requires only the Python 3.12+ standard library.",
        "Import this file as a module to use the embedded package, or run it",
        "directly to execute the entry point.  Embedded data files are served",
        "from the virtual directory %s via importlib.resources / pkgutil." % VFS_PREFIX,
        "=" * 74,
    ]
    if header_lines:
        lines.append("")
        lines.extend(header_lines)
    return "\n".join("# " + ln for ln in lines)


_RUNTIME_TEMPLATE: str = r'''# ---------------------------------------------------------------------------
# st runtime shim (standard library only, zero dependencies)
# ---------------------------------------------------------------------------
import base64 as _st_b64
import importlib as _st_importlib
import importlib.abc as _st_abc
import importlib.machinery as _st_mach
import importlib.resources.abc as _st_res_abc
import io as _st_io
import sys as _st_sys
import warnings as _st_warnings

_ST_VERSION = "@@VERSION@@"
_ST_GENERATED = "@@GENERATED@@"
_ST_VFS = "@@VFS@@"
_ST_ENTRY = @@ENTRY@@

_ST_MODULES = @@MODULES@@
_ST_PACKAGES = frozenset(@@PACKAGES@@)
_ST_DATA = @@DATA@@
_ST_TOPS = frozenset(@@TOPS@@)
_ST_BLOB = @@BLOB@@

if _ST_BLOB is not None:
    import json as _st_json
    import zlib as _st_zlib
    _payload = _st_json.loads(_st_zlib.decompress(_st_b64.b64decode(_ST_BLOB)))
    _ST_MODULES = _payload["m"]
    _ST_PACKAGES = frozenset(_payload["p"])
    _ST_DATA = _payload["d"]
    del _payload

_st_source_cache = {}
_st_tree_root = None


def _st_decode(text):
    """Decode a base64 string into text (UTF-8)."""
    return _st_b64.b64decode(text).decode("utf-8")


def _st_source(name):
    """Return the embedded source of module *name*."""
    src = _st_source_cache.get(name)
    if src is None:
        try:
            src = _st_decode(_ST_MODULES[name])
        except KeyError:
            raise ImportError(
                "module %r is not embedded in this bundle" % (name,), name=name
            ) from None
        _st_source_cache[name] = src
    return src


def _st_is_package(name):
    return name in _ST_PACKAGES


def _st_vpath(name):
    """Virtual filesystem path for embedded module *name*."""
    if _st_is_package(name):
        return _ST_VFS + "/" + name.replace(".", "/") + "/__init__.py"
    parent, _, leaf = name.rpartition(".")
    prefix = parent.replace(".", "/") + "/" if parent else ""
    return _ST_VFS + "/" + prefix + leaf + ".py"


def _st_dpath(name):
    """Virtual filesystem directory for embedded package *name*."""
    return _ST_VFS + "/" + name.replace(".", "/")


def _st_lookup_data(path):
    """Return embedded data bytes for a virtual path (loader.get_data)."""
    key = str(path)
    prefix = _ST_VFS + "/"
    if key.startswith(prefix):
        key = key[len(prefix):]
    if key in _ST_DATA:
        return _st_b64.b64decode(_ST_DATA[key])
    raise FileNotFoundError("no embedded data file for virtual path %r" % str(path))


# --- virtual filesystem served to importlib.resources ----------------------

class _StMissing(_st_res_abc.Traversable):
    """Placeholder for a path that does not exist in the virtual fs."""

    __slots__ = ("name",)

    def __init__(self, name):
        self.name = str(name)

    def is_dir(self):
        return False

    def is_file(self):
        return False

    def iterdir(self):
        return iter(())

    def read_bytes(self):
        raise FileNotFoundError("no embedded data file %r" % self.name)

    def read_text(self, encoding="utf-8", errors="strict"):
        raise FileNotFoundError("no embedded data file %r" % self.name)

    def open(self, mode="r", *args, **kwargs):
        raise FileNotFoundError("no embedded data file %r" % self.name)

    def __truediv__(self, child):
        return _StMissing(child)

    def joinpath(self, *parts):
        node = self
        for part in parts:
            node = node / part
        return node


class _StFile(_st_res_abc.Traversable):
    """A regular file in the virtual filesystem."""

    __slots__ = ("name", "_raw")

    def __init__(self, name, raw):
        self.name = str(name)
        self._raw = raw

    def is_dir(self):
        return False

    def is_file(self):
        return True

    def iterdir(self):
        return iter(())

    def read_bytes(self):
        return self._raw

    def read_text(self, encoding="utf-8", errors="strict"):
        return self._raw.decode(encoding, errors)

    def open(self, mode="r", *args, **kwargs):
        if mode in ("r", "rt", "tr"):
            encoding = kwargs.pop("encoding", None) or (args[0] if args else None) or "utf-8"
            errors = kwargs.pop("errors", "strict")
            return _st_io.StringIO(self.read_text(encoding, errors))
        if mode == "rb":
            return _st_io.BytesIO(self._raw)
        raise OSError("embedded data files are read-only (mode %r not supported)" % mode)

    def __truediv__(self, child):
        raise NotADirectoryError("%r is a file, not a directory" % self.name)

    def joinpath(self, *parts):
        if not parts:
            return self
        raise NotADirectoryError("%r is a file, not a directory" % self.name)


class _StDir(_st_res_abc.Traversable):
    """A directory in the virtual filesystem."""

    __slots__ = ("name", "_children")

    def __init__(self, name, children=None):
        self.name = str(name)
        self._children = {} if children is None else children

    def is_dir(self):
        return True

    def is_file(self):
        return False

    def iterdir(self):
        return iter(list(self._children.values()))

    def read_bytes(self):
        raise IsADirectoryError("%r is a directory" % self.name)

    def read_text(self, encoding="utf-8", errors="strict"):
        raise IsADirectoryError("%r is a directory" % self.name)

    def open(self, mode="r", *args, **kwargs):
        raise IsADirectoryError("%r is a directory" % self.name)

    def __truediv__(self, child):
        node = self
        for part in str(child).split("/"):
            if part in ("", "."):
                continue
            if not isinstance(node, _StDir):
                return _StMissing(child)
            node = node._children.get(part)
            if node is None:
                return _StMissing(part)
        return node

    def joinpath(self, *parts):
        node = self
        for part in parts:
            node = node / part
        return node


def _st_tree():
    """Build (once) the virtual filesystem tree from _ST_DATA."""
    global _st_tree_root
    if _st_tree_root is None:
        root = _StDir("")
        for key in sorted(_ST_DATA):
            raw = _st_b64.b64decode(_ST_DATA[key])
            segments = key.split("/")
            node = root
            for segment in segments[:-1]:
                nxt = node._children.get(segment)
                if not isinstance(nxt, _StDir):
                    nxt = _StDir(segment)
                    node._children[segment] = nxt
                node = nxt
            leaf = segments[-1]
            if not isinstance(node._children.get(leaf), _StDir):
                node._children[leaf] = _StFile(leaf, raw)
        _st_tree_root = root
    return _st_tree_root


def _st_node_at(segments):
    node = _st_tree()
    for segment in segments:
        if not isinstance(node, _StDir):
            return None
        node = node._children.get(segment)
        if node is None:
            return None
    return node


class _StResources(_st_res_abc.TraversableResources):
    """Resource reader backed by the embedded data files."""

    def __init__(self, name):
        self._name = name

    def files(self):
        # Resources "next to" a module live in its parent package directory.
        if self._name in _ST_PACKAGES:
            base = self._name
        elif "." in self._name:
            base = self._name.rpartition(".")[0]
        else:
            base = ""
        node = _st_node_at(base.split(".")) if base else _st_tree()
        if not isinstance(node, _StDir):
            node = _StDir(base)
        return node


class _StLoader(_st_abc.Loader):
    """Source loader serving embedded modules."""

    def create_module(self, spec):
        return None  # use default module creation

    def exec_module(self, module):
        exec(self.get_code(module.__name__), module.__dict__)

    def is_package(self, fullname):
        return _st_is_package(fullname)

    def get_filename(self, fullname):
        if fullname not in _ST_MODULES:
            raise ImportError(
                "module %r is not embedded in this bundle" % (fullname,), name=fullname
            )
        return _st_vpath(fullname)

    def get_source(self, fullname):
        return _st_source(fullname)

    def get_code(self, fullname):
        return compile(
            self.get_source(fullname),
            self.get_filename(fullname),
            "exec",
            dont_inherit=True,
        )

    def get_data(self, path):
        return _st_lookup_data(path)

    def get_resource_reader(self, spec_or_name):
        name = getattr(spec_or_name, "name", spec_or_name)
        if name in _ST_MODULES:
            return _StResources(name)
        return None


class _StFinder(_st_abc.MetaPathFinder):
    """Meta path finder that resolves embedded module names."""

    def find_spec(self, fullname, path=None, target=None):
        if fullname not in _ST_MODULES:
            return None
        spec = _st_mach.ModuleSpec(
            fullname,
            _st_loader,
            origin=_st_vpath(fullname),
            is_package=_st_is_package(fullname),
        )
        spec.has_location = True
        if spec.submodule_search_locations is not None:
            spec.submodule_search_locations = [_st_dpath(fullname)]
        return spec

    def invalidate_caches(self):
        pass


_st_loader = _StLoader()
_st_self_module = _st_sys.modules.get(__name__)


def _st_install():
    """Install the import hook (idempotent) and drop stale real modules."""
    for finder in _st_sys.meta_path:
        if isinstance(finder, _StFinder):
            return
    _st_sys.meta_path.insert(0, _StFinder())
    stale = [
        name
        for name, module in list(_st_sys.modules.items())
        if name.split(".")[0] in _ST_TOPS and module is not _st_self_module
    ]
    if stale:
        for name in stale:
            _st_sys.modules.pop(name, None)
        preview = ", ".join(sorted(stale)[:6]) + (" ..." if len(stale) > 6 else "")
        _st_warnings.warn(
            "st: replaced %d previously imported module(s) (%s) "
            "with the embedded copies from this bundle"
            % (len(stale), preview),
            RuntimeWarning,
            stacklevel=2,
        )


# --- bundle-level helpers ---------------------------------------------------

def data_bytes(key):
    """Raw bytes of an embedded data file (key like ``pkg/data/file.json``)."""
    if key in _ST_DATA:
        return _st_b64.b64decode(_ST_DATA[key])
    raise KeyError(
        "no embedded data file %r (%d file(s) embedded)" % (key, len(_ST_DATA))
    )


def data_text(key, encoding="utf-8"):
    """Text of an embedded data file."""
    return data_bytes(key).decode(encoding)


def extract_data(target_dir=None):
    """Extract all embedded data files to *target_dir* (default: temp dir)."""
    import pathlib
    import tempfile

    if target_dir is None:
        target_dir = tempfile.mkdtemp(prefix="st_data_")
    root = pathlib.Path(target_dir)
    root.mkdir(parents=True, exist_ok=True)
    for key in sorted(_ST_DATA):
        out = root.joinpath(*key.split("/"))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data_bytes(key))
    return root


def embedded_modules():
    """Names of all embedded modules."""
    return tuple(sorted(_ST_MODULES))


def embedded_data_files():
    """Keys of all embedded data files."""
    return tuple(sorted(_ST_DATA))


def _st_run_entry():
    """Execute the entry point with ``python -m``-like semantics."""
    entry = _ST_ENTRY
    if not entry:
        _st_sys.stderr.write(
            "st: this bundle has no entry point "
            "(the source package has no __main__.py); import it from Python instead\n"
        )
        raise SystemExit(2)
    if ":" in entry:
        module_name, _, attribute = entry.partition(":")
        module = _st_importlib.import_module(module_name)
        _st_sys.argv[0] = _st_vpath(module_name)
        func = getattr(module, attribute, None)
        if not callable(func):
            _st_sys.stderr.write(
                "st: entry point %r is not a callable attribute of %r\n"
                % (entry, module_name)
            )
            raise SystemExit(1)
        result = func()
        if result is not None:
            raise SystemExit(result)
        return
    import runpy

    runpy.run_module(entry, run_name="__main__", alter_sys=True)


_st_install()

if __name__ == "__main__":
    _st_run_entry()
'''


def _render(bundle: _Bundle, entry: str | None, *, compress: bool, shebang: bool, header: str | None) -> str:
    modules_b64 = {name: src.encode("utf-8") for name, src in bundle.modules.items()}
    data_b64 = dict(bundle.data)

    if compress:
        payload = json.dumps(
            {
                "m": {k: base64.b64encode(v).decode("ascii") for k, v in modules_b64.items()},
                "p": sorted(bundle.packages),
                "d": {k: base64.b64encode(v).decode("ascii") for k, v in data_b64.items()},
            },
            sort_keys=True,
        ).encode("utf-8")
        blob = _b64_literal(zlib.compress(payload, 9))
        modules_lit = data_lit = "None"
        packs_lit = "[]"
    else:
        blob = "None"
        modules_lit = _emit_mapping(modules_b64)
        packs_lit = repr(sorted(bundle.packages))
        data_lit = _emit_mapping(data_b64)

    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    header_lines = ["# " + ln for ln in (header or "").splitlines() if ln.strip()]

    subs = {
        "@@VERSION@@": __version__,
        "@@GENERATED@@": generated,
        "@@VFS@@": VFS_PREFIX,
        "@@ENTRY@@": repr(entry),
        "@@MODULES@@": modules_lit,
        "@@PACKAGES@@": packs_lit,
        "@@DATA@@": data_lit,
        "@@TOPS@@": repr(sorted({n.split(".")[0] for n in bundle.modules})),
        "@@BLOB@@": blob,
    }
    body = re.sub(r"@@[A-Z0-9_]+@@", lambda m: subs[m.group(0)], _RUNTIME_TEMPLATE)

    parts = []
    if shebang:
        parts.append("#!/usr/bin/env python3")
    parts.append(_banner(bundle, entry, compress, header_lines))
    parts.append(body)
    return "\n".join(parts) + "\n"


def _resolve_entry(bundle: _Bundle, entry: str | None) -> str | None:
    if entry is None:
        if bundle.kind == "module":
            return bundle.top
        if f"{bundle.top}.__main__" in bundle.modules:
            return bundle.top
        return None
    mod, _, attr = entry.partition(":")
    if mod not in bundle.modules:
        msg = (
            f"entry module {mod!r} is not embedded (bundle has {len(bundle.modules)} "
            f"module(s) rooted at {bundle.top!r})"
        )
        raise BuildError(msg)
    if attr and not attr.isidentifier():
        msg = f"entry point attribute {attr!r} is not a valid identifier"
        raise BuildError(msg)
    return entry


def _validate_modules(bundle: _Bundle) -> None:
    for name, src in sorted(bundle.modules.items()):
        try:
            compile(src, VFS_PREFIX + "/" + name.replace(".", "/") + ".py", "exec", dont_inherit=True)
        except SyntaxError as exc:
            msg = f"module {name!r} does not compile: {exc}"
            raise BuildError(msg) from exc


def tape(
    target: str | os.PathLike[str],
    output: str | os.PathLike[str] | None = None,
    *,
    entry: str | None = None,
    include_data: list[str] | tuple[str, ...] | None = None,
    exclude: list[str] | tuple[str, ...] = (),
    search_paths: list[str] | tuple[str, ...] = (),
    shebang: bool = True,
    compress: bool = False,
    validate: bool = True,
    header: str | None = None,
) -> Path | None:
    bundle = _collect(
        target,
        include_data=tuple(include_data) if include_data is not None else None,
        exclude=tuple(exclude),
        search_paths=tuple(Path(sp) for sp in search_paths),
    )
    entry = _resolve_entry(bundle, entry)
    if validate:
        _validate_modules(bundle)

    text = _render(bundle, entry, compress=compress, shebang=shebang, header=header)
    if validate:
        try:
            compile(text, "<st bundle>", "exec", dont_inherit=True)
        except SyntaxError as exc:
            msg = f"generated bundle does not compile: {exc}"
            raise BuildError(msg) from exc

    if isinstance(output, (str, os.PathLike)) and str(output) == "-":
        sys.stdout.write(text)
        return None

    out_path = Path(output) if output is not None else Path(f"{bundle.top}_bundle.py")
    if out_path.stem == bundle.top:
        warnings.warn(
            f"output file {out_path.name!r} has the same name as the embedded "
            f"package {bundle.top!r}: importing the bundle under this name will "
            f"shadow the embedded package -- pick a different file name",
            UserWarning,
            stacklevel=2,
        )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    if shebang:
        out_path.chmod(out_path.stat().st_mode | 0o755)
    return out_path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="st",
        description="Tape a pure-Python package (and its data files) into a single self-contained .py bundle.",
    )
    parser.add_argument(
        "sources",
        nargs="*",
        default=["."],
        metavar="SOURCE",
        help="package director(y/ies), .py file(s), or importable names (default: .)",
    )
    parser.add_argument(
        "-o", "--output", metavar="FILE", help="output file (default: <name>_bundle.py; '-' for stdout)"
    )
    parser.add_argument(
        "--entry",
        metavar="MOD|MOD:FUNC",
        help="entry point, e.g. 'mypkg' (runs mypkg.__main__) or 'mypkg.cli:main' (calls the function)",
    )
    parser.add_argument(
        "--data",
        nargs="+",
        metavar="PATTERN",
        default=None,
        help="embed only data files matching these patterns (default: all non-code files)",
    )
    parser.add_argument("--no-data", action="store_true", help="do not embed any data files")
    parser.add_argument(
        "--exclude",
        nargs="+",
        metavar="PATTERN",
        default=[],
        help="exclude modules and data files matching these patterns",
    )
    parser.add_argument(
        "--search-path",
        action="append",
        default=[],
        metavar="DIR",
        dest="search_paths",
        help="extra directory to search for the package (repeatable)",
    )
    parser.add_argument("--compress", action="store_true", help="store the payload as a zlib-compressed blob")
    parser.add_argument("--no-shebang", action="store_true", help="do not prepend a shebang / mark executable")
    parser.add_argument("--no-validate", action="store_true", help="skip build-time compile checks")
    parser.add_argument("--header", metavar="TEXT", default=None, help="extra comment header line(s)")
    parser.add_argument("--version", action="version", version=f"st {__version__}")
    return parser


def main(argv: list[str] | tuple[str, ...] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.no_data and args.data:
        parser.error("--no-data and --data are mutually exclusive")
    include_data: tuple[str, ...] | None
    if args.no_data:
        include_data = ()
    elif args.data:
        include_data = tuple(args.data)
    else:
        include_data = None

    if len(args.sources) > 1 and args.output:
        parser.error("--output cannot be used with multiple sources")
    for source in args.sources:
        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                out = tape(
                    source,
                    args.output,
                    entry=args.entry,
                    include_data=include_data,
                    exclude=tuple(args.exclude),
                    search_paths=tuple(args.search_paths),
                    shebang=not args.no_shebang,
                    compress=args.compress,
                    validate=not args.no_validate,
                    header=args.header,
                )
            for warning in caught:
                print(f"[st] warning: {warning.message}", file=sys.stderr)
        except BuildError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

        if out is None:
            return 0
        size = _human(out.stat().st_size)
        print(f"[st] wrote {out} ({size}); run it with: python {out.name} ...")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
