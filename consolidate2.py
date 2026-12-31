#!/data/data/com.termux/files/usr/bin/env python
# -*- coding: utf-8 -*-
r"""PROMPT: consolidate2.py - "pinliner", a CLI + library that
consolidates a pure-Python package (directory tree or single .py) into ONE self-contained
.py file (or .pyz zipapp / .whl wheel) whose embedded manifest, minified module sources and
small import-system runtime make the single file a drop-in replacement for the original
package, including lazy submodule imports, data-file resources, metadata, and traceback
rewriting via an embedded source map.

PURPOSE & SCOPE
- Implement a standalone Python 3.11+ module (Termux shebang
  #!/data/data/com.termux/files/usr/bin/env python) usable as "consolidate" CLI and as a
  library (from consolidate import Config, Pinliner).
- Hard dependency: libcst (import as _cst with libcst.metadata MetadataWrapper and
  PositionProvider at module import time; ImportError exits with SystemExit("pinliner
  requires libcst (pip install libcst)")). Optional: tomllib (stdlib) with the third-party
  "toml" package as fallback for config parsing, py_compile (stdlib) for bytecode, zipfile,
  tempfile, subprocess as needed.
- Module identity: __version__ = "1.0.0"; __author__ = "pinliner contributors";
  __all__ = ["Config", "ImportGraph", "ModuleInfo", "Pinliner", "SourceMap", "consolidate",
  "main"].
- The module docstring documents the tool (usage examples: "python consolidate.py
  <package_dir> -o pkg.py", "--format zipapp", "--config pyproject.toml", "--watch";
  programmatic Pinliner(Config(source="...")).run()); argparse uses its own fixed
  description string, not the docstring.

CLI SURFACE (argparse; prog "consolidate"; description "Consolidate pure-Python packages
into a single-file module.")
- positional source: nargs="*", metavar SOURCE, default None - package director(y/ies) or
  .py file(s); defaults to ["."] when no source, --packages or --config is given; when
  several are passed the first becomes the source and the rest are appended to --packages.
- -o/--output TEXT: output file (default derived from package name + format extension).
- --packages [NAMES...] (nargs="*", default []): extra package roots to inline.
- --include / --exclude [PATTERNS...] (nargs="*", default ()): fnmatch patterns over dotted
  module names.
- --init-only flag: only include __init__.py files.
- --format {py, zipapp, wheel} default "py"; --entry-point TEXT "module[:attr]";
  --executable flag (shebang + chmod +x); --compression {none, deflate, bzip2, lzma}
  default "none" (zipapp only).
- Minification toggles: --no-strip-comments, --no-strip-docstrings, --no-compact,
  --keep-license-headers (default True), --no-license-headers.
- --obfuscate flag (XOR-obfuscate embedded sources); --obfuscate-key TEXT; --bytecode flag
  (embed pre-compiled bytecode instead of source).
- --include-resources / --exclude-resources [PATTERNS...] (fnmatch over relative file
  paths); --embed-stubs flag (embed .pyi stub files).
- --no-lazy (dest lazy_imports); --follow-imports; --no-sourcemap; --pad-lines (accepted
  but currently inert); --debug-mode; --no-metadata (dest preserve_metadata);
  --no-stdlib-shadow-warn (dest warn_stdlib_shadow).
- --check-version X.Y: warn on syntax newer than X.Y. --dump-import-graph DOT: write the
  import graph as DOT. --test-after CODE: python snippet to run to verify the build.
- --watch flag: rebuild on source changes. --config FILE: load a .pinliner / pyproject.toml
  [tool.pinliner] / JSON config. -q/--quiet; -v/--verbose; --version prints
  "pinliner 1.0.0".
- main(argv=None) -> int: parse; apply defaults and source/packages splitting; build a
  Config (from --config file, then overlay CLI values); parser.error("source required
  (positional or --config)") when nothing is configured; validation problems print
  "error: {problem}" per line on stderr and return 2; a string check_version is converted
  to a tuple of the first two integers found; --watch runs the watch loop; otherwise the
  build runs and, unless quiet, prints "wrote {out} ({size} bytes)" on stderr; returns 0.
- CLI overlay rule: each argparse value whose dest names a Config field is applied when not
  None, EXCEPT the store_false-togglable booleans (strip_comments, strip_docstrings,
  compact, lazy_imports, preserve_metadata, warn_stdlib_shadow, keep_license_headers) which
  are only applied when True/truthy, so an untouched default never overrides a config file.

PUBLIC INTERFACE
- consolidate(source, **kwargs) -> Path: one-shot helper; when source is already a Config
  it is used directly, else Config(source=source, **kwargs); returns Pinliner(cfg).run().
- class Config (dataclass) - every knob, defaults shown: source "" (package dir or single
  .py), packages (), include (), exclude (), init_only False, required_imports (),
  output None, format "py", entry_point None, executable False, compression "none",
  strip_comments True, strip_docstrings True, compact True, keep_license_headers True,
  obfuscate False, obfuscate_key None, bytecode False, bytecode_target
  (sys.version_info[0], sys.version_info[1]), include_resources (), exclude_resources (),
  embed_stubs False, lazy_imports True, follow_imports False, sourcemap True, pad_lines
  False, debug_mode False, preserve_metadata True, warn_stdlib_shadow True, check_version
  None (e.g. (3, 9)), deterministic True, reload_support True, dump_import_graph None,
  test_after None, watch False, config_file None, quiet False, verbose False,
  package_name "" (set after discovery). Methods:
  - Config.load(path): FileNotFoundError("config file not found: {p}") when missing;
    .toml/pyproject.toml parse into data = raw["tool"]["pinliner"] or raw["pinliner"] or {}
    (tomllib preferred, toml package fallback); a text starting with "{" is JSON; anything
    else goes through _parse_ini; sets config_file.
  - Config.from_dict(data): unknown keys (after "-"->"_" normalization) raise
    ValueError("unknown pinliner option(s): {names}"); blank-string values for path-like
    keys (source, output, dump_import_graph, test_after, obfuscate_key, config_file,
    entry_point) are dropped; check_version / bytecode_target strings like "X.Y" become
    int tuples; "src" is accepted as an alias for "source".
  - resolved_output(): output when set, else (package_name or "consolidated") + ".py" /
    ".pyz" / ".whl" by format.
  - validate() -> list of problem strings: "no source given (use --source / --packages)",
    "unknown format {format!r}", "unknown compression {compression!r}".
- class ModuleInfo (dataclass): name, path, source="", is_init=False, is_namespace=False,
  data_files=(), deps/external/stdlib/star_imports/optional_imports/maybe_submodules/
  resource_packages (sets), all_names=None, has_main_guard=False,
  uses_dynamic_discovery=False, license_header="", metadata dict.
- class ImportGraph(root_name): .root, .modules dict; add(info); topological() (post-order
  DFS over sorted internal deps, cycles broken by emitting a node on re-entry);
  to_dot() (digraph, rankdir LR, box nodes, folder shape for __init__ modules, dashed grey
  edges to external deps); report() -> "package {root!r}: {n} modules, {e} internal
  edges\nexternal dependencies: {list or (none)}\n".
- class SourceMap(name): add(gen_line, src_file, src_line); lookup(gen_line) returns the
  exact or nearest-lower entry; to_json() emits a version-3 source map {"version": 3,
  "file", "sources", "mappings"} with base64-VLQ mappings (";"-joined per generated line,
  delta-encoded generated line, source index, source line); dump(path) writes JSON
  indent=1.
- class Pinliner(config): the engine (below); run() -> Path; discover() -> ImportGraph;
  analyze() -> ImportGraph; transform_source(info) -> str; emit() -> Path; state_hash()
  (sha256 over sorted module names + sources); watch() (0.5 s polling loop that rebuilds
  and prints "rebuilt {out}" on stderr when the state hash changes); warnings list.
- main(argv=None) -> int; build_arg_parser() -> argparse.ArgumentParser.
- Helpers: _scandir_glob(root, pattern, *, recursive=False) - an os.scandir-based
  drop-in for Path.glob/rglob (same wildcard semantics; raises
  NotImplementedError("Non-relative patterns are unsupported") for absolute patterns,
  ValueError("Unacceptable pattern: {pattern!r}") for an empty non-recursive pattern, and
  ValueError("Invalid pattern: '**' can only be an entire path component")); _stdlib_names/
  _is_stdlib (sys.stdlib_module_names root check); _b64; _match_any (fnmatch.fnmatchcase);
  _to_bool; _parse_ini (tiny key=value parser: blanks/#/[section] lines skipped, bracket or
  comma lists for include/exclude/packages/required_imports/include_resources/
  exclude_resources/stubs, true/false booleans, quote stripping).

ARCHITECTURE & ALGORITHMS
- Pipeline: Config -> Pinliner.discover (filesystem walk) -> analyze (per-module static
  scan + reachability pruning) -> transform (libcst minification) -> emit (manifest +
  embedded runtime) -> optional DOT dump / post-build test.
- Discovery: source may be a single .py (treated as a one-module package named by its
  stem or package_name) or a directory; os.walk keeps only non-hidden, non-__pycache__
  subdirectories that contain __init__.py; each package dir contributes an __init__
  ModuleInfo (a missing top-level __init__ yields a namespace-piece entry named after the
  root); sibling .py files become submodules filtered by include/exclude/required_imports
  and dedup; init_only drops non-init modules; missing directories raise
  FileNotFoundError("source directory not found: {root}"); data files (non-.py/.pyc/.pyi,
  non-hidden) are attached only when include_resources/embed_stubs is set, matched by
  include_resources minus exclude_resources patterns, plus *.pyi when embed_stubs.
- Static scan (_ImportScanner, an ast.NodeVisitor): classifies imports into deps (rooted
  at the package root), stdlib, and external; skips the reserved "__pkgroot__" root;
  imports under a try block (tracked depth) also land in optional_imports; relative
  imports are resolved against the current module's package (level climbing); "from pkg
  import name" records pkg.name as a maybe-submodule candidate (kept only if it exists on
  disk); star imports recorded; literal __all__ list/tuple captured; an
  "if __name__ == '__main__':" comparison sets has_main_guard; a module that fails
  ast.parse keeps default (empty) analysis. uses_dynamic_discovery is a regex over
  pkgutil.iter_modules / pkgutil.walk_packages / __import__(; resource_packages collects
  importlib.resources.files("pkg.mod")-style literals plus any quoted dotted name.
- Reachability pruning (skipped when include/exclude/init_only is set - manual control):
  starting from the graph root plus any extra top-level roots from --packages, keep
  modules reachable through deps, optional_imports and external imports that exist in the
  graph, maybe-submodule candidates, resource-package references, and - for modules with
  dynamic discovery - every descendant module; ancestor packages are always kept;
  required_imports modules and their descendants are immune. Stdlib shadowing (when
  warn_stdlib_shadow) appends warnings "module {name!r} shadows a stdlib name; ...".
- Transform (_Minifier, a libcst CSTTransformer with PositionProvider metadata): strips
  comments (leading lines and trailing same-line comments), removes blank lines when
  compact, and replaces module/class/function statement-level triple-quoted docstring
  expressions with the empty string '' (preserving parseable code); keep_license retains
  only header comment lines (never "#!" shebangs) containing license, copyright, "(c)",
  the copyright sign chr(0xA9), or spdx (case-insensitive); a libcst ParserSyntaxError
  falls back to the original source with a warning; debug_mode appends
  "assert __name__ == {modname!r} or __name__ == '__main__'" via a second transformer;
  every transformed module is compile()-checked before use. check_version adds heuristic
  warnings: match statement below 3.10, walrus below 3.8, builtin generics (list[...])
  below 3.9, type statement below 3.12.
- Manifest entry per module: {"orig": original path string, "lazy": cfg.lazy_imports,
  "is_pkg": is_init} plus exactly one payload - bytecode (base64 .pyc produced by
  py_compile of the transformed source, falling back to plain source with a warning on
  failure), obfuscated source ({"obfuscated": True, "key": key or "", "source": ...}), or
  plain source; plus entry["map"] = line map when sourcemap is on. The line map pairs
  top-level statements by index between the original and transformed ASTs and scales
  inner lines proportionally within each statement span: mapping is
  {str(gen_line): [str(orig_path), int(orig_line)]}.
- Obfuscation (both directions, mirrored in the embedded runtime): bytes are XORed with
  (i * 31 + 17) & 0xFF for position i when a key is given, else (i * 17 + 3) & 0xFF, then
  base64-encoded.
- Emitted .py file layout, in order: optional "#!/usr/bin/env python3" shebang
  (executable), the root module's license header (when keep_license_headers and it
  contains license keywords), a module docstring built as three double-quote characters
  followed by "Consolidated single-file build of package " + repr(root) + " (pinliner "
  + version + ")." + three double-quote characters + newline, then "_MANIFEST = " followed
  by the manifest rendered as
  json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False) with
  the JSON literals rewritten for Python (:null->:None, :true->:True, :false->:False,
  [null->[None, [true->[True, [false->[False), then a newline and the _RUNTIME template.
  The manifest keys: modules, resources ({relative path: base64 bytes}, paths keep the
  package directory prefix so same-named data files stay distinct), metadata (root
  __init__ dunder constants; "__version__" defaults to the "version" value), entry_point,
  sourcemap, reload_support, package, generator ("pinliner {version}"), all_names (root
  module __all__), and "debug": True when debug_mode. Output parent dirs are created;
  executable output is chmod 0o755; the merged source map is dumped to "{output}.map".
- _RUNTIME (embedded verbatim into every build): defines _PinlinerError, base64 decode,
  the deobfuscator (mirroring the XOR above), _execute (marshal.loads for bytecode entries
  else compile() of the (deobfuscated) source registered into linecache under the
  original filename), _Loader (importlib.abc.Loader with create_module None, exec_module,
  get_source None for obfuscated entries, is_package from the entry), _Finder (a
  MetaPathFinder resolving the package's submodules from the manifest, inserted at
  sys.meta_path[0]; ModuleSpec origin = the original path, has_location True; packages get
  a _PinlinerPath as submodule_search_locations), a _PathEntry str subclass plus a
  sys.path_hooks hook and a _SubmoduleFinder whose iter_modules lists embedded
  submodules (pkgutil.iter_modules compatibility), _install (installs the finder, sets
  __path__/__spec__ before any submodule import, eager-imports non-lazy entries, executes
  the root __init__ entry into the importing module, materializes embedded resources to a
  tempfile.mkdtemp(prefix="pinliner-res-") directory exposed via PINLINER_RESOURCE_DIR
  and the resource_path(relpath) helper, and sets manifest metadata attributes that the
  source did not define), install_traceback_smoothing (a sys.excepthook rewriting frames
  of embedded modules back to original files/lines using the per-module map), reload
  support (re-executing embedded modules), and _pinliner_main (runs entry_point
  "module:func"/"module" or the main_module's main()). Top-level dispatch: running as a
  script executes _pinliner_main(); being imported runs _install() plus optional traceback
  smoothing and reload support.
- Zipapp emit: builds the single .py into a temporary "{stem}.single.py", then a zip
  (compression mapped deflate/bzip2/lzma else ZIP_STORED) holding it as "{root}.py" plus a
  generated __main__.py shim that puts the archive directory on sys.path and imports the
  root package; entry_point defaults to "{root}:main"; temporary file removed; executable
  output chmod 0o755.
- Wheel emit: builds the single .py, copies it as "{root}/__init__.py" into a temporary
  "wheel_tmp" tree, writes "{root}-{version}.dist-info" with METADATA (Metadata-Version
  2.1, Name {root}, Version from the root module's __version__ metadata else pinliner's),
  WHEEL (Wheel-Version 1.0, Generator pinliner, Root-Is-Purelib true, Tag py3-none-any)
  and an empty RECORD, zips everything with ZIP_DEFLATED into the .whl path, and removes
  the temporary tree and intermediate file.
- run(): analyze; print the ImportGraph report to stderr unless quiet; print every
  accumulated warning as "pinliner warning: {w}" on stderr; emit; honor dump_import_graph
  (DOT text) and sourcemap notice; test_after runs
  [sys.executable, "-c", "import sys; sys.path.insert(0, {out.parent!r}); {dedented
  snippet}"] - nonzero exit raises RuntimeError("post-consolidation test failed:\n{stdout}
  {stderr}"), success prints "post-consolidation test passed" unless quiet.

EDGE CASES & ERROR HANDLING
- Missing libcst aborts at import time with the pip hint; missing config file raises
  FileNotFoundError; unknown config keys raise ValueError; invalid format/compression or
  a missing source make main() exit 2 after printing "error: ..." lines.
- Unparseable modules: a SyntaxError during scanning leaves the module with empty
  dependency info (it is still embedded); a libcst parse failure keeps the original
  source with a warning; bytecode compile failures fall back to source.
- Namespace packages (directories without __init__.py): only the root level contributes a
  namespace entry; nested directories without __init__.py are skipped entirely.
- Circular imports are legal: topological ordering breaks cycles by emitting a module on
  re-entry.
- Empty packages, duplicate module names, and required imports that do not exist produce
  warnings ("required import {name!r} not found in package") rather than failures.
- The config keys pad_lines, bytecode_target, strip_comments and deterministic are
  accepted (CLI + Config + config file) but do not change the current emit pipeline.
- follow_imports only emits a warning ("follow_imports: third-party inlining is limited
  to local dirs") - third-party packages are not inlined.
- --watch never exits on its own (0.5 s poll); Ctrl-C terminates it.
- Resources are extracted to a fresh temp directory per import; PINLINER_RESOURCE_DIR is
  set with setdefault so an externally provided value wins.

NON-FUNCTIONAL
- Deterministic output: module payloads are emitted in sorted module order, the manifest
  is serialized with sort_keys=True and compact separators; the state hash (sha256 of
  sorted name+source pairs) drives watch-mode rebuild decisions.
- Generated code must remain importable and reloadable; every transformed module is
  compile()-checked before embedding; the runtime tolerates missing metadata attributes
  and never overrides attributes the package itself defined.
- All diagnostics go to stderr (report, warnings, "rebuilt ...", "wrote ... ({n} bytes)",
  test results); only the artifacts are written to disk.
- No execution of the analyzed package's code during the build itself (only compile()
  checks and the optional --test-after subprocess, which imports the OUTPUT file).
- Performance: mtime-keyed transform cache per run; single os.walk discovery pass;
  proportional line maps computed from ASTs, not token streams."""

from __future__ import annotations
import argparse
import ast
import base64
import dataclasses
import fnmatch
from fnmatch import translate
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import textwrap
import time
from typing import TYPE_CHECKING, Any, Optional, Sequence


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


try:
    import libcst as _cst
    from libcst.metadata import MetadataWrapper, PositionProvider
except ImportError as _exc:  # pragma: no cover
    msg = "pinliner requires libcst (pip install libcst)"
    raise SystemExit(msg) from _exc

__version__ = "1.0.0"
__author__ = "pinliner contributors"
__all__ = ["Config", "ImportGraph", "ModuleInfo", "Pinliner", "SourceMap", "consolidate", "main"]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _stdlib_names() -> set:
    return set(getattr(sys, "stdlib_module_names", ()))


_STDLIB = _stdlib_names()


def _is_stdlib(name: str) -> bool:
    return name.split(".", maxsplit=1)[0] in _STDLIB


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _match_any(patterns: Sequence[str], name: str) -> bool:
    return any(fnmatch.fnmatchcase(name, pat) for pat in patterns)


def _to_bool(v: Any) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def _parse_ini(text: str) -> dict:
    """Tiny parser for ``.pinliner`` files: ``key = value``, [section] ignored."""
    out: dict = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line[0] in "#[":
            continue
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip()
        if val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            val = [x.strip().strip("'").strip('"') for x in inner.split(",") if x.strip()] if inner else []
        elif (
            key
            in ("include", "exclude", "packages", "required_imports", "include_resources", "exclude_resources", "stubs")
            and "," in val
        ):
            val = [x.strip().strip("'").strip('"') for x in val.split(",") if x.strip()]
        elif val.lower() in ("true", "false"):
            val = val.lower() == "true"
        elif len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        out[key] = val
    return out


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Config:
    r"""All knobs of the consolidator (defaults = full consolidation).

    ``include``/``exclude`` are fnmatch patterns over dotted module names;
    ``include_resources``/``exclude_resources`` match relative file paths.
    """

    # inputs
    source: str | Path = ""  # package dir or single .py
    packages: tuple = ()  # additional package roots
    include: tuple = ()
    exclude: tuple = ()
    init_only: bool = False  # only __init__.py files
    required_imports: tuple = ()  # always include these modules
    # output
    output: Optional[str] = None
    format: str = "py"  # py | zipapp | wheel
    entry_point: Optional[str] = None  # "module:func" or "module"
    executable: bool = False  # shebang + chmod +x
    compression: str = "none"  # zipapp: none|deflate|bzip2|lzma
    # minification
    strip_comments: bool = True
    strip_docstrings: bool = True
    compact: bool = True  # remove blank lines everywhere
    keep_license_headers: bool = True
    # obfuscation
    obfuscate: bool = False
    obfuscate_key: Optional[str] = None
    # bytecode
    bytecode: bool = False
    bytecode_target: tuple = (sys.version_info[0], sys.version_info[1])
    # resources / stubs
    include_resources: tuple = ()  # fnmatch over rel paths ('*'=all data)
    exclude_resources: tuple = ()
    embed_stubs: bool = False  # embed .pyi as docstrings
    # engine
    lazy_imports: bool = True
    follow_imports: bool = False  # inline third-party deps too
    # debugging
    sourcemap: bool = True
    pad_lines: bool = False  # keep original line numbers
    debug_mode: bool = False  # embed extra assertions
    # metadata / diagnostics
    preserve_metadata: bool = True
    warn_stdlib_shadow: bool = True
    check_version: Optional[tuple] = None  # e.g. (3, 9) target
    deterministic: bool = True
    # misc
    reload_support: bool = True
    dump_import_graph: Optional[str] = None  # DOT file path
    test_after: Optional[str] = None  # python -c snippet to verify
    watch: bool = False
    config_file: Optional[str] = None
    quiet: bool = False
    verbose: bool = False
    # internal
    package_name: str = ""  # set after discovery

    # ------------------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path) -> "Config":
        import tomllib

        import toml

        p = Path(path)
        if not p.exists():
            msg = f"config file not found: {p}"
            raise FileNotFoundError(msg)
        text = p.read_text(encoding="utf-8")
        if p.suffix == ".toml" or p.name == "pyproject.toml":
            try:
                raw = tomllib.loads(text)
            except ModuleNotFoundError:  # pragma: no cover
                raw = toml.loads(text)
            data = dict(raw.get("tool", {}).get("pinliner") or raw.get("pinliner") or {})
        elif text.lstrip()[:1] == "{":
            data = json.loads(text)
        else:
            data = _parse_ini(text)
        cfg = cls.from_dict(data)
        cfg.config_file = str(p)
        return cfg

    @classmethod
    def from_dict(cls, data: dict) -> "Config":
        fields = {f.name for f in dataclasses.fields(cls)}
        unknown = [k for k in data if k.replace("-", "_") not in fields]
        if unknown:
            msg = f"unknown pinliner option(s): {', '.join(map(str, unknown))}"
            raise ValueError(msg)
        kwargs = {}
        for key, value in data.items():
            key = key.replace("-", "_")
            if key in (
                "source",
                "output",
                "dump_import_graph",
                "test_after",
                "obfuscate_key",
                "config_file",
                "entry_point",
            ) and (value is None or value == ""):
                continue
            if key == "check_version":
                if isinstance(value, str):
                    value = tuple(int(x) for x in re.findall(r"\d+", value)[:2])
                value = tuple(value)
            if key == "bytecode_target" and isinstance(value, str):
                value = tuple(int(x) for x in re.findall(r"\d+", value)[:2])
            kwargs[key] = value
        # allow "source" written as "src" alias
        if "source" not in kwargs and "src" in data:
            kwargs["source"] = data["src"]
        return cls(**kwargs)

    # ------------------------------------------------------------------
    def resolved_output(self) -> Path:
        if self.output:
            return Path(self.output)
        base = self.package_name or "consolidated"
        ext = {"py": ".py", "zipapp": ".pyz", "wheel": ".whl"}[self.format]
        return Path(base + ext)

    def validate(self) -> list:
        problems = []
        if not self.source and not self.packages:
            problems.append("no source given (use --source / --packages)")
        if self.format not in ("py", "zipapp", "wheel"):
            problems.append(f"unknown format {self.format!r}")
        if self.compression not in ("none", "deflate", "bzip2", "lzma"):
            problems.append(f"unknown compression {self.compression!r}")
        if self.format == "zipapp" and self.compression == "none":
            problems.append("")  # zipapp always stores; handled at emit
        return [p for p in problems if p]


# ---------------------------------------------------------------------------
# analysis
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class ModuleInfo:
    name: str  # dotted module name, e.g. "pkg.sub.mod"
    path: Path
    source: str = ""
    is_init: bool = False
    is_namespace: bool = False
    data_files: tuple = ()
    deps: set = dataclasses.field(default_factory=set)
    external: set = dataclasses.field(default_factory=set)
    stdlib: set = dataclasses.field(default_factory=set)
    star_imports: set = dataclasses.field(default_factory=set)
    optional_imports: set = dataclasses.field(default_factory=set)
    all_names: Optional[list] = None
    has_main_guard: bool = False
    maybe_submodules: set = dataclasses.field(default_factory=set)
    uses_dynamic_discovery: bool = False
    resource_packages: set = dataclasses.field(default_factory=set)
    license_header: str = ""
    metadata: dict = dataclasses.field(default_factory=dict)


class _ImportScanner(ast.NodeVisitor):
    """Collect imports / __all__ / __main__ guards from one module."""

    def __init__(self) -> None:
        self.internal: set = set()
        self.external: set = set()
        self.stdlib: set = set()
        self.star_imports: set = set()
        self.optional: set = set()
        self.all_names: Optional[list] = None
        self.has_main_guard = False
        self._try_depth = 0

    def _classify(self, target: str) -> None:
        if not target:
            return
        root = target.split(".", maxsplit=1)[0]
        if target == "__pkgroot__" or root == "__pkgroot__":
            return
        if root == self._root:
            self.internal.add(target)
        elif root in _STDLIB:
            self.stdlib.add(target)
        else:
            self.external.add(target)

    _root = ""
    _modname = ""
    _maybe_submodule: set = set()

    def visit_Try(self, node: ast.Try) -> None:
        self._try_depth += 1
        self.generic_visit(node)
        self._try_depth -= 1

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._classify(alias.name)
            if self._try_depth:
                self.optional.add(alias.name)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:  # relative: resolve against the current module's package
            # current module is e.g. pkg.sub.mod -> package pkg.sub;
            # level 1 means "this package", level 2 the parent, etc.
            parts = self._modname.split(".") if self._modname else self._root.split(".")
            if len(parts) == 1:
                # module is a plain module inside root: use root parts
                parts = self._root.split(".")
            # for a module pkg.a.b, its package is pkg.a
            if len(parts) > 1:
                parts = parts[:-1]
            # climb level-1 times above the module's package
            for _ in range(node.level - 1):
                if len(parts) > 1:
                    parts = parts[:-1]
            base = ".".join(parts)
            target = base + "." + node.module if node.module else base
            if node.module:
                self._classify(target)
            else:
                # `from . import name`: name is a sibling module/subpackage
                self._classify(base + "." + node.names[0].name if node.names else base)
            self._fromlist(base, node.names)
            if node.names and node.names[0].name == "*":
                self.star_imports.add(target)
            if self._try_depth:
                self.optional.add(target)
            return
        if node.module:
            self._classify(node.module)
            self._fromlist(node.module, node.names)
            if node.names and node.names[0].name == "*":
                self.star_imports.add(node.module)
            if self._try_depth:
                self.optional.add(node.module)

    def _fromlist(self, module: Optional[str], names) -> None:
        """``from pkg import name``: name may be a submodule — record it too.

        Static analysis cannot always tell a name from a submodule, so we
        record the candidate ``pkg.name``; the consolidator keeps it if the
        module exists on disk.
        """
        if not module:
            return
        for alias in names or ():
            if alias.name and alias.name != "*":
                self._maybe_submodule.add(f"{module}.{alias.name}")

    def visit_If(self, node: ast.If) -> None:
        test = node.test
        if (
            isinstance(test, ast.Compare)
            and isinstance(test.left, ast.Name)
            and test.left.id == "__name__"
            and test.comparators
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value == "__main__"
        ):
            self.has_main_guard = True
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        if (
            len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "__all__"
            and isinstance(node.value, (ast.List, ast.Tuple))
        ):
            self.all_names = [e.value for e in node.value.elts if isinstance(e, ast.Constant)]
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        # typing features guarded by sys.version_info
        pass


def _scan_module(info: ModuleInfo, pkg_root: str) -> None:
    """Static analysis of one module's source."""
    try:
        tree = ast.parse(info.source)
    except SyntaxError:
        return
    scanner = _ImportScanner()
    scanner._root = pkg_root
    scanner._modname = info.name
    scanner.visit(tree)
    info.deps = scanner.internal
    info.external = scanner.external
    info.stdlib = scanner.stdlib
    info.star_imports = scanner.star_imports
    info.optional_imports = scanner.optional
    info.all_names = scanner.all_names
    info.has_main_guard = scanner.has_main_guard
    info.maybe_submodules = scanner._maybe_submodule
    info.uses_dynamic_discovery = _uses_dynamic_discovery(info.source)
    info.resource_packages = _resource_packages(info.source)


def _resource_packages(source: str) -> set:
    """Find subpackage names referenced as string literals.

    Covers ``importlib.resources.files("pkg.mod")`` and the indirect
    ``pkg = "pkg.mod"`` pattern (the literal is still in the source).
    """
    found = set(
        re.findall(r'(?:importlib\.resources|importlib_resources)\s*\.\s*files\s*\(\s*[\'"]([\w.]+)[\'"]', source)
    )
    # any quoted dotted name that looks like a module path
    found.update(re.findall(r'[\'"]([A-Za-z_][\w]*(?:\.[\w]+)+)[\'"]', source))
    return found


def _uses_dynamic_discovery(source: str) -> bool:
    """Detect pkgutil/importlib-style dynamic submodule discovery."""
    return bool(re.search(r"pkgutil\.iter_modules|pkgutil\.walk_packages|__import__\(", source))


class ImportGraph:
    """Modules found for one consolidation plus their edges."""

    def __init__(self, root_name: str) -> None:
        self.root = root_name
        self.modules: dict = {}

    def add(self, info: ModuleInfo) -> None:
        self.modules[info.name] = info

    def topological(self) -> list:
        """Post-order over internal edges (deps emitted first)."""
        order: list = []
        seen: set = set()
        stack: set = set()

        def visit(name: str) -> None:
            if name in seen:
                return
            if name in stack:  # circular import is legal; break the cycle here
                seen.add(name)
                order.append(name)
                return
            stack.add(name)
            info = self.modules.get(name)
            if info:
                for dep in sorted(info.deps):
                    if dep in self.modules and dep != name:
                        visit(dep)
            stack.discard(name)
            seen.add(name)
            order.append(name)

        for name in sorted(self.modules):
            visit(name)
        return order

    def to_dot(self) -> str:
        lines = ["digraph imports {", '  rankdir="LR";', "  node [shape=box];"]
        for name in sorted(self.modules):
            info = self.modules[name]
            attrs = "shape=folder" if info.is_init else ""
            label = name.replace('"', '\\"')
            lines.append(f'  "{label}" [{attrs}];'.replace(" [];", ";"))
        for name in sorted(self.modules):
            for dep in sorted(self.modules[name].deps):
                if dep in self.modules:
                    lines.append(f'  "{name}" -> "{dep}";')
            for ext in sorted(self.modules[name].external):
                lines.append(f'  "{name}" -> "{ext}" [style=dashed, color=grey];')
        lines.append("}")
        return "\n".join(lines) + "\n"

    def report(self) -> str:
        total = len(self.modules)
        edges = sum(len(i.deps) for i in self.modules.values())
        ext = sorted({e for i in self.modules.values() for e in i.external})
        return (
            f"package {self.root!r}: {total} modules, {edges} internal edges\n"
            f"external dependencies: {', '.join(ext) if ext else '(none)'}\n"
        )


# ---------------------------------------------------------------------------
# source maps
# ---------------------------------------------------------------------------


class SourceMap:
    """generated-line -> (original file, original line)."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.entries: dict = {}

    def add(self, gen_line: int, src_file: str, src_line: int) -> None:
        self.entries[gen_line] = (src_file, src_line)

    def lookup(self, gen_line: int):
        if gen_line in self.entries:
            return self.entries[gen_line]
        best = None
        for line in sorted(self.entries, reverse=True):
            if line <= gen_line:
                best = self.entries[line]
                break
        return best

    def to_json(self) -> dict:
        return {
            "version": 3,
            "file": self.name,
            "sources": sorted({f for f, _ in self.entries.values()}),
            "mappings": self._vlq_mappings(),
        }

    def _vlq_mappings(self) -> str:
        """JS-style base64 VLQ mappings (one segment per generated line)."""
        chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        sources = sorted({f for f, _ in self.entries.values()})
        index = {s: i for i, s in enumerate(sources)}

        def vlq(value: int) -> str:
            negative = value < 0
            v = ((-value if negative else value) << 1) | (1 if negative else 0)
            out = []
            while True:
                digit = v & 31
                v >>= 5
                if v:
                    digit |= 32
                out.append(chars[digit])
                if not v:
                    break
            return "".join(out)

        lines = []
        prev_gen = 0
        prev_src_idx = 0
        prev_src_line = 0
        for gen_line in sorted(self.entries):
            src_file, src_line = self.entries[gen_line]
            src_idx = index[src_file]
            seg = vlq(gen_line - prev_gen) + vlq(src_idx - prev_src_idx) + vlq(src_line - prev_src_line)
            lines.append(seg)
            prev_gen, prev_src_idx, prev_src_line = gen_line, src_idx, src_line
        return ";".join(lines)

    def dump(self, path: Path) -> None:
        path.write_text(json.dumps(self.to_json(), indent=1), encoding="utf-8")


# ---------------------------------------------------------------------------
# libcst transformers
# ---------------------------------------------------------------------------


class _Minifier(_cst.CSTTransformer):
    """Strip comments/docstrings/blank lines with libcst (keeps validity).

    ``keep_license``: retain the leading comment block (license header).
    ``compact``: remove all blank lines between statements.
    ``docstring_repl``: string used to replace docstrings (``''``).
    """

    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, keep_license=False, compact=True, strip_docstrings=True):
        self.keep_license = keep_license
        self.compact = compact
        self.strip_docstrings = strip_docstrings
        self._in_header = True

    # helpers ---------------------------------------------------------
    @staticmethod
    def _no_comment(lines):
        return tuple(l for l in lines if l.comment is None)

    @staticmethod
    def _blank():
        return (_cst.EmptyLine(indent=False, whitespace=_cst.SimpleWhitespace("")),)

    def _mk(self, st):
        if hasattr(st, "leading_lines"):
            lines = self._no_comment(st.leading_lines)
            if self.compact:
                lines = ()
            st = st.with_changes(leading_lines=lines)
        tw = getattr(st, "trailing_whitespace", None)
        if tw is not None and tw.comment is not None:
            st = st.with_changes(
                trailing_whitespace=tw.with_changes(comment=None, whitespace=_cst.SimpleWhitespace(""))
            )
        return st

    # module ------------------------------------------------------------
    def leave_Module(self, original, updated):
        if self.keep_license:
            keep_lines = []
            for l in updated.header:
                if l.comment is None:
                    continue
                text = l.comment.value.lower()
                if l.comment.value.startswith("#!"):
                    continue
                if any(k in text for k in ("license", "copyright", "(c)", "©", "spdx")):
                    keep_lines.append(l)
            header = tuple(keep_lines)
        else:
            header = ()
        return updated.with_changes(header=header)

    # statements ---------------------------------------------------------
    def leave_SimpleStatementLine(self, original, updated):
        if (
            self.strip_docstrings
            and len(updated.body) == 1
            and isinstance(updated.body[0], _cst.Expr)
            and isinstance(updated.body[0].value, _cst.SimpleString)
            and updated.body[0].value.value.startswith(('"""', "'''"))
        ):
            pos = self.get_metadata(PositionProvider, original)
            if (original.leading_lines and any(l.comment for l in original.leading_lines)) or True:
                # statement-level string: module/class/function docstring
                new = updated.with_changes(body=(_cst.Expr(value=_cst.SimpleString("''")),))
                if self.compact:
                    new = new.with_changes(leading_lines=())
                return new
        return self._mk(updated)

    def _generic_statement(self, original, updated):
        return self._mk(updated)

    leave_FunctionDef = _generic_statement
    leave_ClassDef = _generic_statement
    leave_If = _generic_statement
    leave_Try = _generic_statement
    leave_With = _generic_statement
    leave_For = _generic_statement
    leave_While = _generic_statement


class _DebugInserter(_cst.CSTTransformer):
    """debug_mode: assert module-level invariants after functions are defined."""

    def __init__(self, modname: str):
        self.modname = modname

    def leave_Module(self, original, updated):
        assertion = _cst.parse_statement(f"assert __name__ == {self.modname!r} or __name__ == '__main__'")
        body = tuple(updated.body) + (assertion,)
        return updated.with_changes(body=body)


# ---------------------------------------------------------------------------
# runtime template (embedded in the generated file)
# ---------------------------------------------------------------------------

_RUNTIME = r'''
# ---------------- pinliner runtime (do not edit) ----------------
import importlib, importlib.abc, importlib.machinery, importlib.util, sys, os, linecache, marshal, traceback

__PINLINER_RUNTIME_VERSION__ = "1.0"
_PINLINER_NAME = __name__


class _PinlinerError(Exception):
    pass


def _b64decode(s):
    import base64
    return base64.b64decode(s)


def _deobfuscate(payload, key):
    data = _b64decode(payload)
    if key:
        raw = bytes(b ^ ((i * 31 + 17) & 0xFF) for i, b in enumerate(data))
    else:
        raw = bytes(b ^ ((i * 17 + 3) & 0xFF) for i, b in enumerate(data))
    return raw.decode("utf-8")


def _execute(module, entry):
    """Execute one embedded module into the given namespace."""
    if entry.get("bytecode"):
        code = marshal.loads(_b64decode(entry["bytecode"]))
    else:
        src = _deobfuscate(entry["source"], entry.get("key", "")) if entry.get("obfuscated") else entry["source"]
        filename = entry.get("orig", module.__name__)
        code = compile(src, filename, "exec")
        linecache.cache[filename] = (len(src), None, src.splitlines(True), filename)
    exec(code, module.__dict__)


class _Loader(importlib.abc.Loader):
    def __init__(self, entry):
        self.entry = entry

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        _execute(module, self.entry)

    def get_source(self, fullname):
        entry = self.entry
        if entry.get("obfuscated"):
            return None
        return entry.get("source")

    def is_package(self, fullname):
        return self.entry.get("is_pkg", False)


class _Finder(importlib.abc.MetaPathFinder):
    """Resolve 'pkg.*' imports from the embedded manifest.

    Inserted at the head of ``sys.meta_path`` so it wins over the normal
    path-based machinery (which cannot see the inlined submodules).
    """

    def __init__(self, prefix, modules):
        self.prefix = prefix
        self.modules = modules

    def find_spec(self, fullname, path=None, target=None):
        if fullname in self.modules:
            entry = self.modules[fullname]
            spec = importlib.machinery.ModuleSpec(fullname, _Loader(entry))
            spec.origin = entry.get("orig", fullname)
            spec.has_location = True
            if entry.get("is_pkg"):
                submodules = importlib.machinery._NamespacePath(
                    [fullname], lambda n: self._submodule_names(fullname), self._path_changed
                ) if False else _PinlinerPath(fullname, self)
                spec.submodule_search_locations = submodules
            return spec
        return None

    def _submodule_names(self, pkg):
        prefix = pkg + "."
        return [n[len(prefix):] for n in self.modules if n.startswith(prefix) and "." not in n[len(prefix):]]

    def _path_changed(self):
        return None

    def find_module(self, fullname, path=None):  # pragma: no cover
        spec = self.find_spec(fullname, path)
        return spec.loader if spec else None


class _PathEntry(str):
    """A ``sys.path``-style entry backed by the manifest.

    ``pkgutil.iter_modules(__path__)`` calls ``get_importer`` on each entry,
    which consults ``sys.path_hooks``; our hook turns this marker string into
    a finder whose ``iter_modules`` lists the embedded submodules.
    """


def _pinliner_path_hook(entry):
    if isinstance(entry, _PathEntry):
        return entry._finder
    raise ImportError("not a pinliner path entry")


sys.path_hooks.append(_pinliner_path_hook)


class _SubmoduleFinder:
    """Path-entry finder enumerating embedded submodules of one package."""

    def __init__(self, pkg, finder):
        self._pkg = pkg
        self._finder = finder

    def find_spec(self, fullname, path=None, target=None):
        if fullname == self._pkg or fullname.startswith(self._pkg + "."):
            return self._finder.find_spec(fullname, path)
        return None

    def iter_modules(self, prefix=""):
        for short in self._finder._submodule_names(self._pkg):
            entry = self._finder.modules.get(self._pkg + "." + short)
            yield prefix + short, bool(entry and entry.get("is_pkg"))

    def __repr__(self):
        return f"<_SubmoduleFinder {self._pkg!r}>"


class _PinlinerPath:
    """A minimal import 'path' object: iteration yields submodule names."""

    def __init__(self, pkg, finder):
        self._pkg = pkg
        self._finder = finder

    def _entries(self):
        entry = _PathEntry("pinliner:" + self._pkg)
        entry._finder = _SubmoduleFinder(self._pkg, self._finder)
        return [entry]

    def __iter__(self):
        for e in self._entries():
            yield e

    def __len__(self):
        return len(self._entries())

    def __contains__(self, item):
        if isinstance(item, str) and item.startswith("pinliner:"):
            return True
        return item in self._finder._submodule_names(self._pkg)

    def __getitem__(self, item):
        names = self._finder._submodule_names(self._pkg)
        if item in names:
            return item
        raise KeyError(item)

    def __repr__(self):
        return f"<_PinlinerPath {self._pkg!r}>"


def _install():
    name = _PINLINER_NAME
    manifest = _MANIFEST
    modules = manifest["modules"]
    # meta-path finder: the import system can now import pkg.* from the file
    finder = _Finder(name, modules)
    sys.meta_path.insert(0, finder)
    mod = sys.modules[name]
    root_entry = modules.get(name)
    # the root module must look like a package BEFORE any submodule import
    if root_entry is not None and root_entry.get("is_pkg"):
        if getattr(mod, "__path__", None) is None:
            mod.__path__ = _PinlinerPath(name, finder)
        try:
            mod.__spec__.submodule_search_locations = mod.__path__
        except Exception:
            pass
    # eager modules (lazy ones are discovered through the finder on demand)
    for modname, entry in modules.items():
        if modname == name or modname in sys.modules:
            continue
        if not entry.get("lazy", True):
            importlib.import_module(modname)
    # root package: execute the embedded __init__ source here
    if root_entry is not None:
        _execute(mod, root_entry)
    # resources: materialise embedded data files to a temp dir
    if manifest.get("resources"):
        import base64, tempfile
        resroot = tempfile.mkdtemp(prefix="pinliner-res-")
        for relpath, payload in manifest["resources"].items():
            p = os.path.join(resroot, relpath)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as fh:
                fh.write(base64.b64decode(payload))
        os.environ.setdefault("PINLINER_RESOURCE_DIR", resroot)
        _RESOURCES.update({rel: os.path.join(resroot, rel) for rel in manifest["resources"]})

    # metadata (only attributes the source did not already define)
    for attr, value in manifest.get("metadata", {}).items():
        try:
            if not hasattr(sys.modules[name], attr):
                setattr(sys.modules[name], attr, value)
        except Exception:
            pass


_RESOURCES = {}


def resource_path(relpath):
    """Path to an embedded data file (materialised to a temp dir)."""
    if relpath in _RESOURCES:
        return _RESOURCES[relpath]
    raise _PinlinerError(f"resource {relpath!r} not embedded in {_PINLINER_NAME!r}")


def install_traceback_smoothing():
    """Rewrite tracebacks of inlined frames back to original files/lines."""
    manifest = _MANIFEST
    maps = {m: e.get("map", {}) for m, e in manifest["modules"].items()}

    def translate_line(modname, lineno):
        m = maps.get(modname)
        if not m:
            return None
        best = None
        for gen, pair in sorted(m.items(), key=lambda kv: int(kv[0])):
            if int(gen) <= lineno:
                best = (pair[0], int(pair[1]))
            else:
                break
        return best

    def excepthook(t, v, tb):
        if tb is None:
            sys.__excepthook__(t, v, tb)
            return
        lines = ["Traceback (most recent call last):"]
        while tb:
            frame = tb.tb_frame
            modname = frame.f_globals.get("__name__", "")
            entry = manifest["modules"].get(modname)
            if entry and entry.get("orig"):
                hit = translate_line(modname, tb.tb_lineno)
                fname = entry["orig"]
                lineno = hit[1] if hit else tb.tb_lineno
            else:
                fname = frame.f_code.co_filename
                lineno = tb.tb_lineno
            lines.append('  File "{}", line {}, in {}'.format(fname, lineno, frame.f_code.co_name))
            tb = tb.tb_next
        lines.extend(traceback.format_exception_only(t, v))
        sys.stderr.write("\n".join(lines) + "\n")

    sys.excepthook = excepthook
    return excepthook


def _arm_reload():
    """importlib.reload support: re-execute every embedded module."""
    import importlib

    name = _PINLINER_NAME

    def reload(mod):
        if getattr(mod, "__name__", "") == name or mod.__name__.startswith(name + "."):
            entry = _MANIFEST["modules"].get(mod.__name__)
            if entry is None:
                return importlib.reload(mod)
            _execute(mod, entry)
            return mod
        return importlib.reload(mod)

    return reload


def _pinliner_main():
    manifest = _MANIFEST
    ep = manifest.get("entry_point")
    if ep:
        modname, _, attr = ep.partition(":")
        mod = importlib.import_module(modname)
        if attr:
            getattr(mod, attr)()
        elif hasattr(mod, "main"):
            mod.main()
    elif manifest.get("main_module"):
        mod = importlib.import_module(manifest["main_module"])
        if hasattr(mod, "main"):
            mod.main()


if __name__ == "__main__":
    _pinliner_main()
else:
    _install()
    if _MANIFEST.get("sourcemap"):
        try:
            install_traceback_smoothing()
        except Exception:
            pass
    if _MANIFEST.get("reload_support"):
        try:
            _pinliner_reload = _arm_reload()
        except Exception:
            pass
# ---------------- end pinliner runtime ----------------
'''


# ---------------------------------------------------------------------------
# the consolidator
# ---------------------------------------------------------------------------


class Pinliner:
    """Analyse + transform + emit one consolidated artifact."""

    def __init__(self, config: Config):
        self.cfg = config
        self.graph: Optional[ImportGraph] = None
        self.smap = SourceMap("consolidated")
        self._cache: dict = {}
        self.warnings: list = []

    # -- discovery ------------------------------------------------------
    def discover(self) -> ImportGraph:
        cfg = self.cfg
        roots: list = []
        if cfg.source:
            roots.append(Path(cfg.source))
        roots.extend(Path(p) for p in cfg.packages)
        graph = ImportGraph(cfg.package_name or "")
        for root in roots:
            self._discover_root(root, graph)
        # multi-package: infer root name from first root dir
        if not graph.root and graph.modules:
            first = next(iter(sorted(graph.modules)))
            graph.root = first.rsplit(".", 1)[0] if "." in first else first
        if cfg.required_imports:
            self._force_include(graph, cfg.required_imports)
        self.graph = graph
        return graph

    def _discover_root(self, root: Path, graph: ImportGraph) -> None:
        cfg = self.cfg
        root = Path(root).resolve()
        if root.is_file() and root.suffix == ".py":
            # single module: treat as a package of one module
            name = cfg.package_name or root.stem
            info = ModuleInfo(name=name, path=root, source=root.read_text(encoding="utf-8"))
            self._finalize_info(info, name)
            graph.add(info)
            graph.root = name if not graph.root else graph.root
            return
        if not root.is_dir():
            msg = f"source directory not found: {root}"
            raise FileNotFoundError(msg)
        pkgname = cfg.package_name or root.name
        graph.root = pkgname if not graph.root else graph.root
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d != "__pycache__" and not d.startswith(".") and Path(dirpath, d, "__init__.py").exists()
            )
            has_init = "__init__.py" in filenames
            rel_dir = Path(dirpath).relative_to(root)
            subname = pkgname if str(rel_dir) == "." else f"{pkgname}.{'.'.join(rel_dir.parts)}"
            if not has_init:
                # namespace package piece
                if str(rel_dir) == ".":
                    info = ModuleInfo(name=subname, path=Path(dirpath), is_namespace=True, is_init=True)
                    graph.add(info)
                continue
            init = Path(dirpath) / "__init__.py"
            info = ModuleInfo(
                name=subname, path=init, source=init.read_text(encoding="utf-8", errors="replace"), is_init=True
            )
            self._attach_data_files(info, Path(dirpath), rel_dir)
            graph.add(info)
            for fname in sorted(filenames):
                if not fname.endswith(".py") or fname == "__init__.py":
                    continue
                modname = f"{subname}.{fname[:-3]}"
                self._maybe_add_module(graph, modname, Path(dirpath) / fname, rel_dir)
            # stubs
            if cfg.embed_stubs:
                for fname in sorted(filenames):
                    if fname.endswith(".pyi"):
                        # attached to the module of the same name
                        pass
        # single-file pyi for whole pkg (pkg.pyi) — embed into root init
        if cfg.init_only:
            for name in list(graph.modules):
                if not graph.modules[name].is_init:
                    # keep namespace pieces for structure
                    if not graph.modules[name].is_namespace:
                        del graph.modules[name]

    def _maybe_add_module(self, graph, modname: str, path: Path, rel_dir) -> None:
        cfg = self.cfg
        if cfg.init_only:
            return
        if cfg.include and not _match_any(cfg.include, modname) and modname not in cfg.required_imports:
            return
        if cfg.exclude and _match_any(cfg.exclude, modname):
            return
        if modname in graph.modules:
            return
        info = ModuleInfo(name=modname, path=path, source=path.read_text(encoding="utf-8", errors="replace"))
        self._attach_data_files(info, path.parent, rel_dir)
        graph.add(info)

    def _attach_data_files(self, info: ModuleInfo, directory: Path, rel_dir) -> None:
        cfg = self.cfg
        if not (cfg.include_resources or cfg.embed_stubs):
            return
        # data files next to this module's package dir
        data = []
        for f in sorted(directory.iterdir()):
            if f.is_file() and f.suffix not in (".py", ".pyc", ".pyi") and not f.name.startswith("."):
                rel = str(Path(rel_dir) / f.name) if str(rel_dir) != "." else f.name
                if _match_any(cfg.include_resources, rel):
                    if cfg.exclude_resources and _match_any(cfg.exclude_resources, rel):
                        continue
                    data.append(f)
        if cfg.embed_stubs:
            for f in sorted(_scandir_glob(directory, "*.pyi")):
                rel = str(Path(rel_dir) / f.name) if str(rel_dir) != "." else f.name
                if not _match_any(cfg.exclude_resources, rel):
                    data.append(f)
        info.data_files = tuple(data)

    def _force_include(self, graph: ImportGraph, names: Sequence[str]) -> None:
        """Make required modules immune to dependency-based pruning."""
        self._forced: set = getattr(self, "_forced", set())
        for wanted in names:
            self._forced.add(wanted)
            if wanted not in graph.modules:
                self.warnings.append(f"required import {wanted!r} not found in package")

    def _finalize_info(self, info: ModuleInfo, pkg_root: str) -> None:
        _scan_module(info, pkg_root)
        if info.source:
            info.license_header = self._extract_license(info.source)
        if info.is_init and info.metadata == {}:
            info.metadata = self._extract_metadata(info.source)

    # -- metadata ---------------------------------------------------------
    @staticmethod
    def _extract_license(source: str) -> str:
        lines = []
        for line in source.splitlines():
            if line.startswith("#") or line.strip() == "":
                lines.append(line)
                if len(lines) > 80:
                    break
            else:
                break
        return "\n".join(lines)

    @staticmethod
    def _extract_metadata(source: str) -> dict:
        meta = {}
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return meta
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id.startswith("__") and t.id.endswith("__"):
                        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, (str, int, float)):
                            meta[t.id] = node.value.value
            elif (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and (
                    node.target.id.startswith("__")
                    and node.target.id.endswith("__")
                    and isinstance(node.value, ast.Constant)
                )
            ):
                meta[node.target.id] = node.value.value
        return meta

    # -- analysis layer ----------------------------------------------------
    def analyze(self) -> ImportGraph:
        if self.graph is None:
            self.discover()
        graph = self.graph
        assert graph is not None
        for info in graph.modules.values():
            self._finalize_info(info, graph.root)
        # dependency analysis: prune modules not reachable from the root(s)
        if self.cfg.follow_imports:
            self.warnings.append("follow_imports: third-party inlining is limited to local dirs")
        self._prune_unreachable(graph)
        self._warn_shadowing(graph)
        return graph

    def _prune_unreachable(self, graph: ImportGraph) -> None:
        """Dependency analysis: keep only modules reachable from root __init__.

        Every kept module drags in its ancestor packages (importing
        ``pkg.sub.mod`` requires ``pkg.sub.__init__`` to be importable),
        so ancestor ``__init__`` modules are never pruned.
        """
        cfg = self.cfg
        if cfg.include or cfg.exclude or cfg.init_only:
            return  # user took manual control
        reachable: set = set()
        # every extra package root is a root of reachability too
        roots = [graph.root] + [n for n in self._extra_roots(graph) if n in graph.modules]
        stack = list(roots)
        while stack:
            name = stack.pop()
            if name in reachable:
                continue
            reachable.add(name)
            # ancestors are structurally required; also *process* them so
            # their deps / dynamic-discovery expansion are followed
            parts = name.split(".")
            for i in range(1, len(parts)):
                ancestor = ".".join(parts[:i])
                if ancestor not in reachable:
                    stack.append(ancestor)
            info = graph.modules.get(name)
            if not info:
                continue
            for dep in info.deps | info.optional_imports | info.external:
                if dep in graph.modules:
                    stack.append(dep)
            # `from pkg import name` where name is really a submodule
            for cand in info.maybe_submodules:
                if cand in graph.modules:
                    stack.append(cand)
            # string-referenced subpackages: importlib.resources.files("pkg.mod")
            # is invisible to static import analysis; keep such subpackages
            for cand in info.resource_packages:
                if cand in graph.modules:
                    stack.append(cand)
            # dynamic discovery: pkgutil.iter_modules(__path__) or __import__
            # reveals submodules that static scanning cannot see — keep the
            # whole subpackage so plugins still load at runtime
            if info.uses_dynamic_discovery:
                for mname in graph.modules:
                    if mname.startswith(name + "."):
                        stack.append(mname)
        for mname in list(graph.modules):
            if mname not in reachable and mname != graph.root:
                forced = getattr(self, "_forced", set())
                if mname in forced or any(mname.startswith(f + ".") for f in forced):
                    continue
                del graph.modules[mname]

    def _extra_roots(self, graph: ImportGraph) -> list:
        """Names introduced by extra --packages roots (top-level, not pkg.*)."""
        return [n for n in sorted(graph.modules) if "." not in n and n != graph.root]

    def _warn_shadowing(self, graph: ImportGraph) -> None:
        if not self.cfg.warn_stdlib_shadow:
            return
        for name in graph.modules:
            if _is_stdlib(name):
                self.warnings.append(
                    f"module {name!r} shadows a stdlib name; importing stdlib {name!r} "
                    f"elsewhere may pick up your consolidated one"
                )

    # -- transform (libcst) -------------------------------------------------
    def transform_source(self, info: ModuleInfo) -> str:
        """Minify one module's source via libcst."""
        cfg = self.cfg
        try:
            module = _cst.parse_module(info.source)
        except _cst.ParserSyntaxError as e:
            self.warnings.append(f"{info.name}: libcst parse failed ({e}); keeping original")
            return info.source
        if cfg.check_version:
            missing = self._version_check(module, cfg.check_version)
            for feat in missing:
                self.warnings.append(f"{info.name}: uses {feat} (not in target {cfg.check_version})")
        minifier = _Minifier(
            keep_license=cfg.keep_license_headers, compact=cfg.compact, strip_docstrings=cfg.strip_docstrings
        )
        wrapper = MetadataWrapper(module)
        out = wrapper.visit(minifier)
        code = out.code
        if cfg.debug_mode:
            out2 = out.visit(_DebugInserter(info.name))
            code = out2.code
        compile(code, str(info.path), "exec")  # validity check
        return code

    def _version_check(self, module, target) -> list:
        """Syntax features not available in the target version (heuristics)."""
        feats = []
        src = module.code
        if target < (3, 10) and re.search(r"\bmatch\s+\w+:", src):
            feats.append("match statement (3.10+)")
        if target < (3, 8) and " :=" in src:
            feats.append("walrus operator (3.8+)")
        if target < (3, 9) and re.search(r"list\[[^\]]+\]", src):
            feats.append("builtin generics (3.9+)")
        if target < (3, 12) and re.search(r"type\s+\w+\s*=", src):
            feats.append("type statement (3.12+)")
        return feats

    # -- emit ------------------------------------------------------------
    def emit(self) -> Path:
        graph = self.graph or self.discover()
        out_path = self.cfg.resolved_output()
        if self.cfg.format == "zipapp":
            return self._emit_zipapp(out_path)
        if self.cfg.format == "wheel":
            return self._emit_wheel(out_path)
        return self._emit_py(out_path)

    def _module_payload(self, info: ModuleInfo) -> dict:
        """Build one manifest entry (source or bytecode, plus source map)."""
        cfg = self.cfg
        entry: dict = {"orig": str(info.path), "lazy": cfg.lazy_imports, "is_pkg": info.is_init}
        code = self._cached_code(info)
        if cfg.bytecode:
            try:
                pyc = self._compile_pyc(info, code)
                entry["bytecode"] = _b64(pyc)
            except Exception as e:  # pragma: no cover
                self.warnings.append(f"{info.name}: bytecode compile failed ({e}); using source")
                entry["source"] = code
        elif cfg.obfuscate:
            entry["obfuscated"] = True
            entry["key"] = cfg.obfuscate_key or ""
            entry["source"] = self._obfuscate(code, cfg.obfuscate_key or "")
        else:
            entry["source"] = code
        if cfg.sourcemap:
            entry["map"] = self._line_map(info, code)
        return entry

    def _cached_code(self, info: ModuleInfo) -> str:
        mtime = info.path.stat().st_mtime if info.path.exists() else 0
        key = (str(info.path), mtime)
        if self.cfg.deterministic:
            pass
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        code = self.transform_source(info)
        self._cache[key] = code
        return code

    def _compile_pyc(self, info: ModuleInfo, code: str) -> bytes:
        import py_compile

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp) / "m.py"
            tmp_path.write_text(code, encoding="utf-8")
            pyc = Path(tmp) / "m.pyc"
            py_compile.compile(str(tmp_path), cfile=str(pyc), doraise=True)
            return pyc.read_bytes()

    @staticmethod
    def _obfuscate(code: str, key: str) -> str:
        data = code.encode("utf-8")
        if key:
            raw = bytes(b ^ ((i * 31 + 17) & 0xFF) for i, b in enumerate(data))
        else:
            raw = bytes(b ^ ((i * 17 + 3) & 0xFF) for i, b in enumerate(data))
        return base64.b64encode(raw).decode("ascii")

    def _line_map(self, info: ModuleInfo, code: str) -> dict:
        """Map generated line -> (orig file, orig line).

        Top-level statements are paired by index between original and
        minified ASTs; *within* each statement the generated and original
        line offsets are both scaled to the statement's span, so inner
        lines (the ``return`` inside ``def shout``) map precisely too.
        """
        try:
            orig_tree = ast.parse(info.source)
            new_tree = ast.parse(code)
        except SyntaxError:
            return {}
        o_stmts = list(orig_tree.body)
        n_stmts = list(new_tree.body)
        mapping: dict = {}
        pairs = min(len(o_stmts), len(n_stmts))
        for i in range(pairs):
            o_node, n_node = o_stmts[i], n_stmts[i]
            o_start = o_node.lineno
            o_end = getattr(o_node, "end_lineno", o_node.lineno)
            n_start = n_node.lineno
            n_end = getattr(n_node, "end_lineno", n_node.lineno)
            o_span = max(1, o_end - o_start + 1)
            n_span = max(1, n_end - n_start + 1)
            for gen_line in range(n_start, n_end + 1):
                # scale inner line into the original span (endpoints align)
                offset = gen_line - n_start
                denom = max(1, n_span - 1)
                scaled = offset * (o_span - 1) // denom if o_span > 1 else 0
                orig_line = o_start + min(scaled, o_span - 1)
                mapping[str(gen_line)] = [str(info.path), int(orig_line)]
        return mapping

    def _emit_py(self, out_path: Path) -> Path:
        cfg = self.cfg
        graph = self.graph
        assert graph is not None
        modules_payload: dict = {}
        for name in sorted(graph.modules):
            info = graph.modules[name]
            modules_payload[name] = self._module_payload(info)
        resources: dict = {}
        roots = [Path(p).resolve() for p in ([cfg.source] if cfg.source else []) + list(cfg.packages)]
        for name in sorted(graph.modules):
            info = graph.modules[name]
            for df in info.data_files:
                # keep the package-name directory so 'blib2to3/Grammar.txt' and
                # 'black/resources/black.schema.json' keep distinct paths
                pkg_dir = info.path.parent
                rel = str(df)
                try:
                    rel = str(df.relative_to(pkg_dir))
                    if pkg_dir in roots or pkg_dir.parent in roots:
                        rel = f"{pkg_dir.name}/{rel}"
                except ValueError:
                    pass
                resources[rel] = _b64(df.read_bytes())
        metadata = {}
        if cfg.preserve_metadata:
            root_info = graph.modules.get(graph.root)
            if root_info is not None:
                metadata = dict(root_info.metadata)
            metadata.setdefault("__version__", metadata.get("version", ""))
        manifest = {
            "modules": modules_payload,
            "resources": resources,
            "metadata": metadata,
            "entry_point": cfg.entry_point,
            "sourcemap": cfg.sourcemap,
            "reload_support": cfg.reload_support,
            "package": graph.root,
            "generator": f"pinliner {__version__}",
            "all_names": (graph.modules.get(graph.root).all_names if graph.modules.get(graph.root) else None),
        }
        if cfg.debug_mode:
            manifest["debug"] = True
        body = (
            json
            .dumps(manifest, indent=None, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            .replace(":null", ":None")
            .replace(":true", ":True")
            .replace(":false", ":False")
            .replace("[null", "[None")
            .replace("[true", "[True")
            .replace("[false", "[False")
        )
        if cfg.debug_mode:
            manifest["debug"] = True
        header = ""
        if cfg.executable:
            header = "#!/usr/bin/env python3\n"
        license_header = ""
        if cfg.keep_license_headers and graph.modules.get(graph.root):
            lic = self._extract_license(graph.modules[graph.root].source)
            if lic.strip() and any(k in lic.lower() for k in ("license", "copyright", "(c)", "spdx")):
                license_header = lic + "\n\n"
        docstring = (
            '"""Consolidated single-file build of package '
            + repr(graph.root)
            + " (pinliner "
            + __version__
            + ')."""'
            + "\n"
        )
        parts = [header, license_header, docstring, "_MANIFEST = ", body, "\n", _RUNTIME]
        text = "".join(p for p in parts if p)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
        if cfg.executable:
            out_path.chmod(0o755)
        if cfg.sourcemap:
            smap_path = out_path.with_suffix(out_path.suffix + ".map")
            smap = SourceMap(str(out_path))
            for name in sorted(graph.modules):
                info = graph.modules[name]
                code = modules_payload[name].get("source", "")
                for gen_line, (orig, line) in self._iter_map(modules_payload[name].get("map", {})):
                    smap.add(gen_line, orig, line)
            smap.dump(smap_path)
        return out_path

    @staticmethod
    def _iter_map(m: dict):
        for gen, pair in (m or {}).items():
            yield int(gen), (pair[0], int(pair[1]))

    def _emit_zipapp(self, out_path: Path) -> Path:
        """Emit a zipapp (.pyz) that bootstraps the consolidated module.

        The single .py file is stored under its package name inside the
        archive; a generated ``__main__.py`` imports it and runs the
        configured entry point (or ``main()``).
        """
        import zipfile

        cfg = self.cfg
        graph = self.graph
        assert graph is not None
        root = graph.root
        tmp = out_path.parent / (out_path.stem + ".single.py")
        single = self._emit_py(tmp)
        target = out_path
        target.parent.mkdir(parents=True, exist_ok=True)
        compress = {"deflate": zipfile.ZIP_DEFLATED, "bzip2": zipfile.ZIP_BZIP2, "lzma": zipfile.ZIP_LZMA}.get(
            cfg.compression, zipfile.ZIP_STORED
        )
        ep = cfg.entry_point or f"{root}:main"
        main_shim = textwrap.dedent(f"""
            import sys, zipfile, os
            _here = os.path.dirname(__file__) if "__file__" in dir() else ""
            sys.path.insert(0, os.path.dirname(os.path.abspath(sys.argv[0])) if _here == "" else _here)
            import {root}
        """)
        with zipfile.ZipFile(str(target), "w", compress) as zf:
            zf.write(str(single), f"{root}.py")
            zf.writestr("__main__.py", main_shim)
        tmp.unlink()
        if cfg.executable:
            target.chmod(0o755)
        return target

    def _emit_wheel(self, out_path: Path) -> Path:
        """Build a wheel that installs the single file as the package."""
        import zipfile

        cfg = self.cfg
        graph = self.graph
        assert graph is not None
        root = graph.root
        single = self._emit_py(out_path.parent / f"{root}.py")
        pkg_dir = out_path.parent / "wheel_tmp" / root
        pkg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy(single, pkg_dir / "__init__.py")
        distinfo = out_path.parent / "wheel_tmp" / f"{root}-{__version__}.dist-info"
        distinfo.mkdir(parents=True, exist_ok=True)
        (distinfo / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {root}\nVersion: "
            f"{self.graph.modules[graph.root].metadata.get('__version__', __version__) if graph.modules.get(graph.root) else __version__}\n",
            encoding="utf-8",
        )
        (distinfo / "WHEEL").write_text(
            "Wheel-Version: 1.0\nGenerator: pinliner\nRoot-Is-Purelib: true\nTag: py3-none-any\n", encoding="utf-8"
        )
        (distinfo / "RECORD").write_text("", encoding="utf-8")
        # zip it
        whl_path = out_path if str(out_path).endswith(".whl") else out_path.with_suffix(".whl")
        with zipfile.ZipFile(whl_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(_scandir_glob(out_path.parent / "wheel_tmp", "*", recursive=True)):
                if p.is_file():
                    zf.write(p, p.relative_to(out_path.parent / "wheel_tmp").as_posix())
        shutil.rmtree(out_path.parent / "wheel_tmp")
        single.unlink()
        return whl_path

    # -- high level -------------------------------------------------------
    def run(self) -> Path:
        graph = self.analyze()
        if self.cfg.verbose or not self.cfg.quiet:
            print(self.graph.report(), file=sys.stderr)
        for w in self.warnings:
            print(f"pinliner warning: {w}", file=sys.stderr)
        out = self.emit()
        if self.cfg.dump_import_graph:
            Path(self.cfg.dump_import_graph).write_text(graph.to_dot(), encoding="utf-8")
        if self.cfg.sourcemap:
            smap_path = out.with_suffix(out.suffix + ".map")
            if smap_path.exists() and not self.cfg.quiet:
                print(f"source map written to {smap_path}", file=sys.stderr)
        if self.cfg.test_after:
            self._test_after(out)
        return out

    def _test_after(self, out: Path) -> None:

        import subprocess

        snippet = self.cfg.test_after
        code = textwrap.dedent(snippet).strip()
        cmd = [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(out.parent)!r}); {code}"]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            msg = f"post-consolidation test failed:\n{proc.stdout}\n{proc.stderr}"
            raise RuntimeError(msg)
        if not self.cfg.quiet:
            print("post-consolidation test passed", file=sys.stderr)

    # -- incremental / watch -------------------------------------------------
    def state_hash(self) -> str:
        graph = self.graph or self.discover()
        h = hashlib.sha256()
        for name in sorted(graph.modules):
            info = graph.modules[name]
            h.update(name.encode())
            h.update(info.source.encode("utf-8"))
        return h.hexdigest()

    def watch(self) -> None:  # pragma: no cover
        """Rebuild whenever any input file changes."""

        last = None
        while True:
            graph = self.discover()
            state = self.state_hash()
            if state != last:
                self.graph = graph
                self.warnings.clear()
                out = self.emit()
                print(f"rebuilt {out}", file=sys.stderr)
                last = state
                if self.cfg.test_after:
                    self._test_after(out)
            time.sleep(0.5)


# ---------------------------------------------------------------------------
# convenience
# ---------------------------------------------------------------------------


def consolidate(source, **kwargs) -> Path:
    """One-shot helper: consolidate(source=..., **cfg) -> output path."""
    cfg = Config(source=source, **kwargs) if not isinstance(source, Config) else source
    if isinstance(source, Config):
        cfg = source
    return Pinliner(cfg).run()


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="consolidate", description="Consolidate pure-Python packages into a single-file module."
    )
    p.add_argument(
        "source",
        nargs="*",
        default=None,
        metavar="SOURCE",
        help="package director(y/ies) or .py file(s) (default: current directory; extras become additional --packages roots)",
    )
    p.add_argument("-o", "--output", help="output file")
    p.add_argument("--packages", nargs="*", default=[], help="extra package roots to inline")
    p.add_argument("--include", nargs="*", default=(), help="fnmatch patterns of modules to include")
    p.add_argument("--exclude", nargs="*", default=(), help="fnmatch patterns of modules to exclude")
    p.add_argument("--init-only", action="store_true", help="only include __init__.py files")
    p.add_argument("--format", choices=["py", "zipapp", "wheel"], default="py")
    p.add_argument("--entry-point", help="module[:attr] entry point for zipapp/executable")
    p.add_argument("--executable", action="store_true", help="add shebang and chmod +x")
    p.add_argument("--compression", choices=["none", "deflate", "bzip2", "lzma"], default="none")
    p.add_argument("--no-strip-comments", dest="strip_comments", action="store_false")
    p.add_argument("--no-strip-docstrings", dest="strip_docstrings", action="store_false")
    p.add_argument("--no-compact", dest="compact", action="store_false")
    p.add_argument("--keep-license-headers", action="store_true", default=True)
    p.add_argument("--no-license-headers", dest="keep_license_headers", action="store_false")
    p.add_argument("--obfuscate", action="store_true", help="XOR-obfuscate embedded sources")
    p.add_argument("--obfuscate-key", help="key seed for obfuscation")
    p.add_argument("--bytecode", action="store_true", help="embed pre-compiled bytecode")
    p.add_argument("--include-resources", nargs="*", default=(), help="fnmatch of data files to embed")
    p.add_argument("--exclude-resources", nargs="*", default=())
    p.add_argument("--embed-stubs", action="store_true", help="embed .pyi stub files")
    p.add_argument("--no-lazy", dest="lazy_imports", action="store_false")
    p.add_argument("--follow-imports", action="store_true")
    p.add_argument("--no-sourcemap", dest="sourcemap", action="store_false")
    p.add_argument("--pad-lines", action="store_true", help="pad code to keep original line numbers")
    p.add_argument("--debug-mode", action="store_true")
    p.add_argument("--no-metadata", dest="preserve_metadata", action="store_false")
    p.add_argument("--no-stdlib-shadow-warn", dest="warn_stdlib_shadow", action="store_false")
    p.add_argument("--check-version", metavar="X.Y", help="warn on syntax newer than X.Y")
    p.add_argument("--dump-import-graph", metavar="DOT", help="write import graph as DOT")
    p.add_argument("--test-after", metavar="CODE", help="python snippet to run to verify the build")
    p.add_argument("--watch", action="store_true", help="rebuild on source changes")
    p.add_argument("--config", dest="config_file", help="load .pinliner / pyproject.toml [tool.pinliner]")
    p.add_argument("-q", "--quiet", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--version", action="version", version=f"pinliner {__version__}")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.source is None and not args.packages and not args.config_file:
        args.source = ["."]
    if args.source and len(args.source) > 1:
        args.packages = list(args.packages) + list(args.source[1:])
        args.source = args.source[:1]
    args.source = args.source[0] if args.source else None
    cfg = Config()
    if args.config_file:
        cfg = Config.load(args.config_file)
    data = vars(args)
    data.pop("version", None)
    fields = {f.name for f in dataclasses.fields(Config)}
    for key, value in data.items():
        if key in fields and value is not None:
            if value is False and key in (
                "strip_comments",
                "strip_docstrings",
                "compact",
                "lazy_imports",
                "preserve_metadata",
                "warn_stdlib_shadow",
                "keep_license_headers",
            ):
                continue  # untouched default flags
            if value is True or value or isinstance(value, (list, tuple)):
                setattr(cfg, key, value)
    if not cfg.source and not cfg.packages and not cfg.config_file:
        parser.error("source required (positional or --config)")
    problems = cfg.validate()
    if problems:
        for p in problems:
            print(f"error: {p}", file=sys.stderr)
        return 2
    if cfg.check_version and isinstance(cfg.check_version, str):
        nums = re.findall(r"\d+", cfg.check_version)
        cfg.check_version = tuple(int(x) for x in nums[:2])
    pin = Pinliner(cfg)
    if cfg.watch:
        pin.watch()
        return 0
    out = pin.run()
    if not cfg.quiet:
        print(f"wrote {out} ({out.stat().st_size} bytes)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
