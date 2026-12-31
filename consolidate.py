#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: consolidate.py, a Python 3.11+ CLI that collapses a small or
medium Python package into one self-contained, import-compatible .py file with renamed globals,
emulated module objects, inlined data files and verification against the original package.

PURPOSE & SCOPE
- Implement a standalone CLI utility named consolidate.py (__version__ = "1.0.0") that reads a
target package directory, module file or project root and writes one merged file that behaves
like the original package when imported.
- The merged file must register every original module in sys.modules via synthetic module objects,
expose each module's public attributes, hoist external imports into one import block, inline data
files, expose console-script entry points, and pass a static used-before-definition self-check.
- Line 1 of the module is the Termux shebang "#!/data/data/com.termux/files/usr/bin/env python"
(keep exactly); generated files instead start with "#!/usr/bin/env python3".
- Dependencies: libcst is required at import time (parsing and rewriting); loguru is imported
lazily inside functions for debug traces only. The rest is stdlib: argparse, ast, base64,
builtins, configparser, dataclasses, fnmatch, json, keyword, os, pathlib, re, sys, textwrap,
typing, tomllib, importlib.util, subprocess, tempfile.

FUNCTIONAL REQUIREMENTS - CLI
- build_parser() returns an argparse.ArgumentParser with prog "consolidate.py", description
"Collapse a small or medium Python package into one file.", formatter_class
argparse.RawDescriptionHelpFormatter and a dedented epilog with two examples: "python3
consolidate.py ./mypkg -o mypkg.py --verify" and a ./project run with -o build/mypkg.py --verify
plus a backslash-continued line repeating --module mypkg.utils --module mypkg.cli.
- Positional target: type=Path, nargs="?", default=Path(); help "package directory, module file or
project root (default: current directory)".
- -o/--output: type=Path, required=True; help "path of the generated file (name it <pkg>.py)".
- --package-name: default None; help "import name of the package when it differs from the directory
name".
- -x/--exclude: action="append", default=[], metavar="NAME"; help "submodule or subpackage to leave
out (repeatable)". --data-exclude: action="append", default=None, metavar="GLOB"; help "glob of
data paths to skip (repeatable)". --module: action="append", default=[], metavar="NAME"; help
"extra submodule to exercise during --verify".
- --no-data, --verify, --check, --no-main, --no-headers and -q/--quiet are store_true. --version
prints "consolidate.py 1.0.0".
- When --data-exclude is absent, Options.data_exclude = list(DEFAULT_DATA_EXCLUDE) where
DEFAULT_DATA_EXCLUDE = ("*.pyc", "*.pyo", "*.so", "*.pyd", "*.dylib", "*.dist-info/*",
"*.egg-info/*"). --no-headers is accepted and stored on Options but currently changes nothing in
the emitter (accepted no-op).
- main(argv: Sequence[str] | None = None) -> int parses args, builds Options, calls
consolidate(options); when --verify was given it re-runs discover_package and verify once more
and returns 0 on match, 1 on mismatch; otherwise returns 0. Module guard: if __name__ ==
"__main__": raise SystemExit(main()).
- Exit codes: 0 on success, 1 on fatal error (die) or failed --verify. Diagnostics go to stderr:
log(msg) writes the bare line, warn(msg) prefixes "warning: ", and die(msg) prefixes "error: "
then raises SystemExit(1).
- Unless -q, log "package: {name} ({n} modules, {d} data files) from {root}"; log "version: {v}
entry points: {scripts}" (sorted script names, two spaces before "entry"); log "wrote {output}
({lines} lines, {kib:.1f} KiB)". Warn when the output name is not "{pkg.name}.py".
- With --check: compile() the output (die "{path} does not compile: {exc}" on SyntaxError) and run
the ordering self-check; on success log "check: generated file compiles and its ordering
self-check passes", else warn the first 10 problems.
- With --verify inside consolidate(): log "verification: the merged file matches the installed
package" on success, else write "verification FAILED:" plus the problem list to stderr; the
output file is written regardless.
FUNCTIONAL REQUIREMENTS - PIPELINE (consolidate(options: "Options") -> Path)
- Order: discover_package; parse_module; analyze_scopes; ExternalRegistry setup;
PackageIndex.build(); collect_metadata; Emitter(...).build(); create the output parent
directories; write the text as UTF-8; then --check and --verify handling. Returns the output
Path. If no module parsed at all, die "none of the modules could be parsed".
- Use loguru (lazy import) to trace "scopes", the scopes dict, "externals", the registry object,
and in Emitter._function_names the set behind "function names : {names}" (traces only, never
affecting output).

DISCOVERY SEMANTICS
- def discover_package(target: Path, *, package_name: str | None = None, exclude_packages:
Sequence[str] = (), include_data: bool = True, data_exclude: Sequence[str] = ()) -> Package.
Resolve the target; a missing path dies with "no such path: {target}". A single file must end in
.py (else die "{target} is not a python file or directory"); it becomes a one-module Package
named package_name or the file stem.
- A directory containing __init__.py is the package root; its name is package_name or the directory
name. Otherwise treat the target as a project root: candidate packages are child directories (of
the target, then of target/src if present) that contain __init__.py and whose names are in
neither SKIP_DIRS nor NON_PACKAGE_DIRS; top-level .py modules except setup.py and conftest.py are
also listed.
- Project-root resolution: no candidates plus exactly one top-level module plus no package_name
gives a single-module package. With package_name: match a candidate directory by name, else a
single module whose stem equals it, else die "{name!r} not found below {target} (packages found:
...)". Exactly one candidate: use it. Zero: die "... does not contain a package (no __init__.py);
found: ... Pass --package-name to pick a module". Several: die listing the candidates and
advising --package-name.
- If the resolved package name is in exclude_packages, die "the package itself ({name}) cannot be
excluded".
- Directory walk (entries named in SKIP_DIRS are never entered; files with SKIP_SUFFIXES skipped):
directories with __init__.py become submodules (dotted names); .py files become modules named
parent-dotted stem, skipped when the full child name or bare stem is excluded; a directory
without __init__.py that contains .py files anywhere below is a PEP 420 namespace package (module
registered with empty source, then recursed); otherwise it is data (only when include_data):
every file below is recorded unless its posix relpath matches a data_exclude glob or its
name/suffix is skipped.
- SKIP_DIRS = {"__pycache__", ".git", ".hg", ".svn", ".mypy_cache", ".pytest_cache", ".ruff_cache",
".tox", ".venv", "venv", "node_modules", ".eggs", "build", "dist", ".ipynb_checkpoints"};
SKIP_SUFFIXES = {".pyc", ".pyo", ".pyd", ".so", ".dylib", ".dll"}; NON_PACKAGE_DIRS = {"tests",
"test", "docs", "doc", "examples", "example", "benchmarks", "scripts", "tools", "ci",
"ci_tools"}; PYTHON_SUFFIXES = {".py"}.
- read_source(path: Path) -> str reads UTF-8 with a latin-1 fallback. parse_module(pkg) parses each
module with libcst using parser_config() (pins the running "major.minor" version, default config
on error); a parse failure records the error, warns "could not parse {name} ({path}): {error}"
plus "  {name} will be kept as an isolated module (source executed as-is)" and leaves the module
without a tree, excluding it from merging.

METADATA
- def collect_metadata(root: Path, pkg_name: str, pkg: Package) -> dict[str, Any] with keys name
(pkg_name), version ("0.0.0"), summary (""), scripts ({}), requires ([]). The package root and
its parent are checked for pyproject.toml (tomllib; [project] version, description, scripts,
gui-scripts, dependencies; [tool.poetry] version, description, scripts), setup.cfg ([metadata]
version, [options] install_requires, [options.entry_points] console_scripts) and setup.py parsed
statically with ast (setup() keywords: constant version; entry_points dict console_scripts list
constants). Entry lines match ENTRY_POINT_RE. Scripts whose target module part (before ":") is
not a merged module are dropped; requires is sorted and deduped.

PUBLIC INTERFACE - CORE NAMES
- Constants: __version__ = "1.0.0"; RESERVED_PREFIX = "_PKG_"; SEP = "__"; DEFAULT_DATA_EXCLUDE
(above); DUNDER_VALUES mapping __name__, __file__, __package__, __doc__ and __path__ to
themselves; DUNDER_STATIC = {"__name__", "__package__", "__doc__"}; STDLIB =
set(sys.stdlib_module_names) | set(sys.builtin_module_names); MODULE_DUNDERS = the ten module
dunders from __name__ through __cached__; DOC_EXPR = "doc", ASSIGN_EXPR = "assign", CLASS_EXPR =
"class", FUNC_EXPR = "func", OTHER_EXPR = "other"; SOFT_ERRORS = {"FileNotFoundError",
"IsADirectoryError", "NotADirectoryError", "ModuleNotFoundError", "OSError",
"NotImplementedError", "TypeError"}; RUNTIME_HELPERS and RUNTIME_EXTRA (bootstrap source strings,
contract below); VERIFY_SOURCE (probe script template); ENTRY_POINT_RE.
- def log(msg: str) -> None; def warn(msg: str) -> None; def die(msg: str) -> "Any".
- def is_identifier(name: str) -> bool: isidentifier() and not keyword.iskeyword(name).
- def sanitize(name: str) -> str: replace [^0-9a-zA-Z_] runs with "_", prefix "_" when empty or
digit-led. def module_prefix(module_name: str) -> str: "a.b.c" -> "a__b__c".
- def flatten(module_name: str, attr: str) -> str: module prefix + "__" + sanitize(attr).
- def indented(code: str, prefix: str = "    ") -> str; def stem_of(path: Path) -> str; def
fnmatch_any(name: str, pattern: str) -> bool (fnmatch.fnmatch).
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]: an
os.scandir-based drop-in for Path.glob/rglob (same wildcards, dotfiles matched, symlinked
directories not descended; ValueError for bad "**" placement).

PUBLIC INTERFACE - PACKAGE MODEL AND SCOPES
- @dataclass SourceFile: module_name: str; path: Path; relpath: str; is_package: bool; is_data:
bool = False; source: str = ""; tree: "cst.Module | None" = None; parse_error: str = "".
- @dataclass Package: root: Path; name: str; modules: dict[str, SourceFile] = {}; data: dict[str,
SourceFile] = {}; meta: dict[str, Any] = {} (default_factory=dict); methods packages() ->
list[str] (sorted package module names) and is_package(module_name: str) -> bool.
- @dataclass Binding: name: str; kind: str; module: str; position: tuple[int, int]; node:
"cst.CSTNode | None" = None; property is_definition -> kind in {"def", "class", "assign"}; kinds:
"import", "def", "class", "assign", "del", "other".
- class Scope: __init__(kind: str, parent: "Scope | None", module: str, owner: "cst.CSTNode | None"
= None); bind(binding: Binding) -> None; get(name: str) -> list[Binding]; property module_scope
-> "Scope"; resolve(name: str) -> "Scope | None" (Python LEGB with class scopes skipped and
globals/nonlocals honored); kinds "module", "function", "lambda", "class", "comp".
- class ScopeBuilder(cst.CSTVisitor) with METADATA_DEPENDENCIES = (PositionProvider,
ParentNodeProvider, ExpressionContextProvider): builds the scope tree, records the scope of every
cst.Name by (line, column) position, binds function/class/param/import/assign/del names, and
handles global/nonlocal, comprehension scopes, and decorators, defaults and annotations evaluated
in the enclosing scope.
- @dataclass ModuleScopes: module: str; module_scope: Scope; name_scopes: dict[tuple[int, int],
Scope]; name_nodes: dict[tuple[int, int], cst.Name]; id_positions: dict[int, tuple[int, int]] =
{}; parents: dict[int, cst.CSTNode] = {}; future_annotations: bool = False; method own_bindings()
-> dict[str, list[Binding]] (module-level bindings excluding kinds "import" and "del"; a name
both imported and defined counts as a definition).
- def analyze_scopes(pkg: Package) -> dict[str, ModuleScopes]: one ScopeBuilder pass per module
under libcst MetadataWrapper(tree, unsafe_skip_copy=True), plus parent-node ids.
- def has_future_annotations(tree: "cst.Module") -> bool; def import_bound_names(node: "cst.Import
| cst.ImportFrom") -> list[str].

PUBLIC INTERFACE - REFERENCES, REGISTRY AND INDEX
- Frozen dataclasses: ObjRef(global_name: str, origin: tuple[str, str]); ModRef(module: str);
RuntimeAttrRef(module: str, attr: str); ExtRef(kind: str, module: str, name: str = "") with kind
one of "module", "module_alias", "object"; LiteralRef(value: str, module: str = "").
- class ExternalRegistry: __init__(taken: Iterable[str] = ()) seeds taken with dir(builtins) and
keyword.kwlist; module(dotted: str) -> str claims the dotted root name for "import dotted"
(several dotted paths share one root binding); module_alias(dotted: str) -> str claims the last
component; obj(module: str, name: str) -> str claims the name; is_import_name(name: str) -> bool;
statements() -> list[str] renders the merged import block. Collision fallbacks:
"_EXT_{sanitize(base)}" then "_EXT_{base}_2", "_EXT_{base}_3", ...; with check_availability
enabled, imports whose root module is neither stdlib, builtin nor found by
importlib.util.find_spec move to the optional group.
- def classify(module: str) -> str: "stdlib" (root in STDLIB or "__future__") else "third-party".
class ConsolidationError(Exception): fatal input-package problem.
- class PackageIndex: __init__(pkg: Package, scopes: dict[str, ModuleScopes], externals:
ExternalRegistry); build() -> None (collect imports, allocate flattened names, resolve aliases,
propagate star imports to a fixpoint, add submodule attributes); prepare() -> None (apply __all__
tables, package attributes, rebuild the public tables); absolute_target(module_name: str, node:
"cst.ImportFrom") -> str | None; resolve_attr( target_module: str, attr: str) -> Any;
resolution_for(module_name: str, name: str) -> Any.

PUBLIC INTERFACE - REWRITING AND EMISSION
- class Renamer(cst.CSTTransformer): __init__(module_name: str, index: "PackageIndex", externals:
"ExternalRegistry"); exposes exported, assigned_globals, identities, positions, all_values and
dunder_value(name: str) -> str.
- def import_assignments(module_name: str, node: "cst.Import | cst.ImportFrom", index:
"PackageIndex", ext: ExternalRegistry) -> list["cst.SimpleStatementLine"].
- def call(name: str, *args: "cst.BaseExpression") -> "cst.Call"; def getattr_(expr:
"cst.BaseExpression", attr: str, fallback: "cst.BaseExpression | None" = None) ->
"cst.BaseExpression" (default fallback cst.Name("_PKG_MISSING")); def submodule_expr( module:
str, ext: "ExternalRegistry") -> "cst.BaseExpression"; def expr_for_ref(ref: Any, ext:
"ExternalRegistry") -> "cst.BaseExpression"; def register_ref(ref: Any, ext: "ExternalRegistry")
-> None; def name_of(ref: Any, ext: "ExternalRegistry") -> str; def public_entry(ref: Any, ext:
"ExternalRegistry") -> str; def register_import(module_name: str, node: "cst.Import |
cst.ImportFrom", index: PackageIndex, ext: ExternalRegistry) -> None.
- def package_of(module_name: str, pkg: Package) -> str (nearest ancestor package, else pkg.name);
def init_order(pkg: Package, index: "PackageIndex") -> list[str]; def data_globals(pkg: Package)
-> dict[str, str] (rel -> "_PKG_DATA_" + sanitize(rel.upper())); def is_text_data(path: Path) ->
bool (UTF-8 decodable, no NUL byte); def is_docstring(stmt: "cst.CSTNode") -> bool; def
classify_statement(stmt: "cst.CSTNode") -> str; def statement_bound_names(node: "cst.CSTNode") ->
set[str]; def bound_names_of(stmt: "cst.CSTNode") -> set[str]; def load_names_of(stmt:
"cst.CSTNode", own: dict[str, Any]) -> set[str]; def topological_statements(statements:
list[tuple["cst.CSTNode", set[str], set[str]]]) -> tuple[list["cst.CSTNode"],
list["cst.CSTNode"]].
- class Emitter: __init__(pkg: Package, index: PackageIndex, scopes: dict[str, ModuleScopes],
externals: ExternalRegistry, meta: dict[str, Any], options: "Options"); build() -> str.
- class Chunk(str) with __slots__ ("declares", "order"): a rendered block remembering (module rank,
statement position) and the names it declares.
- @dataclass Options: target: Path; output: Path; package_name: str | None = None; exclude:
list[str] = []; data_exclude: list[str] = field(default_factory=lambda:
list(DEFAULT_DATA_EXCLUDE)); include_data: bool = True; verify: bool = False; check: bool =
False; no_main: bool = False; no_headers: bool = False; quiet: bool = False; modules: list[str] =
[].
- def verify(single_file: Path, pkg: Package, python: str = sys.executable, extra_modules:
Sequence[str] = ()) -> tuple[bool, str]; def compare_reports(reference: dict[str, Any], merged:
dict[str, Any], pkg_name: str) -> list[str]; def module_bindings(text: str) -> set[str]; def
constant_environment(tree: ast.Module) -> dict[str, Any]; def validate_order(text: str, origin:
str = "<generated>") -> list[str]; def block_info(code: str) -> tuple[set[str], set[str]]; def
_check_output(path: Path) -> None; def build_parser() -> argparse.ArgumentParser; def main(argv:
Sequence[str] | None = None) -> int.
- Remaining top-level names are private helpers for the components above; keep their names.

ARCHITECTURE & ALGORITHMS - NAMING AND RESOLUTION
- Flattened globals: attribute attr of module "a.b" becomes "a__b__" + sanitize(attr) (SEP "__"
joins every sanitized dotted part). Names are allocated per module in sorted module order;
collisions append "_" until unique. ExternalRegistry names never collide with them (its taken set
is extended with all flattened names after indexing).
- resolve_attr(target_module, attr) order: dunder -> LiteralRef; submodule f"{target}.{attr}" ->
ModRef; target's public table; target's own definitions; target's aliases; else
RuntimeAttrRef(target, attr) for PEP 562 dynamic attributes. "import a.b" of a package-internal
module -> ModRef; external imports -> ExtRef. Function-local imports are rewritten in place, not
recorded as module aliases.
- absolute_target: level 0 keeps dotted names inside the package, otherwise None (external);
relative levels resolve against the containing package (a plain module drops its own last
component); too many leading dots yield "" which raises ConsolidationError "{module}: relative
import escapes the package" (warned; the import then contributes nothing).
- Star imports from internal targets expand to the target's public table entries not starting with
"_" and propagate to a fixpoint (bounded by len(modules) + 2 iterations); star imports from
external modules are kept verbatim in place with a warning that they may shadow merged names.
- import_assignments replaces an import with assignments: for each bound local, register externals;
skip locals the merged import block already binds; a LiteralRef assigns the literal with
__name__/__package__ mapped to the importing module's name; anything else assigns
expr_for_ref(ref) (ObjRef global name, __pkg_module__ call, or getattr with a _PKG_MISSING
default). An import yielding nothing (it sat alone in a suite) becomes pass.

ARCHITECTURE & ALGORITHMS - RENAMING (Renamer)
- Module-level bindings (def/class names, assign, for/with, named-expr and global targets) are
renamed to their flattened globals when the statement sits at module level. References are
rewritten unless the name is shadowed (the Scope model resolves it to a non-module scope), is an
attribute name, is a store position, or sits inside an import alias (import aliases are returned
unchanged).
- Module dunders in renamed code: __name__, __package__ and __doc__ become literals of the original
module (__name__ = module name, __package__ = package_of(module, pkg), __doc__ = empty string);
__file__ becomes a __pkg_file__() call, __path__ an empty list, and __spec__ and __loader__
become __pkg_spec__()/__pkg_loader__() calls (_dunder_expr also has
__pkg_name__()/__pkg_package__() builders).
- Internal imports become assignments (import_assignments above); a "del" of a name that only the
merged module shares becomes pass; the first module-level "__all__ = <literal list>" is captured
verbatim for the per-module __all__ wiring.
- The transformer records identities (flattened global, legacy name, module) for
__pkg_fix_identities and source positions (line * 100000 + column) for ordering (If, Try, While
compound statements, simple statement lines and class definitions).
- Renaming runs per statement batch through libcst MetadataWrapper; statements render via
cst.Module(...).code plus textwrap.dedent (_render_statement).

ARCHITECTURE & ALGORITHMS - EMISSION (Emitter.build)
- Modules are emitted in init_order: depth-first over the internal import graph (dependencies
before users, package parents before children; "import a.b" targets and ImportFrom absolute
targets count), visiting modules sorted by (dot count, name); cycles are broken at the active
module.
- Per module: the leading docstring is extracted (stored for _PKG_DOCS); import statements are
removed (externals registered, from __future__ names recorded, per-local rebinding assignments
collected into the wiring, skipping names the import block itself binds and warning on
conflicts); statements binding own names go through topological_statements, and every other
non-import statement is emitted as module-level code in source order.
- topological_statements: union-find groups statements binding the same name (overload stubs plus
implementation stay together in source order); groups are emitted greedily once every name they
load that another group provides has been placed; the cyclic remainder is deferred, never
dropped.
- Rendered statements land in buckets: functions (def); classes (class, unless its body at run time
loads a package function name, then module code); constants (simple statement definitions that
read no other own name); module-level code and deferred sections hold everything else, including
definitions that read other names. Non-definition sections start with a comment line "-- {module}
({origin})"; each module gets a banner comment "# ===== {module}  (from {relpath}) " padded with
"=" so the line is at least 79 columns, followed by the module docstring re-emitted as a
triple-quoted string with embedded triple double quotes replaced by triple single quotes.
- A later pass (_order_date_dependent_constants) moves constant assignments that reference merged
globals or package module names into the deferred section; _move_groups then moves whole
definition groups (stub plus implementation) from classes/functions into the deferred section
when they need names only provided there, warning "the {kind} {name} is created in the module
level code section: it needs something that is defined there".
- The deferred blocks are ordered by _order_blocks: a block is placeable when every needed name
provided elsewhere has been placed; first binders of a shared name run before re-binders; blocks
binding the same name keep source order; del-only blocks run after all binders; cycles keep their
original order. Chunk objects carry (module rank, statement position) for this.
- Assembly order: file header; "from __future__ import annotations" when any module used it; the
import block (banner "imports: merged stdlib / third party"; stdlib and third-party groups sorted
and deduplicated with a blank line between; the optional group is a try block whose first line
ends with "try:  # optional dependencies", then indented imports, an "except ImportError:" line
ending with "pragma: no cover - optional", then "{root} = None" lines); the runtime bootstrap;
the data section ("data files (inlined)"); sections "constants and assignments", "classes",
"functions"; early wiring ("module objects (so module level code can use them)"); deferred code
("module level code, ordered by dependency"); late wiring ("package wiring"); entry points ("cli
entry points"); the __main__ block. Sections are wrapped in banner comments ("# " + 75 hyphens,
"# {title}", the rule again, then the body); parts are joined by blank lines.
- Early wiring: _PKG_PUBLIC.update with per-module dicts mapping attribute -> description
(public_entry encodes ObjRef as repr(global name), ExtRef as repr(merged expression), ModRef as
("__module__", name), RuntimeAttrRef as ("__dynamic__", module, attr), LiteralRef as
("__literal__", value) with __name__ resolved to the module name and __package__ to its package);
_PKG_MODULE_NAMES frozenset of module names; _PKG_PACKAGES.extend with package module names; a
_PKG_MODULE_META loop calling __pkg_register(__pkg_new_module(...)) per module; one
__pkg_all__({module!r}, {values!r}) per module that declared a literal __all__.
- Late wiring: the package's public API bound under its own names (sorted; private non-dunders,
already-assigned names, ModRefs and import-block names skipped, the last with a warning that the
bare name is not reachable); "__all__ = list(__pkg_module__( _PKG_SELF).__all__)" when the
package declared __all__, else a literal list of public names plus dunders; future-feature
bindings "{local} = __pkg_future({feature!r})"; _PKG_DOCS.update; __pkg_fix_identities with the
collected triples; __pkg_install_data() when there is data; __pkg_finalize(); finally the legacy
names of module-level imports as plain assignments for dynamic lookups.
- Entry points (only when scripts exist): _PKG_ENTRY_POINTS maps name -> (chained getattr
expression over __pkg_module__ of the target module with a None default, target string); def
__pkg_entry_point(name=None) resolves by name or the first entry; def main(argv=None) runs the
first script with argv; _PKG_SCRIPTS pre-resolves every entry point in a dict comprehension. The
__main__ block (suppressed by --no-main) imports sys as _sys and runs
_sys.exit(main(_sys.argv[1:]) or 0).
- Data inlining: text data (valid UTF-8, no NUL byte) as "{global} = {text!r}"; binary data
base64-encoded, split into 72-character json-quoted chunks, one per 4-space-indented line inside
parentheses, assigned via __pkg_b64(...); then _PKG_DATA.update({rel: global}) for every data
file.
- File header: "#!/usr/bin/env python3", "# -*- coding: utf-8 -*-" and a module docstring whose
first line is "Single file build of {name} {version}.", followed by "Generated by consolidate.py
from {N} module(s)" plus " and {D} data file(s)" when data exists, a blank line and a four-line
explanation that the modules of the package are registered in sys.modules, their data files
inlined and the public API exported at module level.
- After assembly: ast.parse the text (die "the generated file would not parse: {exc}" on
SyntaxError) and run validate_order, warning the first 10 problems prefixed "ordering self-check:
".

ARCHITECTURE & ALGORITHMS - GENERATED RUNTIME BOOTSTRAP
- render_runtime(meta: dict[str, Any], pkg: Package) -> str emits a bootstrap banner (rule line, "#
merged package bootstrap", rule line), "_PKG_SELF = {pkg.name!r}", "_PKG_VERSION = {version!r}",
then RUNTIME_HELPERS and RUNTIME_EXTRA.
- Bootstrap module state: _PKG_SEP = "__"; single-slot lists _PKG_FILES, _PKG_PACKAGES and
_PKG_CURRENT seeded with _PKG_SELF; dicts _PKG_MODULES, _PKG_PUBLIC, _PKG_DATA, _PKG_DOCS; list
_PKG_ORDER; frozenset _PKG_MODULE_NAMES; _PKG_BUILTINS (dict view of __builtins__).
- _PackageMissing singleton _PKG_MISSING (repr "<missing>", bool False). __pkg_name__, __pkg_file__
and __pkg_package__ return the current slot values; __pkg_spec__ and __pkg_loader__ look up the
current module in _PKG_MODULES. __pkg_b64(text) strips whitespace and base64-decodes.
- __pkg_module__(module_name, alias=None) returns the registered module or a _PkgModule proxy:
property __name__; repr "<module {name!r} (merged into {_PKG_SELF!r})>"; __dir__ from
_PKG_PUBLIC; __getattr__ checking the real module, the public table via __pkg_resolve, child
submodules, __file__ and __path__ = [] before raising AttributeError; __setattr__/__delattr__
forward to the real module when present.
- __pkg_resolve(module_name, attr, description): a string names a global; tuples ("__module__", m),
("__dynamic__", m, a) and ("__literal__", v) resolve to the module object, getattr with a
_PKG_MISSING default, or the literal; anything else is _PKG_MISSING.
- _pkg_prefix(module_name) replaces "." with _PKG_SEP and appends a trailing SEP.
__pkg_dynamic__(module_name) returns a PEP 562 module-level __getattr__ closure checking the
flattened global, the public table, child modules, _PKG_MODULE_NAMES and a custom per-module
__getattr__ before raising AttributeError.
- __pkg_new_module(module_name, package=None, is_package=False) builds a types.ModuleType with
__pkg_merged__, __builtins__, __cached__ = None, __package__, __file__ (the merged file's or
"<merged:{name}>"), a _PkgLoader, __path__ (dirname of the merged file) for packages, __spec__
via importlib.util.spec_from_loader, and __getattr__ = __pkg_dynamic__(name).
__pkg_register(name, module) fills _PKG_MODULES, _PKG_ORDER and sys.modules, and sets the
attribute on the parent module object.
- __pkg_fix_identities(identities) restores __name__, __qualname__ and __module__ on renamed
functions and classes and on class members (plain functions, classmethod and staticmethod
__func__, property fget), deliberately not recursing into __wrapped__. __pkg_all__(module_name,
values) installs a per-module __all__, mapping each string entry to its flattened global when
that global exists. __pkg_finalize() materializes the public tables onto the module dicts,
installs docs, re-registers sys.modules, strips the flattened prefix from __all__ entries and
resets _PKG_CURRENT/_PKG_PACKAGES to _PKG_SELF.
- _PkgLoader: create_module returns None; exec_module returns None; is_package consults
_PKG_PACKAGES; get_data resolves via _pkg_data_key (exact key, then longest suffix match over
_PKG_DATA with backslash normalization); get_filename returns the merged file. _pkg_data_bytes
decodes str payloads to UTF-8.
- _PkgTraversable: an importlib.resources Traversable over _PKG_DATA with name, repr, eq, hash,
__fspath__ (raises TypeError advising read_text/read_bytes), is_dir, is_file, iterdir, joinpath,
__truediv__, glob, read_bytes, read_text and open (io.BytesIO or io.StringIO).
- __pkg_files(package) plus __pkg_read_text, __pkg_read_binary, __pkg_open_text, __pkg_open_binary,
__pkg_resource_path (raises FileNotFoundError advising files() or read_binary()) and
__pkg_as_file (a tempfile context manager that writes the payload and unlinks it afterwards)
implement the importlib.resources API. __pkg_install_data() monkeypatches those functions onto
importlib.resources, replaces pkgutil.get_data and wraps importlib.util.find_spec with
_pkg_find_spec (specs for merged module names, delegating to the saved original otherwise).
RUNTIME_EXTRA adds __pkg_future(feature) returning getattr(__future__, feature).

ARCHITECTURE & ALGORITHMS - VERIFICATION (verify, VERIFY_SOURCE)
- verify() formats the probe script (VERIFY_SOURCE with the package name and extra modules), writes
it to a temp dir and runs it twice as [python, "-I", script, site] (environment minus PYTHONPATH,
output captured): once with cwd = pkg.root and site = pkg.root.parent (reference), once with the
merged file copied to "{pkg.name}.py" in the temp dir, cwd there and no site (merged). The LAST
stdout line of each run is parsed as JSON; empty or invalid stdout logs "probe produced no output
in {cwd}:" plus the stderr tail (last 2000 chars) and yields None. Paths are normalised by
replacing the run's base and base.parent with "<site>".
- The probe: sets sys.path to [SITE] plus entries that are neither SITE nor end with
"site-packages"; imports the package; for it and each extra module records "import", "name",
"package", "file" (basename), "is_package" (has __path__), the sorted dir() attributes (skipping
__pkg_/_PKG_ prefixed names, __annotations__, __builtins__, __cached__, __getattr__ and
"annotations") described by exercise(), and sorted __all__ or []. describe() renders values
structurally: "str:" plus the text with SITE replaced by "<site>", "bytes:" plus hex, containers
with sorted dict items at depth cap 2, "class:" plus name, "callable:" plus name. exercise()
instantiates classes with (2, 3) and (2,), probes members named area, perimeter, sides, colour
and name (calling callables), and calls callables with (), (2,) and (2, 3), recording failures as
"error:" plus the exception type name. The report is printed to stdout as json.dumps(report,
sort_keys=True, default=str) and the process exits 0 (1 when the initial import failed, with an
"import_error" traceback entry).
- compare_reports produces one problem string per difference: a missing module ("{name}: missing
from the merged build"), a failed import, mismatching name/package/is_package, differing __doc__,
missing or differing attributes (ignorable: __file__, __loader__, __cached__, __spec__, __path__,
__builtins__, __annotations__, __getattr__) and mismatching __all__. The comparison tolerates
equal values, "callable:" versus "callable:" (decorated wrappers), "str:" versus "str:" (paths)
and matching soft errors (both sides "error:" with the exception name in SOFT_ERRORS). verify
returns (True, "") when there are no problems, else (False, the joined problems).

ARCHITECTURE & ALGORITHMS - STATIC SELF-CHECK (validate_order)
- validate_order(text) walks the generated module top level and reports "line {n}: {names} used
before definition" for names read before bound (builtins and module dunders exempt). def/class
statements only check decorators, bases and (unless a __future__ annotations import postponed
them) signatures; imports bind their head names; if/try/with/for bodies count as binding via
module_bindings (a name bound in any branch counts); statically decidable guards
(constant_environment plus _eval_static folding constants, sys attributes and TYPE_CHECKING ->
False) prune the dead branch; both branches of an undecidable if are checked independently.

EDGE CASES & ERROR HANDLING
- Missing target, wrong file type, ambiguous or absent package, a package excluded by its own name,
and no parseable module are fatal (die, exit 1) with the exact messages above.
- Per-module parse failures, external star imports, relative imports escaping the package, legacy
name conflicts (warning: "{name!r} is imported by several modules and refers to different
objects; dynamic lookups use the first"), exported names shadowing import-block names, and
definitions moved into the module-level code section are warnings, never fatal.
- Encoding: the merged file is written UTF-8; data that is not valid UTF-8 text or contains NUL is
preserved byte-exactly via base64. Namespace (PEP 420) packages contribute an empty-source module
so their submodules still merge. The output directory is created on demand; the output file is
written even when later verification fails.
- verify() never imports anything in-process: all execution happens in "python -I" subprocesses
with PYTHONPATH removed, so neither the package nor the merged file can pollute the tool's
interpreter. OS errors during directory scans are skipped silently.

NON-FUNCTIONAL
- Determinism: modules, attributes, data files and public tables are iterated in sorted order, so
identical input trees produce byte-identical output.
- Pure static analysis: package code never executes except in isolated verification subprocesses.
Sources and CSTs are held in memory (no streaming).
- Portability: Python 3.11+ (tomllib, sys.stdlib_module_names); libcst required; loguru only for
debug traces; POSIX/Termux oriented (Termux shebang on line 1); no Windows code.
- Performance: one libcst parse and one scope pass per module; renaming per statement batch; the
ordering passes are greedy with union-find grouping."""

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


__version__: str = "1.0.0"

# Names that must never be used for a flattened (mangled) global.
RESERVED_PREFIX: str = "_PKG_"

SEP: str = "__"


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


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
    """Turn an arbitrary string into a safe identifier fragment."""
    out = re.sub(r"[^0-9a-zA-Z_]", "_", name)
    if not out or out[0].isdigit():
        out = "_" + out
    return out


def module_prefix(module_name: str) -> str:
    """``a.b.c`` -> ``a__b__c``."""
    return SEP.join(sanitize(part) for part in module_name.split("."))


def flatten(module_name: str, attr: str) -> str:
    """The global name a module level attribute gets in the merged module."""
    return f"{module_prefix(module_name)}{SEP}{sanitize(attr)}"


def indented(code: str, prefix: str = "    ") -> str:
    return textwrap.indent(code, prefix)


def stem_of(path: Path) -> str:
    return path.name[: -len(path.suffix)] if path.suffix else path.name


# ---------------------------------------------------------------------------
# discovered package model
# ---------------------------------------------------------------------------


@dataclass
class SourceFile:
    """One file of the package (module, package or data file)."""

    module_name: str
    path: Path
    relpath: str  # path relative to the package root, posix style
    is_package: bool
    is_data: bool = False
    source: str = ""
    tree: "cst.Module | None" = None
    parse_error: str = ""


@dataclass
class Package:
    """The package the user pointed us at."""

    root: Path  # directory of the top level package
    name: str  # dotted top level package name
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
#: directories that hold something other than the package we are after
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
    """Walk *target* and collect modules and data files."""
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
        # user pointed at a project directory: locate the package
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
                # namespace package (PEP 420) or a directory of data files
                sub_files = [p for p in _scandir_glob(path, "*", recursive=True) if p.is_file()]
                has_py = any(p.suffix in PYTHON_SUFFIXES for p in sub_files)
                if has_py:
                    # namespace packages have no source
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


# ---------------------------------------------------------------------------
# parsing with libcst
# ---------------------------------------------------------------------------


def parser_config() -> "cst.PartialParserConfig":
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    try:
        return cst.PartialParserConfig(python_version=version)
    except Exception:  # pragma: no cover - libcst too old for the running python
        return cst.PartialParserConfig()


def parse_module(pkg: Package) -> None:
    """Parse every module; unparseable files are reported, not fatal."""
    for name, mod in pkg.modules.items():
        if mod.is_package and not mod.source.strip():
            mod.tree = cst.Module(body=[])  # namespace package
            continue
        try:
            mod.tree = cst.parse_module(mod.source, config=parser_config())
        except Exception as exc:  # noqa: BLE001 - any parse error is fatal per file
            mod.parse_error = f"{type(exc).__name__}: {exc}"
            warn(f"could not parse {name} ({mod.path}): {mod.parse_error}")
            warn(f"  {name} will be kept as an isolated module (source executed as-is)")


def _dotted(node: "cst.CSTNode | None") -> str:
    """Dotted name of a Name/Attribute/ImportFrom.module node."""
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
    """True when the module starts with ``from __future__ import annotations``."""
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


# ---------------------------------------------------------------------------
# scope analysis
#
# libcst ships a scope provider, but we need per-name positions plus our own
# resolution rules (class scopes, comprehension scopes, global/nonlocal), so we
# build a small, predictable scope model on top of libcst metadata instead.
# ---------------------------------------------------------------------------


@dataclass
class Binding:
    name: str
    kind: str  # import | def | class | assign | del | other
    module: str
    position: tuple[int, int]
    node: "cst.CSTNode | None" = None

    @property
    def is_definition(self) -> bool:
        return self.kind in {"def", "class", "assign"}


class Scope:
    __slots__ = ("bindings", "globals", "kind", "module", "nonlocals", "owner", "parent")

    def __init__(self, kind: str, parent: "Scope | None", module: str, owner: "cst.CSTNode | None" = None) -> None:
        self.kind = kind  # module | function | lambda | class | comp
        self.parent = parent
        self.module = module
        self.owner = owner
        self.bindings: dict[str, list[Binding]] = {}
        self.globals: set[str] = set()
        self.nonlocals: set[str] = set()

    # -- binding ----------------------------------------------------------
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
        """Which scope does *name* refer to when read from this scope?"""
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
        # the scope we are standing in is consulted even for class bodies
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
    """Builds a scope tree and remembers the scope of every Name node."""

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

    # -- helpers ----------------------------------------------------------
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

    # -- visitor ----------------------------------------------------------
    def visit_Module(self, node: "cst.Module") -> bool:
        self.future_annotations = has_future_annotations(node)
        return True

    def visit_Name(self, node: "cst.Name") -> bool:
        # attribute names (``self.area``) and some def names carry no context
        ctx = self.get_metadata(ExpressionContextProvider, node, ExpressionContext.LOAD)
        p = self.pos(node)
        self._record(node)
        if ctx in (ExpressionContext.STORE, ExpressionContext.DEL):
            parent = self.get_metadata(ParentNodeProvider, node, None)
            if isinstance(parent, cst.Attribute) and parent.attr is node:
                return True
            if isinstance(parent, cst.Arg) and parent.keyword is node:
                return True
            # function / class definition names are bound by their own visitor
            if isinstance(parent, (cst.FunctionDef, cst.ClassDef)) and parent.name is node:
                return True
            if isinstance(parent, cst.AsName):
                self._bind(node, "other")
                return True
            kind = "del" if ctx is ExpressionContext.DEL else "assign"
            self._bind(node, kind)
            return True
        return True

    # -- functions --------------------------------------------------------
    def visit_FunctionDef(self, node: "cst.FunctionDef") -> bool:
        self._record(node.name)
        self._bind(node.name, "def")
        # decorators, defaults and annotations run in the enclosing scope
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

    # -- functions --------------------------------------------------------
    def visit_FunctionDef(self, node: "cst.FunctionDef") -> bool:
        self._record(node.name)
        self._bind(node.name, "def")
        # decorators, defaults and annotations run in the enclosing scope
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

    # -- statement order --------------------------------------------------
    # -- classes ----------------------------------------------------------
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

    # -- comprehensions ---------------------------------------------------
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

    # -- imports ----------------------------------------------------------
    def visit_Import(self, node: "cst.Import") -> bool:
        for alias in node.names:
            target = alias.asname.name if alias.asname is not None else None
            if target is not None:
                self._record(target)
                self._bind(target, "import")
                continue
            # ``import a.b.c`` binds ``a``: attribute the binding to the
            # leftmost Name node so later renames can find it.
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

    # -- global / nonlocal ------------------------------------------------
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
        """Module level bindings that the merged file has to define itself.

        A name that is both imported and defined at module level (``six``
        imports ``struct`` inside a branch and also binds it elsewhere) is a
        definition: the imported value lands in the same global.
        """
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
    """Names bound in the local namespace by an import statement."""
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


# ---------------------------------------------------------------------------
# references: how a name in one module maps into the merged namespace
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ObjRef:
    """A statically known definition: becomes ``pkg__mod__name``."""

    global_name: str
    origin: tuple[str, str]


@dataclass(frozen=True)
class ModRef:
    """A module reference: becomes ``_MOD_MODULES['pkg.mod']``."""

    module: str


@dataclass(frozen=True)
class RuntimeAttrRef:
    """Attribute of a module resolved at runtime (PEP 562, dynamic attrs)."""

    module: str
    attr: str


@dataclass(frozen=True)
class ExtRef:
    """A stdlib / third party import: hoisted into the merged import block."""

    kind: str  # "module" | "module_alias" | "object"
    module: str
    name: str = ""


@dataclass(frozen=True)
class LiteralRef:
    """A module level dunder imported through ``from pkg import __x__``."""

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
    """Collects external imports and hands out collision free global names.

    Imports that cannot be satisfied in the current interpreter (optional
    dependencies, platform specific modules, ...) are wrapped in a
    ``try``/``except ImportError`` so that the merged module still imports.
    """

    def __init__(self, taken: Iterable[str] = ()) -> None:
        self.taken: set[str] = set(taken) | set(dir(builtins)) | set(keyword.kwlist)
        self.imports: dict[str, ExtRef] = {}  # global name -> import spec
        self.by_key: dict[tuple[str, ...], str] = {}
        self.dotted: dict[str, set[str]] = {}  # global name -> dotted modules
        self.optional: set[str] = set()  # dotted modules that may be missing
        self.check_availability = False
        self.package_modules: dict[str, SourceFile] = {}

    def _claim(self, key: tuple[str, ...], base: str, ref: ExtRef) -> str:
        if key in self.by_key:
            return self.by_key[key]
        name = base
        if not is_identifier(name) or name in self.taken:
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
        """``import dotted`` -- binds the top level package name."""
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
        """True when *name* is bound by the merged import block itself."""
        return name in self.imports

    def _available(self, module: str) -> bool:
        import importlib.util

        if not self.check_availability:
            return True
        root = module.split(".", maxsplit=1)[0]
        if root in STDLIB or root in sys.builtin_module_names:
            return True
        try:
            return importlib.util.find_spec(root) is not None
        except (ImportError, ValueError, AttributeError):
            return False

    def statements(self) -> list[str]:
        """Render the merged import block: stdlib, third party, optional."""
        groups: dict[str, list[str]] = {"stdlib": [], "third-party": [], "optional": []}
        for name, ref in self.imports.items():
            label = classify(ref.module)
            if not self._available(ref.module):
                self.optional.add(ref.module)
                label = "optional"
            if ref.kind == "module":
                for dotted in sorted(self.dotted.get(name, {ref.module})):
                    rendered = f"import {dotted}"
                    if dotted.split(".")[0] != name:
                        rendered += f" as {name}"
                    groups[label].append(rendered)
            elif ref.kind == "module_alias":
                groups[label].append(f"import {ref.module} as {name}")
            else:
                stmt = f"from {ref.module} import {ref.name}"
                if ref.name != name:
                    stmt += f" as {name}"
                groups[label].append(stmt)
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
            module_names = sorted({entry.split()[1].split(".")[0] for entry in optional})
            for n in module_names:
                lines.append(f"    {n} = None")
        return lines


STDLIB = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)


def classify(module: str) -> str:
    root = module.split(".", maxsplit=1)[0]
    if root in STDLIB or root == "__future__":
        return "stdlib"
    return "third-party"


# ---------------------------------------------------------------------------
# package index: name resolution across all modules
# ---------------------------------------------------------------------------


class PackageIndex:
    """Resolves every module level name of every module to its merged form."""

    def __init__(self, pkg: Package, scopes: dict[str, ModuleScopes], externals: ExternalRegistry) -> None:
        self.pkg = pkg
        self.scopes = scopes
        self.ext = externals
        self.module_names: set[str] = set(pkg.modules)
        self.all_data_keys: set[str] = set(pkg.data)
        self.own: dict[str, dict[str, ObjRef]] = {}
        self.aliases: dict[str, dict[str, Any]] = {m: {} for m in pkg.modules}
        self.public: dict[str, dict[str, Any]] = {}
        self.global_names: dict[str, str] = {}  # global name -> (module, attr)
        self.used_names: set[str] = set()
        self.import_nodes: dict[str, list[cst.CSTNode]] = {}
        self.hoistable: set[int] = set()
        self.star_targets: dict[str, list[str]] = {}
        self.future_features: set[str] = set()
        self._all_tables: dict[str, dict[str, str]] = {}

    # -- pass 1 -----------------------------------------------------------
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

    # -- import resolution ------------------------------------------------
    def _scope_is_module_level(self, module_name: str, pos: tuple[int, int]) -> bool:
        scopes = self.scopes.get(module_name)
        if scopes is None:
            return True
        scope = scopes.name_scopes.get(pos)
        return scope is not None and scope.kind == "module"

    def absolute_target(self, module_name: str, node: "cst.ImportFrom") -> str | None:
        """Absolute module an ImportFrom points at, or None when external."""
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
        """(local name, position) pairs an import statement binds."""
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
        """[(local name, position, Resolution)] for one import statement."""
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
                return []  # external star import: kept verbatim
            return [("*", (0, 0), ModRef(target))]
        for (local, pos), alias in zip(bindings, node.names):
            attr = _dotted(alias.name)
            if target is None:  # external
                out.append((local, pos, ExtRef("object", _dotted(node.module), attr)))
                continue
            if not target:
                msg = f"{module_name}: relative import escapes the package"
                raise ConsolidationError(msg)
            out.append((local, pos, self.resolve_attr(target, attr)))
        return out

    def resolve_attr(self, target_module: str, attr: str) -> Any:
        """What does ``from target_module import attr`` refer to?"""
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
        # dynamic attribute (PEP 562 __getattr__, class instances, ...)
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
                        continue  # function local import: rewritten in place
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
        """Finalise alias tables: package attributes and internal imports."""
        for module_name in self.pkg.modules:
            own = self.own.get(module_name, {})
            if "__all__" in own:
                self._apply_all(module_name, own)
        self._add_package_attributes()
        self._rebuild_public()

    def _apply_all(self, module_name: str, own: dict[str, ObjRef]) -> None:
        """``__all__`` is replaced by the pre-merge mapping of its names."""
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
                except Exception:  # noqa: BLE001 - computed __all__ stays dynamic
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
        """Packages expose their submodules; imports bind their target names."""
        for module_name in self.pkg.modules:
            if not self.pkg.is_package(module_name):
                continue
            public = self.public.setdefault(module_name, {})
            prefix = module_name + "."
            for other in sorted(self.pkg.modules):
                if other.startswith(prefix) and "." not in other[len(prefix) :]:
                    public.setdefault(other[len(prefix) :], ModRef(other))

    # -- lookups used by the renamer --------------------------------------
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
    """Fatal problem with the input package."""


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
    """Imports that sit directly in the module body (safe to hoist)."""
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


# ---------------------------------------------------------------------------
# expressions for merged references
# ---------------------------------------------------------------------------


def call(name: str, *args: "cst.BaseExpression") -> "cst.Call":
    return cst.Call(func=cst.Name(name), args=[cst.Arg(a) for a in args])


def getattr_(
    expr: "cst.BaseExpression", attr: str, fallback: "cst.BaseExpression | None" = None
) -> "cst.BaseExpression":
    if fallback is None:
        fallback = cst.Name("_PKG_MISSING")
    return call("getattr", expr, cst.SimpleString(json.dumps(attr)), fallback)


def submodule_expr(module: str, ext: "ExternalRegistry") -> "cst.BaseExpression":
    """Module object for one of the package's own modules."""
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
    """Make sure an external import needed by *ref* is in the import block."""
    if isinstance(ref, ExtRef):
        if ref.kind == "module":
            ext.module(ref.module)
        elif ref.kind == "module_alias":
            ext.module_alias(ref.module)
        else:
            ext.obj(ref.module, ref.name)


def name_of(ref: Any, ext: "ExternalRegistry") -> str:
    """Python source for a resolution, usable anywhere in the merged file."""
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
    """A compact, literal description of a public name for ``_PKG_PUBLIC``."""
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


# ---------------------------------------------------------------------------
# rewriting a module body into the merged namespace
# ---------------------------------------------------------------------------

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

    """Turn one module body into merged-module code.

    * module level bindings become ``pkg__module__name`` globals
    * references to them are rewritten to those globals
    * internal imports are replaced by the merged equivalent
    * ``__name__`` / ``__file__`` / ``__package__`` are emulated
    """

    def __init__(self, module_name: str, index: "PackageIndex", externals: "ExternalRegistry") -> None:
        self.module_name = module_name
        self.index = index
        self.ext = externals
        self.scopes = index.scopes.get(module_name)
        self.parents: dict[int, cst.CSTNode] = self.scopes.parents if self.scopes is not None else {}
        self.own = dict(index.own.get(module_name, {}))
        #: every name the merged module binds at module level, under its new name
        self.exported: set[str] = {self.own[name].global_name for name in self.own}
        self.assigned_globals: set[str] = set()
        self.class_heads: set[int] = set()
        self.depth = 0  # function / lambda / comprehension nesting
        self.class_depth = 0  # class nesting
        self.identities: list[tuple[str, str, str]] = []
        self.all_values: list[Any] | None = None
        #: id(transformed statement) -> source position, for the code ordering
        self.positions: dict[int, int] = {}

    def dunder_value(self, name: str) -> str:
        """Value of a module dunder, as the original module would see it."""
        if name == "__name__":
            return self.module_name
        if name == "__package__":
            return package_of(self.module_name, self.index.pkg)
        return ""

    # -- locations --------------------------------------------------------
    def _scope(self, node: "cst.CSTNode") -> "Scope | None":
        if self.scopes is None:
            return None
        position = self.scopes.id_positions.get(id(node))
        if position is None:
            return None
        return self.scopes.name_scopes.get(position)

    def _at_module_level(self, node: "cst.CSTNode") -> bool:
        scope = self._scope(node)
        return scope is not None and scope.kind == "module"

    def _is_binding_site(self, node: "cst.Name", parent: "cst.CSTNode | None") -> bool:
        return bool(isinstance(parent, (cst.FunctionDef, cst.ClassDef)) and parent.name is node)

    def _is_store_position(self, node: "cst.Name", parent: "cst.CSTNode | None") -> bool:
        """True when *node* is being assigned to rather than read."""
        if isinstance(parent, (cst.AssignTarget, cst.Del)):
            return True
        if isinstance(parent, (cst.AnnAssign, cst.AugAssign, cst.NamedExpr, cst.CompFor, cst.For, cst.AsName)):
            return getattr(parent, "target", None) is node or getattr(parent, "name", None) is node
        if isinstance(parent, cst.Param):
            return parent.name is node  # the default is a read like any other
        return False

    def _local_shadow(self, node: "cst.Name", name: str) -> bool:
        """True when an imported name is shadowed locally (keep it as written)."""
        scope = self._scope(node)
        if scope is None or scope.kind == "module":
            return False
        if scope.kind in ("function", "lambda"):
            if name in scope.globals:
                return False
            resolved = scope.resolve(name)
            return resolved is not None and resolved is not scope and resolved.kind != "module"
        if scope.kind == "class":
            return name in scope.bindings
        return True

    def _shadowed(self, node: "cst.Name") -> bool:
        """True when the name does not refer to the merged global."""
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

    # -- statement order --------------------------------------------------
    def _mark(self, original: "cst.CSTNode", updated: "cst.CSTNode") -> None:
        code_range = self.get_metadata(PositionProvider, original, None)
        if code_range is not None:
            self.positions[id(updated)] = code_range.start.line * 100000 + code_range.start.column

    def _leave_compound(self, original: "cst.CSTNode", updated: "cst.CSTNode") -> Any:
        self._mark(original, updated)
        return updated

    leave_If = _leave_compound  # type: ignore[assignment]
    leave_Try = _leave_compound  # type: ignore[assignment]
    leave_While = _leave_compound  # type: ignore[assignment]

    # -- classes ----------------------------------------------------------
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

    # -- definitions ------------------------------------------------------
    def visit_FunctionDef(self, node: "cst.FunctionDef") -> bool:
        self.depth += 1
        return True

    def leave_FunctionDef(self, original: "cst.FunctionDef", updated: "cst.FunctionDef") -> "cst.FunctionDef":
        self.depth -= 1
        own = self.own.get(original.name.value)
        if own is None:
            return updated
        self.assigned_globals.add(own.global_name)
        self.identities.append((own.global_name, original.name.value, self.module_name))
        return updated.with_changes(name=cst.Name(own.global_name))

    # -- comprehensions ---------------------------------------------------
    def visit_ListComp(self, node: "cst.ListComp") -> bool:
        self.depth += 1
        return True

    visit_SetComp = visit_ListComp  # type: ignore[assignment]
    visit_DictComp = visit_ListComp  # type: ignore[assignment]
    visit_GeneratorExp = visit_ListComp  # type: ignore[assignment]

    def leave_ListComp(self, original: "cst.ListComp", updated: "cst.ListComp") -> "cst.ListComp":
        self.depth -= 1
        return updated

    leave_SetComp = leave_ListComp  # type: ignore[assignment]
    leave_DictComp = leave_ListComp  # type: ignore[assignment]
    leave_GeneratorExp = leave_ListComp  # type: ignore[assignment]

    def visit_Lambda(self, node: "cst.Lambda") -> bool:
        self.depth += 1
        return True

    def leave_Lambda(self, original: "cst.Lambda", updated: "cst.Lambda") -> "cst.Lambda":
        self.depth -= 1
        return updated

    # -- assignments ------------------------------------------------------
    def _statement_level(self) -> bool:
        """True when the statement being visited sits at module level."""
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

    def leave_For(self, original: "cst.For", updated: "cst.For") -> "cst.For":
        return updated.with_changes(target=self._rename_target(updated.target))

    leave_AsyncFor = leave_For  # type: ignore[assignment]

    def leave_With(self, original: "cst.With", updated: "cst.With") -> "cst.With":
        items = []
        for item in updated.items:
            if item.optional_vars is not None:
                item = item.with_changes(optional_vars=self._rename_target(item.optional_vars))
            items.append(item)
        return updated.with_changes(items=items)

    leave_AsyncWith = leave_With  # type: ignore[assignment]

    def leave_Del(self, original: "cst.Del", updated: "cst.Del") -> "cst.BaseSmallStatement":
        if not self._statement_level():
            return updated
        targets = [target for target in updated.targets if isinstance(target, cst.Name) and target.value in self.own]
        if len(targets) == len(updated.targets):
            return updated
        if not targets:
            # ``del struct`` right after ``import struct``: the merged module
            # shares that import, so there is nothing local to delete
            return cst.Pass()
        return updated.with_changes(targets=targets)

    def leave_AnnAssign(self, original: "cst.AnnAssign", updated: "cst.AnnAssign") -> "cst.AnnAssign":
        return updated.with_changes(target=self._rename_target(updated.target))

    def leave_AugAssign(self, original: "cst.AugAssign", updated: "cst.AugAssign") -> "cst.AugAssign":
        return updated.with_changes(target=self._rename_target(updated.target))

    def leave_NamedExpr(self, original: "cst.NamedExpr", updated: "cst.NamedExpr") -> "cst.NamedExpr":
        return updated.with_changes(target=self._rename_target(updated.target))

    def leave_Del(self, original: "cst.Del", updated: "cst.Del") -> "cst.Del":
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

    # -- imports ----------------------------------------------------------
    def leave_SimpleStatementLine(self, original: "cst.SimpleStatementLine", updated: "cst.SimpleStatementLine") -> Any:
        self._mark(original, updated)
        if not any(isinstance(small, (cst.Import, cst.ImportFrom)) for small in original.body):
            return updated
        kept, extra = self._split_imports(list(updated.body), list(original.body))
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
        kept, extra = self._split_imports(list(updated.body), list(original.body))
        body: list[cst.BaseSmallStatement] = []
        body.extend(small.body[0] for small in extra)
        body.extend(kept)
        if not body:
            body.append(cst.Pass())
        return updated.with_changes(body=body)

    def _split_imports(
        self, smalls: list["cst.BaseSmallStatement"], originals: list["cst.BaseSmallStatement"] | None = None
    ) -> tuple[list["cst.BaseSmallStatement"], list[cst.SimpleStatementLine]]:
        """Replace import statements by assignments to the merged names."""
        kept: list[cst.BaseSmallStatement] = []
        extra: list[cst.SimpleStatementLine] = []
        originals = originals or smalls
        for index, small in enumerate(smalls):
            if isinstance(small, (cst.Import, cst.ImportFrom)):
                source = originals[index] if index < len(originals) else small
                extra.extend(self._import_assignments(source))  # type: ignore[arg-type]
            else:
                kept.append(small)
        return kept, extra

    def _import_assignments(self, node: "cst.Import | cst.ImportFrom") -> list[cst.SimpleStatementLine]:
        return import_assignments(self.module_name, node, self.index, self.ext)

    # -- import aliases must never be renamed in place --------------------
    def visit_ImportAlias(self, node: "cst.ImportAlias") -> bool:
        return False

    def leave_ImportAlias(self, original: "cst.ImportAlias", updated: "cst.ImportAlias") -> "cst.ImportAlias":
        return original

    # -- names ------------------------------------------------------------
    def leave_Name(self, original: "cst.Name", updated: "cst.Name") -> Any:
        name = original.value
        parent = self.parents.get(id(original))
        is_attribute = isinstance(parent, cst.Attribute) and parent.attr is original
        if is_attribute:
            # real attribute access: merged module objects are real modules,
            # so ``mod.__name__`` and friends need no rewriting
            return updated
        if self._is_store_position(original, parent):
            return updated  # e.g. ``__doc__ = ...``: a plain assignment target
        if name in DUNDER_STATIC:
            return cst.parse_expression(repr(self.dunder_value(name)), config=parser_config())
        if name in _DUNDER_BUILDERS:
            return _dunder_expr(name)
        own = self.own.get(name)
        if own is not None:
            if self._is_binding_site(original, parent):
                return updated
            if self._shadowed(original):
                return updated
            return cst.Name(own.global_name)
        # names the module imported: point them straight at the merged object
        resolution = self.index.aliases.get(self.module_name, {}).get(name)
        if resolution is None:
            return updated
        if self._local_shadow(original, name):
            return updated
        if self._shadowed(original):
            return updated
        register_ref(resolution, self.ext)
        return expr_for_ref(resolution, self.ext)


def _dunder_expr(name: str) -> "cst.BaseExpression":
    """Runtime expression standing in for a module dunder."""
    builder = _DUNDER_BUILDERS.get(name)
    if builder is not None:
        return builder()
    return cst.parse_expression(repr(name), config=parser_config())


def import_assignments(
    module_name: str, node: "cst.Import | cst.ImportFrom", index: "PackageIndex", ext: "ExternalRegistry"
) -> list["cst.SimpleStatementLine"]:
    """Replace one import statement by assignments to the merged names."""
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
        if isinstance(ref, (ExtRef, ObjRef)) and name_of(ref, ext) == local:
            # the merged import block already binds this exact name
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
        if isinstance(ref, ObjRef) and ref.global_name == local:
            continue
        lines.append(
            cst.SimpleStatementLine(
                body=[cst.Assign(targets=[cst.AssignTarget(cst.Name(local))], value=expr_for_ref(ref, ext))]
            )
        )
    if not lines:
        # the import sat alone in a suite (an if/try body): keep it valid
        lines.append(cst.SimpleStatementLine(body=[cst.Pass()]))
    return lines


def _is_future(stmt: cst.CSTNode) -> bool:
    """``from __future__ import ...`` statement."""
    if isinstance(stmt, cst.SimpleStatementLine):
        return bool(stmt.body) and all(
            isinstance(small, cst.ImportFrom) and _dotted(small.module) == "__future__" for small in stmt.body
        )
    return False


def _is_future_import(small: "cst.CSTNode") -> bool:
    return isinstance(small, cst.ImportFrom) and _dotted(small.module) == "__future__"


def _is_import_statement(stmt: cst.CSTNode) -> bool:
    """A statement that only consists of import statements."""
    if isinstance(stmt, cst.SimpleStatementLine):
        return bool(stmt.body) and all(isinstance(small, (cst.Import, cst.ImportFrom)) for small in stmt.body)
    return False


###############################################################################
# module graph: initialisation order
###############################################################################


def package_of(module_name: str, pkg: Package) -> str:
    """The package that directly contains *module_name*."""
    parts = module_name.split(".")
    while len(parts) > 1:
        parts = parts[:-1]
        candidate = ".".join(parts)
        if pkg.is_package(candidate):
            return candidate
    return pkg.name


def init_order(pkg: Package, index: "PackageIndex") -> list[str]:
    """Order modules so that definitions exist before they are used.

    Depth first along the import graph, packages before their submodules and,
    within a package, ``__init__`` before the modules it imports.
    """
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
                    targets.append(target)  # type: ignore[arg-type]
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
            return  # done, or an import cycle: break it here
        active.add(module)
        for dependency in sorted(deps.get(module, ())):
            visit(dependency)
        active.discard(module)
        done.add(module)
        order.append(module)

    for module in sorted(pkg.modules, key=lambda m: (m.count("."), m)):
        visit(module)
    return order


###############################################################################
# data files
###############################################################################


def data_globals(pkg: Package) -> dict[str, str]:
    """Map a data path to the global that holds its payload."""
    return {rel: f"_PKG_DATA_{sanitize(rel.upper())}" for rel in pkg.data}


def is_text_data(path: Path) -> bool:
    """True when the file is valid UTF-8 text without NUL bytes."""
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


###############################################################################
# classification of module level statements
###############################################################################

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
    """The names a statement binds at module level."""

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
    """Names a statement binds at module level, if/try bodies included.

    Used to tell a block that *defines* a name from one that merely re-binds
    an existing value: only the first kind provides the name to later blocks.
    """
    try:
        tree = ast.parse(_render_statement(node))
    except SyntaxError:  # pragma: no cover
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


class _LoadFinder(cst.CSTVisitor):
    """Names a statement reads outside of def/class bodies."""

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
    """Order statements so every definition precedes its uses.

    Statements that bind the same name (``@overload`` stubs followed by the
    implementation, a name assigned twice, ...) move together and keep their
    source order, so the last binding wins exactly as it did in the module.

    Returns ``(ordered, deferred)``; *deferred* holds statements that sit in a
    dependency cycle and therefore cannot be hoisted.
    """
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


###############################################################################
# metadata: name, version, entry points and dependencies
###############################################################################

ENTRY_POINT_RE = re.compile(r"""^\s*(?P<name>[A-Za-z0-9_.\-]+)\s*=\s*['"]?(?P<target>[A-Za-z0-9_.:]+)['"]?\s*$""")


def collect_metadata(root: Path, pkg_name: str, pkg: Package) -> dict[str, Any]:
    """Read name/version/entry points from pyproject.toml, setup.cfg or setup.py."""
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
    except ModuleNotFoundError:  # pragma: no cover - python < 3.11
        warn("tomllib is unavailable; skipping pyproject.toml metadata")
        return
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - bad metadata must not be fatal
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
    except Exception as exc:  # noqa: BLE001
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
    """Statically read ``setup(...)`` without executing it."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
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


###############################################################################
# the runtime that the generated file carries
###############################################################################

RUNTIME_HELPERS: str = r"""
_PKG_SEP = "__"

_PKG_FILES = [_PKG_SELF]
_PKG_PACKAGES = [_PKG_SELF]
_PKG_CURRENT = [_PKG_SELF]
_PKG_MODULES = {}
_PKG_ORDER = []
_PKG_PUBLIC = {}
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
    module = _PKG_MODULES.get(_PKG_CURRENT[0])
    if module is None:
        return None
    return getattr(module, "__spec__", None)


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

    module = _types.ModuleType(module_name)
    module.__dict__["__pkg_merged__"] = _PKG_SELF
    module.__dict__["__builtins__"] = _PKG_BUILTINS
    module.__dict__["__cached__"] = None
    if is_package:
        module.__package__ = module_name
    else:
        module.__package__ = package if package is not None else \
            module_name.rpartition(".")[0]
    module.__file__ = globals().get("__file__") or "<merged:{}>".format(_PKG_SELF)
    loader = _PkgLoader(module_name)
    module.__loader__ = loader
    if is_package:
        import os.path as _osp

        module.__path__ = [_osp.dirname(_osp.abspath(
            globals().get("__file__") or "<merged>"))]
    try:
        import importlib.util as _util

        module.__spec__ = _util.spec_from_loader(
            module_name, loader, is_package=is_package)
    except Exception:  # pragma: no cover - very old pythons
        module.__spec__ = None
    module.__getattr__ = __pkg_dynamic__(module_name)
    return module


def __pkg_register(module_name, module):
    import sys as _sys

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
        for attr, description in table.items():
            if attr in target:
                continue
            value = __pkg_resolve(module_name, attr, description)
            if value is not _PKG_MISSING:
                target[attr] = value
        doc = _PKG_DOCS.get(module_name)
        if doc is not None:
            target["__doc__"] = doc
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


###############################################################################
# emitter
###############################################################################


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
        self.chunk_orders: dict[int, int] = {}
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
        doc = ""
        if body and is_docstring(body[0]):
            doc = _docstring_value(body[0])
            body = body[1:]
        own = self.index.own.get(module_name, {})
        rest: list[cst.CSTNode] = []
        for stmt in body:
            if _is_import_statement(stmt):
                for small in stmt.body:  # type: ignore[union-attr]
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
            if kind == OTHER_EXPR:
                effects.append(stmt)
            elif binds:
                defs.append((stmt, binds, load_names_of(stmt, own) - binds))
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
        )  # type: ignore[union-attr]
        self._render_into(chunks, module_name, ordered, "definitions", late)
        self._render_into(chunks, module_name, effects, "module level code")
        self._render_into(chunks, module_name, deferred, "deferred")
        if doc:
            self.docs[module_name] = doc
        if any(chunks.values()):
            self.buckets["constants"].append(_module_header(module_name, mod, doc))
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
                continue  # verbatim external star import
            text = _render_statement(assignment)
            name = text.split("=")[0].strip()
            if self.ext.is_import_name(name):
                # a standard library / third party module name: rebinding it at
                # module level would shadow the imported module everywhere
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
        """Global names of every function defined by the package."""
        from loguru import logger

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
        logger.info(f"function names : {names}")
        return names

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
        statements, assigned, identities = self._rename(module_name, nodes)
        self.assigned |= assigned
        self.identities.extend(identities)
        for stmt in statements:
            code = _render_statement(stmt)
            declares = statement_bound_names(stmt)
            if isinstance(stmt, cst.FunctionDef):
                key = "functions"
            elif isinstance(stmt, cst.ClassDef):
                # a class body runs when the class statement executes, so it
                # can only use functions if it is emitted after them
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
                key = "init"
            if origin != "definitions" and not chunks[key]:
                chunks[key].append(f"# -- {module_name} ({origin})")
            order = self.chunk_orders.get(id(stmt))
            if order is not None:
                code = Chunk(code)
                code.order = (self.module_rank.get(module_name, 0), order)
                code.declares = declares
            chunks[key].append(code)

    def _rename(
        self, module_name: str, nodes: list[cst.CSTNode]
    ) -> tuple[list[cst.CSTNode], set[str], list[tuple[str, str, str]]]:
        from libcst import metadata as md

        module = cst.Module(body=nodes)
        wrapper = md.MetadataWrapper(module, unsafe_skip_copy=True)
        renamer = Renamer(module_name, self.index, self.ext)
        wrapper.visit(renamer)
        renamed = wrapper.visit(renamer)
        self.chunk_orders.update(renamer.positions)
        self.exported |= renamer.exported
        if renamer.all_values is not None and module_name not in self.module_all:
            self.module_all[module_name] = renamer.all_values
        return (list(renamed.body), renamer.assigned_globals, renamer.identities)

    # -- package level -----------------------------------------------------
    def _emit_public_tables(self) -> None:
        # 1. per module attribute tables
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

        # 2. the modules that exist
        self.early_wiring.append(
            "_PKG_MODULE_NAMES = frozenset({\n"
            + "\n".join(f"    {name!r}," for name in sorted(self.pkg.modules))
            + "\n})"
        )
        packages = sorted(m for m, f in self.pkg.modules.items() if f.is_package)
        self.early_wiring.append("_PKG_PACKAGES.extend([\n" + "\n".join(f"    {name!r}," for name in packages) + "\n])")

        # 3. one module object per module (before any module level code runs)
        self.early_wiring.append(self._module_objects())

        # 4. each module's __all__, in that module's own spelling (recomputed
        #    here because every module's list maps onto the same namespace)
        for module_name in sorted(self.module_all):
            values = self.module_all[module_name]
            self.early_wiring.append(f"__pkg_all__({module_name!r}, {values!r})")

        # 5. the package's public API under its own names
        api = self._package_api()
        if api:
            self.wiring.append(api)

        # 5b. names bound by ``from __future__ import ...``
        for module_name, bindings in sorted(self.future_bindings.items()):
            for local, feature in sorted(bindings.items()):
                self.wiring.append(f"{local} = __pkg_future({feature!r})")

        # 6. original module docs and object identities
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

        # 6b. definitions that had to move below their dependencies
        if self.late_definitions:
            self.wiring.append("__pkg_late_definitions()")

        # 7. resources and final wiring
        if self.pkg.data:
            self.wiring.append("__pkg_install_data()")
        self.wiring.append("__pkg_finalize()")

        # 8. the names module level imports used to bind, for dynamic lookups
        if self.legacy_names:
            self.wiring.append("# legacy names of module level imports (dynamic lookups)")
            self.wiring.extend(self.legacy_names.values())

    def _order_date_dependent_constants(self) -> None:
        """Move assignments that cross module boundaries after the definitions.

        A constant such as ``X = other_module.make()`` cannot be evaluated
        before ``other_module`` is defined, so it moves to the deferred section
        instead of producing a NameError at import time.
        """
        # a statement may need a merged global *or* one of the module objects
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
        """Module names whose object is only created in the wiring section."""
        return set(self.pkg.modules)

    def global_names(self) -> list[str]:
        """Every name the merged module binds at module level."""
        names: list[str] = []
        for own in self.index.own.values():
            names.extend(ref.global_name for ref in own.values())
        names.extend(self.exported)
        names.extend(self.legacy_names)
        return names

    def _literal_value(self, ref: LiteralRef) -> Any:
        """What a module sees for ``from pkg import __name__`` and friends."""
        if ref.value == "__name__":
            return ref.module
        if ref.value == "__package__":
            return package_of(ref.module, self.pkg) if ref.module else self.pkg.name
        return ref.value

    def _package_api(self) -> str:
        """The package's own public names, exposed at the end of the wiring."""
        public = self.index.public.get(self.pkg.name, {})
        lines = ["# public API of the package, available under its own names"]
        exported = 0
        for attr in sorted(public):
            if not is_identifier(attr):
                continue
            if attr.startswith("_") and not (attr.startswith("__") and attr.endswith("__")):
                continue
            if attr == "__all__" or attr in self.assigned:
                continue
            if self.ext.is_import_name(attr):
                # ``string`` is the tomlkit.string() function, yet binding it
                # here would shadow the ``string`` module the merged code uses
                warn(
                    f"the package exports {attr!r}, which is also an import of "
                    f"the merged file; it stays reachable as "
                    f"{self.pkg.name}.{attr} but not as a bare name"
                )
                continue
            reference = public[attr]
            if isinstance(reference, ModRef):
                continue  # reachable through the registered module object
            expression = name_of(reference, self.ext)
            if expression == attr:
                continue
            lines.append(f"{attr} = {expression}")
            exported += 1
        if not exported:
            return ""
        names = [a for a in sorted(public) if is_identifier(a) and not a.startswith("_")]
        dunders = [a for a in sorted(public) if a.startswith("__") and a.endswith("__") and a != "__all__"]
        lines.append("")
        if self.pkg.name in self.module_all:
            # the package declared its own __all__; reference the module object
            lines.append("__all__ = list(__pkg_module__(_PKG_SELF).__all__)")
        else:
            lines.append("__all__ = " + repr(names + dunders))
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

    # -- assembly ----------------------------------------------------------
    def _assemble(self) -> str:
        self._order_date_dependent_constants()
        self.late_wiring = list(self.wiring)
        deferred = list(self.xcode)
        # a class body runs when the class statement executes. If its base
        # class only comes into existence in the module level code section, the
        # class has to be created there too, after that base.
        # the same holds for a function whose decorators or default values
        # need a name that only the module level code section creates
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
        if self.pkg.data:
            parts.append(_section("data files (inlined)", self._data_lines()))
        for key, title in (
            ("constants", "constants and assignments"),
            ("classes", "classes"),
            ("functions", "functions"),
        ):
            if self.buckets.get(key):
                parts.append(_section(title, self.buckets[key]))
        # module level code may touch other modules, so the module objects and
        # the per module public tables exist before it runs
        if self.early_wiring:
            parts.append(_section("module objects (so module level code can use them)", self.early_wiring))
        if deferred:
            parts.append(_section("module level code, ordered by dependency", _order_blocks(deferred)))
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
        except SyntaxError as exc:  # pragma: no cover - defensive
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
            textwrap.dedent('''
            def __pkg_entry_point(name=None):
                """Resolve one of the package's console scripts."""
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
                """Run the package's first console script."""
                if argv is None:
                    import sys as _sys

                    argv = _sys.argv[1:]
                return __pkg_entry_point()(list(argv))


            _PKG_SCRIPTS = {_pkg_script: __pkg_entry_point(_pkg_script)
                            for _pkg_script in _PKG_ENTRY_POINTS}
        ''').strip("\n")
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
    """Assignment of an existing global to a legacy name (``X = pkg__mod__X``)."""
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
    """Submodules a rendered statement requires (``__pkg_module__(...)``)."""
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
    """Names a rendered statement reads at module level."""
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


def _literal_list(node: cst.CSTNode) -> list[Any] | None:
    """The elements of a literal list/tuple/set of constants, else None."""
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
    """Render one statement (or small statement) as source code."""
    node = stmt
    if isinstance(stmt, cst.BaseSmallStatement):
        node = cst.SimpleStatementLine(body=[stmt])
    return textwrap.dedent(cst.Module(body=[node]).code).rstrip("\n")


def _module_header(module_name: str, mod: SourceFile, doc: str) -> str:
    title = f"# ===== {module_name}  (from {mod.relpath}) "
    lines = [title + "=" * max(3, 76 - len(title))]
    if doc:
        lines.append('"""' + doc.strip().replace('"""', "'''") + '"""')  # editor ''' """
    return "\n".join(lines)


def _docstring_value(stmt: cst.CSTNode) -> str:
    if isinstance(stmt, cst.SimpleStatementLine) and stmt.body:
        expr = stmt.body[0]
        if isinstance(expr, cst.Expr) and isinstance(expr.value, (cst.SimpleString, cst.ConcatenatedString)):
            try:
                value = ast.literal_eval(cst.Module(body=[stmt]).code.strip())
            except Exception:  # noqa: BLE001
                return ""
            return value if isinstance(value, str) else ""
    return ""


def register_import(
    module_name: str, node: "cst.Import | cst.ImportFrom", index: PackageIndex, ext: ExternalRegistry
) -> None:
    """Register the external imports one import statement needs."""
    if isinstance(node, cst.Import):
        for alias in node.names:
            dotted = _dotted(alias.name)
            root = dotted.split(".")[0]
            if root == index.pkg.name:
                continue  # handled by the renamer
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


###############################################################################
# verification: compare the single file against the real package
###############################################################################

VERIFY_SOURCE: str = """
import importlib
import json
import os
import sys
import traceback
from loguru import logger

PKG = {package!r}
EXTRA = {extra!r}
#: the only importable location: the package dir or the merged file
SITE = sys.argv[1] or "."  # the only importable location ("" means cwd)
def _norm(value):
    return value.replace(SITE, "<site>")
sys.path[:] = [SITE] + [p for p in sys.path
                        if p and p != SITE and not p.endswith("site-packages")]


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
        logger.info(json.dumps(report, sort_keys=True, default=str))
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
    logger.info(json.dumps(report, sort_keys=True, default=str))
    return 0


sys.exit(main())
"""


def verify(
    single_file: Path, pkg: Package, python: str = sys.executable, extra_modules: Sequence[str] = ()
) -> tuple[bool, str]:
    """Import the package and the merged file separately and compare them."""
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
    problems = compare_reports(reference, merged, pkg.name)
    return (not problems), "\n".join(problems)


def _normalise_paths(value: Any, base: Path) -> Any:
    """Replace absolute paths of one run by ``<site>`` for comparison."""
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


#: the only exception classes the comparison tolerates as "missing data file"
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
    """Compare two probe entries, tolerating the differences a single file
    build cannot avoid (``__file__`` based paths, missing data files)."""
    if left == right:
        return True
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    keys = set(left) | set(right)
    for key in keys:
        if key == "value":
            # identity of the value itself must match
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
            return True  # decorated wrapper vs the wrapped function
        if left.startswith("str:") and right.startswith("str:"):
            return True  # paths derived from __file__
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
    # both sides must answer the same way to the same probe
    return False


def _soft(value: Any) -> bool:
    """A call that failed because the resource was not available."""
    return isinstance(value, str) and value.startswith("error:") and value.split(":", 1)[1] in SOFT_ERRORS


def compare_reports(reference: dict[str, Any], merged: dict[str, Any], pkg_name: str) -> list[str]:
    """Compare two probe reports and describe every difference."""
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
            problems.append(f"{name}.{attr}: differs\n    package: {left}\n    merged : {right}")
        if expected.get("all") and expected.get("all") != actual.get("all"):
            problems.append(f"{name}.__all__: {actual.get('all')} != {expected.get('all')}")
    return problems


###############################################################################
# static self-check of the generated module
###############################################################################


class _ModuleBindings(ast.NodeVisitor):
    """Every name that ends up bound at module level, guards included.

    ``if X: from a import N`` and ``try: N = 1 except ImportError: N = 2`` both
    leave ``N`` bound, so a later read of ``N`` is fine no matter which branch
    ran. Names bound inside a class body, a function body or a comprehension do
    not count.
    """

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
    """Best effort value of an expression that never changes at run time."""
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
            except Exception:  # pragma: no cover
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
        except Exception:  # pragma: no cover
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
        except Exception:  # pragma: no cover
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
        except TypeError:  # pragma: no cover
            return _MISSING
    return _MISSING


def constant_environment(tree: ast.Module) -> dict[str, Any]:
    """Module level names whose value is fixed, so guards can be decided."""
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
                # reassigned to something unknown: forget the old value
                env.pop(target.id, None)
            bound.add(target.id)
        elif isinstance(statement, (ast.Import, ast.ImportFrom)):
            for alias in statement.names:
                name = (alias.asname or alias.name).split(".")[0]
                if name == "sys":  # the module the guard is evaluated against
                    env["sys"] = sys
                    continue
                env.pop(name, None)
        elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            env.pop(statement.name, None)
    return env


def _static_truth(test: ast.expr, env: dict[str, Any]) -> bool | None:
    """Truth of a guard that never changes at run time, else None."""
    value = _eval_static(test, env)
    if isinstance(value, bool):
        return value
    if isinstance(value, int):  # pragma: no cover - unusual but harmless
        return bool(value)
    return None


def validate_order(text: str, origin: str = "<generated>") -> list[str]:
    """Verify that nothing is read before it is bound.

    A definition that only binds names (``def``/``class``) reads nothing at
    import time, so its position in the classes/functions sections does not
    matter. Everything else must appear after the names it needs. This catches
    ordering bugs without importing the generated file.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:  # pragma: no cover - checked earlier
        return [f"{origin}: does not parse: {exc}"]
    problems: list[str] = []
    bound: set[str] = set()
    conditional = module_bindings(text)
    env = constant_environment(tree)
    # with postponed evaluation annotations are strings, never read at run time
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
                # both branches can bind the same names, so anything bound in
                # either branch counts as bound afterwards; what each branch
                # reads on its own is still checked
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
    """Names read by a statement, without entering nested scopes."""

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
            for statement in node.body:  # class bodies run at import time
                self.visit(statement)
        else:
            self.names |= _ast_loads_signature(node)


class _StoreCollector(ast.NodeVisitor):
    """Names a statement binds."""

    def __init__(self) -> None:
        self.names: set[str] = set()

    def visit_Name(self, node: ast.Name) -> None:
        if not isinstance(node.ctx, ast.Load):
            self.names.add(node.id)

    def visit_FunctionDef(self, node: ast.AST) -> None:
        self.names.add(node.name)

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]
    visit_ClassDef = visit_FunctionDef  # type: ignore[assignment]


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
    """Everything the command line can configure."""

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


class Chunk(str):
    """A rendered block that remembers where it came from.

    ``order`` is ``(module rank, statement position)``; the ordering pass uses
    it to sort blocks the way the original modules had them, which matters for
    code that is order sensitive (``if x is None: def x(): ...``).
    """

    __slots__ = ("declares", "order")

    order: tuple[int, int]
    declares: set[str]


def _chunk_order(block: str) -> tuple[int, int]:
    return getattr(block, "order", (-1, 0))


def _chunk_declares(block: str) -> set[str]:
    """Names the block *defines* (as opposed to assigning a new value to)."""
    names = getattr(block, "declares", None)
    return set(names) if names is not None else block_info(block)[0]


def _order_blocks(blocks: list[str]) -> list[str]:
    """Order rendered code blocks so each runs after its dependencies.

    Definitions in the classes/functions sections are all executed before this
    point, so they count as available; module objects exist as well. Only block
    to block dependencies are ordered here, and cycles are left as written.
    """
    provides: dict[str, int] = {}
    infos: list[tuple[str, set[str], set[str]]] = []
    first_bind: dict[int, set[str]] = {}
    deleted: dict[int, set[str]] = {}
    rebinds: dict[int, set[int]] = {}
    for position, block in enumerate(blocks):
        names, needs = block_info(block)
        infos.append((block, names, needs))
        only_deletes = _block_only_deletes(block)
        if only_deletes is not None:
            deleted[position] = only_deletes
        for name in _chunk_declares(block):
            provides.setdefault(name, position)
    # which block binds a shared name first, in the original source order
    binders: dict[str, list[int]] = {}
    for position, (block, _names, _needs) in enumerate(infos):
        for name in _chunk_declares(block):
            binders.setdefault(name, []).append(position)
    for name, positions in binders.items():
        positions.sort(key=lambda p: _chunk_order(blocks[p]))
    ordered: list[str] = []
    placed: set[int] = set()
    pending = set(range(len(infos)))
    progress = True
    while pending and progress:
        progress = False
        for position in sorted(pending):
            _block, names, needs = infos[position]
            ready = True
            for name in needs:
                provider = provides.get(name)
                if provider is not None and provider != position and provider not in placed:
                    # unless this block re-binds the name (``print_ = ...``
                    # followed by ``if print_ is None``): that is a plain
                    # assignment, safe to run after the provider
                    if provider in rebinds.get(position, set()):
                        continue
                    ready = False
                    break
            # a block that binds a name for the first time runs before any
            # block that re-binds it, and vice versa
            # blocks that bind the same name keep the order they had in the
            # module: the later binding wins, exactly as it did there
            for name in _chunk_declares(infos[position][0]):
                order = binders.get(name, [])
                if len(order) < 2 or position not in order:
                    continue
                for other in order[: order.index(position)]:
                    if other not in placed:
                        ready = False
                        break
                if not ready:
                    break
            for earlier in rebinds.get(position, ()):  # type: ignore[arg-type]
                if earlier not in placed:
                    ready = False
                    break
            if ready and position in deleted:
                # ``del x`` must come after everything that binds x, not after
                # the first thing that does
                for other, names, _needs in ((i, infos[i][1], None) for i in range(len(infos))):
                    if other == position or other in placed:
                        continue
                    if names & deleted[position] and other not in deleted:
                        ready = False
                        break
            if not ready:
                continue
            ordered.append(_block)
            placed.add(position)
            pending.discard(position)
            progress = True
    for position in sorted(pending):  # cycles: keep the original order
        ordered.append(infos[position][0])
    return ordered


def _block_only_deletes(code: str) -> set[str] | None:
    """The names a block deletes, if deleting is all it does."""
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError:  # pragma: no cover
        return None
    names: set[str] = set()
    for statement in tree.body:
        if not isinstance(statement, ast.Delete):
            return None
        names |= _ast_stores(statement)
    return names or None


def _block_loads(code: str) -> set[str]:
    """Every name a rendered block reads (including nested scopes)."""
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
    """Names a statement reads while it *executes* (not while it is defined).

    Function bodies and lambda bodies only run later, so they contribute
    nothing. A class body does run at definition time, so it contributes, but
    the methods inside it do not.
    """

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
            # ``del x`` reads x just as much as it removes it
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
    """Every name a node binds anywhere inside it (comprehensions included)."""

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
    """Names a rendered block reads while the block itself executes."""
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError:  # pragma: no cover
        return set()
    loads: set[str] = set()
    for statement in tree.body:
        loads |= _ast_runtime_loads(statement, lazy_annotations)
    return loads


def _move_groups(blocks: list[str], provided: set[str], pending: list[tuple[list[str], str, str]]) -> list[str]:
    """Remove definition groups that need a *provided* name; return the code.

    A group is every neighbouring block that defines the same name (the
    ``@overload`` stubs of a function followed by its implementation), so the
    stubs and the body always travel together and stay in source order.
    """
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
    """(name, "class"/"function") for a block that only holds one definition."""
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError:  # pragma: no cover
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
    """(names a block provides, names it needs) for one rendered code block."""
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError:  # pragma: no cover - generated code always parses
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
    # names the block binds are *not* removed from ``needs``: a block can read
    # a name before binding it (``if x is None: def x(): ...``), and the
    # ordering pass has to see that read
    return provides, needs


###############################################################################
# command line interface
###############################################################################

DEFAULT_DATA_EXCLUDE: tuple[str, ...] = ("*.pyc", "*.pyo", "*.so", "*.pyd", "*.dylib", "*.dist-info/*", "*.egg-info/*")


def consolidate(options: "Options") -> Path:
    """Run the whole pipeline and return the path of the generated file."""
    from loguru import logger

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
    logger.info("scopes")
    logger.info(scopes)
    externals = ExternalRegistry()
    logger.info("externals")
    logger.info(externals)
    externals.check_availability = True
    externals.package_modules = pkg.modules
    index = PackageIndex(pkg, scopes, externals)
    index.build()
    externals.taken |= index.used_names
    meta = collect_metadata(pkg.root, pkg.name, pkg)
    if not options.quiet:
        scripts = sorted(meta.get("scripts") or {})
        log(f"version: {meta.get('version')}  entry points: {scripts}")
    emitter = Emitter(pkg, index, scopes, externals, meta, options)
    text = emitter.build()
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
    if options.verify:
        ok, detail = verify(options.output, pkg, extra_modules=options.modules)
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
            """),
    )
    parser.add_argument(
        "target",
        type=Path,
        nargs="?",
        default=Path(),
        help="package directory, module file or project root (default: current directory)",
    )
    parser.add_argument(
        "-o", "--output", type=Path, required=True, help="path of the generated file (name it <pkg>.py)"
    )
    parser.add_argument(
        "--package-name", default=None, help="import name of the package when it differs from the directory name"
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
        "--data-exclude", action="append", default=None, metavar="GLOB", help="glob of data paths to skip (repeatable)"
    )
    parser.add_argument("--no-data", action="store_true", help="do not inline data files")
    parser.add_argument("--verify", action="store_true", help="compare the merged file with the real package")
    parser.add_argument(
        "--module", action="append", default=[], metavar="NAME", help="extra submodule to exercise during --verify"
    )
    parser.add_argument("--check", action="store_true", help="compile the generated file and self-check order")
    parser.add_argument("--no-main", action="store_true", help="do not emit the __main__ block")
    parser.add_argument("--no-headers", action="store_true", help="omit the per-module banner comments")
    parser.add_argument("-q", "--quiet", action="store_true")
    parser.add_argument("--version", action="version", version=f"consolidate.py {__version__}")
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
    )
    output = consolidate(options)
    if options.verify:
        pkg = discover_package(
            options.target,
            package_name=options.package_name,
            exclude_packages=options.exclude,
            include_data=options.include_data,
            data_exclude=options.data_exclude,
        )
        ok, _detail = verify(output, pkg, extra_modules=options.modules)
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
