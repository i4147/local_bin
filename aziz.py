#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: aziz.py -- "consolidate.py" v1.1.0, a LibCST-based build tool
that collapses a Python package (or a single module) into one self-contained .py file that
registers the package's modules in sys.modules, inlines its data files and re-exports its API.

PURPOSE & SCOPE
- Implement a standalone CLI (argparse prog is exactly "consolidate.py" although the file is
  named aziz.py) that reads a package from disk and writes a single merged file implementing it.
- Must import: argparse, ast, base64, builtins, configparser, dataclasses (dataclass, field),
  fnmatch plus fnmatch.translate, json, keyword, os, re, sys, textwrap, pathlib.Path,
  typing (Any, Iterable, Iterator, Sequence); third-party: libcst as cst and
  libcst.metadata (ExpressionContext, ExpressionContextProvider, ParentNodeProvider,
  PositionProvider). tomllib, importlib.util, subprocess and tempfile are imported lazily
  inside the functions that use them.
- Start with "from __future__ import annotations"; shebang is the Termux env path
  /data/data/com.termux/files/usr/bin/env python.
- log(msg) writes msg to stderr; warn(msg) prefixes "warning: "; die(msg) writes "error: " +
  msg to stderr and raises SystemExit(1).

CLI CONTRACT (exact argparse surface of build_parser() -> argparse.ArgumentParser)
- Parser: prog="consolidate.py", description="Collapse a small or medium Python package into
  one file.", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=textwrap.dedent of
  four indented example lines, each starting "python3 consolidate.py": "./mypkg -o mypkg.py
  --verify"; "./project -o build/mypkg.py --verify --module mypkg.utils --module mypkg.cli";
  "./mypkg -o mypkg.py --verify-script tests/smoke.py"; "./mypkg -o mypkg.py --strip
  --modernize six".
- target: positional, type=Path, help "package directory, module file or project root".
- -o/--output: type=Path, required, help "path of the generated file (name it <pkg>.py)".
- -p/--package-name: default=None, help "import name of the package when it differs from the
  directory name".
- -x/--exclude: action="append", default=[], metavar="NAME", help "submodule or subpackage to
  leave out (repeatable)".
- -d/--data-exclude: action="append", default=None, metavar="GLOB", help "glob of data paths
  to skip (repeatable)"; None means the built-in default list is used.
- -n/--no-data ("do not inline data files"), -v/--verify ("compare the merged file with the
  real package"), -c/--check ("compile the generated file and self-check order"),
  -N/--no-main ("do not emit the __main__ block"), -O/--no-headers ("omit the per-module
  banner comments" -- accepted and stored on Options but must NOT change emission),
  -s/--strip ("drop comments and docstrings (keeps the directive ones: noqa, type:, pylint:,
  coding)"), -q/--quiet: all action="store_true".
- -m/--module: action="append", default=[], metavar="NAME", help "extra submodule to exercise
  during --verify".
- -V/--verify-script: type=Path, default=None, metavar="PATH", help "run this script against
  the package and against the merged file; both runs must agree".
- -M/--modernize: action="append", default=[], metavar="PASS", help "rewrite the generated
  file: 'six' (six -> plain Python 3) or 'ospath' (os.path -> pathlib)".
- -e/--version: action="version", version=f"consolidate.py {__version__}".
- main(argv: Sequence[str] | None = None) -> int: parse, build Options, call consolidate();
  return 0, or 1 when --verify or --verify-script was requested and verification failed.
- Guard: if __name__ == "__main__": raise SystemExit(main()).

FUNCTIONAL REQUIREMENTS (pipeline of consolidate(options: Options) -> Path)
- discover_package(target, *, package_name=None, exclude_packages=(), include_data=True,
  data_exclude=()) -> Package. Resolve target; missing -> die("no such path: {target}").
  A .py file -> single-module Package named target.stem (or package_name); non-.py file ->
  die("{target} is not a python file or directory").
- Directory handling: if it has __init__.py it is the package root; else look for candidate
  subpackages (immediate subdirs of target and of target/src that contain __init__.py and are
  not in SKIP_DIRS or NON_PACKAGE_DIRS) and top-level modules (.py files excluding setup.py
  and conftest.py). Exactly one candidate -> use it; none and exactly one module and no
  package_name -> single-module package; --package-name picks a matching candidate dir or a
  module file with that stem, else die("{name!r} not found below {target} (packages found:
  ...)"); no candidates -> die("{target} does not contain a package (no __init__.py); found:
  .... Pass --package-name to pick a module"); several -> die("{target} contains several
  packages (...); pass --package-name or point at the package directory").
- Walking (_walk_package): skip entries whose name is in SKIP_DIRS or suffix in
  SKIP_SUFFIXES; subdirs with __init__.py recurse as subpackages; dirs without __init__.py
  but containing .py files anywhere below (via _scandir_glob recursive) become synthetic
  packages (SourceFile with source=""); dirs without .py files yield data files unless a
  data_exclude glob (fnmatch on the posix relpath) matches the dir or file. Modules are
  excluded when their dotted name or stem is in exclude_packages; excluding the root package
  dies with "the package itself ({name}) cannot be excluded"; empty result dies with
  "no python modules found in {root}". read_source() reads utf-8, falling back to latin-1.
- parse_module(pkg): LibCST-parse each module with parser_config() (PartialParserConfig with
  python_version "{major}.{minor}" of the running interpreter, plain default on failure);
  an empty __init__ becomes cst.Module(body=[]); parse failures set mod.parse_error and warn
  "could not parse {name} ({path}): {error}" plus "{name} will be kept as an isolated module
  (source executed as-is)" -- unparsed modules are skipped by the emitter.
- analyze_scopes(pkg) -> dict[str, ModuleScopes]: a ScopeBuilder (cst.CSTVisitor with
  METADATA_DEPENDENCIES = (PositionProvider, ParentNodeProvider,
  ExpressionContextProvider)) builds module/function/class/lambda/comprehension scopes with
  global/nonlocal tracking, binding kinds def/class/assign/import/del/other, and a
  (line, column)-keyed map of every cst.Name to its scope.
- PackageIndex(pkg, scopes, externals).build() resolves all imports: absolute_target()
  maps "from .x import y" to a dotted module (level-0 imports only count when they start
  with the package name; a relative import escaping the package raises ConsolidationError
  "{module}: relative import escapes the package", which is warned and skipped). Every
  intra-package reference resolves, in order, to: a dunder LiteralRef (DUNDER_VALUES maps
  __name__/__file__/__package__/__doc__/__path__), a submodule ModRef, a public name, an
  own name, an alias, or a RuntimeAttrRef(module, attr). Star imports from inside the
  package propagate through a fixpoint (bounded by len(modules)+2 rounds); star imports of
  external modules are kept verbatim with the warning "{module}: star import from an
  external module is kept verbatim and may shadow merged names". prepare() applies each
  module's literal __all__, adds submodule names as package attributes, rebuilds public.
- Module-level own names are flattened: sanitize() replaces [^0-9a-zA-Z_] with "_"
  (prefix "_" when empty or digit-leading); module_prefix joins sanitized dotted parts with
  SEP "__"; flatten(module, attr) = prefix + "__" + sanitize(attr); collisions append "_".
- Emitter(pkg, index, scopes, externals, meta, options).build() produces the text (see
  OUTPUT FILE LAYOUT). External imports go through ExternalRegistry: names not valid or
  already taken (builtins + keywords + package names) are claimed as "_EXT_{sanitized}"
  with "_2", "_3"... suffixes; classify() labels stdlib via
  STDLIB = set(sys.stdllib_module_names) | set(sys.builtin_module_names) or "__future__";
  with check_availability (set by consolidate) unavailable roots (importlib.util.find_spec)
  go into an optional group rendered as a try/except ImportError block that binds each name
  to None.
- Post-processing on the emitted text, in order: --strip runs strip_source(text) ->
  (text, dropped) using a CST transformer that deletes Comment nodes unless a line matches
  the DIRECTIVE_COMMENT regex (noqa, type:, mypy:, pyright:, pylint:, pragma, fmt:, isort:,
  nosec, -\*-, coding[:=], !) or FILE_HEADER (from/source/generated, case-insensitive) or
  starts with "!" after the hashes; module docstring is kept, function/class docstrings and
  docstring-position expressions in suites are dropped. --modernize runs modernize(text,
  passes); unknown passes raise ConsolidationError("unknown modernization pass(es): ...;
  valid: ['six', 'ospath']") which die()s. Then options.output.parent is created, the file
  written utf-8; if its name differs from pkg.name + ".py" warn that "import {pkg}" only
  works with the proper name; log "wrote {output} ({n} lines, {k:.1f} KiB)" when not quiet.
- --check: compile() the file (SyntaxError -> die("{path} does not compile: {exc}")) and run
  validate_order, warning the first 10 problems or logging "check: generated file compiles
  and its ordering self-check passes".
- Exit code: main returns 1 only when verification was requested and failed.

MODERNIZE PASSES (modernize(text, passes) -> (text, notes))
- "six": rewrite "from six.moves.X import ..." to the mapped modern module (SIX_MOVES_MAP,
  e.g. six.moves.urllib.parse -> urllib.parse, six.moves.range -> builtins, meaning the
  import is dropped); "from six import N" becomes "local = EXPR" using SIX_NAME_EXPR
  (PY2/PY34 -> False/True, PY3 -> True, text_type -> str, binary_type -> bytes, class_types
  -> type, integer_types -> (int,), string_types -> (str,), unichr -> chr, unicode -> str,
  MAXSIZE -> sys.maxsize, Iterator -> collections.abc.Iterator); unknown names keep the
  import verbatim with a note; "import six" is dropped; six.PY2/six.PY3/six.ATTR become
  literals/names via SIX_ATTR_MAP; six.iteritems/iterkeys/itervalues/viewitems/viewkeys/
  viewvalues(x) become x.items()/keys()/values(); six.u(x) unwraps to x.
- "ospath": os.path.join(a, b, ...) -> Path(a).joinpath(b, ...) (bare Path(a) when one
  arg); os.path.dirname/basename -> .parent/.name properties; exists/isdir/isfile/islink/
  abspath/realpath/expanduser/remove/unlink/stat/mkdir map to same-named Path methods;
  os.makedirs(x) -> Path(x).mkdir(parents=True); arguments already built by Path(...) calls
  are not re-wrapped; calls with keyword/star args are untouched; afterwards ensure
  "from pathlib import Path" is imported (inserted after the docstring and __future__
  imports, only when "Path(" appears) and drop now-unused os.path imports.

OUTPUT FILE LAYOUT (Emitter._assemble, sections separated by blank lines, each opened by a
bar of "# " + "-" * 75, then "# {title}", then the bar again)
- Header: lines "#!/usr/bin/env python3" and "# -*- coding: utf-8 -*-", then a module
  docstring: "Single file build of {name} {version}." / blank / "Generated by
  consolidate.py from {n} module(s)[ and {m} data file(s)]." / blank / three lines
  explaining that the modules are registered in sys.modules, data inlined and the public
  API exported so the file can be dropped next to importing code.
- "from __future__ import annotations" when any source module used it.
- Section "imports: merged stdlib / third party" (or the comment "(the package needed no
  external imports)").
- Section "merged package bootstrap": "_PKG_SELF = {pkg.name!r}", "_PKG_VERSION =
  {version!r}", then the RUNTIME_HELPERS constant and RUNTIME_EXTRA (see RUNTIME
  CONTRACT). If optional imports exist: "_PKG_OPTIONAL_NULLS_SET = frozenset([...])".
- Section "data files (inlined)" when data exists: for each file (sorted relpath)
  "_PKG_DATA_{SANITIZE(rel.upper())} = {text!r}" when is_text_data() (no NUL byte and
  valid utf-8) else "... = __pkg_b64(...)" with the base64 wrapped in json.dumps chunks of
  72 characters joined as a parenthesised multi-line expression; closed by
  "_PKG_DATA.update({rel: global, ...})".
- Sections "constants and assignments", "classes", "functions" (per-module banner comments
  of the form "# ===== {module}  (from {relpath}) " padded with "=" plus the module
  docstring as a literal when present, internal triple quotes swapped to single ones).
  Statements that depend on unavailable optional imports are indented under
  "if __pkg_available({min(name)!r}):".
- Section "module objects (so module level code can use them)": _PKG_PUBLIC.update with
  per-module dict of attribute -> description (description = repr(global name), or the
  tuples ("__module__", mod) / ("__dynamic__", mod, attr) / ("__literal__", value));
  "_PKG_MODULE_NAMES = frozenset({...})"; "_PKG_PACKAGES.extend([...])"; a
  _PKG_MODULE_META loop calling __pkg_register(__pkg_new_module(...)) for every parsed
  module; "__pkg_all__({module!r}, {values!r})" lines; future-feature bindings
  "{local} = __pkg_future({feature!r})".
- Section "module level code, ordered by dependency": effect statements in dependency
  order (topological_statements groups definitions sharing bound names via union-find and
  greedily schedules providers before users; _order_blocks then orders Chunk blocks by
  (module rank, statement position) with a provider map; blocks that only delete names are
  not providers). Definitions (classes/functions) whose runtime loads need deferred code
  are moved here with the marker comment "# {name} ({kind} of this package, moved here so
  what it needs exists)" and a warning is printed.
- Section "package wiring": the package's public API via "_PKG_EXPORTED = __pkg_export([("
  name", lambda: expr), ...])" (skipping names that are imports, submodules, __all__ or
  already assigned; warning when a public name collides with an import) plus "__all__";
  "_PKG_DOCS.update(...)"; "__pkg_fix_identities([(global, legacy, module), ...])";
  "__pkg_late_definitions()" when needed; "__pkg_install_data()" when data exists;
  "__pkg_finalize()"; then legacy import-name assignments for dynamic lookups.
- Section "cli entry points" when metadata has scripts: "_PKG_ENTRY_POINTS = {name:
  (getattr-chain over __pkg_module__(module) for each dotted part of the target attr,
  default "main", target-string)}", functions __pkg_entry_point(name=None) (first entry,
  KeyError "unknown entry point {!r}", AttributeError "entry point {!r} could not be
  resolved"), main(argv=None) -> __pkg_entry_point()(list(argv)), and _PKG_SCRIPTS.
- Final "__main__" block (unless --no-main or no scripts): import sys as _sys then
  _sys.exit(main(_sys.argv[1:]) or 0).
- The assembled text must pass ast.parse (else die "the generated file would not parse:
  {exc}") and validate_order, whose first 10 problems are warned as "ordering self-check".

RUNTIME CONTRACT (RUNTIME_HELPERS + RUNTIME_EXTRA, embedded verbatim into every build)
- Module state: _PKG_SEP="__"; _PKG_FILES/_PKG_PACKAGES/_PKG_CURRENT are one-element lists
  holding _PKG_SELF; dicts _PKG_MODULES, _PKG_PUBLIC, _PKG_DATA, _PKG_DOCS; lists
  _PKG_ORDER; frozensets _PKG_OPTIONAL_NULLS_SET, _PKG_MODULE_NAMES; _PKG_BUILTINS.
- _PackageMissing singleton _PKG_MISSING: repr "<missing>", bool False.
- Dunder accessors: __pkg_name__/_PKG_CURRENT[0], __pkg_file__/_PKG_FILES[0],
  __pkg_package__/_PKG_PACKAGES[0], __pkg_spec__ (spec_from_loader with _PkgLoader,
  is_package for the root), __pkg_loader__.
- __pkg_b64(text): base64.b64decode of the whitespace-stripped string.
- __pkg_module__(module_name, alias=None): registered module or a _PkgModule proxy whose
  __getattr__ resolves _PKG_MODULES, the _PKG_PUBLIC table (via __pkg_resolve), child
  modules, __file__ -> _PKG_FILES[0], __path__ -> []; setattr/delattr forward to a live
  module; __dir__ from the public table; repr "<module {name!r} (merged into {pkg!r})>".
- __pkg_resolve(module, attr, description): str -> globals().get(description,
  _PKG_MISSING); ("__module__", m) -> __pkg_module__(m); ("__dynamic__", m, a) ->
  getattr(__pkg_module__(m), a, _PKG_MISSING); ("__literal__", v) -> v.
- __pkg_dynamic__(module_name) builds a module-level __getattr__ that checks the prefixed
  global, the public table, child modules and a custom "{prefix}__getattr__" hook before
  raising AttributeError "module {m!r} has no attribute {a!r}".
- __pkg_new_module(module_name, package, is_package): reuses the live sys.modules entry
  for the root name; sets __pkg_merged__, __package__, __file__ (fallback
  "<merged:{pkg}>"), _PkgLoader, __path__ (dirname of this file) for packages, __spec__
  and __getattr__ = __pkg_dynamic__(module_name).
- __pkg_register: fills _PKG_MODULES/_PKG_ORDER/sys.modules and sets the attribute on the
  parent module; for the root it adopts the live module's spec/loader/file.
- __pkg_fix_identities(identities): for each (global_name, legacy_name, module_name)
  restore __name__/__qualname__/__module__ on the object (and on function members of
  classes, unwrapping classmethod/staticmethod/property); never recurse into __wrapped__.
- __pkg_export(pairs): evaluate (name, thunk) pairs, tolerate NameError, bind into
  globals(); __package__ is special-cased into _PKG_PACKAGES[0] and the root module.
- __pkg_all__(module_name, values): rewrite a module's __all__ to prefixed global names;
  __pkg_finalize() later strips the prefixes again.
- __pkg_finalize(): for every module fill missing attributes from _PKG_PUBLIC (except
  optional-null placeholders), set __doc__ from _PKG_DOCS, refresh sys.modules, restore
  __all__ prefixes, reset _PKG_CURRENT/_PKG_PACKAGES to _PKG_SELF.
- _PkgLoader: create_module None; exec_module None; is_package via _PKG_PACKAGES;
  get_data via _pkg_data_key (exact key, else the longest key whose path the request
  ends with after backslash -> slash); get_filename returns this file.
- _PkgTraversable implements the importlib.resources Traversable protocol over _PKG_DATA
  (name, is_dir/is_file/iterdir/joinpath and "/" operator, glob, read_bytes/read_text/
  open; __fspath__ raises TypeError telling the caller to use read_text/read_bytes).
- __pkg_files(package) -> root traversable for the merged package (or unknown -> any),
  else ModuleNotFoundError "{name!r} is not part of the merged package {pkg!r}";
  __pkg_read_text/read_binary/open_text/open_binary/resource_path (FileNotFoundError) and
  __pkg_as_file (temp-file context manager) mirror importlib.resources.
- __pkg_install_data(): monkeypatch importlib.resources attributes (files, read_text,
  read_binary, open_text, open_binary, path, as_file), pkgutil.get_data, and wrap
  importlib.util.find_spec (original stored as __pkg_original_find_spec) so merged module
  names resolve to _PkgLoader specs.
- RUNTIME_EXTRA: __pkg_future(feature) -> getattr(__future__, feature).

METADATA (collect_metadata(root, pkg_name, pkg) -> dict with keys name/version ("0.0.0")/
summary ("")/scripts ({})/requires ([]))
- Read pyproject.toml, setup.cfg and setup.py from root and root.parent: pyproject
  [project] version/description/scripts+gui-scripts/dependencies and [tool.poetry]
  version/description/scripts (setdefault); setup.cfg [metadata] version, [options]
  install_requires lines, [options.entry_points] console_scripts matched by
  ENTRY_POINT_RE (name = optional-quoted module:attr); setup.py parsed with ast, reading
  setup(version=Constant) and entry_points console_scripts lists. Scripts whose target
  module is not in pkg.modules are dropped; requires is sorted and deduplicated.

VERIFICATION
- verify(single_file, pkg, python=sys.executable, extra_modules=(), notes=None) ->
  (bool, str): render the VERIFY_SOURCE probe (a self-contained script templated with the
  package name and extra modules that imports the package plus extras, and JSON-prints a
  report describing every non-internal attribute: describe() gives "str:"/"bytes:"+hex/
  container/class:/callable: forms with depth limit 2 and paths under the import site
  normalised to "<site>"; exercise() calls callables with (), (2,), (2, 3), instantiates
  classes with (2, 3) and (2,) and probes members area/perimeter/sides/colour/name).
  Run it against the package (cwd=pkg.root, site=pkg.root.parent) and against an isolated
  temp dir containing the merged file renamed "{pkg.name}.py", both via
  [python, "-I", script, site]; compare_reports() flags missing/differing attributes
  (ignoring __file__, __loader__, __cached__, __spec__, __path__, __builtins__,
  __annotations__, __getattr__; tolerating differing "str:"/"callable:" values, soft
  errors from SOFT_ERRORS = FileNotFoundError, IsADirectoryError, NotADirectoryError,
  ModuleNotFoundError, OSError, NotImplementedError, TypeError; __dir__ only noted via
  NOTE_ONLY). Returns (not problems, "\n".join(problems)).
- verify_script(single_file, pkg, script, python=sys.executable) -> (bool, str): run the
  user script against the package (cwd=pkg.root, PYTHONPATH=pkg.root.parent) and against
  the merged file (cwd=temp dir, PYTHONPATH removed), both with PYTHONHASHSEED="0" and a
  600 s timeout; compare returncode/stdout/stderr (diffs truncated at 800 chars).

ORDERING SELF-CHECK (validate_order(text, origin="<generated>") -> list[str])
- ast walk proving names are bound before use at module level: a constant environment
  (starting {"sys": sys, "TYPE_CHECKING": False}) evaluates simple literal assignments;
  statically-true/false if/while tests walk only the live branch, undecidable tests walk
  both branches but discard their problems; try walks everything; functions/classes check
  decorators plus non-lazy annotations; names bound anywhere in the file, builtins and
  MODULE_DUNDERS never count as missing. Problems read "line {n}: {names} used before
  definition".

PUBLIC INTERFACE (top-level names; exact signatures where load-bearing)
- Constants: __version__ = "1.1.0"; RESERVED_PREFIX = "_PKG_"; SEP = "__"; SKIP_DIRS =
  {__pycache__, .git, .hg, .svn, .mypy_cache, .pytest_cache, .ruff_cache, .tox, .venv,
  venv, node_modules, .eggs, build, dist, .ipynb_checkpoints}; SKIP_SUFFIXES = {.pyc,
  .pyo, .pyd, .so, .dylib, .dll}; NON_PACKAGE_DIRS = {tests, test, docs, doc, examples,
  example, benchmarks, scripts, tools, ci, ci_tools}; PYTHON_SUFFIXES = {".py"};
  DUNDER_VALUES; DUNDER_STATIC = {__name__, __package__, __doc__}; STDLIB; MODERNIZE_PASSES
  = ("six", "ospath"); DEFAULT_DATA_EXCLUDE = ("*.pyc", "*.pyo", "*.so", "*.pyd",
  "*.dylib", "*.dist-info/*", "*.egg-info/*"); SOFT_ERRORS; NOTE_ONLY = {__dir__};
  MODULE_DUNDERS; ENTRY_POINT_RE; DIRECTIVE_COMMENT; FILE_HEADER; RUNTIME_HELPERS;
  RUNTIME_EXTRA; VERIFY_SOURCE; DOC_EXPR/ASSIGN_EXPR/CLASS_EXPR/FUNC_EXPR/OTHER_EXPR;
  the SIX_* and _OSPATH_* mapping tables.
- Dataclasses: SourceFile(module_name, path, relpath, is_package, is_data=False,
  source="", tree=None, parse_error=""); Package(root, name, modules, data, meta) with
  packages() -> sorted package module names and is_package(module_name) -> bool;
  Binding(name, kind, module, position, node=None) with property is_definition (kind in
  def/class/assign); ModuleScopes(module, module_scope, name_scopes, name_nodes,
  id_positions, parents, future_annotations) with own_bindings() (drops import/del kinds);
  frozen refs ObjRef(global_name, origin), ModRef(module), RuntimeAttrRef(module, attr),
  ExtRef(kind, module, name=""), LiteralRef(value, module=""); Options(target, output,
  package_name=None, exclude=[], data_exclude=list(DEFAULT_DATA_EXCLUDE), include_data=
  True, verify=False, check=False, no_main=False, no_headers=False, quiet=False,
  modules=[], strip=False, modernize=[], verify_script=None, verified=False);
  Chunk(str) subclass with __slots__ ("declares", "order").
- Classes: Scope (bind/get/module_scope/resolve with global+nonlocal semantics);
  ScopeBuilder(cst.CSTVisitor); ExternalRegistry(taken=()) with module/module_alias/obj/
  reserve/is_import_name/statements; PackageIndex with build/prepare/absolute_target/
  resolve_attr/resolve_import_node/resolution_for; ConsolidationError(Exception); Renamer
  (cst.CSTTransformer) renaming module-level definitions to flattened globals, rewriting
  imports into assignments, replacing dunders (__name__/__package__/__doc__ become module
  literals, __file__ -> __pkg_file__(), __path__ -> [], __spec__ -> __pkg_spec__(),
  __loader__ -> __pkg_loader__()), turning del of unknown names into pass and recording
  (global, legacy, module) identity triples; Emitter with build(); plus CST visitors
  _StripTransformer, _SixTransformer, _OsPathTransformer, _DropUnusedOsPath,
  DefinitionCollector, _StatementPositions and ast visitors _ModuleBindings,
  _LoadCollector, _StoreCollector, _AllLoads, _RuntimeLoads.
- Key functions: _scandir_glob(root, pattern, *, recursive=False) (a Path.glob/rglob
  drop-in driven by os.scandir; same pattern semantics including "**" components);
  log/warn/die; is_identifier/sanitize/module_prefix/flatten; discover_package;
  read_source; parser_config; parse_module; analyze_scopes; classify(module) -> "stdlib" |
  "third-party"; import_bound_names(node) -> list[str]; package_of(module_name, pkg)
  (nearest package ancestor or the root package name); init_order(pkg, index) ->
  dependency-ordered module list (DFS with cycle tolerance, sorted by (dot count, name));
  data_globals(pkg) -> {rel: "_PKG_DATA_" + sanitize(rel.upper())}; is_text_data(path);
  import_assignments(module_name, node, index, ext) -> replacement assignment statements
  for one import; expr_for_ref/name_of/public_entry (render references as CST/text/repr);
  strip_source(text) -> (text, dropped); modernize(text, passes) -> (text, notes);
  render_runtime(meta, pkg) -> bootstrap section; collect_metadata/_read_pyproject/
  _read_setup_cfg/_read_setup_py; verify; verify_script; compare_reports;
  module_bindings(text); constant_environment(tree); validate_order; block_info(code) ->
  (provides, needs); topological_statements(statements) -> (ordered, deferred);
  consolidate(options) -> Path; _check_output(path); build_parser(); main(argv).
- Helper families (by responsibility, exact behavior per sections above): glob scanning,
  scope recording, name allocation, import resolution, statement classification
  (classify_statement returns doc/assign/class/func/other), bound/load name collection
  over CST and ast (bound_names_of, declared_names_of, load_names_of, _ast_loads,
  _ast_stores, _ast_runtime_loads, _block_runtime_loads), ordering (_statement_positions,
  _order_blocks, _move_groups, _block_definition, _chunk_order/_chunk_declares), section
  rendering (_bar, _section, _module_header, _docstring_value, _render_statement,
  _literal_value, _literal_list), verify plumbing (_run_probe, _run_script,
  _normalise_paths, _same/_same_value/_same_call/_soft, _short) and static evaluation
  (_eval_static, _static_truth).

EDGE CASES & ERROR HANDLING
- UTF-8 source files decode via latin-1 fallback; data files containing NUL bytes or
  invalid utf-8 are base64-inlined.
- Modules that fail CST parsing are excluded from the merge but never crash the run.
- Relative imports escaping the package, external star imports, name collisions between
  the package API and merged-file imports (warned: the name "stays reachable as
  {pkg}.{attr} but not as a bare name"), and legacy import names imported by several
  modules with different targets (warned, first wins) all degrade with warnings.
- Sub-module renames must never touch local shadows: names rebound in function/lambda/
  comprehension/class scopes stay local; global statements referencing merged names are
  rewritten to the flattened globals.
- The generated file must remain importable when optional third-party dependencies are
  missing (try/except ImportError placeholders + __pkg_available guards).
- Verification failure paths: "the reference run (the package itself) failed", "the merged
  file could not be imported", "the script failed against the package itself"/"... merged
  file", "the script timed out in {cwd}".

NON-FUNCTIONAL
- Deterministic output: sorted iteration everywhere (modules by dependency rank then name,
  public tables by sorted attribute, data files by sorted relpath); PYTHONHASHSEED pinned
  during verify_script runs.
- The merged file is validated (ast.parse + validate_order) before being written; --check
  re-compiles it afterwards. Never execute repo/package code in-process; all verification
  runs through subprocess with the configured interpreter.
- Performance: directory discovery uses os.scandir-based globbing; scope metadata reuses
  libcst MetadataWrapper(unsafe_skip_copy=True); module render results are cached per
  module (the whole-module rename is rendered once and chunks are reused).
- Portability: pure Python 3.11+ plus libcst; no platform-specific code besides the Termux
  shebang; all paths handled via pathlib."""

from __future__ import annotations
import argparse
import ast
import base64
import builtins
import configparser
from dataclasses import dataclass, field
import fnmatch
from fnmatch import translate
import json
import keyword
import os
from pathlib import Path
import re
import sys
import textwrap
from typing import Any, Iterable, Iterator, Sequence

import libcst as cst
from libcst.metadata import ExpressionContext, ExpressionContextProvider, ParentNodeProvider, PositionProvider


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


__version__: str = "1.1.0"

RESERVED_PREFIX: str = "_PKG_"

SEP: str = "__"


def log(msg: str) -> None:
    sys.stderr.write(msg + "\n")


def warn(msg: str) -> None:
    sys.stderr.write("warning: " + msg + "\n")


def die(msg: str) -> "Any":
    sys.stderr.write("error: " + msg + "\n")
    raise SystemExit(1)


def is_identifier(name: str) -> bool:
    return name.isidentifier() and not keyword.iskeyword(name)


def sanitize(name: str) -> str:
    out = re.sub(r"[^0-9a-zA-Z_]", "_", name)
    if not out or out[0].isdigit():
        out = "_" + out
    return out


def module_prefix(module_name: str) -> str:
    return SEP.join(sanitize(part) for part in module_name.split("."))


def flatten(module_name: str, attr: str) -> str:
    return f"{module_prefix(module_name)}{SEP}{sanitize(attr)}"


def indented(code: str, prefix: str = "    ") -> str:
    return textwrap.indent(code, prefix)


def stem_of(path: Path) -> str:
    return path.name[: -len(path.suffix)] if path.suffix else path.name


@dataclass
class SourceFile:
    module_name: str
    path: Path
    relpath: str
    is_package: bool
    is_data: bool = False
    source: str = ""
    tree: "cst.Module | None" = None
    parse_error: str = ""


@dataclass
class Package:
    root: Path
    name: str
    modules: dict[str, SourceFile] = field(default_factory=dict)
    data: dict[str, SourceFile] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)

    def packages(self) -> list[str]:
        return sorted(m for m, f in self.modules.items() if f.is_package)

    def is_package(self, module_name: str) -> bool:
        f = self.modules.get(module_name)
        return bool(f and f.is_package)


SKIP_DIRS: set[str] = {
    "__pycache__",
    ".git",
    ".hg",
    ".svn",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    "venv",
    "node_modules",
    ".eggs",
    "build",
    "dist",
    ".ipynb_checkpoints",
}
SKIP_SUFFIXES: set[str] = {".pyc", ".pyo", ".pyd", ".so", ".dylib", ".dll"}
NON_PACKAGE_DIRS: set[str] = {
    "tests",
    "test",
    "docs",
    "doc",
    "examples",
    "example",
    "benchmarks",
    "scripts",
    "tools",
    "ci",
    "ci_tools",
}
PYTHON_SUFFIXES: set[str] = {".py"}


def discover_package(
    target: Path,
    *,
    package_name: str | None = None,
    exclude_packages: Sequence[str] = (),
    include_data: bool = True,
    data_exclude: Sequence[str] = (),
) -> Package:
    target = target.resolve()
    if not target.exists():
        die(f"no such path: {target}")
    if target.is_file():
        if target.suffix != ".py":
            die(f"{target} is not a python file or directory")
        name = package_name or target.stem
        pkg = Package(root=target.parent, name=name)
        pkg.modules[name] = SourceFile(module_name=name, path=target, relpath=target.name, is_package=False)
        pkg.modules[name].source = read_source(target)
        return pkg

    if (target / "__init__.py").exists():
        root, name = target, package_name or target.name
    else:
        roots = [target]
        if (target / "src").is_dir():
            roots.append(target / "src")
        candidates: list[Path] = []
        for base in roots:
            candidates.extend(
                d
                for d in sorted(base.iterdir())
                if d.is_dir()
                and (d / "__init__.py").exists()
                and d.name not in SKIP_DIRS
                and d.name not in NON_PACKAGE_DIRS
            )
        modules = [
            f for f in sorted(target.iterdir()) if f.suffix == ".py" and f.name not in {"setup.py", "conftest.py"}
        ]
        if not candidates and len(modules) == 1 and not package_name:
            source = modules[0]
            pkg = Package(root=target, name=source.stem)
            pkg.modules[source.stem] = SourceFile(
                module_name=source.stem, path=source, relpath=source.name, is_package=False, source=read_source(source)
            )
            return pkg
        if package_name:
            match = [d for d in candidates if d.name == package_name]
            if match:
                root, name = match[0], package_name
            else:
                single = [f for f in modules if f.stem == package_name]
                if not single:
                    names = ", ".join(d.name for d in candidates) or "none"
                    die(f"{package_name!r} not found below {target} (packages found: {names})")
                pkg = Package(root=target, name=package_name)
                pkg.modules[package_name] = SourceFile(
                    module_name=package_name,
                    path=single[0],
                    relpath=single[0].name,
                    is_package=False,
                    source=read_source(single[0]),
                )
                return pkg
        elif len(candidates) == 1:
            root, name = candidates[0], candidates[0].name
        elif not candidates:
            names = ", ".join(f.name for f in modules) or "nothing"
            die(
                f"{target} does not contain a package (no __init__.py); "
                f"found: {names}. Pass --package-name to pick a module"
            )
        else:
            names = ", ".join(str(d.relative_to(target)) for d in candidates)
            die(f"{target} contains several packages ({names}); pass --package-name or point at the package directory")

    if name in exclude_packages:
        die(f"the package itself ({name}) cannot be excluded")

    pkg = Package(root=root, name=name)
    _walk_package(pkg, root, name, exclude_packages, include_data, data_exclude)
    pkg.modules[name].is_package = True
    if not pkg.modules:
        die(f"no python modules found in {root}")
    return pkg


def _walk_package(
    pkg: Package,
    directory: Path,
    module_name: str,
    exclude_packages: Sequence[str],
    include_data: bool,
    data_exclude: Sequence[str],
) -> None:
    init = directory / "__init__.py"
    is_pkg = init.exists()
    if is_pkg:
        pkg.modules[module_name] = SourceFile(
            module_name=module_name,
            path=init,
            relpath=init.relative_to(pkg.root).as_posix(),
            is_package=True,
            source=read_source(init),
        )

    files = sorted(p for p in directory.iterdir() if p.name not in SKIP_DIRS)
    for path in files:
        rel = path.relative_to(pkg.root).as_posix()
        if path.is_dir():
            if any(fnmatch_any(rel, pat) for pat in data_exclude):
                continue
            child_name = f"{module_name}.{path.name}"
            if path.name in exclude_packages or child_name in exclude_packages:
                continue
            if (path / "__init__.py").exists():
                _walk_package(pkg, path, child_name, exclude_packages, include_data, data_exclude)
            else:
                sub_files = [p for p in _scandir_glob(path, "*", recursive=True) if p.is_file()]
                has_py = any(p.suffix in PYTHON_SUFFIXES for p in sub_files)
                if has_py:
                    pkg.modules[child_name] = SourceFile(
                        module_name=child_name, path=path, relpath=rel, is_package=True, is_data=False, source=""
                    )
                    _walk_package(pkg, path, child_name, exclude_packages, include_data, data_exclude)
                elif include_data and not _is_excluded(rel, data_exclude):
                    for p in sorted(sub_files):
                        if p.name in SKIP_DIRS or p.suffix in SKIP_SUFFIXES:
                            continue
                        prel = p.relative_to(pkg.root).as_posix()
                        if _is_excluded(prel, data_exclude):
                            continue
                        pkg.data[prel] = SourceFile(
                            module_name=module_name, path=p, relpath=prel, is_package=False, is_data=True
                        )
        elif path.suffix in PYTHON_SUFFIXES:
            if path.name == "__init__.py":
                continue
            child_name = f"{module_name}.{stem_of(path)}"
            if child_name in exclude_packages or path.stem in exclude_packages:
                continue
            pkg.modules[child_name] = SourceFile(
                module_name=child_name, path=path, relpath=rel, is_package=False, source=read_source(path)
            )
        elif include_data and not _is_excluded(rel, data_exclude):
            if path.suffix in SKIP_SUFFIXES:
                continue
            pkg.data[rel] = SourceFile(module_name=module_name, path=path, relpath=rel, is_package=False, is_data=True)
    _ = is_pkg


def _is_excluded(relpath: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch_any(relpath, pat) for pat in patterns)


def fnmatch_any(name: str, pattern: str) -> bool:
    return fnmatch.fnmatch(name, pattern)


def read_source(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="latin-1")


def parser_config() -> "cst.PartialParserConfig":
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    try:
        return cst.PartialParserConfig(python_version=version)
    except Exception:
        return cst.PartialParserConfig()


def parse_module(pkg: Package) -> None:
    for name, mod in pkg.modules.items():
        if mod.is_package and not mod.source.strip():
            mod.tree = cst.Module(body=[])
            continue
        try:
            mod.tree = cst.parse_module(mod.source, config=parser_config())
        except Exception as exc:
            mod.parse_error = f"{type(exc).__name__}: {exc}"
            warn(f"could not parse {name} ({mod.path}): {mod.parse_error}")
            warn(f"  {name} will be kept as an isolated module (source executed as-is)")


def _dotted(node: "cst.CSTNode | None") -> str:
    if node is None:
        return ""
    if isinstance(node, cst.Name):
        return node.value
    if isinstance(node, cst.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr.value}" if base else node.attr.value
    if isinstance(node, cst.ImportFrom):
        return _dotted(node.module)
    return ""


def has_future_annotations(tree: "cst.Module") -> bool:
    for stmt in tree.body:
        if isinstance(stmt, cst.SimpleStatementLine):
            for small in stmt.body:
                if (
                    isinstance(small, cst.ImportFrom)
                    and _dotted(small.module) == "__future__"
                    and isinstance(small.names, Sequence)
                    and any(isinstance(a, cst.ImportAlias) and _dotted(a.name) == "annotations" for a in small.names)
                ):
                    return True
        elif isinstance(stmt, cst.EmptyLine):
            continue
        else:
            break
    return False


@dataclass
class Binding:
    name: str
    kind: str
    module: str
    position: tuple[int, int]
    node: "cst.CSTNode | None" = None

    @property
    def is_definition(self) -> bool:
        return self.kind in {"def", "class", "assign"}


class Scope:
    __slots__ = ("bindings", "globals", "kind", "module", "nonlocals", "owner", "parent")

    def __init__(self, kind: str, parent: "Scope | None", module: str, owner: "cst.CSTNode | None" = None) -> None:
        self.kind = kind
        self.parent = parent
        self.module = module
        self.owner = owner
        self.bindings: dict[str, list[Binding]] = {}
        self.globals: set[str] = set()
        self.nonlocals: set[str] = set()

    def bind(self, binding: Binding) -> None:
        self.bindings.setdefault(binding.name, []).append(binding)

    def get(self, name: str) -> list[Binding]:
        return self.bindings.get(name, [])

    @property
    def module_scope(self) -> "Scope":
        s: Scope = self
        while s.parent is not None:
            s = s.parent
        return s

    def resolve(self, name: str) -> "Scope | None":
        scope: Scope | None = self
        if name in scope.globals:
            return scope.module_scope
        if name in scope.nonlocals:
            parent = scope.parent
            while parent is not None:
                if parent.kind != "class" and name in parent.bindings:
                    return parent
                parent = parent.parent
            return None
        if name in scope.bindings:
            return scope
        parent = scope.parent
        while parent is not None:
            if parent.kind != "class" and name in parent.bindings:
                return parent
            parent = parent.parent
        return None

    def __repr__(self) -> str:
        return f"<Scope {self.kind} {self.module} {sorted(self.bindings)}>"


class ScopeBuilder(cst.CSTVisitor):
    METADATA_DEPENDENCIES = (PositionProvider, ParentNodeProvider, ExpressionContextProvider)

    def __init__(self, module_name: str) -> None:
        self.module_name = module_name
        self.module_scope = Scope("module", None, module_name)
        self.scope = self.module_scope
        self.name_scopes: dict[tuple[int, int], Scope] = {}
        self.name_nodes: dict[tuple[int, int], "cst.Name"] = {}
        self.id_positions: dict[int, tuple[int, int]] = {}
        self.future_annotations = False
        self._deferred: list[tuple[cst.BaseExpression, Scope]] = []

    def pos(self, node: "cst.CSTNode") -> tuple[int, int]:
        known = self.id_positions.get(id(node))
        if known is not None:
            return known
        p = self.get_metadata(PositionProvider, node)
        position = (p.start.line, p.start.column)
        self.id_positions[id(node)] = position
        return position

    def _record(self, node: "cst.Name", scope: "Scope | None" = None) -> None:
        p = self.pos(node)
        self.name_scopes[p] = scope if scope is not None else self.scope
        self.name_nodes[p] = node
        self.id_positions[id(node)] = p

    def scope_at(self, node: "cst.CSTNode") -> Scope:
        return self.name_scopes[self.pos(node)]

    def _push(self, kind: str, owner: "cst.CSTNode") -> Scope:
        self.scope = Scope(kind, self.scope, self.module_name, owner)
        return self.scope

    def _pop(self) -> None:
        parent = self.scope.parent
        assert parent is not None
        self.scope = parent

    def _bind(self, node: "cst.Name", kind: str, target: Scope | None = None, record_name_scope: bool = True) -> None:
        scope = target or self.scope
        if record_name_scope:
            self._record(node, scope)
        if node.value in scope.globals:
            scope = scope.module_scope
        elif node.value in scope.nonlocals:
            return
        scope.bind(Binding(node.value, kind, self.module_name, self.pos(node), node))

    def visit_Module(self, node: "cst.Module") -> bool:
        self.future_annotations = has_future_annotations(node)
        return True

    def visit_Name(self, node: "cst.Name") -> bool:
        ctx = self.get_metadata(ExpressionContextProvider, node, ExpressionContext.LOAD)
        p = self.pos(node)
        self._record(node)
        if ctx in (ExpressionContext.STORE, ExpressionContext.DEL):
            parent = self.get_metadata(ParentNodeProvider, node, None)
            if isinstance(parent, cst.Attribute) and parent.attr is node:
                return True
            if isinstance(parent, cst.Arg) and parent.keyword is node:
                return True
            if isinstance(parent, (cst.FunctionDef, cst.ClassDef)) and parent.name is node:
                return True
            if isinstance(parent, cst.AsName):
                self._bind(node, "other")
                return True
            kind = "del" if ctx is ExpressionContext.DEL else "assign"
            self._bind(node, kind)
            return True
        return True

    def visit_FunctionDef(self, node: "cst.FunctionDef") -> bool:
        self._record(node.name)
        self._bind(node.name, "def")
        for dec in node.decorators:
            dec.visit(self)
        self._visit_params_signature(node.params)
        if node.returns is not None:
            node.returns.visit(self)
        self._push("function", node)
        self._bind_params(node.params)
        for stmt in node.body.body:
            stmt.visit(self)
        self._pop()
        return False

    def _visit_params_signature(self, params: "cst.Parameters") -> None:
        for group in (params.params, params.kwonly_params, params.posonly_params):
            for param in group:
                if param.annotation is not None:
                    param.annotation.visit(self)
                if param.default is not None:
                    param.default.visit(self)
        for star in (params.star_arg, params.star_kwarg):
            if isinstance(star, cst.Param):
                if star.annotation is not None:
                    star.annotation.visit(self)
                if star.default is not None:
                    star.default.visit(self)

    def _bind_params(self, params: "cst.Parameters") -> None:
        for group in (params.posonly_params, params.params, params.kwonly_params):
            for param in group:
                self._record(param.name)
                self._bind(param.name, "other")
        for star in (params.star_arg, params.star_kwarg):
            if isinstance(star, cst.Param):
                self._record(star.name)
                self._bind(star.name, "other")

    def visit_Lambda(self, node: "cst.Lambda") -> bool:
        for param in list(node.params.params) + list(node.params.kwonly_params) + list(node.params.posonly_params):
            if param.default is not None:
                param.default.visit(self)
        self._push("lambda", node)
        self._bind_params(node.params)
        node.body.visit(self)
        self._pop()
        return False

    def visit_FunctionDef(self, node: "cst.FunctionDef") -> bool:
        self._record(node.name)
        self._bind(node.name, "def")
        for dec in node.decorators:
            dec.visit(self)
        self._visit_params_signature(node.params)
        if node.returns is not None:
            node.returns.visit(self)
        self._push("function", node)
        self._bind_params(node.params)
        for stmt in node.body.body:
            stmt.visit(self)
        self._pop()
        return False

    def _visit_params_signature(self, params: "cst.Parameters") -> None:
        for group in (params.params, params.kwonly_params, params.posonly_params):
            for param in group:
                if param.annotation is not None:
                    param.annotation.visit(self)
                if param.default is not None:
                    param.default.visit(self)
        for star in (params.star_arg, params.star_kwarg):
            if isinstance(star, cst.Param):
                if star.annotation is not None:
                    star.annotation.visit(self)
                if star.default is not None:
                    star.default.visit(self)

    def _bind_params(self, params: "cst.Parameters") -> None:
        for group in (params.posonly_params, params.params, params.kwonly_params):
            for param in group:
                self._record(param.name)
                self._bind(param.name, "other")
        for star in (params.star_arg, params.star_kwarg):
            if isinstance(star, cst.Param):
                self._record(star.name)
                self._bind(star.name, "other")

    def visit_Lambda(self, node: "cst.Lambda") -> bool:
        for param in list(node.params.params) + list(node.params.kwonly_params) + list(node.params.posonly_params):
            if param.default is not None:
                param.default.visit(self)
        self._push("lambda", node)
        self._bind_params(node.params)
        node.body.visit(self)
        self._pop()
        return False

    def visit_ClassDef(self, node: "cst.ClassDef") -> bool:
        self._record(node.name)
        self._bind(node.name, "class")
        for dec in node.decorators:
            dec.visit(self)
        for arg in node.bases:
            arg.visit(self)
        for kw in node.keywords:
            kw.visit(self)
        self._push("class", node)
        for stmt in node.body.body:
            stmt.visit(self)
        self._pop()
        return False

    def visit_ListComp(self, node: "cst.ListComp") -> bool:
        return self._comp(node, [node.elt], node.for_in)

    def visit_SetComp(self, node: "cst.SetComp") -> bool:
        return self._comp(node, [node.elt], node.for_in)

    def visit_GeneratorExp(self, node: "cst.GeneratorExp") -> bool:
        return self._comp(node, [node.elt], node.for_in)

    def visit_DictComp(self, node: "cst.DictComp") -> bool:
        return self._comp(node, [node.key, node.value], node.for_in)

    def _comp(self, node: "cst.CSTNode", elements: list[cst.BaseExpression], for_in: "cst.CompFor") -> bool:
        self._push("comp", node)
        for elt in elements:
            elt.visit(self)
        for_in.visit(self)
        self._pop()
        return False

    def visit_Import(self, node: "cst.Import") -> bool:
        for alias in node.names:
            target = alias.asname.name if alias.asname is not None else None
            if target is not None:
                self._record(target)
                self._bind(target, "import")
                continue
            head = alias.name
            while isinstance(head, cst.Attribute):
                head = head.value
            assert isinstance(head, cst.Name)
            self._record(head)
            self._bind(head, "import")
        return False

    def visit_ImportFrom(self, node: "cst.ImportFrom") -> bool:
        if isinstance(node.names, cst.ImportStar):
            return False
        for alias in node.names:
            if alias.asname is not None:
                target = alias.asname.name
            elif isinstance(alias.name, cst.Name):
                target = alias.name
            else:
                continue
            self._record(target)
            self._bind(target, "import")
        return False

    def visit_Global(self, node: "cst.Global") -> bool:
        for name in node.names:
            self.scope.globals.add(name.name.value)
            self._record(name.name)
        return False

    def visit_Nonlocal(self, node: "cst.Nonlocal") -> bool:
        for name in node.names:
            self.scope.nonlocals.add(name.name.value)
            self._record(name.name)
        return False


@dataclass
class ModuleScopes:
    module: str
    module_scope: Scope
    name_scopes: dict[tuple[int, int], Scope]
    name_nodes: dict[tuple[int, int], "cst.Name"]
    id_positions: dict[int, tuple[int, int]] = field(default_factory=dict)
    parents: dict[int, "cst.CSTNode"] = field(default_factory=dict)
    future_annotations: bool = False

    def own_bindings(self) -> dict[str, list[Binding]]:
        out: dict[str, list[Binding]] = {}
        for name, bindings in self.module_scope.bindings.items():
            kept = [b for b in bindings if b.kind not in ("import", "del")]
            if kept:
                out[name] = kept
        return out


def analyze_scopes(pkg: Package) -> dict[str, ModuleScopes]:
    from libcst import metadata as md

    result: dict[str, ModuleScopes] = {}
    for name, mod in pkg.modules.items():
        if mod.tree is None:
            continue
        wrapper = md.MetadataWrapper(mod.tree, unsafe_skip_copy=True)
        builder = ScopeBuilder(name)
        wrapper.visit(builder)
        parents = wrapper.resolve(ParentNodeProvider)
        result[name] = ModuleScopes(
            module=name,
            module_scope=builder.module_scope,
            name_scopes=builder.name_scopes,
            name_nodes=builder.name_nodes,
            id_positions=builder.id_positions,
            parents={id(node): parent for node, parent in parents.items()},
            future_annotations=builder.future_annotations,
        )
    return result


def _iter_small_statements(node: "cst.CSTNode") -> Iterator["cst.BaseSmallStatement"]:
    if isinstance(node, cst.SimpleStatementLine):
        yield from node.body
    elif isinstance(node, cst.SimpleStatementSuite):
        yield from node.body


def import_bound_names(node: "cst.Import | cst.ImportFrom") -> list[str]:
    names: list[str] = []
    if isinstance(node, cst.Import):
        for alias in node.names:
            if alias.asname is not None:
                names.append(alias.asname.name.value)
            else:
                names.append(_dotted(alias.name).split(".")[0])
    else:
        if node.names is cst.ImportStar():
            return names
        for alias in node.names:
            if alias.asname is not None:
                names.append(alias.asname.name.value)
            else:
                names.append(alias.name.value if isinstance(alias.name, cst.Name) else _dotted(alias.name))
    return names


@dataclass(frozen=True)
class ObjRef:
    global_name: str
    origin: tuple[str, str]


@dataclass(frozen=True)
class ModRef:
    module: str


@dataclass(frozen=True)
class RuntimeAttrRef:
    module: str
    attr: str


@dataclass(frozen=True)
class ExtRef:
    kind: str
    module: str
    name: str = ""


@dataclass(frozen=True)
class LiteralRef:
    value: str
    module: str = ""


DUNDER_VALUES: dict[str, str] = {
    "__name__": "__name__",
    "__file__": "__file__",
    "__package__": "__package__",
    "__doc__": "__doc__",
    "__path__": "__path__",
}


class ExternalRegistry:
    def __init__(self, taken: Iterable[str] = ()) -> None:
        self.taken: set[str] = set(taken) | set(dir(builtins)) | set(keyword.kwlist)
        self.imports: dict[str, ExtRef] = {}
        self.by_key: dict[tuple[str, ...], str] = {}
        self.dotted: dict[str, set[str]] = {}
        self.optional: set[str] = set()
        self.defined_names: set[str] = set()
        self.check_availability = False
        self.package_modules: dict[str, SourceFile] = {}
        self.optional_roots: list[str] = []
        self.reserved: set[str] = set()

    def _claim(self, key: tuple[str, ...], base: str, ref: ExtRef) -> str:
        if key in self.by_key:
            return self.by_key[key]
        name = base
        if not is_identifier(name) or name in self.taken or name in self.reserved:
            root = f"_EXT_{sanitize(base)}"
            name = root
            n = 2
            while name in self.taken:
                name = f"{root}_{n}"
                n += 1
        self.taken.add(name)
        self.by_key[key] = name
        self.imports[name] = ref
        return name

    def module(self, dotted: str) -> str:
        root = dotted.split(".", maxsplit=1)[0]
        name = self._claim(("module", root), root, ExtRef("module", root))
        self.dotted.setdefault(name, set()).add(dotted)
        return name

    def module_alias(self, dotted: str) -> str:
        base = dotted.rsplit(".", maxsplit=1)[-1] if dotted else "mod"
        return self._claim(("module_alias", dotted), base, ExtRef("module_alias", dotted))

    def obj(self, module: str, name: str) -> str:
        return self._claim(("object", module, name), name, ExtRef("object", module, name))

    def is_import_name(self, name: str) -> bool:
        return name in self.imports

    def _available(self, module: str) -> bool:
        import importlib.util

        if not self.check_availability:
            return True
        root = module.split(".", maxsplit=1)[0]
        if root in sys.builtin_module_names:
            return True
        if root in STDLIB:
            try:
                return importlib.util.find_spec(root) is not None
            except (ImportError, ValueError, AttributeError):
                return False
        try:
            return importlib.util.find_spec(root) is not None
        except (ImportError, ValueError, AttributeError):
            return False

    def reserve(self, names: Iterable[str]) -> None:
        self.reserved |= set(names)

    def statements(self) -> list[str]:
        groups: dict[str, list[str]] = {"stdlib": [], "third-party": [], "optional": []}
        self._optional_names: list[str] = []
        for name, ref in self.imports.items():
            label = classify(ref.module)
            if not self._available(ref.module):
                self.optional.add(ref.module)
                label = "optional"
            if ref.kind == "module":
                self.defined_names.add(name)
                for dotted in sorted(self.dotted.get(name, {ref.module})):
                    rendered = f"import {dotted}"
                    if dotted.split(".")[0] != name:
                        rendered += f" as {name}"
                    groups[label].append(rendered)
            elif ref.kind == "module_alias":
                groups[label].append(f"import {ref.module} as {name}")
                self.defined_names.add(name)
            else:
                stmt = f"from {ref.module} import {ref.name}"
                if ref.name != name:
                    stmt += f" as {name}"
                groups[label].append(stmt)
            if label == "optional":
                self._optional_names.append(name)
        self.optional_roots = sorted(self._optional_names)
        lines: list[str] = []
        for label in ("stdlib", "third-party"):
            entries = sorted(set(groups[label]))
            if not entries:
                continue
            if lines:
                lines.append("")
            lines.extend(entries)
        optional = sorted(set(groups["optional"]))
        if optional:
            if lines:
                lines.append("")
            lines.append("try:  # optional dependencies")
            for entry in optional:
                lines.append("    " + entry)
            lines.append("except ImportError:  # pragma: no cover - optional")
            for n in sorted(set(self._optional_names)):
                lines.append(f"    {n} = None")
        return lines


STDLIB = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)


def classify(module: str) -> str:
    root = module.split(".", maxsplit=1)[0]
    if root in STDLIB or root == "__future__":
        return "stdlib"
    return "third-party"


class PackageIndex:
    def __init__(self, pkg: Package, scopes: dict[str, ModuleScopes], externals: ExternalRegistry) -> None:
        self.pkg = pkg
        self.scopes = scopes
        self.ext = externals
        self.module_names: set[str] = set(pkg.modules)
        self.all_data_keys: set[str] = set(pkg.data)
        self.own: dict[str, dict[str, ObjRef]] = {}
        self.aliases: dict[str, dict[str, Any]] = {m: {} for m in pkg.modules}
        self.public: dict[str, dict[str, Any]] = {}
        self.global_names: dict[str, str] = {}
        self.used_names: set[str] = set()
        self.import_nodes: dict[str, list[cst.CSTNode]] = {}
        self.hoistable: set[int] = set()
        self.star_targets: dict[str, list[str]] = {}
        self.future_features: set[str] = set()
        self._all_tables: dict[str, dict[str, str]] = {}

    def build(self) -> None:
        self._collect_imports()
        self._allocate_own_names()
        self._resolve_aliases()
        self._propagate_stars()
        self._add_submodule_attrs()

    def _collect_imports(self) -> None:
        for name, mod in self.pkg.modules.items():
            if mod.tree is None:
                continue
            hoistable = _hoistable_import_ids(mod.tree)
            self.hoistable |= hoistable
            found: list[cst.CSTNode] = []
            for node in mod.tree.body:
                for child in _walk_all(node):
                    if isinstance(child, (cst.Import, cst.ImportFrom)):
                        if isinstance(child, cst.ImportFrom) and _dotted(child.module) == "__future__":
                            self.future_features.update(
                                a.name.value
                                for a in child.names
                                if isinstance(a, cst.ImportAlias) and isinstance(a.name, cst.Name)
                            )
                            continue
                        found.append(child)
            self.import_nodes[name] = found

    def _allocate_own_names(self) -> None:
        taken: set[str] = set()
        for name in sorted(self.pkg.modules):
            own: dict[str, ObjRef] = {}
            bindings = self.scopes[name].own_bindings() if name in self.scopes else {}
            for attr in bindings:
                candidate = flatten(name, attr)
                while candidate in taken:
                    candidate += "_"
                taken.add(candidate)
                own[attr] = ObjRef(candidate, (name, attr))
                self.global_names[candidate] = f"{name}.{attr}"
            self.own[name] = own
        self.used_names = taken

    def _scope_is_module_level(self, module_name: str, pos: tuple[int, int]) -> bool:
        scopes = self.scopes.get(module_name)
        if scopes is None:
            return True
        scope = scopes.name_scopes.get(pos)
        return scope is not None and scope.kind == "module"

    def absolute_target(self, module_name: str, node: "cst.ImportFrom") -> str | None:
        dotted = _dotted(node.module)
        level = len(node.relative) if isinstance(node.relative, Sequence) else 0
        if level == 0:
            if dotted == self.pkg.name or dotted.startswith(self.pkg.name + "."):
                return dotted
            return None
        parts = module_name.split(".")
        if not self.pkg.is_package(module_name):
            parts = parts[:-1]
        drop = level - 1
        if drop:
            if drop > len(parts):
                return ""
            parts = parts[: len(parts) - drop]
        base = ".".join(parts)
        return f"{base}.{dotted}" if dotted else base

    def _bind_positions(self, module_name: str, node: "cst.CSTNode") -> list[tuple[str, tuple[int, int]]]:
        scopes = self.scopes.get(module_name)
        out: list[tuple[str, tuple[int, int]]] = []
        if isinstance(node, cst.Import):
            for alias in node.names:
                if alias.asname is not None:
                    out.append((alias.asname.name.value, _pos(scopes, alias.asname.name)))
                else:
                    head = alias.name
                    while isinstance(head, cst.Attribute):
                        head = head.value
                    out.append((_dotted(alias.name).split(".")[0], _pos(scopes, head)))
        elif isinstance(node, cst.ImportFrom) and not isinstance(node.names, cst.ImportStar):
            for alias in node.names:
                if alias.asname is not None:
                    out.append((alias.asname.name.value, _pos(scopes, alias.asname.name)))
                elif isinstance(alias.name, cst.Name):
                    out.append((alias.name.value, _pos(scopes, alias.name)))
        return out

    def resolve_import_node(
        self, module_name: str, node: "cst.Import | cst.ImportFrom"
    ) -> list[tuple[str, tuple[int, int], Any]]:
        out: list[tuple[str, tuple[int, int], Any]] = []
        bindings = self._bind_positions(module_name, node)
        if isinstance(node, cst.Import):
            for (local, pos), alias in zip(bindings, node.names):
                dotted = _dotted(alias.name)
                internal = dotted == self.pkg.name or dotted.startswith(self.pkg.name + ".")
                if internal:
                    ref: Any = ModRef(dotted)
                elif alias.asname is not None:
                    ref = ExtRef("module_alias", dotted)
                else:
                    ref = ExtRef("module", dotted)
                out.append((local, pos, ref))
            return out

        target = self.absolute_target(module_name, node)
        if isinstance(node.names, cst.ImportStar):
            if target is None:
                return []
            return [("*", (0, 0), ModRef(target))]
        for (local, pos), alias in zip(bindings, node.names):
            attr = _dotted(alias.name)
            if target is None:
                out.append((local, pos, ExtRef("object", _dotted(node.module), attr)))
                continue
            if not target:
                msg = f"{module_name}: relative import escapes the package"
                raise ConsolidationError(msg)
            out.append((local, pos, self.resolve_attr(target, attr)))
        return out

    def resolve_attr(self, target_module: str, attr: str) -> Any:
        if attr in DUNDER_VALUES:
            return LiteralRef(DUNDER_VALUES[attr], target_module)
        if f"{target_module}.{attr}" in self.module_names:
            return ModRef(f"{target_module}.{attr}")
        public = self.public.get(target_module, {})
        if attr in public:
            return public[attr]
        own = self.own.get(target_module, {})
        if attr in own:
            return own[attr]
        aliases = self.aliases.get(target_module, {})
        if attr in aliases:
            return aliases[attr]
        return RuntimeAttrRef(target_module, attr)

    def _resolve_aliases(self) -> None:
        for module_name in sorted(self.pkg.modules):
            scopes = self.scopes.get(module_name)
            if scopes is None:
                continue
            for node in self.import_nodes.get(module_name, []):
                try:
                    resolved = self.resolve_import_node(module_name, node)
                except ConsolidationError as exc:
                    warn(str(exc))
                    continue
                for local, pos, ref in resolved:
                    if local == "*":
                        continue
                    if not self._scope_is_module_level(module_name, pos):
                        continue
                    self.aliases[module_name][local] = ref
        self._rebuild_public()

    def _rebuild_public(self) -> None:
        for module_name in self.pkg.modules:
            public: dict[str, Any] = {}
            public.update(self.aliases.get(module_name, {}))
            public.update(self.own.get(module_name, {}))
            for star_target in self.star_targets.get(module_name, []):
                for attr, ref in self.public.get(star_target, {}).items():
                    if attr.startswith("_"):
                        continue
                    public.setdefault(attr, ref)
            self.public[module_name] = public

    def _propagate_stars(self) -> None:
        for module_name in sorted(self.pkg.modules):
            for node in self.import_nodes.get(module_name, []):
                if isinstance(node, cst.ImportFrom) and isinstance(node.names, cst.ImportStar):
                    target = self.absolute_target(module_name, node)
                    if target:
                        self.star_targets.setdefault(module_name, []).append(target)
                    else:
                        warn(
                            f"{module_name}: star import from an external module "
                            f"is kept verbatim and may shadow merged names"
                        )
        for _ in range(len(self.pkg.modules) + 2):
            before = {m: dict(p) for m, p in self.public.items()}
            self._resolve_alias_fixpoint()
            self._rebuild_public()
            if before == self.public:
                break

    def _resolve_alias_fixpoint(self) -> None:
        for module_name in sorted(self.pkg.modules):
            scopes = self.scopes.get(module_name)
            if scopes is None:
                continue
            for node in self.import_nodes.get(module_name, []):
                if isinstance(node, cst.ImportFrom) and isinstance(node.names, cst.ImportStar):
                    continue
                if isinstance(node, cst.ImportFrom):
                    target = self.absolute_target(module_name, node)
                    if target is None:
                        continue
                    for (local, pos), alias in zip(self._bind_positions(module_name, node), node.names):
                        if not self._scope_is_module_level(module_name, pos):
                            continue
                        attr = _dotted(alias.name)
                        if f"{target}.{attr}" in self.module_names:
                            self.aliases[module_name][local] = ModRef(f"{target}.{attr}")
                        elif attr in DUNDER_VALUES:
                            self.aliases[module_name][local] = LiteralRef(DUNDER_VALUES[attr], target)
                        elif attr in self.public.get(target, {}):
                            self.aliases[module_name][local] = self.public[target][attr]
                        elif attr in self.own.get(target, {}):
                            self.aliases[module_name][local] = self.own[target][attr]

    def _add_submodule_attrs(self) -> None:
        self._add_package_attributes()

    def prepare(self) -> None:
        for module_name in self.pkg.modules:
            own = self.own.get(module_name, {})
            if "__all__" in own:
                self._apply_all(module_name, own)
        self._add_package_attributes()
        self._rebuild_public()

    def _apply_all(self, module_name: str, own: dict[str, ObjRef]) -> None:
        mod = self.pkg.modules[module_name]
        tree = mod.tree
        if tree is None:
            return
        names: list[str] | None = None
        for stmt in tree.body:
            if (
                isinstance(stmt, cst.SimpleStatementLine)
                and len(stmt.body) == 1
                and isinstance(stmt.body[0], cst.Assign)
                and isinstance(stmt.body[0].targets[0].target, cst.Name)
                and stmt.body[0].targets[0].target.value == "__all__"
            ):
                try:
                    value = ast.literal_eval(_render_statement(stmt).split("=", 1)[1])
                except Exception:
                    value = None
                if isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
                    names = list(value)
                break
        if names is None:
            return
        table: dict[str, str] = {}
        for name in names:
            ref = self.public.get(module_name, {}).get(name)
            if isinstance(ref, ObjRef):
                table[name] = ref.global_name
        if table:
            self._all_tables[module_name] = table

    def _add_package_attributes(self) -> None:
        for module_name in self.pkg.modules:
            if not self.pkg.is_package(module_name):
                continue
            public = self.public.setdefault(module_name, {})
            prefix = module_name + "."
            for other in sorted(self.pkg.modules):
                if other.startswith(prefix) and "." not in other[len(prefix) :]:
                    public.setdefault(other[len(prefix) :], ModRef(other))

    def resolution_for(self, module_name: str, name: str) -> Any:
        if name in DUNDER_VALUES:
            return LiteralRef(DUNDER_VALUES[name])
        own = self.own.get(module_name, {})
        if name in own:
            return own[name]
        aliases = self.aliases.get(module_name, {})
        if name in aliases:
            return aliases[name]
        public = self.public.get(module_name, {})
        if name in public:
            return public[name]
        return None


class ConsolidationError(Exception):
    pass


def _pos(scopes: "ModuleScopes | None", node: "cst.CSTNode") -> tuple[int, int]:
    if scopes is None:
        return (0, 0)
    known = scopes.id_positions.get(id(node))
    if known is not None:
        return known
    return (0, 0)


def _walk_all(node: "cst.CSTNode") -> Iterator["cst.CSTNode"]:
    yield node
    for child in node.children:
        yield from _walk_all(child)


def _hoistable_import_ids(tree: "cst.Module") -> set[int]:
    ids: set[int] = set()
    for stmt in tree.body:
        if isinstance(stmt, cst.SimpleStatementLine):
            for small in stmt.body:
                if isinstance(small, (cst.Import, cst.ImportFrom)):
                    if isinstance(small, cst.ImportFrom) and _dotted(small.module) == "__future__":
                        ids.add(id(small))
                        continue
                    ids.add(id(small))
    return ids


def call(name: str, *args: "cst.BaseExpression") -> "cst.Call":
    return cst.Call(func=cst.Name(name), args=[cst.Arg(a) for a in args])


def getattr_(
    expr: "cst.BaseExpression", attr: str, fallback: "cst.BaseExpression | None" = None
) -> "cst.BaseExpression":
    if fallback is None:
        fallback = cst.Name("_PKG_MISSING")
    return call("getattr", expr, cst.SimpleString(json.dumps(attr)), fallback)


def submodule_expr(module: str, ext: "ExternalRegistry") -> "cst.BaseExpression":
    leaf = module.rpartition(".")[2]
    return call("__pkg_module__", cst.SimpleString(json.dumps(module)), cst.SimpleString(json.dumps(leaf)))


def expr_for_ref(ref: Any, ext: "ExternalRegistry") -> "cst.BaseExpression":
    if isinstance(ref, ObjRef):
        return cst.Name(ref.global_name)
    if isinstance(ref, ModRef):
        return submodule_expr(ref.module, ext)
    if isinstance(ref, RuntimeAttrRef):
        return getattr_(submodule_expr(ref.module, ext), ref.attr)
    if isinstance(ref, LiteralRef):
        if ref.value in ("__package__", "__name__", "__doc__"):
            return cst.parse_expression(repr(ref.module), config=parser_config())
        if ref.value == "__file__":
            return _dunder_expr("__file__")
        if ref.value == "__path__":
            return cst.List(elements=[])
        return cst.parse_expression(repr(ref.value), config=parser_config())
    if isinstance(ref, ExtRef):
        if ref.kind == "module":
            return cst.Name(ext.module(ref.module))
        if ref.kind == "module_alias":
            return cst.Name(ext.module_alias(ref.module))
        return cst.Name(ext.obj(ref.module, ref.name))
    msg = f"cannot render reference {ref!r}"
    raise ConsolidationError(msg)


def _file_for_ref(ref: LiteralRef, ext: "ExternalRegistry") -> str:
    module = ext.package_modules.get(ref.module)
    return str(module.path) if module is not None else ""


def register_ref(ref: Any, ext: "ExternalRegistry") -> None:
    if isinstance(ref, ExtRef):
        if ref.kind == "module":
            ext.module(ref.module)
        elif ref.kind == "module_alias":
            ext.module_alias(ref.module)
        else:
            ext.obj(ref.module, ref.name)


def name_of(ref: Any, ext: "ExternalRegistry") -> str:
    if isinstance(ref, ObjRef):
        return ref.global_name
    if isinstance(ref, ModRef):
        return "__pkg_module__({!r}, {!r})".format(ref.module, ref.module.rpartition(".")[2])
    if isinstance(ref, RuntimeAttrRef):
        return "getattr(__pkg_module__({!r}, {!r}), {!r}, _PKG_MISSING)".format(
            ref.module, ref.module.rpartition(".")[2], ref.attr
        )
    if isinstance(ref, ExtRef):
        if ref.kind == "module":
            return ext.module(ref.module)
        if ref.kind == "module_alias":
            return ext.module_alias(ref.module)
        return ext.obj(ref.module, ref.name)
    if isinstance(ref, LiteralRef):
        return repr(ref.value)
    return "_PKG_MISSING"


def public_entry(ref: Any, ext: "ExternalRegistry") -> str:
    if isinstance(ref, ObjRef):
        return repr(ref.global_name)
    if isinstance(ref, ExtRef):
        return repr(name_of(ref, ext))
    if isinstance(ref, ModRef):
        return repr(("__module__", ref.module))
    if isinstance(ref, RuntimeAttrRef):
        return repr(("__dynamic__", ref.module, ref.attr))
    if isinstance(ref, LiteralRef):
        return repr(("__literal__", ref.value))
    msg = f"cannot describe reference {ref!r}"
    raise ConsolidationError(msg)


DUNDER_STATIC: set[str] = {"__name__", "__package__", "__doc__"}
_DUNDER_BUILDERS: dict[str, Any] = {
    "__name__": lambda: cst.Call(func=cst.Name("__pkg_name__"), args=[]),
    "__file__": lambda: cst.Call(func=cst.Name("__pkg_file__"), args=[]),
    "__package__": lambda: cst.Call(func=cst.Name("__pkg_package__"), args=[]),
    "__path__": lambda: cst.List(elements=[]),
    "__doc__": lambda: cst.SimpleString('""'),
    "__spec__": lambda: cst.Call(func=cst.Name("__pkg_spec__"), args=[]),
    "__loader__": lambda: cst.Call(func=cst.Name("__pkg_loader__"), args=[]),
}


class Renamer(cst.CSTTransformer):
    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(
        self,
        module_name: str,
        index: "PackageIndex",
        externals: "ExternalRegistry",
        body_order: dict[int, int] | None = None,
    ) -> None:
        self.module_name = module_name
        self.index = index
        self.ext = externals
        self.scopes = index.scopes.get(module_name)
        self.parents: dict[int, cst.CSTNode] = self.scopes.parents if self.scopes is not None else {}
        self.own = dict(index.own.get(module_name, {}))
        self.exported: set[str] = {self.own[name].global_name for name in self.own}
        self.assigned_globals: set[str] = set()
        self.class_heads: set[int] = set()
        self.depth = 0
        self.class_depth = 0

        self.identities: list[tuple[str, str, str]] = []
        self.all_values: list[Any] | None = None
        self.positions: dict[int, int] = {}
        self.body_order = body_order or {}
        self.owned_before: dict[tuple[str, int], set[str]] = {}
        self.imported_names: dict[str, str] = {}
        self._imports: list[tuple[int, dict[str, "BaseRef"]]] = self._import_scopes() if body_order else []
        self.first_binds: dict[str, int] = self._first_binds() if body_order else {}

    def dunder_value(self, name: str) -> str:
        if name == "__name__":
            return self.module_name
        if name == "__package__":
            return package_of(self.module_name, self.index.pkg)
        return ""

    def _scope(self, node: "cst.CSTNode") -> "Scope | None":
        if self.scopes is None:
            return None
        position = self.scopes.id_positions.get(id(node))
        if position is None:
            return None
        return self.scopes.name_scopes.get(position)

    def _enclosing_order(self, node: "cst.CSTNode") -> int | None:
        current: "cst.CSTNode | None" = node
        seen = 0
        while current is not None and seen < 100:
            index = self.body_order.get(id(current))
            if index is not None:
                return index
            current = self.parents.get(id(current))
            seen += 1
        return None

    def _first_binds(self) -> dict[str, int]:
        module = self.index.pkg.modules.get(self.module_name)
        if module is None or module.tree is None:
            return {}
        positions = _statement_positions(module.tree)
        orders: dict[str, int] = {}
        for statement in module.tree.body:
            order = positions.get(id(statement))
            if order is None:
                continue
            names = _import_bound_names_all(statement) if _is_import_statement(statement) else bound_names_of(statement)
            for name in names:
                orders.setdefault(name, order)
        return orders

    def _import_scopes(self) -> list[tuple[int, dict[str, "BaseRef"]]]:
        from libcst import metadata as md

        module = self.index.pkg.modules.get(self.module_name)
        if module is None or module.tree is None:
            return []
        wrapper = md.MetadataWrapper(module.tree, unsafe_skip_copy=True)
        positions = _statement_positions(wrapper.module)
        table: list[tuple[int, dict[str, "BaseRef"]]] = []
        for statement in wrapper.module.body:
            if not _is_import_statement(statement):
                continue
            bound: dict[str, "BaseRef"] = {}
            for small in statement.body:
                if _is_future_import(small):
                    continue
                try:
                    resolved = self.index.resolve_import_node(self.module_name, small)
                except ConsolidationError:
                    continue
                for local, _position, ref in resolved:
                    if local != "*":
                        bound[local] = ref
            if bound:
                order = positions.get(id(statement))
                if order is not None:
                    table.append((order, bound))
        return table

    def _earlier_import(self, node: "cst.CSTNode", name: str) -> "cst.BaseExpression | None":
        position = self._enclosing_order(node)
        if position is None:
            return None
        for order, bound in self._imports:
            if order < position and name in bound:
                resolution = bound[name]
                own = self.own.get(name)
                if own is not None and getattr(resolution, "global_name", None) == own.global_name:
                    return None
                register_ref(resolution, self.ext)
                return expr_for_ref(resolution, self.ext)
        return None

    def _at_module_level(self, node: "cst.CSTNode") -> bool:
        scope = self._scope(node)
        return scope is not None and scope.kind == "module"

    def _is_binding_site(self, node: "cst.Name", parent: "cst.CSTNode | None") -> bool:
        return bool(isinstance(parent, (cst.FunctionDef, cst.ClassDef)) and parent.name is node)

    def _is_store_position(self, node: "cst.Name", parent: "cst.CSTNode | None") -> bool:
        if isinstance(parent, (cst.AssignTarget, cst.Del)):
            return True
        if isinstance(parent, (cst.AnnAssign, cst.AugAssign, cst.NamedExpr, cst.CompFor, cst.For, cst.AsName)):
            return getattr(parent, "target", None) is node or getattr(parent, "name", None) is node
        if isinstance(parent, cst.Param):
            return parent.name is node
        return False

    def _reads_before_binding(self, node: "cst.CSTNode", name: str) -> bool:
        position = self._enclosing_order(node)
        first = self.first_binds.get(name)
        if position is None or first is None or position >= first:
            return False
        return hasattr(builtins, name) or name in {local for _order, bound in self._imports for local in bound}

    def _rebinds_own(self, node: "cst.Name", parent: "cst.CSTNode | None") -> bool:
        if not isinstance(parent, cst.ImportFrom):
            return False
        try:
            resolved = self.index.resolve_import_node(self.module_name, parent)
        except ConsolidationError:
            return False
        own = self.own.get(node.value)
        if own is None:
            return False
        for local, _position, ref in resolved:
            if local == node.value:
                return getattr(ref, "global_name", None) != own.global_name
        return False

    def _local_shadow(self, node: "cst.Name", name: str) -> bool:
        scope = self._scope(node)
        if scope is None or scope.kind == "module":
            return False
        if scope.kind in ("function", "lambda", "comp"):
            if name in scope.globals:
                return False
            if name not in scope.bindings:
                return False
            resolved = scope.resolve(name)
            return resolved is not None and resolved is not scope and resolved.kind != "module"
        if scope.kind == "class":
            return name in scope.bindings
        return True

    def _shadowed(self, node: "cst.Name") -> bool:
        scope = self._scope(node)
        if scope is None:
            return True
        if scope.kind == "module":
            return False
        if scope.kind in ("function", "lambda", "comp"):
            if node.value in scope.globals:
                return False
            resolved = scope.resolve(node.value)
            return resolved is None or resolved.kind != "module"
        if scope.kind == "class":
            return node.value in scope.bindings
        return True

    def on_leave(self, original_node: "cst.CSTNode", updated_node: Any) -> Any:
        index = self.body_order.get(id(original_node))
        result = super().on_leave(original_node, updated_node)
        if index is not None:
            nodes = result if isinstance(result, cst.FlattenSentinel) else [result]
            for node in nodes:
                if isinstance(node, cst.CSTNode):
                    self.positions[id(node)] = index
            key = _chunk_order(original_node)
            if key != (-1, 0):
                names = _chunk_declares(original_node) & set(self.own)
                if names:
                    self.owned_before[key] = {self.own[name].global_name for name in names}
        return result

    def _mark(self, original: "cst.CSTNode", updated: "cst.CSTNode") -> None:
        index = self.body_order.get(id(original))
        if index is not None:
            self.positions[id(updated)] = index
            key = _chunk_order(original)
            if key[0] != -1:
                names = _chunk_declares(original) & set(self.own)
                if names:
                    self.owned_before[key] = {self.own[name].global_name for name in names}

    def _leave_compound(self, original: "cst.CSTNode", updated: "cst.CSTNode") -> Any:
        self._mark(original, updated)
        return updated

    leave_If = _leave_compound
    leave_Try = _leave_compound
    leave_While = _leave_compound
    leave_With = _leave_compound
    leave_Match = _leave_compound

    def visit_ClassDef(self, node: "cst.ClassDef") -> bool:
        self.class_heads.add(id(node))
        self.class_depth += 1
        return True

    def leave_ClassDef(self, original: "cst.ClassDef", updated: "cst.ClassDef") -> "cst.ClassDef":
        self.class_depth -= 1
        self._mark(original, updated)
        own = self.own.get(original.name.value)
        if own is None:
            return updated
        bases: list[cst.Arg] = []
        for arg in updated.bases:
            if id(arg) in self.class_heads:
                value = arg.value
                if isinstance(value, cst.NamedExpr):
                    named = value.with_changes(target=cst.Name(own.global_name))
                    value = cst.Call(func=cst.parse_expression("type", config=parser_config()), args=[cst.Arg(named)])
                bases.append(arg.with_changes(value=value))
            else:
                bases.append(arg)
        self.assigned_globals.add(own.global_name)
        self.identities.append((own.global_name, original.name.value, self.module_name))
        return updated.with_changes(name=cst.Name(own.global_name), bases=bases)

    def visit_FunctionDef(self, node: "cst.FunctionDef") -> bool:
        self.depth += 1
        return True

    def leave_FunctionDef(self, original: "cst.FunctionDef", updated: "cst.FunctionDef") -> "cst.FunctionDef":
        self.depth -= 1
        self._mark(original, updated)
        if self.class_depth:
            return updated
        own = self.own.get(original.name.value)
        if own is None:
            return updated
        self.assigned_globals.add(own.global_name)
        self.identities.append((own.global_name, original.name.value, self.module_name))
        return updated.with_changes(name=cst.Name(own.global_name))

    def visit_ListComp(self, node: "cst.ListComp") -> bool:
        self.depth += 1
        return True

    visit_SetComp = visit_ListComp
    visit_DictComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def leave_ListComp(self, original: "cst.ListComp", updated: "cst.ListComp") -> "cst.ListComp":
        self.depth -= 1
        return updated

    leave_SetComp = leave_ListComp
    leave_DictComp = leave_ListComp
    leave_GeneratorExp = leave_ListComp

    def visit_Lambda(self, node: "cst.Lambda") -> bool:
        self.depth += 1
        return True

    def leave_Lambda(self, original: "cst.Lambda", updated: "cst.Lambda") -> "cst.Lambda":
        self.depth -= 1
        return updated

    def _statement_level(self) -> bool:
        return self.depth == 0 and self.class_depth == 0

    def _rename_target(self, target: "cst.BaseExpression") -> "cst.BaseExpression":
        if isinstance(target, cst.Name) and target.value in self.own and self._statement_level():
            own = self.own.get(target.value)
            if own is not None:
                self.assigned_globals.add(own.global_name)
                return cst.Name(own.global_name)
        return target

    def leave_Assign(self, original: "cst.Assign", updated: "cst.Assign") -> "cst.Assign":
        if (
            self.all_values is None
            and self._statement_level()
            and len(original.targets) == 1
            and isinstance(original.targets[0].target, cst.Name)
            and original.targets[0].target.value == "__all__"
        ):
            values = _literal_list(original.value)
            if values is not None:
                self.all_values = values
        return updated.with_changes(
            targets=[t.with_changes(target=self._rename_target(t.target)) for t in updated.targets]
        )

    def leave_For(self, original: "cst.For", updated: "cst.For") -> Any:
        marked = updated.with_changes(target=self._rename_target(updated.target))
        self._mark(original, marked)
        return marked

    leave_AsyncFor = leave_For

    def leave_With(self, original: "cst.With", updated: "cst.With") -> "cst.With":
        self._mark(original, updated)
        items = []
        for item in updated.items:
            target = item.asname.name if item.asname is not None else None
            if isinstance(target, cst.Name) and target.value in self.own:
                own = self.own[target.value]
                self.assigned_globals.add(own.global_name)
                item = item.with_changes(asname=item.asname.with_changes(name=cst.Name(own.global_name)))
            items.append(item)
        return updated.with_changes(items=items)

    leave_AsyncWith = leave_With

    def leave_Del(self, original: "cst.Del", updated: "cst.Del") -> "cst.BaseSmallStatement":
        if not self._statement_level():
            return updated
        target = updated.target
        if isinstance(target, cst.Name):
            if target.value in self.own:
                return updated.with_changes(target=self._rename_target(target))
            return cst.Pass()
        if isinstance(target, (cst.Tuple, cst.List)):
            elements = [
                element
                for element in target.elements
                if isinstance(element.value, cst.Name) and element.value.value in self.own
            ]
            if not elements:
                return cst.Pass()
            if len(elements) != len(target.elements):
                return updated.with_changes(target=target.with_changes(elements=elements))
        return updated.with_changes(target=self._rename_target(target))

    def leave_AnnAssign(self, original: "cst.AnnAssign", updated: "cst.AnnAssign") -> "cst.AnnAssign":
        return updated.with_changes(target=self._rename_target(updated.target))

    def leave_AugAssign(self, original: "cst.AugAssign", updated: "cst.AugAssign") -> "cst.AugAssign":
        return updated.with_changes(target=self._rename_target(updated.target))

    def leave_NamedExpr(self, original: "cst.NamedExpr", updated: "cst.NamedExpr") -> "cst.NamedExpr":
        return updated.with_changes(target=self._rename_target(updated.target))

    def leave_Global(self, original: "cst.Global", updated: "cst.Global") -> "cst.Global":
        names = []
        for item in updated.names:
            own = self.own.get(item.name.value)
            if own is not None:
                self.assigned_globals.add(own.global_name)
                names.append(item.with_changes(name=cst.Name(own.global_name)))
            else:
                names.append(item)
        return updated.with_changes(names=names)

    def leave_SimpleStatementLine(self, original: "cst.SimpleStatementLine", updated: "cst.SimpleStatementLine") -> Any:
        self._mark(original, updated)
        if not any(isinstance(small, (cst.Import, cst.ImportFrom)) for small in original.body):
            return updated
        kept, extra, missing = self._split_imports(list(updated.body), list(original.body))
        if missing:
            pass
        lines: list[cst.BaseStatement] = []
        if extra:
            lines.extend(extra)
        if kept:
            lines.insert(0, updated.with_changes(body=kept))
        if not lines:
            return cst.RemoveFromParent()
        if len(lines) == 1:
            return lines[0]
        return cst.FlattenSentinel(lines)

    def leave_SimpleStatementSuite(
        self, original: "cst.SimpleStatementSuite", updated: "cst.SimpleStatementSuite"
    ) -> Any:
        if not any(isinstance(small, (cst.Import, cst.ImportFrom)) for small in original.body):
            return updated
        kept, extra, missing = self._split_imports(list(updated.body), list(original.body))
        body: list[cst.BaseSmallStatement] = []
        body.extend(small.body[0] for small in extra)
        body.extend(kept)
        if missing:
            body.insert(
                0,
                cst.parse_statement(
                    "raise ImportError({!r}, name={!r})".format("cannot import name %s" % missing[0], missing[0]),
                    config=parser_config(),
                ).body[0],
            )
        if not body:
            body.append(cst.Pass())
        return updated.with_changes(body=body)

    def _split_imports(
        self, smalls: list["cst.BaseSmallStatement"], originals: list["cst.BaseSmallStatement"] | None = None
    ) -> tuple[list["cst.BaseSmallStatement"], list[cst.SimpleStatementLine], list[str]]:
        kept: list[cst.BaseSmallStatement] = []
        extra: list[cst.SimpleStatementLine] = []
        originals = originals or smalls
        missing: list[str] = []
        for index, small in enumerate(smalls):
            if isinstance(small, (cst.Import, cst.ImportFrom)):
                source = originals[index] if index < len(originals) else small
                lines = self._import_assignments(source)
                missing.extend(self._unsatisfied(source, lines))
                extra.extend(lines)
            else:
                kept.append(small)
        return kept, extra, missing

    def _unsatisfied(self, node: "cst.Import | cst.ImportFrom", lines: list[cst.SimpleStatementLine]) -> list[str]:
        if isinstance(node, cst.Import) or isinstance(node.names, cst.ImportStar):
            return []
        if self.index.absolute_target(self.module_name, node) is None:
            return []
        bound = set()
        for line in lines:
            for small in line.body:
                target = None
                if isinstance(small, cst.Assign):
                    target = small.targets[0].target
                elif isinstance(small, cst.AnnAssign):
                    target = small.target
                if isinstance(target, cst.Name):
                    bound.add(target.value)
        out = []
        for alias in node.names:
            local = alias.asname.name.value if alias.asname is not None else _dotted(alias.name)
            if local in bound or local == "*":
                continue
            out.append(local)
        return out

    def _import_assignments(self, node: "cst.Import | cst.ImportFrom") -> list[cst.SimpleStatementLine]:
        lines = import_assignments(self.module_name, node, self.index, self.ext)
        fixed: list[cst.SimpleStatementLine] = []
        for line in lines:
            body: list[cst.BaseSmallStatement] = []
            for small in line.body:
                target = None
                if isinstance(small, cst.Assign):
                    target = small.targets[0].target
                elif isinstance(small, cst.AnnAssign):
                    target = small.target
                if isinstance(target, cst.Name) and target.value in self.own:
                    name = self.own[target.value].global_name
                    if name != target.value:
                        self.assigned_globals.add(name)
                        small = small.with_changes(targets=[small.targets[0].with_changes(target=cst.Name(name))])
                body.append(small)
            fixed.append(line.with_changes(body=body))
        return fixed

    def visit_ImportAlias(self, node: "cst.ImportAlias") -> bool:
        return False

    def leave_ImportAlias(self, original: "cst.ImportAlias", updated: "cst.ImportAlias") -> "cst.ImportAlias":
        return original

    def leave_Name(self, original: "cst.Name", updated: "cst.Name") -> Any:
        name = original.value
        parent = self.parents.get(id(original))
        is_attribute = isinstance(parent, cst.Attribute) and parent.attr is original
        if is_attribute:
            return updated
        if self._is_store_position(original, parent):
            return updated
        if name in DUNDER_STATIC:
            return cst.parse_expression(repr(self.dunder_value(name)), config=parser_config())
        if name in _DUNDER_BUILDERS:
            return _dunder_expr(name)
        own = self.own.get(name)
        if own is not None:
            if self._is_binding_site(original, parent):
                if self._rebinds_own(original, parent):
                    return cst.Name(own.global_name)
                return updated
            if self._shadowed(original):
                return updated
            earlier = self._earlier_import(original, name)
            if earlier is not None:
                return earlier
            if self._reads_before_binding(original, name):
                return updated
            return cst.Name(own.global_name)
        if self._local_shadow(original, name):
            return updated
        if self._shadowed(original):
            return updated
        earlier = self._earlier_import(original, name)
        if earlier is not None:
            return earlier
        resolution = self.index.aliases.get(self.module_name, {}).get(name)
        if resolution is None:
            return updated
        register_ref(resolution, self.ext)
        expression = expr_for_ref(resolution, self.ext)
        if isinstance(expression, cst.Name) and expression.value != name:
            self.imported_names[name] = expression.value
        return expression


def _dunder_expr(name: str) -> "cst.BaseExpression":
    builder = _DUNDER_BUILDERS.get(name)
    if builder is not None:
        return builder()
    return cst.parse_expression(repr(name), config=parser_config())


def _is_prefixed(index: "PackageIndex", module_name: str, local: str) -> bool:
    own = index.own.get(module_name, {})
    entry = own.get(local)
    return entry is not None and entry.global_name != local


def import_assignments(
    module_name: str, node: "cst.Import | cst.ImportFrom", index: "PackageIndex", ext: "ExternalRegistry"
) -> list["cst.SimpleStatementLine"]:
    if isinstance(node, cst.ImportFrom) and isinstance(node.names, cst.ImportStar):
        target = index.absolute_target(module_name, node)
        if target is None:
            warn(f"{module_name}: star import from {_dotted(node.module)!r} is external; it is kept verbatim")
            return [cst.SimpleStatementLine(body=[node])]
        pairs = [(attr, ref) for attr, ref in sorted(index.public.get(target, {}).items()) if not attr.startswith("_")]
    else:
        try:
            resolved = index.resolve_import_node(module_name, node)
        except ConsolidationError as exc:
            warn(str(exc))
            return []
        pairs = [(local, ref) for local, _position, ref in resolved if local != "*"]
    lines: list[cst.SimpleStatementLine] = []
    for local, ref in pairs:
        register_ref(ref, ext)
        if (
            isinstance(ref, (ExtRef, ObjRef))
            and name_of(ref, ext) == local
            and not _is_prefixed(index, module_name, local)
        ):
            continue
        if isinstance(ref, LiteralRef):
            lines.append(
                cst.SimpleStatementLine(
                    body=[
                        cst.Assign(
                            targets=[cst.AssignTarget(cst.Name(local))],
                            value=cst.parse_expression(
                                repr({"__name__": module_name, "__package__": module_name}.get(ref.value, ref.value)),
                                config=parser_config(),
                            ),
                        )
                    ]
                )
            )
            continue
        if isinstance(ref, ObjRef) and ref.global_name == local and not _is_prefixed(index, module_name, local):
            continue
        lines.append(
            cst.SimpleStatementLine(
                body=[cst.Assign(targets=[cst.AssignTarget(cst.Name(local))], value=expr_for_ref(ref, ext))]
            )
        )
    if not lines:
        lines.append(cst.SimpleStatementLine(body=[cst.Pass()]))
    return lines


def _is_future(stmt: cst.CSTNode) -> bool:
    if isinstance(stmt, cst.SimpleStatementLine):
        return bool(stmt.body) and all(
            isinstance(small, cst.ImportFrom) and _dotted(small.module) == "__future__" for small in stmt.body
        )
    return False


def _is_future_import(small: "cst.CSTNode") -> bool:
    return isinstance(small, cst.ImportFrom) and _dotted(small.module) == "__future__"


def _is_import_statement(stmt: cst.CSTNode) -> bool:
    if isinstance(stmt, cst.SimpleStatementLine):
        return bool(stmt.body) and all(isinstance(small, (cst.Import, cst.ImportFrom)) for small in stmt.body)
    return False


def package_of(module_name: str, pkg: Package) -> str:
    parts = module_name.split(".")
    while len(parts) > 1:
        parts = parts[:-1]
        candidate = ".".join(parts)
        if pkg.is_package(candidate):
            return candidate
    return pkg.name if pkg.is_package(pkg.name) else ""


def init_order(pkg: Package, index: "PackageIndex") -> list[str]:
    deps: dict[str, set[str]] = {name: set() for name in pkg.modules}
    for name in pkg.modules:
        for node in index.import_nodes.get(name, []):
            targets: list[str] = []
            if isinstance(node, cst.Import):
                for alias in node.names:
                    dotted = _dotted(alias.name)
                    if dotted in pkg.modules:
                        targets.append(dotted)
            elif isinstance(node, cst.ImportFrom):
                target = index.absolute_target(name, node)
                if target in pkg.modules:
                    targets.append(target)
            for target in targets:
                if target != name:
                    deps[name].add(target)
        parent = name.rpartition(".")[0]
        while parent:
            if parent in pkg.modules:
                deps[name].add(parent)
                break
            parent = parent.rpartition(".")[0]
    order: list[str] = []
    done: set[str] = set()
    active: set[str] = set()

    def visit(module: str) -> None:
        if module in done or module in active:
            return
        active.add(module)
        for dependency in sorted(deps.get(module, ())):
            visit(dependency)
        active.discard(module)
        done.add(module)
        order.append(module)

    for module in sorted(pkg.modules, key=lambda m: (m.count("."), m)):
        visit(module)
    return order


def data_globals(pkg: Package) -> dict[str, str]:
    return {rel: f"_PKG_DATA_{sanitize(rel.upper())}" for rel in pkg.data}


def is_text_data(path: Path) -> bool:
    try:
        raw = path.read_bytes()
    except OSError:
        return False
    if b"\x00" in raw:
        return False
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _wrap_string(value: str, width: int) -> str:
    chunks = [value[i : i + width] for i in range(0, len(value), width)] or [""]
    if len(chunks) == 1:
        return json.dumps(chunks[0])
    inner = "\n".join("    " + json.dumps(chunk) for chunk in chunks)
    return "(\n" + inner + "\n)"


DOC_EXPR: str = "doc"
ASSIGN_EXPR: str = "assign"
CLASS_EXPR: str = "class"
FUNC_EXPR: str = "func"
OTHER_EXPR: str = "other"


def is_docstring(stmt: "cst.CSTNode") -> bool:
    return (
        isinstance(stmt, cst.SimpleStatementLine)
        and len(stmt.body) == 1
        and isinstance(stmt.body[0], cst.Expr)
        and isinstance(stmt.body[0].value, (cst.SimpleString, cst.ConcatenatedString))
    )


def classify_statement(stmt: "cst.CSTNode") -> str:
    if isinstance(stmt, cst.ClassDef):
        return CLASS_EXPR
    if isinstance(stmt, cst.FunctionDef):
        return FUNC_EXPR
    if isinstance(stmt, cst.SimpleStatementLine):
        if is_docstring(stmt):
            return DOC_EXPR
        if all(
            isinstance(small, (cst.Assign, cst.AnnAssign, cst.AugAssign, cst.Pass, cst.Expr)) for small in stmt.body
        ):
            return ASSIGN_EXPR
    return OTHER_EXPR


class DefinitionCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.depth = 0
        self.names: set[str] = set()

    def visit_FunctionDef(self, node: "cst.FunctionDef") -> bool:
        if self.depth == 0:
            self.names.add(node.name.value)
        self.depth += 1
        return True

    def visit_ClassDef(self, node: "cst.ClassDef") -> bool:
        if self.depth == 0:
            self.names.add(node.name.value)
        self.depth += 1
        return True

    def leave_FunctionDef(self, node: "cst.FunctionDef") -> bool:
        self.depth -= 1
        return True

    def leave_ClassDef(self, node: "cst.ClassDef") -> bool:
        self.depth -= 1
        return True

    def visit_Assign(self, node: "cst.Assign") -> bool:
        if self.depth == 0:
            for target in node.targets:
                self.names |= _bound_names(target.target)
        return False

    def visit_AnnAssign(self, node: "cst.AnnAssign") -> bool:
        if self.depth == 0:
            self.names |= _bound_names(node.target)
        return False


def _bound_names(target: "cst.BaseExpression") -> set[str]:
    if isinstance(target, cst.Name):
        return {target.value}
    if isinstance(target, (cst.Tuple, cst.List)):
        names: set[str] = set()
        for element in target.elements:
            if element is not None:
                names |= _bound_names(element.value)
        return names
    if isinstance(target, cst.StarredElement):
        return _bound_names(target.value)
    return set()


def statement_bound_names(node: "cst.CSTNode") -> set[str]:
    try:
        tree = ast.parse(_render_statement(node))
    except SyntaxError:
        return set()
    return _module_binds(tree)


def _module_binds(tree: ast.AST) -> set[str]:
    collector = _ModuleBindings()
    collector.visit(tree)
    return collector.names


def bound_names_of(stmt: "cst.CSTNode") -> set[str]:
    collector = DefinitionCollector()
    stmt.visit(collector)
    return collector.names


def _indent_block(block: str, header: str) -> str:
    body = textwrap.indent(textwrap.dedent(block), "    ")
    return f"{header}\n{body}"


def _import_modules_of(small: "cst.BaseSmallStatement") -> set[str]:
    if isinstance(small, cst.Import):
        return {_dotted(alias.name) for alias in small.names}
    if isinstance(small, cst.ImportFrom) and not isinstance(small.names, cst.ImportStar):
        return {_dotted(small.module)} if small.module is not None else set()
    return set()


def _import_bound_names_all(statement: "cst.CSTNode") -> set[str]:
    names: set[str] = set()
    for small in getattr(statement, "body", ()):
        names |= _import_bound_names(small)
    return names


def _import_bound_names(small: "cst.BaseSmallStatement") -> set[str]:
    names: set[str] = set()
    if isinstance(small, cst.ImportFrom):
        if isinstance(small.names, cst.ImportStar):
            return names
        for alias in small.names:
            names.add(
                alias.evaluated_alias
                or (alias.name.value if isinstance(alias.name, cst.Name) else _dotted(alias.name).split(".")[-1])
            )
    elif isinstance(small, cst.Import):
        for alias in small.names:
            dotted = _dotted(alias.name)
            names.add(alias.evaluated_alias or dotted.split(".")[0])
    return names


def _wraps_definitions(stmt: "cst.CSTNode") -> bool:

    class Finder(cst.CSTVisitor):
        found = False

        def visit_FunctionDef(self, node: "cst.FunctionDef") -> bool:
            Finder.found = True
            return False

        def visit_ClassDef(self, node: "cst.ClassDef") -> bool:
            Finder.found = True
            return False

    if not isinstance(stmt, (cst.If, cst.Try, cst.For, cst.While, cst.With, cst.Match)):
        return False
    try:
        stmt.visit(Finder())
    except Exception:
        return False
    return Finder.found


def declared_names_of(stmt: "cst.CSTNode") -> set[str]:
    try:
        tree = ast.parse(_render_statement(stmt))
    except SyntaxError:
        return set()
    return _module_binds(tree)


class _LoadFinder(cst.CSTVisitor):
    def __init__(self, own: set[str]) -> None:
        self.own = own
        self.names: set[str] = set()

    def visit_Name(self, node: "cst.Name") -> bool:
        if node.value in self.own:
            self.names.add(node.value)
        return True

    def visit_FunctionDef(self, node: "cst.FunctionDef") -> bool:
        for decorator in node.decorators:
            decorator.visit(self)
        self._signature(node)
        return False

    def _signature(self, node: "cst.FunctionDef") -> None:
        params = node.params
        for group in (params.posonly_params, params.params, params.kwonly_params):
            for param in group:
                if param.default is not None:
                    param.default.visit(self)
                if param.annotation is not None:
                    param.annotation.visit(self)
        for star in (params.star_arg, params.star_kwarg):
            if isinstance(star, cst.Param):
                if star.annotation is not None:
                    star.annotation.visit(self)
                if star.default is not None:
                    star.default.visit(self)
        if node.returns is not None:
            node.returns.visit(self)

    def visit_ClassDef(self, node: "cst.ClassDef") -> bool:
        for decorator in node.decorators:
            decorator.visit(self)
        for argument in list(node.bases) + [kw.value for kw in node.keywords]:
            argument.visit(self)
        return False


def load_names_of(stmt: "cst.CSTNode", own: dict[str, Any]) -> set[str]:
    finder = _LoadFinder(set(own))
    stmt.visit(finder)
    return finder.names


def topological_statements(
    statements: list[tuple["cst.CSTNode", set[str], set[str]]],
) -> tuple[list["cst.CSTNode"], list["cst.CSTNode"]]:
    parent = list(range(len(statements)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        left, right = find(left), find(right)
        if left != right:
            parent[max(left, right)] = min(left, right)

    owner: dict[str, int] = {}
    for position, (_node, binds, _loads) in enumerate(statements):
        for name in binds:
            if name in owner:
                union(owner[name], position)
            else:
                owner[name] = position
    groups: dict[int, list[int]] = {}
    for position in range(len(statements)):
        groups.setdefault(find(position), []).append(position)
    units: list[dict[str, Any]] = []
    for positions in groups.values():
        binds: set[str] = set()
        loads: set[str] = set()
        for position in positions:
            binds |= statements[position][1]
            loads |= statements[position][2]
        units.append({"positions": sorted(positions), "binds": binds, "loads": loads - binds})
    units.sort(key=lambda unit: unit["positions"][0])
    provided_by: dict[str, int] = {}
    for index, unit in enumerate(units):
        for name in unit["binds"]:
            provided_by.setdefault(name, index)
    ordered: list[int] = []
    placed: set[int] = set()
    pending = set(range(len(units)))
    progress = True
    while pending and progress:
        progress = False
        for index in sorted(pending, key=lambda i: units[i]["positions"][0]):
            ready = True
            for name in units[index]["loads"]:
                provider = provided_by.get(name)
                if provider is not None and provider not in placed:
                    ready = False
                    break
            if not ready:
                continue
            ordered.extend(units[index]["positions"])
            placed.add(index)
            pending.discard(index)
            progress = True
            break
    deferred = [position for index in sorted(pending) for position in units[index]["positions"]]
    return ([statements[position][0] for position in ordered], [statements[position][0] for position in deferred])


ENTRY_POINT_RE = re.compile(r"""^\s*(?P<name>[A-Za-z0-9_.\-]+)\s*=\s*['"]?(?P<target>[A-Za-z0-9_.:]+)['"]?\s*$""")


def collect_metadata(root: Path, pkg_name: str, pkg: Package) -> dict[str, Any]:
    meta: dict[str, Any] = {"name": pkg_name, "version": "0.0.0", "summary": "", "scripts": dict(), "requires": []}
    paths = [root, root.parent]
    for directory in paths:
        pyproject = directory / "pyproject.toml"
        if pyproject.exists():
            _read_pyproject(pyproject, meta)
        setup_cfg = directory / "setup.cfg"
        if setup_cfg.exists():
            _read_setup_cfg(setup_cfg, meta)
        setup_py = directory / "setup.py"
        if setup_py.exists():
            _read_setup_py(setup_py, meta)
    meta["scripts"] = {
        name: target for name, target in meta["scripts"].items() if target.split(":")[0].strip() in pkg.modules
    }
    meta["requires"] = sorted(set(meta["requires"]))
    return meta


def _read_pyproject(path: Path, meta: dict[str, Any]) -> None:
    import tomllib

    try:
        pass
    except ModuleNotFoundError:
        warn("tomllib is unavailable; skipping pyproject.toml metadata")
        return
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        warn(f"could not read {path}: {exc}")
        return
    project = data.get("project") or {}
    if isinstance(project, dict):
        meta["version"] = project.get("version") or meta["version"]
        meta["summary"] = project.get("description") or meta["summary"]
        for key in ("scripts", "gui-scripts"):
            scripts = project.get(key) or {}
            if isinstance(scripts, dict):
                meta["scripts"].update({k: str(v) for k, v in scripts.items()})
        for requirement in project.get("dependencies") or []:
            meta["requires"].append(str(requirement))
    poetry = (data.get("tool") or {}).get("poetry") or {}
    if isinstance(poetry, dict):
        meta["version"] = poetry.get("version") or meta["version"]
        meta["summary"] = poetry.get("description") or meta["summary"]
        for name, target in (poetry.get("scripts") or {}).items():
            meta["scripts"].setdefault(name, str(target))


def _read_setup_cfg(path: Path, meta: dict[str, Any]) -> None:

    parser = configparser.ConfigParser()
    try:
        parser.read(path, encoding="utf-8")
    except Exception as exc:
        warn(f"could not read {path}: {exc}")
        return
    if parser.has_section("metadata"):
        meta["version"] = parser.get("metadata", "version", fallback=meta["version"])
    if parser.has_section("options"):
        for line in parser.get("options", "install_requires", fallback="").splitlines():
            if line.strip() and not line.strip().startswith("#"):
                meta["requires"].append(line.strip())
    if parser.has_section("options.entry_points"):
        for line in parser.get("options.entry_points", "console_scripts", fallback="").splitlines():
            match = ENTRY_POINT_RE.match(line)
            if match:
                meta["scripts"][match.group("name")] = match.group("target")


def _read_setup_py(path: Path, meta: dict[str, Any]) -> None:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except Exception:
        return
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if name != "setup":
            continue
        for keyword in node.keywords:
            value = keyword.value
            if keyword.arg == "version" and isinstance(value, ast.Constant):
                meta["version"] = str(value.value)
            elif keyword.arg == "entry_points" and isinstance(value, ast.Dict):
                for key, item in zip(value.keys, value.values):
                    if not (isinstance(key, ast.Constant) and key.value == "console_scripts"):
                        continue
                    if not isinstance(item, ast.List):
                        continue
                    for entry in item.elts:
                        if isinstance(entry, ast.Constant):
                            match = ENTRY_POINT_RE.match(str(entry.value))
                            if match:
                                meta["scripts"][match.group("name")] = match.group("target")


RUNTIME_HELPERS: str = r"""
_PKG_SEP = "__"

_PKG_FILES = [_PKG_SELF]
_PKG_PACKAGES = [_PKG_SELF]
_PKG_CURRENT = [_PKG_SELF]
_PKG_MODULES = {}
_PKG_ORDER = []
_PKG_PUBLIC = {}
#: module names the optional-import guard binds to None (a placeholder)
_PKG_OPTIONAL_NULLS_SET = frozenset()
_PKG_DATA = {}
_PKG_MODULE_NAMES = frozenset()
_PKG_DOCS = {}
_PKG_BUILTINS = globals().get("__builtins__", __builtins__)
if not isinstance(_PKG_BUILTINS, dict):  # pragma: no cover
    _PKG_BUILTINS = vars(_PKG_BUILTINS)


class _PackageMissing:

    __slots__ = ()

    def __repr__(self):
        return "<missing>"

    def __bool__(self):
        return False


_PKG_MISSING = _PackageMissing()


def __pkg_name__():
    return _PKG_CURRENT[0]


def __pkg_file__():
    return _PKG_FILES[0]


def __pkg_package__():
    return _PKG_PACKAGES[0]


def __pkg_spec__():
    import importlib.machinery as _machinery
    import importlib.util as _util

    module_name = _PKG_CURRENT[0]
    module = _PKG_MODULES.get(module_name)
    if module is not None:
        spec = getattr(module, "__spec__", None)
        if spec is not None:
            return spec
    spec = _util.spec_from_loader(
        module_name, _PkgLoader(module_name),
        is_package=module_name == _PKG_SELF)
    return spec


def __pkg_loader__():
    module = _PKG_MODULES.get(_PKG_CURRENT[0])
    if module is None:
        return None
    return getattr(module, "__loader__", None)


def __pkg_b64(text):
    if isinstance(text, str):
        text = "".join(text.split())
    import base64 as _b64

    return _b64.b64decode(text)


def __pkg_module__(module_name, alias=None):
    module = _PKG_MODULES.get(module_name)
    if module is not None:
        return module
    return _PkgModule(module_name, alias or module_name.rpartition(".")[2])


class _PkgModule:

    def __init__(self, module_name, alias):
        self._pkg_mod_name = module_name
        self._pkg_mod_alias = alias

    @property
    def __name__(self):
        return self._pkg_mod_name

    def __repr__(self):
        return "<module {!r} (merged into {!r})>".format(
            self._pkg_mod_name, _PKG_SELF)

    def __dir__(self):
        return sorted(_PKG_PUBLIC.get(self._pkg_mod_name, {}))

    def __getattr__(self, attr):
        if attr.startswith("_pkg_"):
            raise AttributeError(attr)
        module = _PKG_MODULES.get(self._pkg_mod_name)
        if module is not None:
            return getattr(module, attr)
        table = _PKG_PUBLIC.get(self._pkg_mod_name, {})
        if attr in table:
            value = __pkg_resolve(self._pkg_mod_name, attr, table[attr])
            if value is not _PKG_MISSING:
                return value
        child = self._pkg_mod_name + "." + attr
        if child in _PKG_MODULES:
            return _PKG_MODULES[child]
        if attr == "__file__":
            return _PKG_FILES[0]
        if attr == "__path__":
            return []
        raise AttributeError(
            "module {!r} has no attribute {!r}".format(self._pkg_mod_name, attr))

    def __setattr__(self, attr, value):
        if attr.startswith("_pkg_"):
            object.__setattr__(self, attr, value)
            return
        module = _PKG_MODULES.get(self._pkg_mod_name)
        if module is not None:
            setattr(module, attr, value)
        else:
            object.__setattr__(self, attr, value)

    def __delattr__(self, attr):
        module = _PKG_MODULES.get(self._pkg_mod_name)
        if module is not None:
            delattr(module, attr)
        else:
            object.__delattr__(self, attr)


def __pkg_resolve(module_name, attr, description):
    if isinstance(description, str):
        return globals().get(description, _PKG_MISSING)
    if isinstance(description, tuple) and description:
        kind = description[0]
        if kind == "__module__":
            return __pkg_module__(description[1])
        if kind == "__dynamic__":
            module = __pkg_module__(description[1])
            return getattr(module, description[2], _PKG_MISSING)
        if kind == "__literal__":
            return description[1]
    return _PKG_MISSING


def _pkg_prefix(module_name):
    return module_name.replace(".", _PKG_SEP) + _PKG_SEP


def __pkg_dynamic__(module_name):
    prefix = _pkg_prefix(module_name)

    def __getattr__(attr):
        merged = globals()
        value = merged.get(prefix + attr, _PKG_MISSING)
        if value is not _PKG_MISSING:
            return value
        table = _PKG_PUBLIC.get(module_name, {})
        if attr in table:
            resolved = __pkg_resolve(module_name, attr, table[attr])
            if resolved is not _PKG_MISSING:
                return resolved
        child = module_name + "." + attr
        if child in _PKG_MODULES:
            return _PKG_MODULES[child]
        if child in _PKG_MODULE_NAMES:
            return __pkg_module__(child)
        custom = merged.get(prefix + "__getattr__")
        if custom is not None:
            return custom(attr)
        raise AttributeError(
            "module {!r} has no attribute {!r}".format(module_name, attr))

    return __getattr__


def __pkg_new_module(module_name, package=None, is_package=False):
    import types as _types

    import sys as _sys

    module = None
    if module_name == _PKG_SELF:
        # the root object has to *be* this file's module: everything the file
        # binds after registration (the public API, ``exec_`` defined names)
        # goes into this very namespace, and ``import <name>`` must hand back
        # that object, not a copy of it
        live = _sys.modules.get(module_name)
        if live is not None and getattr(live, "__name__", None) == module_name:
            module = live
    fresh = module is None
    if fresh:
        module = _types.ModuleType(module_name)
    module.__dict__["__pkg_merged__"] = _PKG_SELF
    if fresh:
        module.__dict__["__builtins__"] = _PKG_BUILTINS
        module.__dict__["__cached__"] = None
    if not module.__dict__.get("__package__"):
        if is_package:
            module.__package__ = module_name
        else:
            module.__package__ = package if package is not None else \
                module_name.rpartition(".")[0]
    if not module.__dict__.get("__file__"):
        module.__file__ = globals().get("__file__") or \
            "<merged:{}>".format(_PKG_SELF)
    loader = _PkgLoader(module_name)
    if not module.__dict__.get("__loader__"):
        module.__loader__ = loader
    if is_package and not module.__dict__.get("__path__"):
        import os.path as _osp

        module.__path__ = [_osp.dirname(_osp.abspath(
            globals().get("__file__") or "<merged>"))]
    if not module.__dict__.get("__spec__"):
        try:
            import importlib.util as _util

            module.__spec__ = _util.spec_from_loader(
                module_name, loader, is_package=is_package)
        except Exception:  # pragma: no cover - very old pythons
            module.__spec__ = None
    module.__getattr__ = __pkg_dynamic__(module_name)
    return module


def __pkg_register(module_name, module):
    import importlib.util as _util
    import sys as _sys

    if module_name == _PKG_SELF:
        # the root object stands in for this very file: it has to carry the
        # spec of the file, so ``import <name>`` hands back the object Python
        # keeps in ``sys.modules`` (and ``__package__`` stays correct)
        here = _sys.modules.get(_PKG_SELF)
        spec = getattr(here, "__spec__", None) if here is not None else None
        if spec is not None:
            module.__spec__ = spec
            module.__loader__ = spec.loader
            module.__file__ = getattr(here, "__file__", module.__file__)
        if not module.__dict__.get("__package__"):
            module.__package__ = _PKG_PACKAGES[0]
    _PKG_MODULES[module_name] = module
    _PKG_ORDER.append(module_name)
    _sys.modules[module_name] = module
    parent, _, child = module_name.rpartition(".")
    if parent:
        parent_module = _PKG_MODULES.get(parent)
        if parent_module is not None:
            try:
                setattr(parent_module, child, module)
            except AttributeError:  # pragma: no cover - exotic module objects
                pass
    return module


def __pkg_fix_identities(identities):
    import types as _types

    def fix(obj, name, module_name, qualname):
        try:
            obj.__name__ = name
            obj.__qualname__ = qualname
            obj.__module__ = module_name
        except (AttributeError, TypeError):  # pragma: no cover - exotic objects
            pass
        # note: deliberately no recursion into __wrapped__: a decorated function
        # keeps the identity of its wrapper, exactly like the original package

    for global_name, legacy_name, module_name in identities:
        obj = globals().get(global_name, _PKG_MISSING)
        if obj is _PKG_MISSING:
            continue
        fix(obj, legacy_name, module_name, legacy_name)
        if not isinstance(obj, type):
            continue
        for member_name, member in list(vars(obj).items()):
            target = member
            if isinstance(member, (classmethod, staticmethod)):
                target = member.__func__
            elif isinstance(member, property):
                target = member.fget
            if isinstance(target, _types.FunctionType):
                fix(target, member_name, module_name,
                    "{}.{}".format(legacy_name, member_name))


def __pkg_available(name):
    return name in globals() and globals()[name] is not None


def __pkg_export(pairs):

    exported = []
    for name, thunk in pairs:
        try:
            value = thunk()
        except NameError:
            continue
        if name == "__package__":
            # the import system writes ``__package__`` on the module object
            # once this file is loaded, so binding it at module level would be
            # undone; the package's own global keeps the value its modules saw
            _PKG_PACKAGES[0] = value
            root = _PKG_MODULES.get(_PKG_SELF)
            if root is not None and value:
                root.__package__ = value
            exported.append(name)
            continue
        globals()[name] = value
        exported.append(name)
    return exported


def __pkg_all__(module_name, values):
    module = _PKG_MODULES.get(module_name)
    if module is None:
        return
    if not isinstance(values, (list, tuple)):
        return
    prefix = _pkg_prefix(module_name)
    resolved = []
    for value in values:
        if not isinstance(value, str):
            resolved.append(value)
            continue
        global_name = prefix + value
        if value in globals() and global_name not in globals():
            resolved.append(global_name)
        else:
            resolved.append(value)
    module.__dict__["__all__"] = resolved


def __pkg_finalize():
    import sys as _sys

    for module_name, table in _PKG_PUBLIC.items():
        module = _PKG_MODULES.get(module_name)
        if module is None:
            continue
        target = module.__dict__
        nulled = _PKG_OPTIONAL_NULLS_SET
        for attr, description in table.items():
            if attr in target and not (attr in nulled
                                       and target[attr] is None):
                continue
            value = __pkg_resolve(module_name, attr, description)
            if value is not _PKG_MISSING:
                target[attr] = value
        if module_name in _PKG_DOCS:
            target["__doc__"] = _PKG_DOCS[module_name]
    for module_name, module in _PKG_MODULES.items():
        _sys.modules[module_name] = module
    for module_name, module in _PKG_MODULES.items():
        values = module.__dict__.get("__all__")
        if not isinstance(values, (list, tuple)):
            continue
        prefix = _pkg_prefix(module_name)
        restored = []
        for value in values:
            if isinstance(value, str) and value.startswith(prefix):
                restored.append(value[len(prefix):])
            else:
                restored.append(value)
        module.__dict__["__all__"] = restored
    _PKG_CURRENT[0] = _PKG_SELF
    _PKG_PACKAGES[0] = _PKG_SELF


class _PkgLoader:

    def __init__(self, module_name):
        self._pkg_loader_name = module_name

    def __repr__(self):
        return "<merged loader {!r}>".format(self._pkg_loader_name)

    def create_module(self, spec):
        return None

    def exec_module(self, module):  # pragma: no cover - modules are pre-built
        return None

    def is_package(self, fullname=None):
        return (fullname or self._pkg_loader_name) in _PKG_PACKAGES

    def get_data(self, path):
        key = _pkg_data_key(path)
        if key is None:
            raise OSError("no inlined data file for {!r}".format(path))
        return _pkg_data_bytes(key)

    def get_filename(self, fullname=None):
        return globals().get("__file__") or "<merged:{}>".format(
            fullname or self._pkg_loader_name)


_PKG_LOADER = _PkgLoader(_PKG_SELF)


def _pkg_data_key(path):
    if path in _PKG_DATA:
        return path
    text = str(path).replace("\\", "/")
    best = None
    for key in _PKG_DATA:
        if text.endswith("/" + key) or text == key or text.endswith(key):
            if best is None or len(key) > len(best):
                best = key
    return best


def _pkg_data_bytes(key):
    value = _PKG_DATA[key]
    if isinstance(value, bytes):
        return value
    return value.encode("utf-8")


class _PkgTraversable:

    def __init__(self, key=""):
        self._pkg_key = key

    @property
    def name(self):
        return self._pkg_key.rstrip("/").rpartition("/")[2] or _PKG_SELF

    def __repr__(self):
        return "<inlined data {!r}>".format(self._pkg_key or _PKG_SELF + "/")

    def __eq__(self, other):
        return isinstance(other, _PkgTraversable) and other._pkg_key == self._pkg_key

    def __hash__(self):
        return hash(self._pkg_key)

    def __fspath__(self):
        raise TypeError(
            "{!r} is inlined into {!r} and has no filesystem path; use "
            "read_text()/read_bytes() instead".format(self.name, _PKG_SELF))

    def is_dir(self):
        if not self._pkg_key:
            return True
        prefix = self._pkg_key + "/"
        return any(key.startswith(prefix) for key in _PKG_DATA)

    def is_file(self):
        return self._pkg_key in _PKG_DATA

    def iterdir(self):
        prefix = self._pkg_key + "/" if self._pkg_key else ""
        seen = set()
        for key in sorted(_PKG_DATA):
            if not key.startswith(prefix):
                continue
            head = key[len(prefix):].split("/")[0]
            if head in seen:
                continue
            seen.add(head)
            yield _PkgTraversable(prefix + head)

    def joinpath(self, *parts):
        key = self._pkg_key
        for part in parts:
            part = str(part).strip("/")
            if part:
                key = part if not key else key + "/" + part
        return _PkgTraversable(key)

    __truediv__ = joinpath

    def glob(self, pattern):
        import fnmatch as _fnmatch

        prefix = self._pkg_key + "/" if self._pkg_key else ""
        for key in sorted(_PKG_DATA):
            if key.startswith(prefix) and _fnmatch.fnmatch(
                    key[len(prefix):], pattern):
                yield _PkgTraversable(key)

    def _payload(self):
        key = _pkg_data_key(self._pkg_key)
        if key is None:
            raise FileNotFoundError(
                "no inlined data file {!r} in {!r}".format(self._pkg_key, _PKG_SELF))
        return _pkg_data_bytes(key)

    def read_bytes(self):
        return self._payload()

    def read_text(self, encoding="utf-8", errors="strict"):
        return self._payload().decode(encoding or "utf-8", errors or "strict")

    def open(self, mode="r", *args, **kwargs):
        import io as _io

        raw = self._payload()
        if "b" in mode:
            return _io.BytesIO(raw)
        return _io.StringIO(raw.decode(kwargs.get("encoding") or "utf-8"))


def __pkg_files(package=None):
    if package is None or package in (_PKG_SELF, __name__):
        return _PkgTraversable("")
    name = package if isinstance(package, str) else getattr(package, "__name__", "")
    if name in _PKG_PUBLIC or name in _PKG_MODULE_NAMES or name == "":
        return _PkgTraversable("")
    raise ModuleNotFoundError(
        "{!r} is not part of the merged package {!r}".format(name, _PKG_SELF))


def __pkg_read_text(package, resource, encoding="utf-8", errors="strict"):
    return __pkg_files(package).joinpath(resource).read_text(encoding, errors)


def __pkg_read_binary(package, resource):
    return __pkg_files(package).joinpath(resource).read_bytes()


def __pkg_open_text(package, resource, encoding="utf-8", errors="strict"):
    return __pkg_files(package).joinpath(resource).open("r", encoding=encoding)


def __pkg_open_binary(package, resource):
    return __pkg_files(package).joinpath(resource).open("rb")


def __pkg_resource_path(package, resource):
    raise FileNotFoundError(
        "{!r} is inlined into {!r}; use files() or read_binary() instead of "
        "path()".format(resource, _PKG_SELF))


def __pkg_as_file(traversable):
    from contextlib import contextmanager
    import os as _os
    import tempfile as _tempfile

    @contextmanager
    def _temporary_path():
        suffix = "_" + (getattr(traversable, "name", None) or "data")
        handle, target = _tempfile.mkstemp(suffix=suffix)
        _os.close(handle)
        try:
            with open(target, "wb") as stream:
                stream.write(traversable.read_bytes())
            yield target
        finally:
            try:
                _os.unlink(target)
            except OSError:  # pragma: no cover
                pass

    return _temporary_path()


def __pkg_install_data():
    import importlib.resources as _resources
    import importlib.util as _util
    import pkgutil as _pkgutil

    for name, value in (
        ("files", __pkg_files),
        ("read_text", __pkg_read_text),
        ("read_binary", __pkg_read_binary),
        ("open_text", __pkg_open_text),
        ("open_binary", __pkg_open_binary),
        ("path", __pkg_resource_path),
        ("as_file", __pkg_as_file),
    ):
        try:
            setattr(_resources, name, value)
        except (AttributeError, TypeError):  # pragma: no cover
            pass
    _pkgutil.get_data = _pkgutil_get_data
    if getattr(_util, "__pkg_original_find_spec", None) is None:
        _util.__pkg_original_find_spec = _util.find_spec
        _util.find_spec = _pkg_find_spec
    return _resources


def _pkgutil_get_data(package, resource):
    try:
        return __pkg_files(package).joinpath(resource).read_bytes()
    except (ModuleNotFoundError, FileNotFoundError):
        return None


def _pkg_find_spec(name, package=None, target=None):
    import importlib.util as _util

    if name in _PKG_MODULE_NAMES:
        loader = getattr(_PKG_MODULES.get(name), "__loader__", None) or \
            _PkgLoader(name)
        return _util.spec_from_loader(name, loader, is_package=name in _PKG_PACKAGES)
    if package and not name.startswith("."):
        full = "{}.{}".format(package, name)
        if full in _PKG_MODULE_NAMES:
            return _util.spec_from_loader(full, _PkgLoader(full),
                                         is_package=full in _PKG_PACKAGES)
    return _util.__pkg_original_find_spec(name, package, target)
"""

RUNTIME_EXTRA: str = """

def __pkg_future(feature):
    import __future__ as _future

    return getattr(_future, feature)
"""


def render_runtime(meta: dict[str, Any], pkg: Package) -> str:
    header = "\n".join([
        "# " + "-" * 75,
        "# merged package bootstrap",
        "# " + "-" * 75,
        f"_PKG_SELF = {pkg.name!r}",
        f"_PKG_VERSION = {meta.get('version') or '0.0.0'!r}",
    ])
    return header + "\n" + RUNTIME_HELPERS.strip("\n") + "\n" + RUNTIME_EXTRA.strip("\n") + "\n"


DIRECTIVE_COMMENT = re.compile(
    r"#\s*(noqa\b|type:|mypy:|pyright:|pylint:|pragma\b|fmt:|isort:|nosec\b|" r"-\*-|coding[:=]|!/)"
)
FILE_HEADER = re.compile(r"#\s*(from|source|generated)\b", re.IGNORECASE)


class _StripTransformer(cst.CSTTransformer):
    def __init__(self) -> None:
        self.dropped = 0

    def _keep(self, comment: str) -> bool:
        for line in comment.value.splitlines():
            text = line.lstrip("#").strip()
            if not text:
                continue
            if not (DIRECTIVE_COMMENT.search(line) or FILE_HEADER.search(line) or line.lstrip("#").startswith("!")):
                return False
        return True

    def leave_Comment(self, original: Any, updated: Any) -> cst.CSTNode:
        if self._keep(updated):
            return updated
        self.dropped += 1
        return cst.RemoveFromParent()

    def _is_docstring(self, node: cst.CSTNode) -> bool:
        return (
            isinstance(node, cst.SimpleStatementLine)
            and len(node.body) == 1
            and isinstance(node.body[0], cst.Expr)
            and isinstance(node.body[0].value, (cst.SimpleString, cst.ConcatenatedString))
        )

    def _strip_body(self, body: ast.Module, keep_first: bool):
        if not body:
            return body
        out = list(body)
        start = 0
        if keep_first:
            out[0] = self._keep_doc_match(out[0])
            start = 1
        if len(out) > start and self._is_docstring(out[start]):
            self.dropped += 1
            del out[start]
        return out

    def _keep_doc_match(self, statement: Any):
        return statement

    def leave_Module(self, original: Any, updated: Any) -> cst.CSTNode:
        body = self._strip_body(updated.body, keep_first=True)
        return updated.with_changes(body=body)

    def leave_IndentedBlock(self, original: Any, updated: Any) -> cst.CSTNode:
        return updated.with_changes(body=self._strip_body(updated.body, False))

    def leave_SimpleStatementSuite(self, original: Any, updated: Any) -> cst.CSTNode:
        body = list(updated.body)
        if (
            body
            and isinstance(body[0], cst.Expr)
            and isinstance(body[0].value, (cst.SimpleString, cst.ConcatenatedString))
        ):
            self.dropped += 1
            body = body[1:] or [cst.Pass()]
        return updated.with_changes(body=body)


def strip_source(text: str) -> tuple[str, int]:
    transformer = _StripTransformer()
    stripped = cst.parse_module(text).visit(transformer)
    code = stripped.code
    if not code.endswith("\n"):
        code += "\n"
    return code, transformer.dropped


SIX_ATTR_MAP: dict[str, str] = {
    "text_type": "str",
    "binary_type": "bytes",
    "class_types": "type",
    "integer_types": "int",
    "string_types": "str",
    "unichr": "chr",
    "unicode": "str",
}
SIX_NAME_EXPR: dict[str, str] = {
    "PY2": "False",
    "PY3": "True",
    "PY34": "True",
    "text_type": "str",
    "binary_type": "bytes",
    "class_types": "type",
    "integer_types": "(int,)",
    "string_types": "(str,)",
    "unichr": "chr",
    "unicode": "str",
    "MAXSIZE": "sys.maxsize",
    "Iterator": "collections.abc.Iterator",
}
SIX_MOVES_PREFIX: dict[str, str] = {
    "urllib_parse": "urllib.parse",
    "urllib_request": "urllib.request",
    "urllib_error": "urllib.error",
    "urllib_response": "urllib.response",
    "urllib_robotparser": "urllib.robotparser",
    "http_client": "http.client",
    "http_cookiejar": "http.cookiejar",
    "http_cookies": "http.cookies",
    "html_entities": "html.entities",
    "html_parser": "html.parser",
    "xmlrpc_client": "xmlrpc.client",
    "xmlrpc_server": "xmlrpc.server",
    "socketserver": "socketserver",
    "configparser": "configparser",
    "queue": "queue",
    "cPickle": "pickle",
    "copyreg": "copyreg",
    "reprlib": "reprlib",
    "tkinter": "tkinter",
    "builtins": "builtins",
    "collections_abc": "collections.abc",
    "dbm_gnu": "dbm.gnu",
}
SIX_MOVES_MAP: dict[str, str] = {
    "six.moves.urllib.request": "urllib.request",
    "six.moves.urllib.error": "urllib.error",
    "six.moves.urllib.parse": "urllib.parse",
    "six.moves.urllib.response": "urllib.response",
    "six.moves.urllib.robotparser": "urllib.robotparser",
    "six.moves.urllib": "urllib",
    "six.moves.http_client": "http.client",
    "six.moves.cPickle": "pickle",
    "six.moves.copyreg": "copyreg",
    "six.moves.queue": "queue",
    "six.moves.reprlib": "reprlib",
    "six.moves.socketserver": "socketserver",
    "six.moves.tkinter": "tkinter",
    "six.moves.configparser": "configparser",
    "six.moves.html_parser": "html.parser",
    "six.moves.xmlrpc_client": "xmlrpc.client",
    "six.moves.range": "builtins",
    "six.moves.map": "builtins",
    "six.moves.zip": "builtins",
    "six.moves.filter": "builtins",
    "six.moves.input": "builtins",
    "six.moves": "builtins",
}
_OSPATH_PROPERTY: dict[str, str] = {"dirname": "parent", "basename": "name"}
_OSPATH_METHOD: dict[str, str] = {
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


def _six_module(module: str) -> str | None:
    if module in SIX_MOVES_MAP:
        return SIX_MOVES_MAP[module]
    if module.startswith("six.moves."):
        tail = module[len("six.moves.") :]
        if tail in SIX_MOVES_PREFIX:
            return SIX_MOVES_PREFIX[tail]
        if tail.startswith("urllib"):
            return "urllib" + tail[len("urllib") :].replace("_", ".")
        return SIX_MOVES_PREFIX.get(tail.replace(".", "_"))
    return None


class _SixTransformer(cst.CSTTransformer):
    def __init__(self, report: list[str]) -> None:
        self.report = report

    def leave_ImportFrom(self, original: Any, updated: Any) -> cst.CSTNode:
        module = _dotted(updated.module) if updated.module is not None else ""
        if updated.relative:
            return updated
        mapped = _six_module(module)
        if mapped is not None:
            if mapped == "builtins":
                self.report.append(f"dropped `from {module} import ...`")
                return cst.RemoveFromParent()
            self.report.append(f"`{module}` -> `{mapped}`")
            return updated.with_changes(module=cst.parse_expression(mapped))
        return updated

    def leave_SimpleStatementLine(self, original: Any, updated: Any) -> cst.CSTNode:
        if len(updated.body) != 1:
            return updated
        small = updated.body[0]
        if not (
            isinstance(small, cst.ImportFrom)
            and not small.relative
            and _dotted(small.module) == "six"
            and not isinstance(small.names, cst.ImportStar)
        ):
            return updated
        lines = []
        for alias in small.names:
            name = _dotted(alias.name)
            local = alias.asname.name.value if alias.asname is not None else name
            expression = SIX_NAME_EXPR.get(name)
            if expression is None:
                self.report.append(f"kept `from six import {name}`")
                return updated
            self.report.append(f"six.{name} -> {expression}")
            lines.append(cst.parse_statement(f"{local} = {expression}", config=parser_config()))
        if not lines:
            return cst.RemoveFromParent()
        return cst.FlattenSentinel(lines)

    def leave_Import(self, original: Any, updated: Any) -> cst.CSTNode:
        kept = [alias for alias in updated.names if _dotted(alias.name) != "six"]
        if not kept:
            self.report.append("dropped `import six`")
            return cst.RemoveFromParent()
        if len(kept) == len(updated.names):
            return updated
        kept[-1] = kept[-1].with_changes(comma=cst.MaybeSentinel.DEFAULT)
        return updated.with_changes(names=tuple(kept))

    def leave_Attribute(self, original: Any, updated: Any) -> cst.CSTNode:
        if isinstance(updated.value, cst.Name) and updated.value.value == "six":
            attr = updated.attr.value
            if attr == "PY2":
                self.report.append("six.PY2 -> False")
                return cst.Name("False")
            if attr == "PY3":
                self.report.append("six.PY3 -> True")
                return cst.Name("True")
            if attr in SIX_ATTR_MAP:
                self.report.append(f"six.{attr} -> {SIX_ATTR_MAP[attr]}")
                return cst.Name(SIX_ATTR_MAP[attr])
        return updated

    def leave_Call(self, original: Any, updated: Any) -> cst.CSTNode:
        func = updated.func
        if not (isinstance(func, cst.Attribute) and isinstance(func.value, cst.Name) and func.value.value == "six"):
            return updated
        method = func.attr.value
        args = list(updated.args)
        mapping = {
            "iteritems": "items",
            "iterkeys": "keys",
            "itervalues": "values",
            "viewitems": "items",
            "viewkeys": "keys",
            "viewvalues": "values",
        }
        if method in mapping and len(args) == 1:
            self.report.append(f"six.{method}() -> .{mapping[method]}()")
            return cst.Call(func=cst.Attribute(value=args[0].value, attr=cst.Name(mapping[method])))
        if method == "u" and len(args) == 1:
            self.report.append("six.u() unwrapped")
            return args[0].value
        return updated


def _is_pathlike(node: "cst.CSTNode") -> bool:
    if isinstance(node, cst.Call):
        func = node.func
        if isinstance(func, cst.Name):
            return func.value == "Path"
        if isinstance(func, cst.Attribute):
            return _is_pathlike(func.value)
        return False
    if isinstance(node, cst.Attribute):
        return _is_pathlike(node.value)
    return False


class _OsPathTransformer(cst.CSTTransformer):
    def __init__(self, report: list[str], bare_path: bool = False) -> None:
        self.report = report
        self.bare_path = bare_path

    def _is_ospath(self, node: cst.CSTNode) -> bool:
        if isinstance(node, cst.Attribute) and isinstance(node.value, cst.Name):
            if node.value.value == "os" and node.attr.value == "path":
                return True
            if self.bare_path and node.value.value == "path":
                return True
        return False

    def leave_Call(self, original: Any, updated: Any) -> cst.CSTNode:
        func = updated.func
        if not isinstance(func, cst.Attribute) or not self._is_ospath(func.value):
            return updated
        method = func.attr.value
        args = list(updated.args)
        if any(arg.keyword is not None or arg.star for arg in args):
            return updated

        def wrap(value: Any):
            if _is_pathlike(value):
                return value
            return cst.Call(func=cst.Name("Path"), args=[cst.Arg(value)])

        if method == "join" and args:
            self.report.append("os.path.join -> Path.joinpath")
            base = wrap(args[0].value)
            if len(args) == 1:
                return base
            return cst.Call(
                func=cst.Attribute(base, cst.Name("joinpath")), args=[cst.Arg(arg.value) for arg in args[1:]]
            )
        if method in _OSPATH_PROPERTY and len(args) == 1:
            self.report.append(f"os.path.{method} -> Path.{_OSPATH_PROPERTY[method]}")
            return cst.Attribute(wrap(args[0].value), cst.Name(_OSPATH_PROPERTY[method]))
        if method in _OSPATH_METHOD and len(args) == 1:
            self.report.append(f"os.path.{method} -> Path.{_OSPATH_METHOD[method]}")
            return cst.Call(func=cst.Attribute(wrap(args[0].value), cst.Name(_OSPATH_METHOD[method])))
        if method == "makedirs" and len(args) == 1:
            self.report.append("os.makedirs -> Path.mkdir(parents=True)")
            return cst.Call(
                func=cst.Attribute(wrap(args[0].value), cst.Name("mkdir")),
                args=[cst.Arg(value=cst.Name("True"), keyword=cst.Name("parents"))],
            )
        return updated


class _DropUnusedOsPath(cst.CSTTransformer):
    def leave_Module(self, original: Any, updated: Any) -> cst.CSTNode:
        code = updated.code
        body = []
        for statement in updated.body:
            if self._is_ospath_import(statement) and "os.path." not in code and "path." not in code:
                continue
            body.append(statement)
        return updated.with_changes(body=body) if len(body) != len(updated.body) else updated

    @staticmethod
    def _is_ospath_import(statement: Any) -> bool:
        if isinstance(statement, cst.SimpleStatementLine) and len(statement.body) == 1:
            small = statement.body[0]
            if isinstance(small, cst.Import):
                return all(_dotted(a.name) == "os.path" for a in small.names)
            if (
                isinstance(small, cst.ImportFrom)
                and not small.relative
                and _dotted(small.module) == "os"
                and not isinstance(small.names, cst.ImportStar)
            ):
                return all(a.name.value == "path" and a.asname is None for a in small.names)
        return False


def _bare_os_path(tree: "cst.Module") -> bool:
    for statement in tree.body:
        if not isinstance(statement, cst.SimpleStatementLine):
            continue
        for small in statement.body:
            if (
                isinstance(small, cst.ImportFrom)
                and not small.relative
                and _dotted(small.module) == "os"
                and not isinstance(small.names, cst.ImportStar)
            ) and any(isinstance(alias, cst.ImportAlias) and alias.name.value == "path" for alias in small.names):
                return True
    return False


def _ensure_pathlib_import(tree: "cst.Module") -> "cst.Module":
    if "Path(" not in tree.code:
        return tree
    for statement in tree.body:
        if not isinstance(statement, cst.SimpleStatementLine):
            continue
        for small in statement.body:
            if (
                isinstance(small, cst.ImportFrom)
                and not small.relative
                and _dotted(small.module) == "pathlib"
                and not isinstance(small.names, cst.ImportStar)
            ) and any(
                isinstance(alias, cst.ImportAlias) and alias.name.value == "Path" and alias.asname is None
                for alias in small.names
            ):
                return tree
    body = list(tree.body)
    index = 0
    if body and is_docstring(body[0]):
        index = 1
    while index < len(body):
        statement = body[index]
        if (
            isinstance(statement, cst.SimpleStatementLine)
            and len(statement.body) == 1
            and isinstance(statement.body[0], cst.ImportFrom)
            and _dotted(statement.body[0].module) == "__future__"
        ):
            index += 1
            continue
        break
    body.insert(index, cst.parse_statement("from pathlib import Path"))
    return tree.with_changes(body=body)


MODERNIZE_PASSES: tuple[str, str] = ("six", "ospath")


def modernize(text: str, passes: Sequence[str]) -> tuple[str, list[str]]:
    wanted = [name.strip() for name in passes if name.strip()]
    unknown = [name for name in wanted if name not in MODERNIZE_PASSES]
    if unknown:
        msg = f"unknown modernization pass(es): {unknown!r}; valid: {list(MODERNIZE_PASSES)}"
        raise ConsolidationError(msg)
    if not wanted:
        return text, []
    tree = cst.parse_module(text)
    notes: list[str] = []
    if "ospath" in wanted:
        report: list[str] = []
        tree = tree.visit(_OsPathTransformer(report, _bare_os_path(tree)))
        if report:
            tree = _ensure_pathlib_import(tree)
            tree = tree.visit(_DropUnusedOsPath())
        notes.extend(f"ospath: {item}" for item in report)
    if "six" in wanted:
        report = []
        tree = tree.visit(_SixTransformer(report))
        notes.extend(f"six: {item}" for item in report)
    return tree.code, notes


class Emitter:
    def __init__(
        self,
        pkg: Package,
        index: PackageIndex,
        scopes: dict[str, ModuleScopes],
        externals: ExternalRegistry,
        meta: dict[str, Any],
        options: "Options",
    ) -> None:
        self.pkg = pkg
        self.index = index
        self.scopes = scopes
        self.ext = externals
        self.meta = meta
        self.options = options
        self.buckets: dict[str, list[str]] = {
            "constants": [],
            "classes": [],
            "functions": [],
            "code": [],
            "deferred": [],
        }
        self.assigned: set[str] = set()
        self.wiring: list[str] = []
        self.early_wiring: list[str] = []
        self.late_wiring: list[str] = []
        self.xcode: list[str] = []
        self.legacy_names: dict[str, str] = {}
        self.legacy_conflicts: set[str] = set()
        self.identities: list[tuple[str, str, str]] = []
        self.docs: dict[str, str] = {}
        self.module_all: dict[str, list[Any]] = {}
        self.lazy_annotations: dict[str, bool] = {}
        self.module_rank: dict[str, int] = {}
        self.body_orders: dict[str, dict[int, int]] = {}
        self._module_renders: dict[
            str, tuple[dict[Any, list[cst.CSTNode]], dict[int, int], set[str], dict[str, str]]
        ] = {}
        self.module_imported: dict[str, dict[str, str]] = {}
        self.future_bindings: dict[str, dict[str, str]] = {}
        self.function_names: set[str] = set()
        self.late_definitions: list[Any] = []
        self.exported: set[str] = set()

    def build(self) -> str:
        self.index.prepare()
        self.function_names = self._function_names()
        order = init_order(self.pkg, self.index)
        self.module_rank = {name: rank for rank, name in enumerate(order)}
        for module_name in order:
            mod = self.pkg.modules[module_name]
            if mod.parse_error or module_name not in self.scopes:
                continue
            self._emit_module(module_name, mod)
        self._emit_public_tables()
        return self._assemble()

    def _emit_module(self, module_name: str, mod: SourceFile) -> None:
        tree = mod.tree
        assert tree is not None
        body = list(tree.body)
        doc: str | None = None
        if body and is_docstring(body[0]):
            doc = _docstring_value(body[0])
            body = body[1:]
        own = self.index.own.get(module_name, {})
        rest: list[cst.CSTNode] = []
        self._note_imports(module_name)
        for stmt in body:
            if _is_import_statement(stmt):
                for small in stmt.body:
                    if _is_future_import(small):
                        self._bind_future_names(module_name, small)
                        continue
                    register_import(module_name, small, self.index, self.ext)
                    self.wiring.extend(self._rebinding(module_name, small))
                continue
            rest.append(stmt)
        defs: list[tuple[cst.CSTNode, set[str], set[str]]] = []
        effects: list[cst.CSTNode] = []
        for stmt in rest:
            kind = classify_statement(stmt)
            binds = bound_names_of(stmt) & set(own)
            if binds and not _wraps_definitions(stmt):
                defs.append((stmt, binds, load_names_of(stmt, own) - binds))
            else:
                effects.append(stmt)
        ordered, deferred = topological_statements(defs)
        late = {
            id(stmt)
            for stmt, binds, loads in defs
            if loads and classify_statement(stmt) != CLASS_EXPR and classify_statement(stmt) != FUNC_EXPR
        }
        chunks: dict[str, list[str]] = {key: [] for key in self.buckets}
        self.lazy_annotations[module_name] = any(
            _is_future_import(small)
            and any(
                isinstance(alias, cst.ImportAlias) and _dotted(alias.name) == "annotations" for alias in small.names
            )
            for stmt in body
            if _is_import_statement(stmt)
            for small in stmt.body
        )
        self._render_into(chunks, module_name, ordered, "definitions", late)
        self._render_into(chunks, module_name, effects, "module level code")
        self._render_into(chunks, module_name, deferred, "deferred")
        self.docs[module_name] = doc
        self._docstring_shims(module_name, doc)
        if any(chunks.values()):
            self.buckets["constants"].append(_module_header(module_name, mod, doc))
        missing = self._missing_modules(module_name)
        if missing:
            guard = "if __pkg_available({!r}):".format(min(missing))
            for key in ("code", "constants"):
                chunks[key] = [_indent_block(block, guard) for block in chunks[key]]
        for key, values in chunks.items():
            if key == "code":
                self.xcode.extend(values)
            else:
                self.buckets.setdefault(key, []).extend(values)

    def _bind_future_names(self, module_name: str, node: "cst.ImportFrom") -> None:
        if not isinstance(node.names, Sequence):
            return
        for alias in node.names:
            if not isinstance(alias, cst.ImportAlias):
                continue
            feature = alias.asname.name.value if alias.asname is not None else _dotted(alias.name)
            self.ext.obj("__future__", feature)
            local = alias.asname.name.value if alias.asname is not None else feature
            self.future_bindings.setdefault(module_name, {})[local] = feature

    def _rebinding(self, module_name: str, node: "cst.Import | cst.ImportFrom") -> list[str]:
        lines: list[str] = []
        for assignment in import_assignments(module_name, node, self.index, self.ext):
            if not isinstance(assignment.body[0], cst.Assign):
                continue
            target = assignment.body[0].targets[0].target
            if not isinstance(target, cst.Name):
                continue
            name = target.value
            scope = self.scopes.get(module_name)
            bindings = scope.module_scope.bindings.get(name, []) if scope else []
            if not any(binding.kind == "import" for binding in bindings):
                continue
            text = _render_statement(assignment)
            if name not in self.index.own.get(module_name, {}):
                continue
            if self.ext.is_import_name(name):
                continue
            previous = self.legacy_names.get(name)
            if previous is not None:
                if previous != text and name not in self.legacy_conflicts:
                    self.legacy_conflicts.add(name)
                    warn(
                        f"{name!r} is imported by several modules and refers "
                        f"to different objects; dynamic lookups use the first"
                    )
                continue
            self.legacy_names[name] = text
            lines.append(text)
        return lines

    def _function_names(self) -> set[str]:
        names: set[str] = set()
        for block in self.xcode:
            for statement in ast.parse(textwrap.dedent(block)).body:
                if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names.add(statement.name)
        for module_name, own in self.index.own.items():
            scopes = self.scopes.get(module_name)
            if scopes is None:
                continue
            for attr, ref in own.items():
                bindings = scopes.module_scope.get(attr)
                if any(binding.kind == "def" for binding in bindings):
                    names.add(ref.global_name)
        return names

    def _missing_modules(self, module_name: str) -> set[str]:
        module = self.pkg.modules[module_name]
        missing: set[str] = set()
        if module.tree is None:
            return missing
        for statement in module.tree.body:
            if not _is_import_statement(statement):
                continue
            for small in statement.body:
                for dotted in _import_modules_of(small):
                    name = self.ext.by_key.get(("module", dotted))
                    if name is not None and not self.ext._available(dotted):
                        missing.add(name)
        return missing

    def _note_imports(self, module_name: str) -> None:
        module = self.pkg.modules[module_name]
        mapping = self.module_imported.setdefault(module_name, {})
        for stmt in module.tree.body if module.tree is not None else ():
            if not _is_import_statement(stmt):
                continue
            for small in stmt.body:
                if _is_future_import(small):
                    continue
                try:
                    resolved = self.index.resolve_import_node(module_name, small)
                except ConsolidationError:
                    continue
                for local, _position, ref in resolved:
                    if local == "*":
                        continue
                    expression = expr_for_ref(ref, self.ext)
                    if isinstance(expression, cst.Name) and expression.value != local:
                        mapping[local] = expression.value

    def _render_into(
        self,
        chunks: dict[str, list[str]],
        module_name: str,
        nodes: list[cst.CSTNode],
        origin: str,
        late: set[int] | None = None,
    ) -> None:
        if not nodes:
            return
        statements, assigned, identities, positions = self._rename_module(module_name, nodes)
        self.assigned |= assigned
        self.identities.extend(identities)
        for stmt in statements:
            code = _render_statement(stmt)
            declares = declared_names_of(stmt)
            if isinstance(stmt, cst.FunctionDef):
                key = "functions"
            elif isinstance(stmt, cst.ClassDef):
                key = (
                    "code"
                    if (_ast_runtime_loads(ast.parse(textwrap.dedent(code)).body[0]) & self.function_names)
                    else "classes"
                )
            elif origin != "definitions" or (late and id(stmt) in late):
                key = "code"
            elif isinstance(stmt, cst.SimpleStatementLine):
                key = "constants"
            else:
                key = "code"
            if origin != "definitions" and not chunks[key]:
                chunks[key].append(f"# -- {module_name} ({origin})")
            order = positions.get(id(stmt))
            if order is None and key == "code":
                order = -1
            if order is not None:
                code = Chunk(code)
                code.order = (self.module_rank.get(module_name, 0), order)
                code.declares = declares
            chunks[key].append(code)

    def _rename_module(
        self, module_name: str, nodes: list[cst.CSTNode]
    ) -> tuple[list[cst.CSTNode], set[str], list[tuple[str, str, str]], dict[int, int]]:
        source = self.pkg.modules[module_name].tree
        whole = list(source.body) if source is not None else []
        if len(nodes) == len(whole):
            result = self._rename(module_name, nodes)
            self._module_renders.pop(module_name, None)
            return result[:4]

        cached = self._module_renders.get(module_name)
        if cached is None:
            rendered, assigned, identities, positions, renamer = self._rename(module_name, whole)
            groups: dict[int | None, list[cst.CSTNode]] = {}
            positions_of: dict[int, int] = {}
            current: int | None = None
            for statement in rendered:
                key = positions.get(id(statement))
                if key is not None:
                    current = key
                    positions_of[id(statement)] = key
                groups.setdefault(current, []).append(statement)
            cached = (groups, positions_of, assigned, renamer.imported_names)
            self._module_renders[module_name] = cached
            identities_out = identities
        else:
            identities_out = []

        groups, positions_of, assigned, imported = cached
        body_order = self.body_orders.get(module_name) or _statement_positions(source)
        keep: list[cst.CSTNode] = []
        for node in nodes:
            key = body_order.get(id(node))
            keep.extend(groups.get(key, ()))
        positions: dict[int, int] = {}
        for statement in keep:
            key = positions_of.get(id(statement))
            if key is not None:
                positions[id(statement)] = key
        self.module_imported.setdefault(module_name, {}).update(imported)
        return keep, assigned, identities_out, positions

    def _rename(
        self, module_name: str, nodes: list[cst.CSTNode]
    ) -> tuple[list[cst.CSTNode], set[str], list[tuple[str, str, str]], dict[int, int], "Renamer"]:
        from libcst import metadata as md

        source = self.pkg.modules[module_name].tree
        body_order: dict[int, int] = {}
        module = cst.Module(body=nodes)
        wrapper = md.MetadataWrapper(module, unsafe_skip_copy=True)
        copy = wrapper.module
        body_order = _statement_positions(copy)
        if copy is source:
            self.body_orders[module_name] = body_order
        renamer = Renamer(module_name, self.index, self.ext, body_order)
        renamed = wrapper.visit(renamer)
        positions = renamer.positions
        self.exported |= renamer.exported
        if renamer.all_values is not None and module_name not in self.module_all:
            self.module_all[module_name] = renamer.all_values
        return (list(renamed.body), renamer.assigned_globals, renamer.identities, positions, renamer)

    def _docstring_shims(self, module_name: str, doc: str | None) -> None:
        module = self.index.own.get(module_name, {})
        public = self.index.public.get(module_name, {})
        if "__doc__" not in module and "__doc__" not in public:
            self.early_wiring.append(f"_PKG_DOCS[{module_name!r}] = {doc!r}")

    def _emit_public_tables(self) -> None:
        chunks = ["# module name -> {public attribute: description}", "_PKG_PUBLIC.update(dict(["]
        for module_name in sorted(self.pkg.modules):
            public = self.index.public.get(module_name) or {}
            if not public:
                continue
            chunks.append(f"    ({module_name!r}, dict([")
            for attr in sorted(public):
                description = public_entry(public[attr], self.ext)
                if isinstance(public[attr], LiteralRef):
                    value = self._literal_value(public[attr])
                    description = repr(("__literal__", value))
                chunks.append(f"        ({attr!r}, {description}),")
            chunks.append("    ])),")
        chunks.append("]))")
        self.early_wiring.append("\n".join(chunks))

        self.early_wiring.append(
            "_PKG_MODULE_NAMES = frozenset({\n"
            + "\n".join(f"    {name!r}," for name in sorted(self.pkg.modules))
            + "\n})"
        )
        packages = sorted(m for m, f in self.pkg.modules.items() if f.is_package)
        self.early_wiring.append("_PKG_PACKAGES.extend([\n" + "\n".join(f"    {name!r}," for name in packages) + "\n])")

        self.early_wiring.append(self._module_objects())

        for module_name in sorted(self.module_all):
            values = self.module_all[module_name]
            self.early_wiring.append(f"__pkg_all__({module_name!r}, {values!r})")

        for module_name, bindings in sorted(self.future_bindings.items()):
            for local, feature in sorted(bindings.items()):
                self.early_wiring.append(f"{local} = __pkg_future({feature!r})")

        api = self._package_api()
        if api:
            self.wiring.append(api)

        if self.docs:
            self.wiring.append("_PKG_DOCS.update(dict([")
            for module_name in sorted(self.docs):
                self.wiring.append(f"    ({module_name!r}, {self.docs[module_name]!r}),")
            self.wiring.append("]))")
        if self.identities:
            self.wiring.append("__pkg_fix_identities([")
            for global_name, legacy_name, module_name in self.identities:
                self.wiring.append(f"    ({global_name!r}, {legacy_name!r}, {module_name!r}),")
            self.wiring.append("])")

        if self.late_definitions:
            self.wiring.append("__pkg_late_definitions()")

        if self.pkg.data:
            self.wiring.append("__pkg_install_data()")
        self.wiring.append("__pkg_finalize()")

        if self.legacy_names:
            self.wiring.append("# legacy names of module level imports (dynamic lookups)")
            self.wiring.extend(self.legacy_names.values())

    def _order_date_dependent_constants(self) -> None:
        providers = set(self.global_names()) | set(self.pkg.modules)
        moved: list[str] = []
        kept: list[str] = []
        for chunk in self.buckets["constants"]:
            imports = _statement_imports(chunk)
            if any(name in providers for name in imports):
                moved.append(chunk)
                continue
            if _statement_loads(chunk) & providers or _alias_loads(chunk, providers):
                moved.append(chunk)
            else:
                kept.append(chunk)
        if moved:
            self.buckets["constants"] = kept
            self.xcode.extend(moved)

    def module_name_providers(self) -> set[str]:
        return set(self.pkg.modules)

    def global_names(self) -> list[str]:
        names: list[str] = []
        for own in self.index.own.values():
            names.extend(ref.global_name for ref in own.values())
        names.extend(self.exported)
        names.extend(self.legacy_names)
        return names

    def _literal_value(self, ref: LiteralRef) -> Any:
        if ref.value == "__name__":
            return ref.module
        if ref.value == "__package__":
            return package_of(ref.module, self.pkg) if ref.module else self.pkg.name
        return ref.value

    def _package_api(self) -> str:
        public = self.index.public.get(self.pkg.name, {})
        own_names = self.index.own.get(self.pkg.name, {})
        shadowed = set(self.ext.imports) | set(getattr(self.ext, "optional_roots", ()))
        lines = ["# public API of the package, available under its own names"]
        pairs: list[str] = []
        exported = 0
        for attr in sorted(public):
            if not is_identifier(attr):
                continue
            if attr.startswith("_") and not (attr.startswith("__") and attr.endswith("__")):
                continue
            if attr == "__all__" or attr in self.assigned:
                continue
            if self.ext.is_import_name(attr):
                warn(
                    f"the package exports {attr!r}, which is also an import of "
                    f"the merged file; it stays reachable as "
                    f"{self.pkg.name}.{attr} but not as a bare name"
                )
                continue
            reference = public[attr]
            if isinstance(reference, ModRef):
                continue
            if attr in shadowed and attr not in own_names:
                pairs.append(f"    ({attr!r}, lambda: {attr}),")
                exported += 1
                continue
            expression = name_of(reference, self.ext)
            if expression == attr:
                continue
            pairs.append(f"    ({attr!r}, lambda: {expression}),")
            exported += 1
        if not exported:
            return ""
        lines.append("_PKG_EXPORTED = __pkg_export([")
        lines.extend(pairs)
        lines.append("])")
        names = [a for a in sorted(public) if is_identifier(a) and not a.startswith("_")]
        dunders = [a for a in sorted(public) if a.startswith("__") and a.endswith("__") and a != "__all__"]
        lines.append("")
        if self.pkg.name in self.module_all:
            lines.append("__all__ = list(__pkg_module__(_PKG_SELF).__all__)")
        else:
            lines.append("__all__ = [name for name in " + repr(names + dunders) + " if name in _PKG_EXPORTED]")
        return "\n".join(lines)

    def _module_objects(self) -> str:
        lines = ["# register the package's modules in sys.modules", "_PKG_MODULE_META = ["]
        for module_name in sorted(self.pkg.modules):
            mod = self.pkg.modules[module_name]
            if mod.parse_error:
                continue
            parent = module_name.rpartition(".")[0]
            lines.append(f"    ({module_name!r}, {parent or None!r}, {bool(mod.is_package)!r}),")
        lines.append("]")
        lines.append(
            textwrap.dedent("""
            for _pkg_mod_name, _pkg_parent, _pkg_is_package in _PKG_MODULE_META:
                __pkg_register(_pkg_mod_name,
                               __pkg_new_module(_pkg_mod_name, _pkg_parent,
                                                _pkg_is_package))
            del _pkg_mod_name, _pkg_parent, _pkg_is_package
        """).strip("\n")
        )
        return "\n".join(lines)

    def _assemble(self) -> str:
        self._order_date_dependent_constants()
        self.late_wiring = list(self.wiring)
        deferred = list(self.xcode)
        for key in ("classes", "functions"):
            pending: list[tuple[list[str], str, str]] = []
            blocks = list(self.buckets.get(key, []))
            changed = True
            while changed:
                changed = False
                provided: set[str] = set()
                for block in deferred:
                    provided |= module_bindings(block)
                moved = _move_groups(blocks, provided, pending)
                deferred.extend(moved)
                changed = bool(moved)
            self.buckets[key] = blocks
        for blocks, name, kind in pending:
            warn(
                f"the {kind} {name} is created in the module level code "
                f"section: it needs something that is defined there"
            )
        parts: list[str] = [self._docstring()]
        if "annotations" in self.index.future_features:
            parts.append("from __future__ import annotations")
        parts.append(self._import_block())
        parts.append(render_runtime(self.meta, self.pkg))
        nulls = list(getattr(self.ext, "optional_roots", ()))
        if nulls:
            parts.append(
                "# placeholders the optional-import guard binds\n"
                "_PKG_OPTIONAL_NULLS_SET = frozenset(" + repr(nulls) + ")"
            )
        if self.pkg.data:
            parts.append(_section("data files (inlined)", self._data_lines()))
        for key, title in (
            ("constants", "constants and assignments"),
            ("classes", "classes"),
            ("functions", "functions"),
        ):
            if self.buckets.get(key):
                parts.append(_section(title, self.buckets[key]))
        if self.early_wiring:
            parts.append(_section("module objects (so module level code can use them)", self.early_wiring))
        if deferred:
            ordered = _order_blocks(deferred)
            parts.append(_section("module level code, ordered by dependency", ordered))
        if self.late_wiring:
            parts.append(_section("package wiring", self.late_wiring))
        entry = self._entry_points()
        if entry:
            parts.append(entry)
        main = self._main_block()
        if main:
            parts.append(main)
        text = "\n\n".join(part.rstrip() + "\n" for part in parts if part.strip())
        try:
            ast.parse(text)
        except SyntaxError as exc:
            die(f"the generated file would not parse: {exc}")
        problems = validate_order(text)
        for problem in problems[:10]:
            warn("ordering self-check: " + problem)
        return text

    def _docstring(self) -> str:
        name = self.meta.get("name") or self.pkg.name
        version = self.meta.get("version") or "0.0.0"
        modules = len(self.pkg.modules)
        data = len(self.pkg.data)
        extra = f" and {data} data file(s)" if data else ""
        return (
            "#!/usr/bin/env python3\n"
            "# -*- coding: utf-8 -*-\n"
            f'"""Single file build of {name} {version}.\n'
            "\n"
            f"Generated by consolidate.py from {modules} module(s){extra}.\n"
            "\n"
            f"The modules of the {self.pkg.name!r} package are registered in\n"
            "sys.modules, their data files are inlined and the public API is\n"
            "exported at module level, so this file can be dropped next to\n"
            "code that imports the package.\n"
            '"""'
        )

    def _import_block(self) -> str:
        statements = [line for line in self.ext.statements() if not line.startswith("from __future__ import")]
        if not statements:
            statements = ["# (the package needed no external imports)"]
        return _bar("imports: merged stdlib / third party", statements)

    def _data_lines(self) -> list[str]:
        lines: list[str] = []
        mapping: list[str] = []
        globals_ = data_globals(self.pkg)
        for rel in sorted(self.pkg.data):
            source = self.pkg.data[rel]
            global_name = globals_[rel]
            if is_text_data(source.path):
                text = source.path.read_bytes().decode("utf-8")
                lines.append(f"{global_name} = {text!r}")
            else:
                blob = base64.b64encode(source.path.read_bytes()).decode("ascii")
                lines.append(f"{global_name} = __pkg_b64({_wrap_string(blob, 72)})")
            mapping.append(f"    {rel!r}: {global_name},")
        lines.append("")
        lines.append("_PKG_DATA.update({")
        lines.extend(mapping)
        lines.append("})")
        return lines

    def _entry_points(self) -> str:
        scripts = self.meta.get("scripts") or {}
        if not scripts:
            return ""
        lines = ["_PKG_ENTRY_POINTS = {"]
        for name in sorted(scripts):
            target = scripts[name]
            module_name, _, attribute = target.partition(":")
            expression = name_of(ModRef(module_name.strip()), self.ext)
            for part in (attribute or "main").strip().split("."):
                expression = f"getattr({expression}, {part!r}, None)"
            lines.append(f"    {name!r}: ({expression}, {target!r}),")
        lines.append("}")
        lines.append(
            textwrap.dedent("""
            def __pkg_entry_point(name=None):
                if name is None:
                    name = next(iter(_PKG_ENTRY_POINTS))
                if name not in _PKG_ENTRY_POINTS:
                    raise KeyError("unknown entry point {!r}".format(name))
                target = _PKG_ENTRY_POINTS[name][0]
                if target is None:
                    raise AttributeError(
                        "entry point {!r} could not be resolved".format(name))
                return target


            def main(argv=None):
                if argv is None:
                    import sys as _sys

                    argv = _sys.argv[1:]
                return __pkg_entry_point()(list(argv))


            _PKG_SCRIPTS = {_pkg_script: __pkg_entry_point(_pkg_script)
                            for _pkg_script in _PKG_ENTRY_POINTS}
        """).strip("\n")
        )
        return _bar("cli entry points", lines)

    def _main_block(self) -> str:
        if self.options.no_main or not self.meta.get("scripts"):
            return ""
        return textwrap.dedent("""
            if __name__ == "__main__":
                import sys as _sys

                _sys.exit(main(_sys.argv[1:]) or 0)
        """).strip("\n")


def _alias_loads(code: str, providers: set[str]) -> set[str]:
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError:
        return set()
    reads: set[str] = set()
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                for node in ast.walk(statement.value):
                    if isinstance(node, ast.Name) and node.id in providers:
                        reads.add(node.id)
    return reads


def _statement_imports(code: str) -> set[str]:
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError:
        return set()
    needed: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "__pkg_module__"
            and node.args
        ):
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                needed.add(first.value)
    return needed


def _statement_loads(code: str) -> set[str]:
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError:
        return set()
    loads: set[str] = set()
    for statement in tree.body:
        loads |= _ast_loads(statement)
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                loads -= _ast_stores(target)
    return loads


def _bar(title: str, body: Iterable[str]) -> str:
    rule = "# " + "-" * 75
    inner = body if isinstance(body, str) else "\n".join(body)
    return f"{rule}\n# {title}\n{rule}\n{inner}"


def _section(title: str, chunks: Iterable[str]) -> str:
    body = "\n\n".join(chunk.rstrip("\n") for chunk in chunks if chunk.strip())
    return _bar(title, [body])


class _NotLiteral:
    def __repr__(self) -> str:
        return "<not a literal>"


_NOT_LITERAL = _NotLiteral()


def _literal_value(node: cst.CSTNode) -> Any:
    if isinstance(node, cst.SimpleString):
        try:
            return ast.literal_eval(node.value)
        except (ValueError, SyntaxError):
            return _NOT_LITERAL
    if isinstance(node, cst.Integer):
        return int(node.value, 0)
    if isinstance(node, cst.Float):
        return float(node.value)
    return _NOT_LITERAL


class _StatementPositions(cst.CSTVisitor):
    def __init__(self) -> None:
        self.order: dict[int, int] = {}
        self.count = 0

    def _number(self, node: cst.CSTNode) -> None:
        self.count += 1
        self.order[id(node)] = self.count

    def on_visit(self, node: "cst.CSTNode") -> bool:
        if isinstance(
            node,
            (cst.SimpleStatementLine, cst.If, cst.Try, cst.For, cst.While, cst.With, cst.ClassDef, cst.FunctionDef),
        ):
            self._number(node)
        return True


def _statement_positions(tree: cst.Module) -> dict[int, int]:
    visitor = _StatementPositions()
    tree.visit(visitor)
    return visitor.order


def _literal_list(node: cst.CSTNode) -> list[Any] | None:
    if isinstance(node, (cst.List, cst.Tuple, cst.Set)):
        values: list[Any] = []
        for element in node.elements:
            if not isinstance(element, cst.Element):
                return None
            value = _literal_value(element.value)
            if value is _NOT_LITERAL:
                return None
            values.append(value)
        return values
    return None


def _render_statement(stmt: cst.CSTNode) -> str:
    node = stmt
    if isinstance(stmt, cst.BaseSmallStatement):
        node = cst.SimpleStatementLine(body=[stmt])
    return textwrap.dedent(cst.Module(body=[node]).code).rstrip("\n")


def _module_header(module_name: str, mod: SourceFile, doc: str | None) -> str:
    title = f"# ===== {module_name}  (from {mod.relpath}) "
    lines = [title + "=" * max(3, 76 - len(title))]
    if doc:
        lines.append('"""' + doc.strip().replace('"""', "'''") + '"""')
    return "\n".join(lines)


def _docstring_value(stmt: cst.CSTNode) -> str:
    if isinstance(stmt, cst.SimpleStatementLine) and stmt.body:
        expr = stmt.body[0]
        if isinstance(expr, cst.Expr) and isinstance(expr.value, (cst.SimpleString, cst.ConcatenatedString)):
            try:
                value = ast.literal_eval(cst.Module(body=[stmt]).code.strip())
            except Exception:
                return ""
            return value if isinstance(value, str) else ""
    return ""


def register_import(
    module_name: str, node: "cst.Import | cst.ImportFrom", index: PackageIndex, ext: ExternalRegistry
) -> None:
    if isinstance(node, cst.Import):
        for alias in node.names:
            dotted = _dotted(alias.name)
            root = dotted.split(".")[0]
            if root == index.pkg.name:
                continue
            if alias.asname is not None:
                ext.module_alias(dotted)
            else:
                ext.module(dotted)
        return
    target = index.absolute_target(module_name, node)
    if isinstance(node.names, cst.ImportStar):
        return
    for alias in node.names:
        if target is None:
            ext.obj(_dotted(node.module), _dotted(alias.name))


VERIFY_SOURCE: str = """\
import importlib
import json
import os
import sys
import traceback

PKG = {package!r}
EXTRA = {extra!r}
#: the only importable location: the package dir or the merged file
SITE = sys.argv[1] or "."  # the only importable location ("" means cwd)
def _norm(value):
    return value.replace(SITE, "<site>")
#: the package (or the merged file) must win over anything installed, but the
#: dependencies of the package still have to be importable: SITE goes first,
#: the interpreter's own paths (stdlib, then site-packages) stay behind it
sys.path[:] = [SITE] + [p for p in sys.path if p and p != SITE] + [SITE]


def describe(value, depth=0):
    if depth > 2:
        return "<...>"
    if value is None or isinstance(value, (bool, int, float, complex)):
        return repr(value)
    if isinstance(value, str):
        return "str:" + _norm(value)
    if isinstance(value, bytes):
        return "bytes:" + value.hex()
    if isinstance(value, (list, tuple, set, frozenset, dict)):
        kind = type(value).__name__
        if isinstance(value, dict):
            items = sorted((repr(k), describe(v, depth + 1)) for k, v in value.items())
        elif isinstance(value, (set, frozenset)):
            items = sorted(describe(v, depth + 1) for v in value)
        else:
            items = [describe(v, depth + 1) for v in value]
        return kind + ":" + repr(items)
    if isinstance(value, type):
        return "class:" + value.__name__
    if callable(value):
        return "callable:" + getattr(value, "__name__", type(value).__name__)
    return type(value).__name__


def exercise(module, attr):
    try:
        value = getattr(module, attr)
        probe = getattr(value, "__wrapped__", value) if callable(value) else value
    except Exception as exc:
        return {{"value": "error:" + type(exc).__name__}}
    out = {{"value": describe(value)}}
    if probe is not value:
        out["value"] = describe(probe)
    if isinstance(value, type):
        for args in ((2, 3), (2,)):
            try:
                instance = value(*args)
            except Exception as exc:
                out["new" + repr(args)] = "error:" + type(exc).__name__
                continue
            out["new" + repr(args)] = describe(instance)
            for member in ("area", "perimeter", "sides", "colour", "name"):
                try:
                    member_value = getattr(instance, member)
                except Exception as exc:
                    continue
                if callable(member_value):
                    try:
                        member_value = member_value()
                    except Exception as exc:
                        member_value = "error:" + type(exc).__name__
                out["member:" + member] = describe(member_value)
    elif callable(value):
        for args in ((), (2,), (2, 3)):
            try:
                out["call" + repr(args)] = describe(value(*args))
            except Exception as exc:
                out["call" + repr(args)] = "error:" + type(exc).__name__
    return out


def main():
    report = {{"modules": {{}}}}
    try:
        importlib.import_module(PKG)
    except Exception:
        report["import_error"] = traceback.format_exc(limit=4)
        print(json.dumps(report, sort_keys=True, default=str))
        return 1
    for name in [PKG] + [PKG + "." + extra for extra in EXTRA]:
        entry = {{}}
        try:
            module = importlib.import_module(name)
            entry["import"] = "ok"
            entry["name"] = module.__name__
            entry["package"] = module.__package__
            entry["file"] = os.path.basename(module.__file__ or "")
            entry["is_package"] = hasattr(module, "__path__")
            attributes = {{}}
            for attr in sorted(dir(module)):
                if attr.startswith("__pkg_") or attr.startswith("_PKG_"):
                    continue
                if attr in ("__annotations__", "__builtins__", "__cached__",
                            "__getattr__", "annotations"):
                    continue  # merged runtime replaces these
                attributes[attr] = exercise(module, attr)
            entry["attrs"] = attributes
            entry["all"] = sorted(getattr(module, "__all__", []) or [])
        except Exception:
            entry["import"] = "error"
            entry["traceback"] = traceback.format_exc(limit=4)
        report["modules"][name] = entry
    print(json.dumps(report, sort_keys=True, default=str))
    return 0


sys.exit(main())
"""


def verify(
    single_file: Path,
    pkg: Package,
    python: str = sys.executable,
    extra_modules: Sequence[str] = (),
    notes: list[str] | None = None,
) -> tuple[bool, str]:
    import tempfile

    origin = pkg.root
    script = VERIFY_SOURCE.format(package=pkg.name, extra=list(extra_modules))
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        script_path = tmp_path / "_verify_probe.py"
        script_path.write_text(script, encoding="utf-8")
        reference = _run_probe(script_path, cwd=origin, python=python, site=origin.parent)
        tmp_root = tmp_path
        isolated = tmp_path / (pkg.name + ".py")
        isolated.write_text(single_file.read_text(encoding="utf-8"), encoding="utf-8")
        merged = _run_probe(script_path, cwd=tmp_path, python=python)
    if reference is not None:
        reference = _normalise_paths(reference, origin)
    if merged is not None:
        merged = _normalise_paths(merged, tmp_root)
    if reference is None:
        return False, "the reference run (the package itself) failed"
    if merged is None:
        return False, "the merged file could not be imported"
    problems = compare_reports(reference, merged, pkg.name, notes)
    return (not problems), "\n".join(problems)


def verify_script(single_file: Path, pkg: Package, script: Path, python: str = sys.executable) -> tuple[bool, str]:
    import tempfile

    source = script.read_text(encoding="utf-8")
    origin = pkg.root
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        runner = tmp_path / "_run_script.py"
        runner.write_text(source, encoding="utf-8")
        merged_file = tmp_path / (pkg.name + ".py")
        merged_file.write_text(single_file.read_text(encoding="utf-8"), encoding="utf-8")
        expected = _run_script(runner, origin, python, site=origin.parent)
        actual = _run_script(runner, tmp_path, python)
    if expected is None:
        return False, "the script failed against the package itself"
    if actual is None:
        return False, "the script failed against the merged file"
    if expected == actual:
        return True, ""
    lines = ["the script behaves differently:"]
    for key in ("returncode", "stdout", "stderr"):
        if expected[key] == actual[key]:
            continue
        lines.append(f"  {key} differs")
        lines.append(f"    package: {_short(expected[key])}")
        lines.append(f"    merged : {_short(actual[key])}")
    return False, "\n".join(lines)


def _short(value: Any, limit: int = 800) -> str:
    text = value if isinstance(value, str) else repr(value)
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + " ..."


def _run_script(script: Path, cwd: Path, python: str, site: Path | None = None) -> dict[str, Any] | None:
    import subprocess

    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["PYTHONPATH"] = str(site) if site is not None else ""
    if site is None:
        env.pop("PYTHONPATH", None)
    env["PYTHONHASHSEED"] = "0"
    try:
        result = subprocess.run(
            [python, str(script)], cwd=str(cwd), env=env, capture_output=True, text=True, timeout=600
        )
    except subprocess.TimeoutExpired:
        log(f"the script timed out in {cwd}")
        return None
    return {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}


def _normalise_paths(value: Any, base: Path) -> Any:
    if isinstance(value, str):
        return value.replace(str(base), "<site>").replace(str(base.parent), "<site>")
    if isinstance(value, list):
        return [_normalise_paths(item, base) for item in value]
    if isinstance(value, dict):
        return {key: _normalise_paths(item, base) for key, item in value.items()}
    return value


def _run_probe(script: Path, cwd: Path, python: str, site: Path | None = None) -> dict[str, Any] | None:
    import subprocess

    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [python, "-I", str(script), str(site or cwd or "")], cwd=str(cwd), env=env, capture_output=True, text=True
    )
    if not result.stdout.strip():
        log(f"probe produced no output in {cwd}:\n{result.stderr[-2000:]}")
        return None
    try:
        return json.loads(result.stdout.strip().splitlines()[-1])
    except json.JSONDecodeError:
        log(f"probe produced invalid output in {cwd}:\n{result.stderr[-2000:]}")
        return None


SOFT_ERRORS: set[str] = {
    "FileNotFoundError",
    "IsADirectoryError",
    "NotADirectoryError",
    "ModuleNotFoundError",
    "OSError",
    "NotImplementedError",
    "TypeError",
}


def _same(left: Any, right: Any) -> bool:
    if left == right:
        return True
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    keys = set(left) | set(right)
    for key in keys:
        if key == "value":
            if not _same_value(left.get(key), right.get(key)):
                return False
            continue
        if not _same_call(left.get(key), right.get(key)):
            return False
    return True


def _same_value(left: Any, right: Any) -> bool:
    if left == right:
        return True
    if isinstance(left, str) and isinstance(right, str):
        if left.startswith("callable:") and right.startswith("callable:"):
            return True
        if left.startswith("str:") and right.startswith("str:"):
            return True
    return False


def _same_call(left: Any, right: Any) -> bool:
    if left == right:
        return True
    if left is None or right is None:
        return False
    if isinstance(left, str) and isinstance(right, str):
        if left.startswith("str:") and right.startswith("str:"):
            return True
        if _soft(left) and _soft(right):
            return True
        if left.startswith("callable:") and right.startswith("callable:"):
            return True
    return False


def _soft(value: Any) -> bool:
    return isinstance(value, str) and value.startswith("error:") and value.split(":", 1)[1] in SOFT_ERRORS


NOTE_ONLY: set[str] = {"__dir__"}


def compare_reports(
    reference: dict[str, Any], merged: dict[str, Any], pkg_name: str, notes: list[str] | None = None
) -> list[str]:
    notes = [] if notes is None else notes
    problems: list[str] = []
    if reference.get("import_error") or merged.get("import_error"):
        problems.append(
            "importing the package failed:\n" + str(merged.get("import_error", reference.get("import_error")))
        )
        return problems
    modules = reference.get("modules", {})
    other = merged.get("modules", {})
    for name in modules:
        if name not in other:
            problems.append(f"{name}: missing from the merged build")
            continue
        expected, actual = modules[name], other[name]
        if expected.get("import") != actual.get("import"):
            problems.append(f"{name}: import failed in the merged build\n" + str(actual.get("traceback", "")))
            continue
        for key in ("name", "package", "is_package"):
            if expected.get(key) != actual.get(key):
                problems.append(f"{name}: {key} is {actual.get(key)!r}, expected {expected.get(key)!r}")
        for attr in ("__doc__",):
            if expected.get("attrs", {}).get(attr, {}).get("value") != actual.get("attrs", {}).get(attr, {}).get(
                "value"
            ):
                problems.append(f"{name}.{attr}: differs")
        expected_attrs = expected.get("attrs", {})
        actual_attrs = actual.get("attrs", {})
        ignorable = {
            "__file__",
            "__loader__",
            "__cached__",
            "__spec__",
            "__path__",
            "__builtins__",
            "__annotations__",
            "__getattr__",
        }
        for attr in sorted(set(expected_attrs) - set(actual_attrs) - ignorable):
            problems.append(f"{name}.{attr}: missing from the merged build")
        for attr in sorted(set(expected_attrs) & set(actual_attrs) - ignorable):
            left, right = expected_attrs[attr], actual_attrs[attr]
            if _same(left, right):
                continue
            if attr in NOTE_ONLY:
                notes.append(
                    f"{name}.{attr}: differs (expected: it inspects the module namespace, which the merged file shares)"
                )
                continue
            problems.append(f"{name}.{attr}: differs\n    package: {left}\n    merged : {right}")
        if expected.get("all") and expected.get("all") != actual.get("all"):
            problems.append(f"{name}.__all__: {actual.get('all')} != {expected.get('all')}")
    return problems


class _ModuleBindings(ast.NodeVisitor):
    def __init__(self) -> None:
        self.names: set[str] = set()

    def visit_Name(self, node: ast.Name) -> None:
        if not isinstance(node.ctx, ast.Load):
            self.names.add(node.id)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.names.add(node.name)
        for decorator in node.decorator_list:
            self.visit(decorator)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.names.add(node.name)
        for decorator in node.decorator_list:
            self.visit(decorator)
        for base in node.bases:
            self.visit(base)
        for keyword in node.keywords:
            self.visit(keyword.value)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.names.add((alias.asname or alias.name).split(".")[0])

    visit_ImportFrom = visit_Import

    def visit_Lambda(self, node: ast.Lambda) -> None:
        pass

    def visit_ListComp(self, node: ast.ListComp) -> None:
        pass

    visit_SetComp = visit_ListComp
    visit_DictComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def visit_If(self, node: ast.If) -> None:
        self.visit(node.test)
        for statement in node.body + node.orelse:
            self.visit(statement)

    def visit_Try(self, node: ast.Try) -> None:
        for statement in node.body + node.orelse + node.finalbody:
            self.visit(statement)
        for handler in node.handlers:
            for statement in handler.body:
                self.visit(statement)

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            if item.optional_vars is not None:
                self.visit(item.optional_vars)
        for statement in node.body:
            self.visit(statement)

    visit_AsyncWith = visit_With

    def visit_For(self, node: ast.For) -> None:
        self.visit(node.target)
        self.visit(node.iter)
        for statement in node.body + node.orelse:
            self.visit(statement)

    visit_AsyncFor = visit_For

    def visit_comprehension(self, node: ast.comprehension) -> None:
        pass


def module_bindings(text: str) -> set[str]:
    collector = _ModuleBindings()
    collector.visit(ast.parse(text))
    return collector.names


_MISSING = object()


def _eval_static(node: ast.expr, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return env.get(node.id, _MISSING)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        items = [_eval_static(element, env) for element in node.elts]
        if any(item is _MISSING for item in items):
            return _MISSING
        return tuple(items)
    if isinstance(node, ast.Attribute):
        base = _eval_static(node.value, env)
        if base is not _MISSING and hasattr(base, node.attr):
            try:
                return getattr(base, node.attr)
            except Exception:
                return _MISSING
        return _MISSING
    if isinstance(node, ast.Subscript):
        base = _eval_static(node.value, env)
        index = node.slice
        if isinstance(index, ast.Slice):
            parts = [
                _eval_static(part, env) if part is not None else None for part in (index.lower, index.upper, index.step)
            ]
            if any(part is _MISSING for part in parts):
                return _MISSING
            if base is _MISSING or not isinstance(base, (tuple, str)):
                return _MISSING
            return base[slice(*parts)]
        key = _eval_static(index, env)
        if base is _MISSING or key is _MISSING:
            return _MISSING
        try:
            return base[key]
        except Exception:
            return _MISSING
    if isinstance(node, ast.UnaryOp):
        value = _eval_static(node.operand, env)
        if value is _MISSING:
            return _MISSING
        if isinstance(node.op, ast.Not):
            return not value
        if isinstance(node.op, ast.USub):
            return -value
        if isinstance(node.op, ast.UAdd):
            return +value
        return _MISSING
    if isinstance(node, ast.BoolOp):
        values = [_eval_static(value, env) for value in node.values]
        if any(value is _MISSING for value in values):
            return _MISSING
        if isinstance(node.op, ast.And):
            return all(values)
        return any(values)
    if isinstance(node, ast.BinOp):
        left = _eval_static(node.left, env)
        right = _eval_static(node.right, env)
        if left is _MISSING or right is _MISSING:
            return _MISSING
        operations = {
            ast.Add: lambda a, b: a + b,
            ast.Sub: lambda a, b: a - b,
            ast.Mult: lambda a, b: a * b,
            ast.Mod: lambda a, b: a % b,
        }
        operation = operations.get(type(node.op))
        if operation is None:
            return _MISSING
        try:
            return operation(left, right)
        except Exception:
            return _MISSING
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        left = _eval_static(node.left, env)
        right = _eval_static(node.comparators[0], env)
        if left is _MISSING or right is _MISSING:
            return _MISSING
        comparisons = {
            ast.Lt: lambda a, b: a < b,
            ast.LtE: lambda a, b: a <= b,
            ast.Gt: lambda a, b: a > b,
            ast.GtE: lambda a, b: a >= b,
            ast.Eq: lambda a, b: a == b,
            ast.NotEq: lambda a, b: a != b,
            ast.In: lambda a, b: a in b,
            ast.NotIn: lambda a, b: a not in b,
            ast.Is: lambda a, b: a is b,
            ast.IsNot: lambda a, b: a is not b,
        }
        comparison = comparisons.get(type(node.ops[0]))
        if comparison is None:
            return _MISSING
        try:
            return comparison(left, right)
        except TypeError:
            return _MISSING
    return _MISSING


def constant_environment(tree: ast.Module) -> dict[str, Any]:
    env: dict[str, Any] = {"sys": sys, "TYPE_CHECKING": False}
    bound: set[str] = set()
    for statement in tree.body:
        if isinstance(statement, (ast.Assign, ast.AnnAssign)):
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            value = statement.value
            if value is None or len(targets) != 1:
                continue
            target = targets[0]
            if not isinstance(target, ast.Name):
                continue
            resolved = _eval_static(value, env)
            if resolved is not _MISSING:
                env[target.id] = resolved
            else:
                env.pop(target.id, None)
            bound.add(target.id)
        elif isinstance(statement, (ast.Import, ast.ImportFrom)):
            for alias in statement.names:
                name = (alias.asname or alias.name).split(".")[0]
                if name == "sys":
                    env["sys"] = sys
                    continue
                env.pop(name, None)
        elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            env.pop(statement.name, None)
    return env


def _static_truth(test: ast.expr, env: dict[str, Any]) -> bool | None:
    value = _eval_static(test, env)
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    return None


def validate_order(text: str, origin: str = "<generated>") -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [f"{origin}: does not parse: {exc}"]
    problems: list[str] = []
    bound: set[str] = set()
    conditional = module_bindings(text)
    env = constant_environment(tree)
    annotations_lazy = any(
        isinstance(statement, ast.ImportFrom)
        and statement.module == "__future__"
        and any(alias.name == "annotations" for alias in statement.names)
        for statement in tree.body
    )

    def check(node: ast.AST, loads: set[str]) -> None:
        missing = sorted(
            name for name in loads if name not in bound and name not in conditional and not _is_builtin(name)
        )
        if missing:
            problems.append(f"line {getattr(node, 'lineno', 0)}: {missing} used before definition")

    def walk(statements: list[ast.stmt]) -> None:
        for statement in statements:
            walk_statement(statement)

    def walk_statement(statement: ast.stmt) -> None:
        if isinstance(statement, (ast.If, ast.While)):
            determined = _static_truth(statement.test, env)
            if determined is None:
                missing = problems[:]
                del problems[:]
                for branch in (statement.body, statement.orelse):
                    del problems[:]
                    walk(branch)
                problems.extend(missing)
            elif determined:
                walk(statement.body)
            else:
                walk(statement.orelse)
            return
        if isinstance(statement, ast.Try):
            walk(statement.body)
            for handler in statement.handlers:
                walk(handler.body)
            walk(statement.orelse)
            walk(statement.finalbody)
            return
        if isinstance(statement, (ast.With, ast.AsyncWith)):
            walk(statement.body)
            return
        check_statement(statement)

    def check_statement(statement: ast.stmt) -> None:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in statement.decorator_list:
                check(statement, _ast_loads(decorator))
            if not annotations_lazy:
                check(statement, _ast_loads_signature(statement))
            bound.add(statement.name)
            return
        if isinstance(statement, ast.ClassDef):
            for decorator in statement.decorator_list:
                check(statement, _ast_loads(decorator))
            for base in statement.bases:
                check(statement, _ast_loads(base))
            for keyword in statement.keywords:
                check(statement, _ast_loads(keyword.value))
            bound.add(statement.name)
            return
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            for alias in statement.names:
                bound.add((alias.asname or alias.name).split(".")[0])
            return
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                check(statement, _ast_loads(statement.value) - _ast_stores_all(statement.value))
                bound.update(_ast_stores(target))
            return
        if isinstance(statement, ast.AnnAssign):
            names = set() if annotations_lazy else _ast_loads(statement.annotation)
            if statement.value is not None:
                names |= _ast_loads(statement.value)
            check(statement, names - _ast_stores(statement.target))
            bound.update(_ast_stores(statement.target))
            return
        if isinstance(statement, ast.AugAssign):
            check(statement, _ast_loads(statement) - _ast_stores(statement))
            return
        check(statement, _ast_loads(statement) - _ast_stores_all(statement))

    walk(tree.body)
    return problems


MODULE_DUNDERS: set[str] = {
    "__name__",
    "__file__",
    "__package__",
    "__doc__",
    "__spec__",
    "__loader__",
    "__path__",
    "__builtins__",
    "__annotations__",
    "__cached__",
}


def _is_builtin(name: str) -> bool:
    return hasattr(builtins, name) or name in MODULE_DUNDERS


def _ast_loads_signature(node: ast.AST) -> set[str]:
    names: set[str] = set()
    arguments = getattr(node, "args", None)
    if isinstance(arguments, ast.arguments):
        for default in list(arguments.defaults) + [default for default in arguments.kw_defaults if default is not None]:
            names |= _ast_loads(default)
        for argument in list(arguments.posonlyargs) + list(arguments.args) + list(arguments.kwonlyargs):
            if argument.annotation is not None:
                names |= _ast_loads(argument.annotation)
        for argument in (arguments.vararg, arguments.kwarg):
            if argument is not None and argument.annotation is not None:
                names |= _ast_loads(argument.annotation)
    returns = getattr(node, "returns", None)
    if returns is not None:
        names |= _ast_loads(returns)
    return names


class _LoadCollector(ast.NodeVisitor):
    def __init__(self) -> None:
        self.names: set[str] = set()

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self.names.add(node.id)

    def visit_FunctionDef(self, node: ast.AST) -> None:
        self._definition(node)

    def visit_AsyncFunctionDef(self, node: ast.AST) -> None:
        self._definition(node)

    def visit_ClassDef(self, node: ast.AST) -> None:
        self._definition(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for default in list(node.args.defaults) + [default for default in node.args.kw_defaults if default is not None]:
            self.visit(default)

    def _definition(self, node: ast.AST) -> None:
        for decorator in getattr(node, "decorator_list", []):
            self.visit(decorator)
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                self.visit(base)
            for keyword in node.keywords:
                self.visit(keyword.value)
            for statement in node.body:
                self.visit(statement)
        else:
            self.names |= _ast_loads_signature(node)


class _StoreCollector(ast.NodeVisitor):
    def __init__(self) -> None:
        self.names: set[str] = set()

    def visit_Name(self, node: ast.Name) -> None:
        if not isinstance(node.ctx, ast.Load):
            self.names.add(node.id)

    def visit_FunctionDef(self, node: ast.AST) -> None:
        self.names.add(node.name)

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef


def _ast_loads(node: ast.AST | None) -> set[str]:
    if node is None:
        return set()
    collector = _LoadCollector()
    collector.visit(node)
    return collector.names


def _ast_stores(node: ast.AST | None) -> set[str]:
    if node is None:
        return set()
    collector = _StoreCollector()
    collector.visit(node)
    return collector.names


@dataclass
class Options:
    target: Path
    output: Path
    package_name: str | None = None
    exclude: list[str] = field(default_factory=list)
    data_exclude: list[str] = field(default_factory=lambda: list(DEFAULT_DATA_EXCLUDE))
    include_data: bool = True
    verify: bool = False
    check: bool = False
    no_main: bool = False
    no_headers: bool = False
    quiet: bool = False
    modules: list[str] = field(default_factory=list)
    strip: bool = False
    modernize: list[str] = field(default_factory=list)
    verify_script: Path | None = None
    verified: bool = False


class Chunk(str):
    __slots__ = ("declares", "order")

    order: tuple[int, int]
    declares: set[str]


def _chunk_order(block: str) -> tuple[int, int]:
    return getattr(block, "order", (-1, 0))


def _chunk_declares(block: str) -> set[str]:
    names = getattr(block, "declares", None)
    return set(names) if names is not None else block_info(block)[0]


def _order_blocks(blocks: list[str]) -> list[str]:
    infos = [block_info(block) for block in blocks]
    needs_here = [
        needs - declared for (_names, needs), declared in zip(infos, (_chunk_declares(block) for block in blocks))
    ]
    keys: list[tuple[int, int, int]] = []
    last_real = (-1, 0)
    synthetic = 0
    for block in blocks:
        key = _chunk_order(block)
        if key != (-1, 0):
            last_real, synthetic = key, 0
            keys.append((key[0], key[1], 0))
        else:
            synthetic += 1
            keys.append((last_real[0], last_real[1], synthetic))

    provider: dict[str, int] = {}
    for position, (block, _names, _needs) in (
        enumerate(zip(blocks, *[infos] * 0))
        if False
        else enumerate((block, infos[i][0], infos[i][1]) for i, block in enumerate(blocks))
    ):
        if _block_only_deletes(str(block)) is not None:
            continue
        for name in info_declares(infos[position], block):
            provider.setdefault(name, position)

    order = sorted(range(len(blocks)), key=lambda p: (keys[p], p))
    placed: set[int] = set()
    result: list[str] = []
    while len(result) < len(blocks):
        chosen = None
        for position in order:
            if position in placed:
                continue
            needed = {
                provider[name] for name in needs_here[position] if name in provider and provider[name] != position
            }
            if needed <= placed:
                chosen = position
                break
        if chosen is None:
            chosen = next(position for position in order if position not in placed)
        placed.add(chosen)
        result.append(blocks[chosen])
    return result


def info_declares(info: tuple[set[str], set[str]], block: str) -> set[str]:
    declared = getattr(block, "declares", None)
    if declared is None:
        return info[0]
    return declared


def _block_only_deletes(code: str) -> set[str] | None:
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError:
        return None
    names: set[str] = set()
    for statement in tree.body:
        if not isinstance(statement, ast.Delete):
            return None
        names |= _ast_stores(statement)
    return names or None


def _block_loads(code: str) -> set[str]:
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError:
        return set()
    return _ast_loads_all(tree)


class _AllLoads(ast.NodeVisitor):
    def __init__(self) -> None:
        self.names: set[str] = set()

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self.names.add(node.id)


def _ast_loads_all(node: ast.AST) -> set[str]:
    collector = _AllLoads()
    collector.visit(node)
    return collector.names


class _RuntimeLoads(ast.NodeVisitor):
    def __init__(self, lazy_annotations: bool = False) -> None:
        self.loads: set[str] = set()
        self.stores: set[str] = set()
        self.lazy_annotations = lazy_annotations

    def _arguments(self, arguments: ast.arguments) -> None:
        for default in list(arguments.defaults) + [d for d in arguments.kw_defaults if d is not None]:
            self.visit(default)
        if not self.lazy_annotations:
            for arg in _all_args(arguments):
                if arg.annotation is not None:
                    self.visit(arg.annotation)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        self._arguments(node.args)
        if node.returns is not None and not self.lazy_annotations:
            self.visit(node.returns)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._arguments(node.args)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        for base in node.bases:
            self.visit(base)
        for keyword in node.keywords:
            self.visit(keyword.value)
        for statement in node.body:
            self.visit(statement)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Load, ast.Del)):
            self.loads.add(node.id)
        else:
            self.stores.add(node.id)


def _all_args(arguments: ast.arguments) -> list[ast.arg]:
    args = list(arguments.posonlyargs) + list(arguments.args)
    if arguments.vararg is not None:
        args.append(arguments.vararg)
    args.extend(arguments.kwonlyargs)
    if arguments.kwarg is not None:
        args.append(arguments.kwarg)
    return args


def _ast_stores_all(node: ast.AST) -> set[str]:

    class Collector(ast.NodeVisitor):
        def __init__(self) -> None:
            self.names: set[str] = set()

        def visit_Name(self, node: ast.Name) -> None:
            if not isinstance(node.ctx, ast.Load):
                self.names.add(node.id)

    collector = Collector()
    collector.visit(node)
    return collector.names


def _ast_runtime_loads(node: ast.AST, lazy_annotations: bool = False) -> set[str]:
    collector = _RuntimeLoads(lazy_annotations)
    collector.visit(node)
    return collector.loads - collector.stores


def _block_runtime_loads(code: str, lazy_annotations: bool = False) -> set[str]:
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError:
        return set()
    loads: set[str] = set()
    for statement in tree.body:
        loads |= _ast_runtime_loads(statement, lazy_annotations)
    return loads


def _move_groups(blocks: list[str], provided: set[str], pending: list[tuple[list[str], str, str]]) -> list[str]:
    moved: list[str] = []
    emitted: list[list[str]] = []
    index = 0
    changes = False
    while index < len(blocks):
        definition = _block_definition(blocks[index])
        index += 1
        if definition is None:
            emitted.append([blocks[index - 1]])
            continue
        group = [blocks[index - 1]]
        name, kind = definition
        while index < len(blocks):
            following = _block_definition(blocks[index])
            if following is None or following[0] != name:
                break
            group.append(blocks[index])
            index += 1
        needs = set()
        for block in group:
            needs |= _block_runtime_loads(block, True)
        if needs & provided:
            if (group, name, kind) not in [(g, n, k) for g, n, k in pending]:
                pending.append((group, name, kind))
            moved.append(f"# {name} ({kind} of this package, moved here so what it needs exists)")
            moved.extend(group)
            changes = True
        else:
            emitted.append(group)
    if changes:
        blocks[:] = [block for group in emitted for block in group]
    return moved


def _block_definition(code: str) -> tuple[str, str] | None:
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError:
        return None
    if len(tree.body) != 1:
        return None
    statement = tree.body[0]
    if isinstance(statement, ast.ClassDef):
        return statement.name, "class"
    if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return statement.name, "function"
    return None


def block_info(code: str) -> tuple[set[str], set[str]]:
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError:
        return set(), set()
    provides: set[str] = set()
    needs: set[str] = set()
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            provides.add(statement.name)
        elif isinstance(statement, ast.ClassDef):
            provides.add(statement.name)
        else:
            provides |= _ast_stores(statement)
        needs |= _ast_runtime_loads(statement)
    return provides, needs


DEFAULT_DATA_EXCLUDE: tuple[str, ...] = ("*.pyc", "*.pyo", "*.so", "*.pyd", "*.dylib", "*.dist-info/*", "*.egg-info/*")


def consolidate(options: "Options") -> Path:
    pkg = discover_package(
        options.target,
        package_name=options.package_name,
        exclude_packages=options.exclude,
        include_data=options.include_data,
        data_exclude=options.data_exclude,
    )
    if not options.quiet:
        log(f"package: {pkg.name} ({len(pkg.modules)} modules, {len(pkg.data)} data files) from {pkg.root}")
    parse_module(pkg)
    if not any(mod.tree is not None for mod in pkg.modules.values()):
        die("none of the modules could be parsed")
    scopes = analyze_scopes(pkg)
    externals = ExternalRegistry()
    externals.check_availability = True
    externals.package_modules = pkg.modules
    index = PackageIndex(pkg, scopes, externals)
    index.build()
    externals.taken |= index.used_names
    ours = set(index.own.get(pkg.name, {}))
    ours |= {attr for attr, ref in index.public.get(pkg.name, {}).items() if isinstance(ref, ObjRef)}
    ours |= {name.rpartition(".")[2] for name in pkg.modules}
    externals.reserve(ours)
    meta = collect_metadata(pkg.root, pkg.name, pkg)
    if not options.quiet:
        scripts = sorted(meta.get("scripts") or {})
        log(f"version: {meta.get('version')}  entry points: {scripts}")
    emitter = Emitter(pkg, index, scopes, externals, meta, options)
    text = emitter.build()
    if options.strip:
        text, dropped = strip_source(text)
        if not options.quiet and dropped:
            log(f"stripped {dropped} comment(s) and docstring(s)")
    if options.modernize:
        try:
            text, notes = modernize(text, options.modernize)
        except ConsolidationError as exc:
            die(str(exc))
        if not options.quiet:
            for note in dict.fromkeys(notes):
                log(f"modernize: {note}")
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(text, encoding="utf-8")
    if options.output.name != pkg.name + ".py":
        warn(
            f"the file is named {options.output.name!r}: `import {pkg.name}` "
            f"only works if it is named {pkg.name + '.py'!r}"
        )
    if not options.quiet:
        log(f"wrote {options.output} ({len(text.splitlines())} lines, {len(text) / 1024:.1f} KiB)")
    if options.check:
        _check_output(options.output)
    if options.verify_script is not None:
        ok, detail = verify_script(options.output, pkg, options.verify_script)
        options.verified = ok and (options.verified or not options.verify)
        if ok:
            log(f"script verification: {options.verify_script} behaves the same against the merged file")
        else:
            sys.stderr.write("script verification FAILED:\n" + detail + "\n")
    if options.verify:
        notes: list[str] = []
        ok, detail = verify(options.output, pkg, extra_modules=options.modules, notes=notes)
        options.verified = ok
        for note in dict.fromkeys(notes):
            warn(note)
        if ok:
            log("verification: the merged file matches the installed package")
        else:
            sys.stderr.write("verification FAILED:\n" + detail + "\n")
    return options.output


def _check_output(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    try:
        compile(source, str(path), "exec")
    except SyntaxError as exc:
        die(f"{path} does not compile: {exc}")
    problems = validate_order(source, str(path))
    if problems:
        for problem in problems[:10]:
            warn(problem)
    else:
        log("check: generated file compiles and its ordering self-check passes")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="consolidate.py",
        description="Collapse a small or medium Python package into one file.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent("""
            examples:
              python3 consolidate.py ./mypkg -o mypkg.py --verify
              python3 consolidate.py ./project -o build/mypkg.py --verify \\
                  --module mypkg.utils --module mypkg.cli
              python3 consolidate.py ./mypkg -o mypkg.py \\
                  --verify-script tests/smoke.py
              python3 consolidate.py ./mypkg -o mypkg.py --strip --modernize six
            """),
    )
    parser.add_argument("target", type=Path, help="package directory, module file or project root")
    parser.add_argument(
        "-o", "--output", type=Path, required=True, help="path of the generated file (name it <pkg>.py)"
    )
    parser.add_argument(
        "-p", "--package-name", default=None, help="import name of the package when it differs from the directory name"
    )
    parser.add_argument(
        "-x",
        "--exclude",
        action="append",
        default=[],
        metavar="NAME",
        help="submodule or subpackage to leave out (repeatable)",
    )
    parser.add_argument(
        "-d",
        "--data-exclude",
        action="append",
        default=None,
        metavar="GLOB",
        help="glob of data paths to skip (repeatable)",
    )
    parser.add_argument("-n", "--no-data", action="store_true", help="do not inline data files")
    parser.add_argument("-v", "--verify", action="store_true", help="compare the merged file with the real package")
    parser.add_argument(
        "-m",
        "--module",
        action="append",
        default=[],
        metavar="NAME",
        help="extra submodule to exercise during --verify",
    )
    parser.add_argument("-c", "--check", action="store_true", help="compile the generated file and self-check order")
    parser.add_argument("-N", "--no-main", action="store_true", help="do not emit the __main__ block")
    parser.add_argument("-O", "--no-headers", action="store_true", help="omit the per-module banner comments")
    parser.add_argument(
        "-s",
        "--strip",
        action="store_true",
        help="drop comments and docstrings (keeps the directive ones: noqa, type:, pylint:, coding)",
    )
    parser.add_argument(
        "-V",
        "--verify-script",
        type=Path,
        default=None,
        metavar="PATH",
        help="run this script against the package and against the merged file; both runs must agree",
    )
    parser.add_argument(
        "-M",
        "--modernize",
        action="append",
        default=[],
        metavar="PASS",
        help="rewrite the generated file: 'six' (six -> plain Python 3) or 'ospath' (os.path -> pathlib)",
    )
    parser.add_argument("-q", "--quiet", action="store_true")
    parser.add_argument("-e", "--version", action="version", version=f"consolidate.py {__version__}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    options = Options(
        target=args.target,
        output=args.output,
        package_name=args.package_name,
        exclude=args.exclude,
        data_exclude=(args.data_exclude if args.data_exclude is not None else list(DEFAULT_DATA_EXCLUDE)),
        include_data=not args.no_data,
        verify=args.verify,
        check=args.check,
        no_main=args.no_main,
        no_headers=args.no_headers,
        quiet=args.quiet,
        modules=args.module,
        strip=args.strip,
        modernize=args.modernize,
        verify_script=args.verify_script,
    )
    output = consolidate(options)
    if options.verify or options.verify_script is not None:
        return 0 if options.verified else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
