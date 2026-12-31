#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: shorten_names.py -- a LibCST-based refactoring CLI and API
that shortens identifier names in a Python file or across a whole package with full scope
awareness, cross-file import rewriting, __all__ preservation, and conservative freezing of
anything it cannot statically prove safe to rename.

PURPOSE & SCOPE
- Single-file Python 3.10+ tool (Termux shebang) requiring libcst; also imports atomic_write
  from the sibling helper module "dh" and configures a loguru stderr sink (level from
  $LOGURU_LEVEL default "INFO", format "<green>{time:HH:mm:ss}</green> | <level>{level: <8}
  </level> | <level>{message}</level>").
- Package mode: pass a directory; every *.py below it is discovered (skipping __pycache__,
  hidden/dot folders, and *.bak files via pattern *.py only) and processed as one unit; a
  single file still works alone.
- Cross-file resolution: when a module-level name is shortened, every internal importer is
  updated (from .models import foo -> from .models import a1) and all references rewritten
  with scope awareness (a local variable shadowing an import keeps its own short name).
  Relative and absolute internal imports resolve through a registry built from the package
  layout; re-export chains are followed transitively; import cycles degrade gracefully (the
  names involved are left untouched).
- __all__ preservation: names in any module's __all__ are never renamed anywhere in the
  package, and __all__ lists themselves are never rewritten, so re-exports through
  __init__.py keep the public API identical.
- What IS renamed: module-level names (functions, classes, constants) not exported via
  __all__, plus function/lambda/comprehension-local names (parameters and variables),
  subject to the safety rules. Short names go to the most-used names first.
- Known limitations (documented, by design): reflection with raw strings (getattr(obj,
  "name"), eval/exec, ctypes) is not tracked; external code importing names not in __all__
  will break.

SAFETY RULES (never rename)
- Anything appearing in any module's __all__ (module-level slots only).
- Names accessed as attributes anywhere (obj.foo / mod.foo), frozen package-wide for
  module-level slots; also match-class keyword captures (case Point(x=0)).
- Names used as call-site keywords anywhere (f(x=1) freezes every parameter named x).
- Names bound by external imports, module references (from . import mod, import pkg.mod),
  and aliased imports (from x import y as z keeps z; the source side is still updated when
  internal).
- Names in modules with star imports, dynamic/unknown __all__, or bare globals()/vars()
  calls (whole module frozen).
- Names mentioned in string annotations (def f(x: "MyType")) and PEP 695 type parameters /
  type aliases.
- Names libcst cannot resolve unambiguously (match-pattern captures, walrus targets leaking
  from comprehensions, conditional-import ambiguities, multi-qname references); a frozen
  name is frozen everywhere it could interact.
- Dunders, the conventional "_", Python keywords, and builtins (RESERVED = set(dir(
  builtins)) | set(keyword.kwlist)).

PUBLIC INTERFACE
- __all__: list[str] = ["shorten_names"].
- def shorten_names(path: str | Path, backup: bool = True, *, dry_run: bool = False,
  verbose: bool = False) -> bool: shorten names in path (a .py file or package directory);
  returns True when at least one file was (or would be) changed; backup=True copies each
  rewritten file to "<name>.py.bak" first (via dh.atomic_write with encoding="utf-8");
  dry_run runs the full analysis and rewrite but writes nothing; package mode skips
  unparseable files with a warning (importers keep old names), single-file mode raises
  SyntaxError(f"Failed to parse {file}: {exc}"); FileNotFoundError(f"No such file or
  directory: {target}") for missing paths; verbose prints per-file messages to stdout and
  skip notices to stderr.
- def build_parser() -> argparse.ArgumentParser; def _main(argv: list[str] | None = None)
  -> int; guard "if __name__ == '__main__': raise SystemExit(_main())".
- Everything else is private (leading underscore) but load-bearing; signatures below.

CLI SURFACE (build_parser; description "Shorten identifier names in a Python file or
package.")
- Positional paths: nargs="*", default ["."], metavar PATH, help "a .py file or a package
  directory (default: current directory, recursive)".
- --no-backup (store_true): "do not write .bak files".
- --dry-run (store_true): "analyze only, write nothing".
- -q/--quiet (store_true): "suppress per-file output".
- _main: processes each path via shorten_names(path, backup=not args.no_backup,
  dry_run=args.dry_run, verbose=not args.quiet); SyntaxError/FileNotFoundError print
  f"error: {exc}" to stderr and return 2; final line "done." (something changed) or
  "nothing to change." unless quiet; returns 0 otherwise.

INTERNAL ARCHITECTURE (exact responsibilities and signatures)
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  drop-in replacement for Path.glob()/rglob() (same *, ?, [...], ** semantics; dotfiles
  matched; ** does not descend symlinked directories) implemented over os.scandir so
  entries are classified without extra stat() calls; raises NotImplementedError("Non-
  relative patterns are unsupported") for patterns starting "/", ValueError(f"Unacceptable
  pattern: {pattern!r}") for empty non-recursive patterns, ValueError("Invalid pattern:
  '**' can only be an entire path component") for partial **; matchers are re.compile(
  fnmatch.translate(part)).match; OSError-tolerant throughout.
- _protected(name: str) -> bool: dunder or "_" only.
- _short_names(taken: set[str]) -> Iterator[str]: for size = 1, 2, ... yields every
  itertools.product(string.ascii_letters, repeat=size) candidate not currently in the live
  set "taken" (checked at generation time).
- _discover(root: Path) -> list[Path]: a file returns [root]; a directory returns sorted
  _scandir_glob(root, "*.py", recursive=True) minus any path whose relative parts include a
  dot-prefixed component or __pycache__.
- _build_registry(files: list[Path], root: Path, root_is_package: bool) -> tuple[dict[str,
  Path], dict[Path, str]]: maps dotted import names to files (registry) and files to
  canonical module names (primary); __init__.py contributes its package name; when the root
  is a package both "rootname.pkg.mod" and "pkg.mod" keys point at the file; ambiguous
  layouts (mod.py next to mod/) keep the first file.
- _resolve_target(module_name: str, is_package: bool, level: int, module_str: str | None)
  -> str | None: dotted path a relative/absolute import refers to, None when it escapes
  the root (level-1 drops base components; packages keep their own name, modules drop
  their last component).
- @dataclass _AliasRecord: node_id (id() of the Import/ImportFrom node), index, binding
  (name bound locally), asname, source_name (source-side name), target (resolved internal
  module primary name or None), module_ref (binds a module object), binding_qnames (set of
  scope-qualified names).
- @dataclass _ModuleFacts: path, name, is_package, source, ok, wrapper (
  libcst.metadata.MetadataWrapper), and the analysis sets: identifiers, attrs, kwargs,
  empty_names, keep_names, qname_counts (Counter), ambiguous_qnames, local_qnames,
  bare_qnames, module_slot_names, aliases, bindings_by_name, import_qnames, all_names
  (None = unknown), has_star_import, reflects.
- _NameCollector(cst.CSTVisitor) with visit_Name / classmethod collect(node) -> list of
  every cst.Name in a subtree.
- _string_literal(node) -> str | None and _string_list_literals(node) -> list[str] | None:
  literal string / list-tuple-set-of-strings extraction via ast.literal_eval.
- _AllScanner(cst.CSTVisitor): statically collects module-level __all__ entries (Assign to
  __all__ or tuple targets, AnnAssign with/without value, +=, __all__.append/extend/insert
  with literal args); any other mention (del, non-literal mutation, use inside defs or
  imports, unpacking) marks the module unknown; _extract_all(tree) -> set[str] | None
  returns None when unknown or unhandled mentions remain.
- _names_in_string_annotation(raw: str) -> set[str]: literal_eval + ast.parse(mode="eval")
  collecting ast.Name ids; parse failures yield an empty set.
- _Analyzer(cst.CSTVisitor, METADATA_DEPENDENCIES = (ScopeProvider,)): builds import
  records (Import and ImportFrom; star imports set has_star_import; from x import y counts
  as a module ref when x.y is in the registry; binding qnames via
  scope.get_qualified_names_for), collects attrs (cst.Attribute outside imports;
  MatchClass keywords), kwargs (Arg.keyword), bare globals()/vars() calls (reflects),
  string annotations and PEP 695 type parameters/type aliases (keep_names), and classifies
  every Name token via ScopeProvider: unresolvable -> empty_names (frozen); single qname ->
  counted, ClassScope members never renamed, "<locals>"/"<comprehension>" qnames ->
  local_qnames, dotless non-import qnames -> bare_qnames + module_slot_names; multiple
  qnames -> ambiguous_qnames.
- _analyze(path: Path, name: str, registry, primary) -> _ModuleFacts: read utf-8,
  cst.parse_module, MetadataWrapper(tree, unsafe_skip_copy=True) (node identity must stay
  stable so id() lookups match between analysis and rewrite), run _Analyzer, then
  _extract_all (None => reflects = True).
- _follow_binding(facts: _ModuleFacts, name: str) -> _AliasRecord | None: the single plain
  internal "from X import name" binding (exactly one record, has target, not module_ref,
  no asname).
- class _Plan: package-wide rename decisions. __init__(self, facts: dict[str,
  _ModuleFacts]) freezes union(all __all__ names, all attrs) as frozen_module and all
  kwargs as frozen_kwargs, seeds global_taken = RESERVED | frozen_module | every module's
  identifiers, creates the global short-name generator, and precomputes force_keep pairs
  (module, name): sources of names bound by multiple imports, and sources whose imported
  binding has ambiguous qnames. decide(module_name: str, name: str) -> str is a cached,
  cycle-safe (visiting set -> keep current name) delegation to _decide_uncached, which
  keeps the name when any safety rule fires, follows internal re-export chains
  recursively, keeps external/aliased/module-ref bindings, requires module_slot_names
  membership, and otherwise draws the next globally-unique short name.
  allocate_module_names() -> None walks (module, qname) pairs by descending usage count
  (ties: module name then qname), attributing internal-import binding counts to the
  (target, source_name) pair. finalize_module(facts) -> tuple[dict[str, str], dict[
  tuple[int, int], str]] returns decisions (qname-or-name -> new name; module slots first,
  then import binding qnames mapped to the followed final name, then per-module locally
  unique short names for local_qnames ordered by descending count, skipping frozen/
  protected/keyword-arg names) and edits ((id(import node), alias index) -> new source
  name) for internal non-module-ref imports whose source name changed.
- class _Rewriter(cst.CSTTransformer, METADATA_DEPENDENCIES = (ScopeProvider,)):
  __init__(self, decisions: dict[str, str], alias_edits: dict[tuple[int, int], str]);
  skips Name tokens inside import statements; leave_Name rewrites tokens whose single
  scope qname has a decision; leave_ImportFrom applies alias_edits by (id(original_node),
  index) to ImportAlias.name values; leave_Global / leave_Nonlocal rewrite declaration
  names via scope qnames, with plain module-slot lookup as the fallback for global.
- shorten_names orchestration: discover -> registry -> analyze all files -> _Plan ->
  allocate_module_names() -> per module (sorted by module name): finalize, skip when no
  decisions and no edits, rewrite via wrapper.visit(_Rewriter(...)).code, skip when the
  source is byte-identical, otherwise count as changed and (unless dry_run) write the
  .bak backup then the new source, both through dh.atomic_write(..., encoding="utf-8").

EDGE CASES & ERROR HANDLING
- Missing path raises FileNotFoundError; empty discovery returns False; single-file parse
  failure raises SyntaxError; package-mode parse failures skip the file with a warning
  (importers keep old names, which is always safe) and a trailing "(N file(s) skipped)"
  stderr line in verbose mode.
- Import cycles resolve to "keep the name" (visiting-set guard in _Plan.decide).
- Ambiguous module layouts keep the first file; from x import y where x.y is itself a
  registered module is treated as a module reference, not a value import.
- Unresolvable names freeze rather than break: empty_names, ambiguous_qnames, star
  imports, and reflection set (bare globals/vars, unknown __all__) all force keeps.
- Backups and rewrites are atomic (temp file + rename via dh.atomic_write); dry-run
  performs the identical analysis and rewrite, only the write is skipped.

NON-FUNCTIONAL
- Deterministic: files processed in sorted order, names allocated by descending frequency
  with stable tie-breaks, short names generated from ascii_letters in lexicographic
  product order (a, b, ..., z, A, ..., aa, ...).
- Global short names are unique across the whole package; local names are unique within a
  module and never collide with the module's identifiers, its new module-level names, or
  RESERVED.
- Memory/performance: single parse per file (MetadataWrapper with unsafe_skip_copy), one
  registry walk, cached decisions; _scandir_glob avoids per-entry stat calls.
- The public API surface must stay exactly ["shorten_names"]."""

from __future__ import annotations
import argparse
import ast
import builtins
from collections import Counter
import contextlib
from dataclasses import dataclass, field
from fnmatch import translate
from itertools import count, product
import keyword
import os
from pathlib import Path
import re
import string
import sys
from typing import TYPE_CHECKING, TypeVar

from dh import atomic_write
import libcst as cst
from loguru import logger


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

_DeclT = TypeVar("_DeclT", cst.Global, cst.Nonlocal)
from libcst.metadata import ClassScope, MetadataWrapper, ScopeProvider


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


__all__: list[str] = ["shorten_names"]

RESERVED = set(dir(builtins)) | set(keyword.kwlist)


def _protected(name: str) -> bool:
    """Dunders (name mangling), and the conventional throwaway ``_``."""
    return name.startswith("__") or name == "_"


def _short_names(taken: set[str]) -> Iterator[str]:
    """Yield short identifiers that are not in the live set ``taken``."""
    for size in count(1):
        for chars in product(string.ascii_letters, repeat=size):
            candidate = "".join(chars)
            if candidate not in taken:
                yield candidate


# ---------------------------------------------------------------------------
# Package discovery and import resolution
# ---------------------------------------------------------------------------


def _discover(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    found = []
    for path in sorted(_scandir_glob(root, "*.py", recursive=True)):
        rel = path.relative_to(root)
        if any(part.startswith(".") or part == "__pycache__" for part in rel.parts):
            continue
        found.append(path)
    return found


def _build_registry(files: list[Path], root: Path, root_is_package: bool) -> tuple[dict[str, Path], dict[Path, str]]:
    """Map every plausible dotted import name to a file, and files to their
    canonical module name."""
    registry: dict[str, Path] = {}
    primary: dict[Path, str] = {}
    for path in files:
        parts = list(path.relative_to(root).with_suffix("").parts)
        is_init = bool(parts) and parts[-1] == "__init__"
        if is_init:
            parts = parts[:-1]
        if root_is_package:
            full = ".".join([root.name, *parts])
            alias = ".".join(parts) if parts else None
        else:
            full = ".".join(parts)
            alias = None
        if not full:
            continue
        if full in registry and registry[full] != path:
            continue  # ambiguous layout (mod.py next to mod/); first wins
        registry.setdefault(full, path)
        if alias and alias not in registry:
            registry[alias] = path
        primary.setdefault(path, full)
    return registry, primary


def _resolve_target(module_name: str, is_package: bool, level: int, module_str: str | None) -> str | None:
    """Dotted path an import refers to, or ``None`` if it escapes the root."""
    if level == 0:
        # absolute import: independent of the importing module
        return module_str
    parts = module_name.split(".")
    base = parts if is_package else parts[:-1]
    drop = level - 1
    if drop > len(base):
        return None
    if drop:
        base = base[: len(base) - drop]
    if module_str:
        merged = [*base, *module_str.split(".")]
        return ".".join(merged) if merged else None
    return ".".join(base) if base else None


# ---------------------------------------------------------------------------
# Per-module static analysis
# ---------------------------------------------------------------------------


@dataclass
class _AliasRecord:
    """One ``from X import name [as alias]`` (or ``import X``) clause."""

    node_id: int  # id() of the enclosing ImportFrom/Import
    index: int  # position within .names
    binding: str  # name bound in this module
    asname: str | None
    source_name: str  # name as written on the source side
    target: str | None  # resolved internal module (primary name)
    module_ref: bool  # binds a module object, not a value
    binding_qnames: set[str] = field(default_factory=set)


@dataclass
class _ModuleFacts:
    path: Path
    name: str
    is_package: bool
    source: str = ""
    ok: bool = False
    wrapper: MetadataWrapper | None = None
    # static name collections
    identifiers: set[str] = field(default_factory=set)
    attrs: set[str] = field(default_factory=set)
    kwargs: set[str] = field(default_factory=set)
    empty_names: set[str] = field(default_factory=set)
    keep_names: set[str] = field(default_factory=set)
    qname_counts: Counter = field(default_factory=Counter)
    ambiguous_qnames: set[str] = field(default_factory=set)
    local_qnames: set[str] = field(default_factory=set)
    bare_qnames: set[str] = field(default_factory=set)
    module_slot_names: set[str] = field(default_factory=set)
    aliases: list[_AliasRecord] = field(default_factory=list)
    bindings_by_name: dict[str, list[_AliasRecord]] = field(default_factory=dict)
    import_qnames: set[str] = field(default_factory=set)
    all_names: set[str] | None = None
    has_star_import: bool = False
    reflects: bool = False  # globals()/vars() or unknown __all__


class _NameCollector(cst.CSTVisitor):
    """Collect every ``cst.Name`` node inside a subtree."""

    def __init__(self) -> None:
        "Initialize the instance state from the supplied arguments."
        self.names: list[cst.Name] = []

    def visit_Name(self, node: cst.Name) -> bool:
        self.names.append(node)
        return True

    @classmethod
    def collect(cls, node: cst.CSTNode) -> list[cst.Name]:
        visitor = cls()
        node.visit(visitor)
        return visitor.names


def _string_literal(node: cst.CSTNode) -> str | None:
    if isinstance(node, cst.SimpleString):
        try:
            value = ast.literal_eval(node.value)
        except (ValueError, SyntaxError):
            return None
        return value if isinstance(value, str) else None
    return None


def _string_list_literals(node: cst.CSTNode) -> list[str] | None:
    """Literal string contents of a list/tuple/set of string literals."""
    if not isinstance(node, (cst.List, cst.Tuple, cst.Set)):
        return None
    out: list[str] = []
    for element in node.elements:
        inner = getattr(element, "value", element)
        literal = _string_literal(inner)
        if literal is None:
            return None
        out.append(literal)
    return out


class _AllScanner(cst.CSTVisitor):
    """Statically collect ``__all__`` entries at module flow level."""

    def __init__(self) -> None:
        "Initialize the instance state from the supplied arguments."
        self.names: set[str] = set()
        self.unknown = False
        self.handled: set[int] = set()
        self.mentions: set[int] = set()
        self._in_def = 0
        self._in_import = 0

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        self._in_def += 1
        return True

    def leave_FunctionDef(self, original_node: cst.FunctionDef) -> None:
        self._in_def -= 1

    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        self._in_def += 1
        return True

    def leave_ClassDef(self, original_node: cst.ClassDef) -> None:
        self._in_def -= 1

    def visit_Import(self, node: cst.Import) -> bool:
        self._in_import += 1
        return True

    def leave_Import(self, original_node: cst.Import) -> None:
        self._in_import -= 1

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool:
        self._in_import += 1
        return True

    def leave_ImportFrom(self, original_node: cst.ImportFrom) -> None:
        self._in_import -= 1

    def visit_Name(self, node: cst.Name) -> bool:
        if node.value == "__all__" and not self._in_def and not self._in_import:
            self.mentions.add(id(node))
        return True

    def _is_all(self, target: cst.CSTNode) -> bool:
        return isinstance(target, cst.Name) and target.value == "__all__"

    def _mentions_all(self, target: cst.CSTNode) -> bool:
        return any(n.value == "__all__" for n in _NameCollector.collect(target))

    def visit_Assign(self, node: cst.Assign) -> bool:
        if self._in_def:
            return True
        # libcst wraps plain assign targets in AssignTarget nodes
        targets = [t.target if isinstance(t, cst.AssignTarget) else t for t in node.targets]
        if not any(self._mentions_all(t) for t in targets):
            return True
        literals = _string_list_literals(node.value)
        if literals is None:
            self.unknown = True
            return True
        self.names.update(literals)
        for target in targets:
            if self._is_all(target):
                self.handled.add(id(target))
            else:  # e.g. tuple unpacking containing __all__
                self.unknown = True
        return True

    def visit_AnnAssign(self, node: cst.AnnAssign) -> bool:
        if self._in_def or not self._is_all(node.target):
            return True
        if node.value is None:
            self.handled.add(id(node.target))
            return True
        literals = _string_list_literals(node.value)
        if literals is None:
            self.unknown = True
            return True
        self.names.update(literals)
        self.handled.add(id(node.target))
        return True

    def visit_AugAssign(self, node: cst.AugAssign) -> bool:
        if self._in_def or not self._is_all(node.target):
            return True
        if not isinstance(node.operator, cst.AddAssign):
            self.unknown = True
            return True
        literals = _string_list_literals(node.value)
        if literals is None:
            self.unknown = True
            return True
        self.names.update(literals)
        self.handled.add(id(node.target))
        return True

    def visit_Del(self, node: cst.Del) -> bool:
        if not self._in_def and self._mentions_all(node.target):
            self.unknown = True
        return True

    def visit_Call(self, node: cst.Call) -> bool:
        if self._in_def:
            return True
        func = node.func
        if not (isinstance(func, cst.Attribute) and isinstance(func.value, cst.Name) and func.value.value == "__all__"):
            return True
        attr = func.attr.value
        if attr == "append" and len(node.args) == 1:
            literal = _string_literal(node.args[0].value)
            if literal is not None:
                self.names.add(literal)
                self.handled.add(id(func.value))
                return True
        elif attr == "extend" and len(node.args) == 1:
            literals = _string_list_literals(node.args[0].value)
            if literals is not None:
                self.names.update(literals)
                self.handled.add(id(func.value))
                return True
        elif attr == "insert" and len(node.args) == 2:
            literal = _string_literal(node.args[1].value)
            if literal is not None:
                self.names.add(literal)
                self.handled.add(id(func.value))
                return True
        self.unknown = True
        return True


def _extract_all(tree: cst.Module) -> set[str] | None:
    scanner = _AllScanner()
    tree.visit(scanner)
    if scanner.unknown or (scanner.mentions - scanner.handled):
        return None
    return scanner.names


def _names_in_string_annotation(raw: str) -> set[str]:
    try:
        text = ast.literal_eval(raw)
        if not isinstance(text, str):
            return set()
        parsed = ast.parse(text, mode="eval")
    except (ValueError, SyntaxError):
        return set()
    return {node.id for node in ast.walk(parsed) if isinstance(node, ast.Name)}


class _Analyzer(cst.CSTVisitor):
    """Collect per-module facts needed to plan and apply renames."""

    METADATA_DEPENDENCIES = (ScopeProvider,)

    def __init__(self, facts: _ModuleFacts, registry: dict[str, Path], primary: dict[Path, str]) -> None:
        "Initialize the instance state from the supplied arguments."
        self.f = facts
        self.registry = registry
        self.primary = primary
        self._import_depth = 0

    # -- imports ---------------------------------------------------------

    def visit_Import(self, node: cst.Import) -> bool:
        from libcst.helpers import get_full_name_for_node

        self._import_depth += 1
        for index, alias in enumerate(node.names):
            asname = alias.asname.name.value if alias.asname and isinstance(alias.asname.name, cst.Name) else None
            dotted = get_full_name_for_node(alias.name) or ""
            bound = asname or dotted.split(".")[0]
            self.f.identifiers.update(dotted.split("."))
            if asname:
                self.f.identifiers.add(asname)
            # uses of a plain-import binding resolve to the *module* qname
            # (e.g. ``import libcst as cst`` -> uses of ``cst`` are 'libcst'),
            # which is dotless for single-component modules - those qnames
            # must never be treated as renameable module slots.
            if dotted:
                self.f.import_qnames.add(dotted)
                self.f.import_qnames.add(dotted.split(".")[0])
            if not bound:
                continue
            record = _AliasRecord(
                node_id=id(node),
                index=index,
                binding=bound,
                asname=asname,
                source_name=dotted,
                target=None,
                module_ref=True,
            )
            self.f.aliases.append(record)
            self.f.bindings_by_name.setdefault(bound, []).append(record)
            self.f.module_slot_names.add(bound)
        return True

    def leave_Import(self, original_node: cst.Import) -> None:
        self._import_depth -= 1

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool:
        from libcst.helpers import get_full_name_for_node

        self._import_depth += 1
        module_str = get_full_name_for_node(node.module) if node.module else None
        level = len(node.relative)
        if module_str:
            self.f.identifiers.update(module_str.split("."))
        if isinstance(node.names, cst.ImportStar):
            self.f.has_star_import = True
            return True
        raw_target = None
        target_primary: str | None = None
        if not (level == 0 and module_str is None):
            raw_target = _resolve_target(self.f.name, self.f.is_package, level, module_str)
            if raw_target and raw_target in self.registry:
                target_primary = self.primary.get(self.registry[raw_target])
        try:
            scope = self.get_metadata(ScopeProvider, node)
        except KeyError:
            scope = None
        for index, alias in enumerate(node.names):
            if isinstance(alias, cst.ImportStar):
                self.f.has_star_import = True
                continue
            source_name = (
                alias.name.value if isinstance(alias.name, cst.Name) else (get_full_name_for_node(alias.name) or "")
            )
            asname = alias.asname.name.value if alias.asname and isinstance(alias.asname.name, cst.Name) else None
            binding = asname or source_name
            self.f.identifiers.update(n for n in (source_name, asname) if n)
            # `from x import y` may actually import the submodule x.y
            module_ref = bool(target_primary and raw_target and f"{raw_target}.{source_name}" in self.registry)
            binding_qnames: set[str] = set()
            if scope is not None and isinstance(alias.name, cst.Name):
                with contextlib.suppress(KeyError):
                    binding_qnames = {q.name for q in scope.get_qualified_names_for(alias.name)}
            record = _AliasRecord(
                node_id=id(node),
                index=index,
                binding=binding,
                asname=asname,
                source_name=source_name,
                target=target_primary,
                module_ref=module_ref,
                binding_qnames=binding_qnames,
            )
            self.f.aliases.append(record)
            self.f.bindings_by_name.setdefault(binding, []).append(record)
            self.f.module_slot_names.add(binding)
        return True

    def leave_ImportFrom(self, original_node: cst.ImportFrom) -> None:
        self._import_depth -= 1

    # -- other static name collections ------------------------------------

    def visit_Attribute(self, node: cst.Attribute) -> bool:
        if not self._import_depth:
            self.f.attrs.add(node.attr.value)
        return True

    def visit_MatchClass(self, node: cst.MatchClass) -> bool:
        # `case Point(x=0)` matches by attribute name on the subject
        for keyword in node.kwds:
            self.f.attrs.add(keyword.key.value)
        return True

    def visit_Arg(self, node: cst.Arg) -> bool:
        if node.keyword is not None:
            self.f.kwargs.add(node.keyword.value)
        return True

    def visit_Call(self, node: cst.Call) -> bool:
        if isinstance(node.func, cst.Name) and node.func.value in ("globals", "vars") and not node.args:
            self.f.reflects = True
        return True

    def visit_Annotation(self, node: cst.Annotation) -> bool:
        annotation = node.annotation
        if isinstance(annotation, cst.SimpleString):
            self.f.keep_names.update(_names_in_string_annotation(annotation.value))
        return True

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        self._collect_type_parameters(getattr(node, "type_parameters", None))
        return True

    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        self._collect_type_parameters(getattr(node, "type_parameters", None))
        return True

    def visit_TypeAlias(self, node: cst.TypeAlias) -> bool:  # pragma: no cover - PEP 695
        try:
            self.f.keep_names.add(node.name.value)
            for name in _NameCollector.collect(node.value):
                self.f.keep_names.add(name.value)
        except AttributeError:
            pass
        return True

    def _collect_type_parameters(self, type_parameters: None) -> None:
        if type_parameters is None:
            return
        for name in _NameCollector.collect(type_parameters):
            self.f.keep_names.add(name.value)

    # -- name tokens -------------------------------------------------------

    def visit_Name(self, node: cst.Name) -> bool:
        if self._import_depth:
            return True
        value = node.value
        self.f.identifiers.add(value)
        try:
            scope = self.get_metadata(ScopeProvider, node)
        except KeyError:
            return True  # attribute / global / nonlocal statement token
        if scope is None:
            return True
        try:
            qnames = scope.get_qualified_names_for(node)
        except KeyError:
            return True  # attribute access - handled via self.f.attrs
        if not qnames:
            # unresolvable: builtin-ish, star import, match capture,
            # walrus leaking out of a comprehension, ... -> freeze the name
            self.f.empty_names.add(value)
        elif len(qnames) == 1:
            qname = next(iter(qnames)).name
            self.f.qname_counts[qname] += 1
            if isinstance(scope, ClassScope):
                pass  # class members are attribute-accessible -> never rename
            elif "<locals>" in qname or "<comprehension>" in qname:
                self.f.local_qnames.add(qname)
            elif "." not in qname and qname not in self.f.import_qnames:
                self.f.bare_qnames.add(qname)
                self.f.module_slot_names.add(qname)
        else:
            for qualified in qnames:
                self.f.ambiguous_qnames.add(qualified.name)
        return True


def _analyze(path: Path, name: str, registry: dict[str, Path], primary: dict[Path, str]) -> _ModuleFacts:
    facts = _ModuleFacts(path=path, name=name, is_package=path.name == "__init__.py")
    facts.source = path.read_text(encoding="utf-8")
    tree = cst.parse_module(facts.source)
    # unsafe_skip_copy keeps node identity stable so id() lookups in the
    # rewrite phase match the analysis phase.
    facts.wrapper = MetadataWrapper(tree, unsafe_skip_copy=True)
    facts.wrapper.visit(_Analyzer(facts, registry, primary))
    facts.all_names = _extract_all(tree)
    if facts.all_names is None:
        facts.reflects = True
    facts.ok = True
    return facts


# ---------------------------------------------------------------------------
# Rename planning
# ---------------------------------------------------------------------------


def _follow_binding(facts: _ModuleFacts, name: str) -> _AliasRecord | None:
    """The single plain internal ``from X import name`` binding, if any."""
    records = facts.bindings_by_name.get(name, [])
    if len(records) != 1:
        return None
    record = records[0]
    if record.target and not record.module_ref and not record.asname:
        return record
    return None


class _Plan:
    """Package-wide rename decisions."""

    def __init__(self, facts: dict[str, _ModuleFacts]) -> None:
        "Initialize the instance state from the supplied arguments."
        self.facts = facts
        self.frozen_module: set[str] = set()
        self.frozen_kwargs: set[str] = set()
        for module in facts.values():
            if module.all_names:
                self.frozen_module |= module.all_names
            self.frozen_module |= module.attrs
            self.frozen_kwargs |= module.kwargs
        self.global_taken: set[str] = set(RESERVED) | self.frozen_module
        for module in facts.values():
            self.global_taken |= module.identifiers
        self.global_gen = _short_names(self.global_taken)
        self.force_keep: set[tuple[str, str]] = set()
        self._cache: dict[tuple[str, str], str] = {}
        self._visiting: set[tuple[str, str]] = set()
        self._precompute_force_keep()

    def _precompute_force_keep(self) -> None:
        for module in self.facts.values():
            for records in module.bindings_by_name.values():
                plain = [r for r in records if r.target and not r.module_ref and not r.asname]
                if plain and len(records) > 1:
                    # one name bound by several imports: cannot follow them
                    # all, so every source must keep its name
                    for record in plain:
                        if record.target is not None:
                            self.force_keep.add((record.target, record.source_name))
                if len(records) == 1 and plain and records[0].module_ref:
                    continue
            # ambiguous references through an import binding freeze the source
            for record in module.aliases:
                if record.target and not record.module_ref and record.binding_qnames & module.ambiguous_qnames:
                    self.force_keep.add((record.target, record.source_name))

    # -- module-level decisions -------------------------------------------

    def decide(self, module_name: str, name: str) -> str:
        """Final name for module-level slot ``name`` (unchanged if kept)."""
        key = (module_name, name)
        if key in self._cache:
            return self._cache[key]
        if key in self._visiting:  # import cycle -> keep
            return name
        self._visiting.add(key)
        try:
            new_name = self._decide_uncached(module_name, name)
        finally:
            self._visiting.discard(key)
        self._cache[key] = new_name
        return new_name

    def _decide_uncached(self, module_name: str, name: str) -> str:
        facts = self.facts.get(module_name)
        if facts is None:
            return name  # target module was skipped (e.g. parse failure)
        if (
            _protected(name)
            or name in RESERVED
            or name in facts.import_qnames
            or name in facts.empty_names
            or name in facts.keep_names
            or name in facts.ambiguous_qnames
            or facts.reflects
            or facts.has_star_import
            or name in self.frozen_module
            or (module_name, name) in self.force_keep
        ):
            return name
        record = _follow_binding(facts, name)
        if record is not None and record.target is not None:
            source = self.facts.get(record.target)
            if source is None or record.source_name not in source.module_slot_names:
                return name
            # follow the chain of internal re-exports
            return self.decide(record.target, record.source_name)
        if facts.bindings_by_name.get(name):
            return name  # external / aliased / module-ref import binding
        if name not in facts.module_slot_names:
            return name
        new_name = next(self.global_gen)
        self.global_taken.add(new_name)
        return new_name

    def allocate_module_names(self) -> None:
        """Hand out the globally-unique short names, hottest names first."""
        frequency: Counter = Counter()
        for module in self.facts.values():
            for qname in module.bare_qnames:
                frequency[(module.name, qname)] += module.qname_counts[qname]
            for record in module.aliases:
                if record.target and not record.module_ref and not record.asname:
                    for qname in record.binding_qnames:
                        frequency[(record.target, record.source_name)] += module.qname_counts.get(qname, 0)
        for key in sorted(frequency, key=lambda k: (-frequency[k], k[0], k[1])):
            self.decide(*key)

    # -- per-module finalization ------------------------------------------

    def finalize_module(self, facts: _ModuleFacts) -> tuple[dict[str, str], dict[tuple[int, int], str]]:
        decisions: dict[str, str] = {}
        edits: dict[tuple[int, int], str] = {}

        slot_names = set(facts.bare_qnames) | set(facts.bindings_by_name)
        module_finals: set[str] = set()
        for name in sorted(slot_names):
            new_name = self.decide(facts.name, name)
            module_finals.add(new_name)
            if new_name != name:
                decisions[name] = new_name

        for name, records in facts.bindings_by_name.items():
            follows = _follow_binding(facts, name) is not None
            final = self.decide(facts.name, name) if follows else name
            for record in records:
                if record.target and not record.module_ref:
                    source_new = self.decide(record.target, record.source_name)
                    if source_new != record.source_name:
                        edits[(record.node_id, record.index)] = source_new
                for qname in record.binding_qnames:
                    if name not in (qname, final):
                        decisions[qname] = final

        local_taken = set(facts.identifiers) | module_finals | set(RESERVED)
        local_gen = _short_names(local_taken)
        for qname in sorted(facts.local_qnames, key=lambda q: (-facts.qname_counts[q], q)):
            name = qname.rsplit(".", 1)[-1]
            if (
                qname in facts.ambiguous_qnames
                or name in facts.empty_names
                or name in facts.keep_names
                or name in self.frozen_kwargs
                or _protected(name)
                or name in RESERVED
            ):
                continue
            new_name = next(local_gen)
            local_taken.add(new_name)
            decisions[qname] = new_name
        return decisions, edits


# ---------------------------------------------------------------------------
# Rewriting
# ---------------------------------------------------------------------------


class _Rewriter(cst.CSTTransformer):
    """Apply a qname-keyed decision map plus import-source edits."""

    METADATA_DEPENDENCIES = (ScopeProvider,)

    def __init__(self, decisions: dict[str, str], alias_edits: dict[tuple[int, int], str]) -> None:
        "Initialize the instance state from the supplied arguments."
        self._decisions = decisions
        self._alias_edits = alias_edits
        self._import_depth = 0

    def visit_Import(self, node: cst.Import) -> bool:
        self._import_depth += 1
        return True

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import) -> cst.Import:
        self._import_depth -= 1
        return updated_node

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool:
        self._import_depth += 1
        return True

    def leave_ImportFrom(self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom) -> cst.ImportFrom:
        self._import_depth -= 1
        if isinstance(original_node.names, cst.ImportStar) or isinstance(updated_node.names, cst.ImportStar):
            return updated_node
        new_names = []
        changed = False
        for index, alias in enumerate(updated_node.names):
            if isinstance(alias, cst.ImportAlias):
                new_source = self._alias_edits.get((id(original_node), index))
                if new_source and isinstance(alias.name, cst.Name) and alias.name.value != new_source:
                    alias = alias.with_changes(name=alias.name.with_changes(value=new_source))
                    changed = True
            new_names.append(alias)
        if changed:
            return updated_node.with_changes(names=tuple(new_names))
        return updated_node

    def leave_Name(self, original_node: cst.Name, updated_node: cst.Name) -> cst.Name:
        if self._import_depth:
            return updated_node
        try:
            scope = self.get_metadata(ScopeProvider, original_node)
        except KeyError:
            return updated_node
        if scope is None:
            return updated_node
        try:
            qnames = scope.get_qualified_names_for(original_node)
        except KeyError:
            return updated_node
        if len(qnames) != 1:
            return updated_node
        new_name = self._decisions.get(next(iter(qnames)).name)
        if new_name is not None and new_name != original_node.value:
            return updated_node.with_changes(value=new_name)
        return updated_node

    def _rewrite_declaration(self, original_node: _DeclT, updated_node: _DeclT) -> _DeclT:
        try:
            scope = self.get_metadata(ScopeProvider, original_node)
        except KeyError:
            scope = None
        new_items = []
        changed = False
        for original_item, updated_item in zip(original_node.names, updated_node.names):
            original_name = original_item.name if isinstance(original_item, cst.NameItem) else original_item
            updated_name = updated_item.name if isinstance(updated_item, cst.NameItem) else updated_item
            new_value = None
            if scope is not None:
                try:
                    qnames = scope.get_qualified_names_for(original_name)
                except KeyError:
                    qnames = set()
                if len(qnames) == 1:
                    new_value = self._decisions.get(next(iter(qnames)).name)
            if new_value is None and isinstance(original_node, cst.Global):
                # `global x` always refers to the module-level slot
                new_value = self._decisions.get(updated_name.value)
            if new_value and new_value != updated_name.value:
                updated_name = updated_name.with_changes(value=new_value)
                if isinstance(updated_item, cst.NameItem):
                    updated_item = updated_item.with_changes(name=updated_name)
                else:
                    updated_item = updated_name
                changed = True
            new_items.append(updated_item)
        if changed:
            return updated_node.with_changes(names=new_items)
        return updated_node

    def leave_Global(self, original_node: cst.Global, updated_node: cst.Global) -> cst.Global:
        return self._rewrite_declaration(original_node, updated_node)

    def leave_Nonlocal(self, original_node: cst.Nonlocal, updated_node: cst.Nonlocal) -> cst.Nonlocal:
        return self._rewrite_declaration(original_node, updated_node)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def shorten_names(path: str | Path, backup: bool = True, *, dry_run: bool = False, verbose: bool = False) -> bool:
    """Shorten names in ``path`` (a ``.py`` file or a package directory).

    Returns ``True`` when at least one file was (or would be) changed.  When
    ``backup`` is true, each rewritten file is first copied to
    ``<name>.py.bak``.  ``dry_run`` performs the full analysis and rewrite but
    does not write anything.  In package mode, files that fail to parse are
    skipped with a warning (their importers keep the old names, which is
    always safe); in single-file mode a :class:`SyntaxError` is raised, as
    before.
    """
    target = Path(path)
    if not target.exists():
        msg = f"No such file or directory: {target}"
        raise FileNotFoundError(msg)
    files = _discover(target)
    if not files:
        return False
    root = target if target.is_dir() else target.parent
    root_is_package = (root / "__init__.py").is_file()
    registry, primary = _build_registry(files, root, root_is_package)

    facts: dict[str, _ModuleFacts] = {}
    skipped = 0
    for file_path in files:
        module_name = primary.get(file_path)
        if module_name is None:
            skipped += 1
            continue
        try:
            facts[module_name] = _analyze(file_path, module_name, registry, primary)
        except Exception as exc:  # parse or read failure
            if target.is_file():
                msg = f"Failed to parse {file_path}: {exc}"
                raise SyntaxError(msg) from exc
            skipped += 1
            if verbose:
                print(f"skipped {file_path}: {exc}", file=sys.stderr)
    if not facts:
        return False

    plan = _Plan(facts)
    plan.allocate_module_names()

    changed_any = False
    for module_name in sorted(facts):
        module = facts[module_name]
        decisions, edits = plan.finalize_module(module)
        if not decisions and not edits:
            if verbose:
                print(f"{module.path}: nothing to rename")
            continue
        if module.wrapper is None:
            continue
        rewriter = _Rewriter(decisions, edits)
        new_source = module.wrapper.visit(rewriter).code
        if new_source == module.source:
            if verbose:
                print(f"{module.path}: nothing to rename")
            continue
        changed_any = True
        if verbose:
            print(f"{module.path}: {len(decisions)} names shortened, {len(edits)} import statement(s) updated")
        if not dry_run:
            if backup:
                backup_path = module.path.with_name(module.path.name + ".bak")
                atomic_write(backup_path, module.source, encoding="utf-8")
            atomic_write(module.path, new_source, encoding="utf-8")
    if verbose and skipped:
        print(f"({skipped} file(s) skipped)", file=sys.stderr)
    return changed_any


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(description="Shorten identifier names in a Python file or package.")
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        metavar="PATH",
        help="a .py file or a package directory (default: current directory, recursive)",
    )
    parser.add_argument("--no-backup", action="store_true", help="do not write .bak files")
    parser.add_argument("--dry-run", action="store_true", help="analyze only, write nothing")
    parser.add_argument("-q", "--quiet", action="store_true", help="suppress per-file output")
    return parser


def _main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    changed = False
    try:
        for path in args.paths:
            if shorten_names(path, backup=not args.no_backup, dry_run=args.dry_run, verbose=not args.quiet):
                changed = True
    except (SyntaxError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not args.quiet:
        print("done." if changed else "nothing to change.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
