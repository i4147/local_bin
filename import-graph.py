#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: import-graph.py is a CLI ("import-graph report") that
analyzes the internal import structure of one or more Python package roots -- modules, import
edges (via AST with optional Grimp augmentation), SCC cycles with shortest representative
cycles, fan-in/fan-out metrics, god modules with importer clustering, layer violations, dead
modules, deferred/dynamic imports, git churn -- and renders the result as markdown, JSON,
Mermaid or DOT.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI in a Linux/Termux bin repo; first line is the Termux env-python
  shebang (hash-bang followed by /data/data/com.termux/files/usr/bin/env python); begins with
  "from __future__ import annotations".
- Stdlib: argparse, ast, collections (defaultdict, deque), dataclasses (asdict, dataclass,
  field), fnmatch.translate, json, os, pathlib.Path, re, sys, typing; lazily imported:
  tomllib, subprocess, grimp (optional third-party). No other third-party dependency;
  everything degrades to the AST resolver when Grimp is absent or fails.

FUNCTIONAL REQUIREMENTS
- CLI: argparse (prog defaults to the script name, description "Report internal dependencies
  in a Python package.") with one required subcommand "report" whose options are: roots
  (type=Path, nargs="*", default [Path()], help "package root(s), e.g. src/shop (default:
  current directory)"); --since (default "12mo", help "Git history window (default: 12mo)");
  --format (choices mermaid, dot, json, markdown; default markdown); --max-nodes (int,
  default 100, help "maximum graph nodes for Mermaid/DOT"; values < 1 -> parser.error(
  "--max-nodes must be at least 1")); --layers (help text 'layer order, e.g. "api >
  services > core"', a ">"-separated list overriding configuration); --include-type-checking
  (store_true, help "include TYPE_CHECKING-only imports as edges").
- Module discovery (discover_modules): recursive *.py walk of each root via _scandir_glob;
  skip paths whose relative parts start with "." or equal __pycache__, venv or .venv; a
  trailing __init__ component is dropped; the module name is "{root.name}.{dotted relative
  path without .py}" (a root-level __init__.py maps to just the root name). Multiple roots
  merge first-wins; duplicate names keep the first root.
- Import extraction (parse_imports): ast.parse each module (SyntaxError -> no sites); an
  ast.NodeVisitor tracks nesting: imports at module level are "runtime", inside function/
  async-function bodies "deferred", inside an "if TYPE_CHECKING:" test (Name or Attribute
  test named TYPE_CHECKING) "type_checking" -- the if-body is visited once with the flag
  raised, the else branch normally. Plain "import a.b" resolves to the longest known dotted
  prefix of a.b. "from X import y" resolution (resolve_from_import): the from-prefix is the
  from-module for absolute imports, or for relative imports (level > 0) the containing
  package (module_package: the module itself for __init__.py else its parent) with level-1
  trailing components removed, joined with the from-module when present; for each imported
  alias (skipping "*") the candidate is prefix.alias (bare alias when the prefix is empty);
  when the candidate is a known module it becomes the target and the from-module target is
  dropped, otherwise the longest known prefix of the candidate (i.e. the from-module) is the
  target. Dynamic imports -- calls to __import__ or *.import_module with a constant string
  first argument -- are recorded with kind "dynamic". Every string constant in the module
  (including dynamic import arguments) is collected into a literals set. Sites whose target
  equals their own module are dropped.
- Analysis (analyze): raises ValueError("No Python modules found under {roots}") when a scan
  finds nothing; unreadable/non-utf-8 files raise OSError("Cannot read {path}: {exc}").
  type_edges are the (source, target) pairs of type_checking sites; runtime sites are all
  others (plus type_checking sites when --include-type-checking); ast_edges derive from
  runtime sites. When Grimp imports, edges = union of Grimp edges (grimp.build(root.name)
  with root.parent temporarily first on sys.path, find_modules_directed_imported_by per
  module, self-edges and non-local targets dropped) and ast_edges, minus type_checking-only
  edges when excluded, engine "grimp + ast sites"; on ImportError a warning "Grimp is not
  installed; using the AST resolver (no __init__ re-export resolution)." is recorded
  (engine stays "ast"); any other Grimp failure records "Grimp could not build this package
  ({exc}); using the AST resolver.".
- Entry points: modules declared in [project.scripts] of each root's pyproject.toml (the
  module part of "module:function" values, read only when a [tool.import-graph] layers string
  exists), plus modules whose file path contains a __main__ component, conftest.py, a
  migrations component, or is named setup.py.
- String references: a module is "string referenced" when any of its four name forms (full
  dotted name, name without the root prefix, and both with "." replaced by "/") appears as a
  substring of any collected string literal; these are never reported dead.
- Churn (churn_counts): "git -C {root} rev-parse --show-toplevel" (10 s timeout) then
  "git -C {repo} log --since={since} --name-only --format=%x1e%H --" (30 s timeout); commits
  are split on the \\x1e sentinel; each file touched by a commit that lies under the analyzed
  root increments its repository-relative posix path count once per commit. Git failures
  record warnings ("Git history unavailable; churn is reported as zero." /
  "Could not read Git churn history ({exc}); churn is reported as zero.") and yield zero
  churn; shallow clones warn "Shallow clone detected; churn counts may be incomplete.";
  empty results warn "No Git commits touching this package found for --since {since}.".
- Report (make_report): per module (sorted) fan_in, fan_out, instability = fan_out /
  (fan_in + fan_out) (0.0 when both zero, rounded to 3), god_score = fan_in * (1 -
  instability) (rounded to 3), path relative to the common root, and churn (commits within
  --since touching the file, keyed by repo-relative path, 0 when unavailable). God modules
  are the top 3 fan-in modules by (-god_score, -churn, module), each annotated with importer
  clusters. Cycles: Tarjan SCC (components of size > 1 or with a self-edge, internally
  sorted) then, per component edge, a BFS from target back to source producing the shortest
  cycle; cycles are canonicalized by rotation (lexicographically smallest rotation first,
  closing back to the start) and sorted by (length, sequence). Layer violations: with a
  non-empty layer list, any runtime edge whose source layer index is greater (lower in the
  stack) than its target layer index, reported with source/target, layer names, matching
  non-type-checking site locations and their count; layer names come from --layers or, when
  absent, from the [tool.import-graph] "layers" string ("a > b > c") in {root}/pyproject.toml
  (missing/invalid configuration means no layers and no script entry points). Dead modules:
  fan_in == 0, not an entry point, no "migrations"/"conftest" component, name not ending
  ".setup", not string-referenced. The report object keys: root, engine, since, module_count,
  edge_count, metrics, god_modules, cycles, layer_violations, dead_modules, deferred_imports
  (asdict of deferred sites), dynamic_imports, string_referenced_modules (sorted), warnings,
  edges (sorted [source, target] lists).
- Importer clustering (cluster_importers, attached to god modules): importers of the target
  (sources with an edge to it); fewer than 2 -> null. Pairwise weights are the overlap of
  the importers' outgoing sets excluding the target; a single label-propagation pass moves
  each importer to the highest-weight neighbour label (ties broken by lexicographic label);
  groups are clusters sorted by (-size, members); the result records count, largest_lines
  (total source lines of the biggest cluster, 0 default), largest_modules (the first
  cluster) and clusters.
- Rendering (render):
  - json: json.dumps(report, indent=2).
  - markdown: a level-1 heading "Import graph: `{root name}`", the summary line "{n}
    modules, {m} internal import edges; engine: {engine}.", then level-2 sections "God
    modules" (per item "- `{path}`" + space + chr(0x2014) + " fan-in {i}, fan-out {o}, churn
    {c} commits/{since}, score {s}." plus an optional " Importer seams: {k} clusters;
    largest {lines} lines ({comma-joined file basenames})."), "Cycles ({n})" ("- " + cycle
    joined by " " + chr(0x2192) + " " per line, else "None found."), "Layer violations"
    ("- `{source}`" + " " + chr(0x2192) + " `{target}` ({src layer} imports higher layer
    {dst layer}; {count} site(s)): " + comma-joined "`{path}:{line}`" locations, else "None
    found (or no layer configuration)."), "Dead modules", "Deferred imports" and "Dynamic
    imports" ("- `{source}`" + " " + chr(0x2192) + " `{target}` at `{path}:{line}`", else
    "None found."), an optional "Warnings" list, closing with "Edges mean **source imports
    target**.".
  - mermaid/dot: nodes ranked by (-fan_in - fan_out, module) truncated to --max-nodes with
    only intra-chosen edges kept; a trailing comment records "Graph truncated to {max} of
    {total} modules." when truncated. Mermaid: "graph TD" then one ' "{node}"' line per
    node, ' "{source}" --> "{target}"' per edge and a " %% {warning}" comment. DOT:
    "digraph imports {", " rankdir=LR;", ' "{node}";' node lines, ' "{source}" ->
    "{target}";' edge lines, an optional " // {warning}" comment and "}".
- Exit codes: 0 on success; OSError/ValueError during analysis print "import-graph: error:
  {exc}" to stderr and return 2. __main__ guard: raise SystemExit(main()).

PUBLIC INTERFACE
- @dataclass(frozen=True) ImportSite(source: str, target: str, path: str, line: int, kind:
  str) -- kind is one of runtime, deferred, type_checking, dynamic.
- @dataclass Analysis(root: Path, modules: dict[str, Path], edges: set[tuple[str, str]],
  sites: list[ImportSite], warnings: list[str] = [], type_edges: set[tuple[str, str]] = set(),
  string_refs: set[str] = set(), entry_points: set[str] = set(), engine: str = "ast").
- Functions (exact signatures): _scandir_glob(root: Path, pattern: str, *, recursive: bool =
  False) -> Iterator[Path] (os.scandir-based Path.glob/rglob drop-in: same pattern
  semantics; NotImplementedError for absolute patterns; ValueError for empty non-recursive
  patterns or non-component "**"; yields nothing for non-directory roots);
  discover_modules(root: Path) -> dict[str, Path]; module_package(module: str, path: Path)
  -> str; resolve_module(name: str, modules: set[str]) -> str | None; resolve_from_import(
  source: str, path: Path, level: int, module: str | None, imported: Iterable[str], known:
  set[str]) -> set[str]; _is_type_checking_test(test: ast.expr) -> bool; parse_imports(
  source: str, path: Path, modules: dict[str, Path]) -> tuple[list[ImportSite], set[str]];
  load_config(root: Path) -> tuple[list[str], set[str]]; grimp_edges(root: Path, modules:
  dict[str, Path]) -> set[tuple[str, str]]; analyze(roots: list[Path],
  include_type_checking: bool) -> Analysis; tarjan_scc(nodes: Iterable[str], edges:
  Iterable[tuple[str, str]]) -> list[list[str]]; shortest_cycles(nodes: Iterable[str],
  edges: set[tuple[str, str]]) -> list[list[str]]; churn_counts(root: Path, since: str,
  warnings: list[str]) -> dict[str, int]; layer_name(module: str, layers: list[str]) -> str
  | None; layer_violations(edges: set[tuple[str, str]], layers: list[str], sites:
  list[ImportSite]) -> list[dict[str, Any]]; cluster_importers(target: str, edges:
  set[tuple[str, str]], modules: dict[str, Path]) -> dict[str, Any] | None; make_report(
  analysis: Analysis, since: str, layers: list[str]) -> dict[str, Any]; graph_nodes(report:
  dict[str, Any], max_nodes: int) -> tuple[list[str], list[list[str]], bool]; render(report:
  dict[str, Any], fmt: str, max_nodes: int) -> str; main(argv: list[str] | None = None) ->
  int.

ARCHITECTURE & ALGORITHMS
- Pipeline: discover -> parse all modules -> build site list and literal set -> derive edge
  sets -> optional Grimp augmentation -> entry points and string references -> metrics,
  cycles, violations, clusters -> render. Analysis is a plain dataclass; the report is a
  JSON-ready dict.
- Tarjan SCC is the classic recursive index/lowlink algorithm over sorted nodes; shortest
  cycles run one BFS per intra-component edge with a seen set, canonicalized by rotation.
- Fan metrics are set-based (unique importers/importees); instability follows the standard
  I = fan_out / (fan_in + fan_out) definition.
- All repository traversal uses the shared _scandir_glob generator (os.scandir, no stat
  storms, symlinked directories not descended for "**").
- The common root of all analyzed roots (os.path.commonpath) anchors relative paths in the
  report.

EDGE CASES & ERROR HANDLING
- Files with syntax errors contribute no sites; unreadable files abort with exit 2; empty
  scans abort with exit 2.
- Grimp is fully optional: ImportError and any build failure fall back to AST edges with a
  recorded warning.
- TYPE_CHECKING-only imports never create edges unless --include-type-checking is passed
  (they are still visible as deferred/type sites in the report).
- Git is optional: missing repositories, failures and shallow clones degrade to zero churn
  with warnings rather than errors.
- Self-imports and imports of unknown modules produce no edges.

NON-FUNCTIONAL
- Read-only: only reads the working tree and git history; writes nothing.
- Deterministic: sorted iteration everywhere; cycle canonicalization makes output stable.
- Performance: linear-ish in module count for parsing, O(V+E) for SCC, BFS-per-edge inside
  cycles only; graph output truncated to --max-nodes for readability.
- Output is UTF-8; markdown uses chr(0x2014) and chr(0x2192) as separators described above."""

from __future__ import annotations
import argparse
import ast
from collections import defaultdict, deque
from dataclasses import asdict, dataclass, field
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any, Iterable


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


@dataclass(frozen=True)
class ImportSite:
    source: str
    target: str
    path: str
    line: int
    kind: str  # runtime, deferred, type_checking, or dynamic


@dataclass
class Analysis:
    root: Path
    modules: dict[str, Path]
    edges: set[tuple[str, str]]
    sites: list[ImportSite]
    warnings: list[str] = field(default_factory=list)
    type_edges: set[tuple[str, str]] = field(default_factory=set)
    string_refs: set[str] = field(default_factory=set)
    entry_points: set[str] = field(default_factory=set)
    engine: str = "ast"


def discover_modules(root: Path) -> dict[str, Path]:
    modules: dict[str, Path] = {}
    for path in sorted(_scandir_glob(root, "*.py", recursive=True)):
        rel = path.relative_to(root)
        if any(part.startswith(".") or part in {"__pycache__", "venv", ".venv"} for part in rel.parts):
            continue
        parts = list(rel.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        if not parts:
            parts = [root.name]
        modules[".".join([root.name, *parts])] = path
    return modules


def module_package(module: str, path: Path) -> str:
    return module if path.name == "__init__.py" else module.rpartition(".")[0]


def resolve_module(name: str, modules: set[str]) -> str | None:
    candidate = name
    while candidate:
        if candidate in modules:
            return candidate
        candidate = candidate.rpartition(".")[0]
    return None


def resolve_from_import(
    source: str, path: Path, level: int, module: str | None, imported: Iterable[str], known: set[str]
) -> set[str]:
    package = module_package(source, path)
    if level:
        bits = package.split(".")
        # A relative import with level 1 starts in the containing package.
        keep = max(1, len(bits) - level + 1)
        base = ".".join(bits[:keep])
        prefix = f"{base}.{module}" if module else base
    else:
        prefix = module or ""
        targets: set[str] = set()
        resolved_base = resolve_module(prefix, known) if prefix else None
        if resolved_base:
            targets.add(resolved_base)
        for alias in imported:
            if alias == "*":
                continue
            candidate = f"{prefix}.{alias}" if prefix else alias
            resolved = resolve_module(candidate, known)
            if resolved:
                # Prefer the imported submodule when it exists; otherwise the from-module.
                if candidate in known:
                    targets.discard(resolved_base) if resolved_base and resolved != resolved_base else None
                targets.add(candidate)
            elif not resolved_base:
                targets.add(resolved)
        return targets
    return None


def _is_type_checking_test(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return False


def parse_imports(source: str, path: Path, modules: dict[str, Path]) -> tuple[list[ImportSite], set[str]]:
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError:
        return [], set()
    known = set(modules)
    source_module = next(name for name, module_path in modules.items() if module_path == path)
    sites: list[ImportSite] = []
    literals: set[str] = set()

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.function_depth = 0
            self.type_depth = 0

        def _kind(self) -> str:
            if self.type_depth:
                return "type_checking"
            if self.function_depth:
                return "deferred"
            return "runtime"

        def _add(self, target: str | None, node: ast.AST, kind: str | None = None) -> None:
            if target and target != source_module:
                sites.append(
                    ImportSite(source_module, target, str(path), getattr(node, "lineno", 1), kind or self._kind())
                )

        def visit_Import(self, node: ast.Import) -> None:
            for alias in node.names:
                self._add(resolve_module(alias.name, known), node)

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            targets = resolve_from_import(
                source_module, path, node.level, node.module, (alias.name for alias in node.names), known
            )
            for target in targets:
                self._add(target, node)

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self.function_depth += 1
            self.generic_visit(node)
            self.function_depth -= 1

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_If(self, node: ast.If) -> None:
            if _is_type_checking_test(node.test):
                self.type_depth += 1
            for child in node.body:
                self.visit(child)
            self.type_depth -= 1
            for child in node.orelse:
                self.visit(child)
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            func = node.func
            dynamic_call = (isinstance(func, ast.Name) and func.id == "__import__") or (
                isinstance(func, ast.Attribute) and func.attr == "import_module"
            )
            if dynamic_call and node.args and isinstance(node.args[0], ast.Constant):
                value = node.args[0].value
                if isinstance(value, str):
                    literals.add(value)
                    resolved = resolve_module(value, known)
                    self._add(resolved, node, "dynamic")
            self.generic_visit(node)

        def visit_Constant(self, node: ast.Constant) -> None:
            if isinstance(node.value, str):
                literals.add(node.value)

    Visitor().visit(tree)
    return sites, literals


def load_config(root: Path) -> tuple[list[str], set[str]]:
    import tomllib

    config_path = root / "pyproject.toml"
    if not config_path.exists():
        return [], set()
    try:
        data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return [], set()
    config = data.get("tool", {}).get("import-graph", {})
    layers = config.get("layers", [])
    if isinstance(layers, str):
        layers = [part.strip() for part in layers.split(">") if part.strip()]
        scripts = data.get("project", {}).get("scripts", {})
        entry_points = set()
        for target in scripts.values():
            if isinstance(target, str):
                module = target.split(":", 1)[0].strip()
                if module:
                    entry_points.add(module)
        return [str(layer) for layer in layers], entry_points
    return None


def grimp_edges(root: Path, modules: dict[str, Path]) -> set[tuple[str, str]]:
    """Use Grimp when installed; callers retain AST edges as the fallback."""

    import grimp

    parent = str(root.parent)
    sys.path.insert(0, parent)
    try:
        graph = grimp.build(root.name, include_external_packages=False)
    finally:
        if sys.path and sys.path[0] == parent:
            sys.path.pop(0)
    known = set(modules)
    edges: set[tuple[str, str]] = set()
    for source in known:
        try:
            imported = graph.find_modules_directly_imported_by(source)
        except (KeyError, ValueError):
            continue
        for target in imported:
            if target in known and target != source:
                edges.add((source, target))
    return edges


def analyze(roots: list[Path], include_type_checking: bool) -> Analysis:
    roots = [root.resolve() for root in roots]
    modules: dict[str, Path] = {}
    module_roots: dict[str, Path] = {}
    for root in roots:
        for name, path in discover_modules(root).items():
            if name not in modules:
                modules[name] = path
                module_roots[name] = root
    if not modules:
        msg = f"No Python modules found under {', '.join(str(item) for item in roots)}"
        raise ValueError(msg)
    common = Path(os.path.commonpath([str(item) for item in roots]))
    sites: list[ImportSite] = []
    literals: set[str] = set()
    for path in modules.values():
        try:
            found, strings = parse_imports(path.read_text(encoding="utf-8"), path, modules)
        except (OSError, UnicodeError) as exc:
            msg = f"Cannot read {path}: {exc}"
            raise OSError(msg) from exc
        sites.extend(found)
        literals.update(strings)
    type_edges = {(site.source, site.target) for site in sites if site.kind == "type_checking"}
    runtime_sites = [site for site in sites if site.kind != "type_checking" or include_type_checking]
    ast_edges = {(site.source, site.target) for site in runtime_sites}
    warnings: list[str] = []
    engine = "ast"
    edges = ast_edges
    try:
        graph_edges: set[tuple[str, str]] = set()
        for root in roots:
            graph_edges |= grimp_edges(root, modules)
        # Respect the AST's type-checking exclusion while using Grimp's resolution.
        edges = graph_edges | ast_edges
        if not include_type_checking:
            edges -= type_edges - {(site.source, site.target) for site in runtime_sites}
        engine = "grimp + ast sites"
    except ImportError:
        warnings.append("Grimp is not installed; using the AST resolver (no __init__ re-export resolution).")
    except Exception as exc:
        warnings.append(f"Grimp could not build this package ({exc}); using the AST resolver.")
    script_entries: set[str] = set()
    for root in roots:
        _, root_scripts = load_config(root)
        script_entries.update(root_scripts)
    entry_points = set(script_entries)
    for module, path in modules.items():
        rel_parts = path.relative_to(module_roots[module]).parts
        if "__main__" in rel_parts or "conftest.py" in rel_parts or "migrations" in rel_parts:
            entry_points.add(module)
        if path.name == "setup.py":
            entry_points.add(module)
    # Include references to a module's dotted or slash-separated name in Python
    # source/config strings, to avoid calling plugin-loaded modules dead.
    string_refs: set[str] = set()
    for target in modules:
        root_name = module_roots[target].name
        short = target.removeprefix(root_name + ".")
        forms = {target, short, target.replace(".", "/"), short.replace(".", "/")}
        if any(form and form in literal for literal in literals for form in forms):
            string_refs.add(target)
    return Analysis(common, modules, edges, runtime_sites, warnings, type_edges, string_refs, entry_points, engine)


def tarjan_scc(nodes: Iterable[str], edges: Iterable[tuple[str, str]]) -> list[list[str]]:
    adjacency: dict[str, list[str]] = defaultdict(list)
    for source, target in edges:
        adjacency[source].append(target)
    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    components: list[list[str]] = []

    def visit(node: str) -> None:
        nonlocal index
        indices[node] = lowlink[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for neighbor in adjacency[node]:
            if neighbor not in indices:
                visit(neighbor)
                lowlink[node] = min(lowlink[node], lowlink[neighbor])
            elif neighbor in on_stack:
                lowlink[node] = min(lowlink[node], indices[neighbor])
        if lowlink[node] == indices[node]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.remove(member)
                component.append(member)
                if member == node:
                    break
            if len(component) > 1 or (node, node) in set(edges):
                components.append(sorted(component))

    for node in sorted(nodes):
        if node not in indices:
            visit(node)
    return components


def shortest_cycles(nodes: Iterable[str], edges: set[tuple[str, str]]) -> list[list[str]]:
    components = tarjan_scc(nodes, edges)
    adjacency: dict[str, set[str]] = defaultdict(set)
    for source, target in edges:
        adjacency[source].add(target)
    cycles: dict[tuple[str, ...], list[str]] = {}
    for component in components:
        allowed = set(component)
        for source, target in edges:
            if source not in allowed or target not in allowed:
                continue
            queue = deque([(target, [target])])
            seen = {target}
            found: list[str] | None = None
            while queue and found is None:
                node, path = queue.popleft()
                if node == source:
                    found = path
                    break
                for neighbor in sorted(adjacency[node] & allowed):
                    if neighbor not in seen:
                        seen.add(neighbor)
                    queue.append((neighbor, [*path, neighbor]))
            if found:
                cycle = [source, *found]
                ring = cycle[:-1]
                rotations = [tuple(ring[i:] + ring[:i]) for i in range(len(ring))]
                canonical = min(rotations)
                cycles[canonical] = [*canonical, canonical[0]]
    return sorted(cycles.values(), key=lambda cycle: (len(cycle), cycle))


def churn_counts(root: Path, since: str, warnings: list[str]) -> dict[str, int]:
    import subprocess

    try:
        repo = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        warnings.append("Git history unavailable; churn is reported as zero.")
        return {}
    git_root = Path(repo)
    try:
        result = subprocess.run(
            ["git", "-C", repo, "log", f"--since={since}", "--name-only", "--format=%x1e%H", "--"],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        warnings.append(f"Could not read Git churn history ({exc}); churn is reported as zero.")
        return {}
    counts: dict[str, int] = defaultdict(int)
    for chunk in result.stdout.split("\x1e"):
        lines = [line.strip() for line in chunk.splitlines() if line.strip()]
        if len(lines) < 2:
            continue
        commit, *names = lines
        if not commit:
            continue
        for name in set(names):
            candidate = (git_root / name).resolve()
            try:
                relative = candidate.relative_to(git_root.resolve()).as_posix()
            except ValueError:
                continue
            if candidate.is_file() and candidate.resolve().is_relative_to(root.resolve()):
                counts[relative] += 1
    if (git_root / ".git" / "shallow").exists():
        warnings.append("Shallow clone detected; churn counts may be incomplete.")
    if not counts:
        warnings.append(f"No Git commits touching this package found for --since {since}.")
    return counts


def layer_name(module: str, layers: list[str]) -> str | None:
    parts = module.split(".")
    return next((layer for layer in layers if layer in parts), None)


def layer_violations(edges: set[tuple[str, str]], layers: list[str], sites: list[ImportSite]) -> list[dict[str, Any]]:
    order = {layer: index for index, layer in enumerate(layers)}
    grouped: dict[tuple[str, str], list[ImportSite]] = defaultdict(list)
    for site in sites:
        if site.kind == "type_checking":
            continue
        grouped[(site.source, site.target)].append(site)
    violations = []
    for source, target in sorted(edges):
        src_layer, dst_layer = layer_name(source, layers), layer_name(target, layers)
        if src_layer in order and dst_layer in order and order[src_layer] > order[dst_layer]:
            locations = grouped.get((source, target), [])
            violations.append({
                "source": source,
                "target": target,
                "source_layer": src_layer,
                "target_layer": dst_layer,
                "sites": [{"path": site.path, "line": site.line} for site in locations],
                "count": len(locations),
            })
    return violations


def cluster_importers(target: str, edges: set[tuple[str, str]], modules: dict[str, Path]) -> dict[str, Any] | None:
    importers = sorted(source for source, dest in edges if dest == target)
    if len(importers) < 2:
        return None
    outgoing: dict[str, set[str]] = defaultdict(set)
    for source, dest in edges:
        outgoing[source].add(dest)
    weights: dict[str, dict[str, int]] = {node: defaultdict(int) for node in importers}
    for i, left in enumerate(importers):
        for right in importers[i + 1 :]:
            overlap = len((outgoing[left] - {target}) & (outgoing[right] - {target}))
            if overlap:
                weights[left][right] = weights[right][left] = overlap
    labels = {node: node for node in importers}
    for _ in range(max(1, len(importers))):
        changed = False
    for node in importers:
        scores: dict[str, int] = defaultdict(int)
        for neighbor, weight in weights[node].items():
            scores[labels[neighbor]] += weight
        if scores:
            best = min(scores, key=lambda label: (-scores[label], label))
            if best != labels[node]:
                labels[node] = best
        changed = True
        if not changed:
            break
    groups: dict[str, list[str]] = defaultdict(list)
    for node, label in labels.items():
        groups[label].append(node)
    clusters = sorted((sorted(group) for group in groups.values()), key=lambda group: (-len(group), group))
    sizes = [
        sum(len(modules[module].read_text(encoding="utf-8").splitlines()) for module in group) for group in clusters
    ]
    return {
        "count": len(clusters),
        "largest_lines": max(sizes, default=0),
        "largest_modules": clusters[0],
        "clusters": clusters,
    }


def make_report(analysis: Analysis, since: str, layers: list[str]) -> dict[str, Any]:
    import subprocess

    modules, edges = analysis.modules, analysis.edges
    incoming: dict[str, set[str]] = defaultdict(set)
    outgoing: dict[str, set[str]] = defaultdict(set)
    for source, target in edges:
        outgoing[source].add(target)
        incoming[target].add(source)
    churn = churn_counts(analysis.root, since, analysis.warnings)
    metrics = []
    for module in sorted(modules):
        fan_in, fan_out = len(incoming[module]), len(outgoing[module])
        instability = fan_out / (fan_in + fan_out) if fan_in + fan_out else 0.0
        score = fan_in * (1.0 - instability)
        relative = modules[module].relative_to(analysis.root).as_posix()
        metrics.append({
            "module": module,
            "path": relative,
            "fan_in": fan_in,
            "fan_out": fan_out,
            "instability": round(instability, 3),
            "god_score": round(score, 3),
            "churn": churn.get((analysis.root.parent.parent / relative).as_posix(), 0),
        })
    # Use the repository-relative file path for churn, including arbitrary root depth.
    try:
        repo = Path(
            subprocess.run(
                ["git", "-C", str(analysis.root), "rev-parse", "--show-toplevel"],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout.strip()
        )
        for metric in metrics:
            metric["churn"] = churn.get(
                (analysis.root / metric["path"]).resolve().relative_to(repo.resolve()).as_posix(), 0
            )
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    god_modules = sorted(
        (item for item in metrics if item["fan_in"]),
        key=lambda item: (-item["god_score"], -item["churn"], item["module"]),
    )[:3]
    for item in god_modules:
        item["clusters"] = cluster_importers(item["module"], edges, modules)
    cycles = shortest_cycles(modules, edges)
    violations = layer_violations(edges, layers, analysis.sites) if layers else []
    dead = [
        item
        for item in metrics
        if item["fan_in"] == 0
        and item["module"] not in analysis.entry_points
        and not any(part in {"migrations", "conftest"} for part in item["module"].split("."))
        and not item["module"].endswith(".setup")
        and item["module"] not in analysis.string_refs
    ]
    deferred = [asdict(site) for site in analysis.sites if site.kind == "deferred"]
    dynamic = [asdict(site) for site in analysis.sites if site.kind == "dynamic"]
    return {
        "root": str(analysis.root),
        "engine": analysis.engine,
        "since": since,
        "module_count": len(modules),
        "edge_count": len(edges),
        "metrics": metrics,
        "god_modules": god_modules,
        "cycles": cycles,
        "layer_violations": violations,
        "dead_modules": dead,
        "deferred_imports": deferred,
        "dynamic_imports": dynamic,
        "string_referenced_modules": sorted(analysis.string_refs),
        "warnings": analysis.warnings,
        "edges": sorted([list(edge) for edge in edges]),
    }


def graph_nodes(report: dict[str, Any], max_nodes: int) -> tuple[list[str], list[list[str]], bool]:
    metrics = report["metrics"]
    ranked = sorted(metrics, key=lambda item: (-item["fan_in"] - item["fan_out"], item["module"]))
    chosen = {item["module"] for item in ranked[:max_nodes]}
    edges = [edge for edge in report["edges"] if edge[0] in chosen and edge[1] in chosen]
    return sorted(chosen), edges, len(metrics) > max_nodes


def render(report: dict[str, Any], fmt: str, max_nodes: int) -> str:
    if fmt == "json":
        return json.dumps(report, indent=2)
    if fmt == "markdown":
        lines = [
            f"# Import graph: `{Path(report['root']).name}`",
            "",
            f"{report['module_count']} modules, {report['edge_count']} internal import edges; engine: {report['engine']}.",
            "",
        ]
        lines += ["## God modules", ""]
        if not report["god_modules"]:
            lines.append("None found.")
        for item in report["god_modules"]:
            lines.append(
                f"- `{item['path']}` — fan-in {item['fan_in']}, fan-out {item['fan_out']}, churn {item['churn']} commits/{report['since']}, score {item['god_score']}."
            )
            clusters = item.get("clusters")
            if clusters:
                names = ", ".join(Path(name.replace(".", "/")).name for name in clusters["largest_modules"])
                lines.append(
                    f" Importer seams: {clusters['count']} clusters; largest {clusters['largest_lines']} lines ({names})."
                )
        lines += ["", f"## Cycles ({len(report['cycles'])})", ""]
        lines += ["- " + " → ".join(cycle) for cycle in report["cycles"]] or ["None found."]
        lines += ["", "## Layer violations", ""]
        lines += [
            f"- `{item['source']}` → `{item['target']}` ({item['source_layer']} imports higher layer {item['target_layer']}; {item['count']} site(s)): "
            + ", ".join(f"`{site['path']}:{site['line']}`" for site in item["sites"])
            for item in report["layer_violations"]
        ] or ["None found (or no layer configuration)."]
        lines += ["", "## Dead modules", ""]
        lines += [f"- `{item['path']}`" for item in report["dead_modules"]] or ["None found."]
        lines += ["", "## Deferred imports", ""]
        lines += [
            f"- `{item['source']}` → `{item['target']}` at `{item['path']}:{item['line']}`"
            for item in report["deferred_imports"]
        ] or ["None found."]
        lines += ["", "## Dynamic imports", ""]
        lines += [
            f"- `{item['source']}` → `{item['target']}` at `{item['path']}:{item['line']}`"
            for item in report["dynamic_imports"]
        ] or ["None found."]
        if report["warnings"]:
            lines += ["", "## Warnings", "", *[f"- {warning}" for warning in report["warnings"]]]
        lines += ["", "Edges mean **source imports target**.", ""]
        return "\n".join(lines)
    nodes, edges, truncated = graph_nodes(report, max_nodes)
    warning = f"Graph truncated to {max_nodes} of {report['module_count']} modules." if truncated else ""
    if fmt == "mermaid":
        lines = ["graph TD"]
        lines += [f' "{node}"' for node in nodes]
        lines += [f' "{source}" --> "{target}"' for source, target in edges]
        if warning:
            lines.append(f" %% {warning}")
        return "\n".join(lines)
    lines = ["digraph imports {", " rankdir=LR;"]
    lines += [f' "{node}";' for node in nodes]
    lines += [f' "{source}" -> "{target}";' for source, target in edges]
    if warning:
        lines.append(f" // {warning}")
    lines.append("}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report internal dependencies in a Python package.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    report_parser = subparsers.add_parser("report", help="analyze a package directory")
    report_parser.add_argument(
        "roots",
        type=Path,
        nargs="*",
        default=[Path()],
        help="package root(s), e.g. src/shop (default: current directory)",
    )
    report_parser.add_argument("--since", default="12mo", help="Git history window (default: 12mo)")
    report_parser.add_argument("--format", choices=("mermaid", "dot", "json", "markdown"), default="markdown")
    report_parser.add_argument("--max-nodes", type=int, default=100, help="maximum graph nodes for Mermaid/DOT")
    report_parser.add_argument("--layers", help='layer order, e.g. "api > services > core"')
    report_parser.add_argument(
        "--include-type-checking", action="store_true", help="include TYPE_CHECKING-only imports as edges"
    )
    args = parser.parse_args(argv)
    if args.max_nodes < 1:
        parser.error("--max-nodes must be at least 1")
    try:
        analysis = analyze(args.roots, args.include_type_checking)
        configured_layers, _ = load_config(analysis.root)
        layers = [part.strip() for part in args.layers.split(">") if part.strip()] if args.layers else configured_layers
        report = make_report(analysis, args.since, layers)
        print(render(report, args.format, args.max_nodes))
    except (OSError, ValueError) as exc:
        print(f"import-graph: error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
