#!/data/data/com.termux/files/usr/bin/env python
# move_imports.py - lazify (default), hoist (--reverse) or remove unused (--clean) imports.
# Analysis and edits use libcst. No docstrings or annotated fields are relied upon,
# so the script keeps working after comments/docstrings/annotations are stripped.
r"""PROMPT: mi.py, a libcst import mover CLI (lazify/hoist/clean).

PURPOSE & SCOPE
- Single-file tool "move_imports" (file mi.py) for Linux and Termux/Android; shebang
  "#!/data/data/com.termux/files/usr/bin/env python"; VERSION = "3.0.0".
- Three modes over Python sources, all powered by LibCST (hard dependency "import libcst as
  cst"; libcst.helpers.get_full_name_for_node and libcst.metadata providers imported lazily):
  default "lazy" moves top-level imports into the functions that use them; "--reverse" hoists
  function-level imports to module top; "--clean" removes unused imports. Preview-only unless
  --apply; applied runs are journalled and revertible with --undo.
- Robustness principle (documented in the file header comment): analysis and edits must rely
  only on LibCST structure, never on docstrings or annotation fields, so the tool keeps working
  on code stripped of comments/docstrings/annotations.

FUNCTIONAL REQUIREMENTS
- Exit codes: 0 ok; 1 when --check is set and any file would change; 2 on any per-file or
  usage-collected error; 130 on KeyboardInterrupt during the run loop.
- Scan: positional paths (default ["."]); directories are walked for .py/.pyw files (symlinks
  skipped, SKIP_DIRS pruned, sorted traversal); explicit files must be .py/.pyw and non-symlink
  (otherwise stderr "error: not a Python file or directory: {raw}" and error count).
  __init__.py files are skipped unless -i/--include-init.
- Preview output per file (unless -q/--quiet or --json): the path, then "  {line}: {action}"
  for each change, and with -v also "  kept {line}: {import}: {reason}". Final summary line:
  "{files} scanned, {changed} {changed|would change}, {total} import(s), {errors} error(s)".
- --json prints a list of {"path", "changes", "kept", "error"} objects (json.dumps indent=2)
  instead of per-file output (summary still suppressed; the report replaces it).
- -d/--diff prints a unified diff per changed file (headers "a/{path}" / "b/{path}", every line
  newline-terminated), ANSI-colored when enabled: prefixes "+++"/"---" bold (code 1), "@@"
  cyan (36), "+" green (32), "-" red (31), wrapped as ESC[{code}m...ESC[0m.
- Color default "auto": on only when stdout is a tty, "NO_COLOR" is unset, and TERM != "dumb";
  --color choices are auto/always/never.
- Apply path: rewritten bytes are journalled (see ARCHITECTURE), then written atomically;
  failures are reported as "error: {path}: write failed: {exc}" and clear the change list.
- Undo: --undo restores the most recent apply session; per file prints "restored {path}";
  refuses (error "edited since it was rewritten; not overwriting", exit 2 with the remaining
  manifest kept) when the current file no longer hashes to the recorded post-rewrite sha;
  "nothing to undo" prints and exits 1 when no session exists.
- Ctrl-C mid-run prints "interrupted; files already written can be reverted with --undo" to
  stderr and exits 130.
- CLI validation: "--jobs must be at least 1"; "--backup needs --apply"; "--force needs
  --reverse or --undo"; passing both --undo and --force discards the undo and runs a forced
  reverse (re-hoist), matching the --force help text.

PUBLIC INTERFACE
- Constants: VERSION = "3.0.0"; STATE_DIR = ".move_imports"; MAX_BYTES = 8 * 1024 * 1024;
  SKIP_DIRS frozenset {.git, .hg, .svn, .bzr, __pycache__, .mypy_cache, .pytest_cache,
  .ruff_cache, .tox, .nox, .venv, venv, env, .env, node_modules, build, dist, .eggs,
  site-packages, .idea, .vscode, .cache} union {STATE_DIR}; NEVER_LAZY = {"os", "sys",
  "pathlib"}; SIDE_EFFECT_MODULES = ("readline", "rlcompleter", "matplotlib.pyplot",
  "mpl_toolkits.mplot3d", "seaborn"); KEEP_MARKERS = ("noqa", "side effect", "side-effect",
  "side_effect", "not lazy", "not-lazy", "keep at module level", "keep-at-module-level",
  "required at import time"); KEEP_LOCAL_MARKERS = ("noqa", "circular", "keep local",
  "lazy import"); DYNAMIC_CALLS = {"eval", "exec", "globals"}; STDLIB =
  frozenset(sys.stdlib_module_names); IDENT = re.compile(r"[A-Za-z_]\w*"); IMPORT_NODES =
  (cst.Import, cst.ImportFrom); PLANNERS = {"lazy": plan_lazy, "reverse": plan_hoist,
  "clean": plan_clean}.
- class Result: __init__(self, path) sets path, error=None, new_data=None, old_sha="", diff="",
  changes=[], kept=[].
- class Imp: one alias of one import statement; __init__(self, node, alias) derives full =
  alias.evaluated_name, asname = alias.evaluated_alias, bound = asname or full.split(".")[0],
  is_from, level = len(node.relative) for ImportFrom else 0, module (dotted module of an
  ImportFrom via get_full_name_for_node, else the full dotted import), root =
  module.split(".")[0]; property signature -> (is_from, level, module, full, asname); property
  text -> canonical rendering "from {'.' * level}{module} import {full}[ as {asname}]" or
  "import {full}[ as {asname}]".
- class Collector(cst.CSTVisitor): __init__(self, scan_strings); attributes imports (list of
  import nodes), globals, exports, strings (sets), dynamic, dynamic_all (bools); visits
  Import/ImportFrom to collect, Global to record names, SimpleString to harvest identifiers
  when scan_strings, Assign/AnnAssign/AugAssign targeting __all__ and Calls of
  __all__.append/__all__.extend to collect exports (recursive through lists/tuples/sets/
  concatenations and string additions; anything else sets dynamic_all), Calls of
  eval/exec/globals to set dynamic.
- class Info: __init__(self, source, scan_strings=False) wraps the parsed module in
  libcst MetadataWrapper and resolves ScopeProvider, ParentNodeProvider, PositionProvider;
  keeps the source lines split on \r\n|\r|\n; builds Collector facts; builds uses: dict keyed
  (id(import node), bound name) -> list of accesses that resolve to that import; unresolved:
  Counter of names accessed with no referents. Methods: ancestors(node) (generator of
  (node, parent) pairs), text_of(node) (source lines joined, lowercased), line_of(node),
  top_level(node) (statement line whose parent is the Module), guarded(node) (True inside
  Try/TryStar/ClassDef, or inside an If that is not exactly "if TYPE_CHECKING:" guarding the
  import directly; False inside functions), in_signature(access) (annotation or any FunctionDef
  ancestor above the statement body), outer_function(scope) (outermost FunctionScope whose node
  is a FunctionDef, walking up to the global scope).
- class Rewriter(cst.CSTTransformer): __init__(self, drop, add, top); removes dropped aliases
  from Import/ImportFrom nodes (dropping the whole statement with cst.RemoveFromParent when no
  alias remains; fixing the trailing comma when a parenthesized ImportFrom shrinks); strips a
  dangling semicolon from shrunken SimpleStatementLine/SimpleStatementSuite; prunes emptied
  statement lines while carrying their comments forward (into the next statement's leading
  lines, or the block/module footer), substituting cst.Pass() for an emptied IndentedBlock;
  leave_FunctionDef inserts the added import statements right after the (possibly split-off)
  docstring, converting a SimpleStatementSuite body to an IndentedBlock when needed;
  leave_Module prunes and inserts hoisted top imports after the docstring and after any
  contiguous run of top-level import statements (a blank leading line is added when inserting
  directly after a docstring with no import run in between).
- class Journal: __init__(self, state) sets folder = state /
  "{strftime %Y%m%d-%H%M%S}-{time.time_ns()}" and records = []; write(self, result,
  side_backup) guards and persists per the ARCHITECTURE section.
- Functions (signatures as in source, untyped): selected(imp, opts); protected(info, imp,
  opts, is_init, module_name); plan_clean(info, imports, opts, is_init, module_name, result);
  plan_lazy(...same...); import_line(node, aliases); direct_in_scope(info, node, force);
  plan_hoist(...same as plan_clean...); is_docstring(stmt); prune(statements); process(job);
  run_jobs(jobs, workers); walk(root, excludes); excluded(path, root, excludes);
  scan_project(roots); atomic_write(path, data, mode); save_manifest(folder, records);
  undo(state); paint(diff); build_parser(); main(argv=None); guard
  "if __name__ == '__main__': sys.exit(main())".
- argparse (prog "move_imports", description "Lazify, hoist or remove Python imports. Previews
  unless --apply is given.", parsed with parse_intermixed_args): paths nargs="*" default
  ["."]; mutually exclusive -r/--reverse, -x/--clean, -u/--undo; mutually exclusive -a/--apply,
  -c/--check; -f/--force (help: "with --reverse (or --undo): hoist every import found directly
  in a function or class body, skipping the safety checks (markers, name clashes, builtins)");
  -d/--diff; -b/--backup; mutually exclusive -3/--third-party and --stdlib; -e/--exclude
  (append, metavar GLOB); -i/--include-init; -s/--scan-strings (help: "keep names that appear
  inside any string (getattr, mock.patch)"); --root (type=Path, project root for cross-module
  scanning and the state dir); -j/--jobs int default min(4, os.cpu_count() or 1); -v/--verbose;
  -q/--quiet; --json; --color choices auto/always/never default auto; --version
  "%(prog)s {VERSION}".

ARCHITECTURE & ALGORITHMS
- Mode selection: mode = "reverse" if --reverse else "clean" if --clean else "lazy"; opts dict
  {"mode", "constraints", "local", "third_party", "stdlib", "scan_strings", "force"}.
- Import selection (selected()): local = relative import (level > 0) or root module in the
  local-module set; --third-party keeps only non-local non-stdlib; --stdlib keeps only
  non-local stdlib; default keeps everything.
- Shared keep-reasons (protected(), checked in order; matching returns the reason string):
  any KEEP_MARKERS substring in the lowercased statement text -> "marked by comment"; dotted
  name (module.full for from-imports, full otherwise) equal to or a submodule path of a
  SIDE_EFFECT_MODULES entry -> "known side-effect module"; file calls eval/exec/globals ->
  "file uses eval/exec/globals"; __all__ not statically resolvable -> "__all__ is dynamic";
  bound name in __all__ -> "exported by __all__"; bound name seen in a scanned string (only
  with -s) -> "name appears in a string"; another module imports this name (or star-imports
  this module, keyed by module name / package dir name) -> "imported by another module";
  relative import inside __init__.py -> "relative re-export in __init__.py"; "import x as x"
  -> "explicit re-export".
- plan_clean: skip imports that are used or unselected; then protected(); then guarded() ->
  "conditional, try-guarded or class-level"; remaining are dropped with change lines
  "{line}: remove {imp.text}"; kept lines record "{line}: {imp.text}: {reason}". Returns
  (drop, {}, []).
- plan_lazy: only top_level imports; after protected(), further reasons in order: root in
  NEVER_LAZY -> "os/sys/pathlib always stay at top"; the bound name has not exactly one
  module-level assignment -> "name is bound more than once"; name declared global anywhere ->
  "declared global somewhere"; no uses -> "no use found (see --clean)"; then per use: inside a
  signature/annotation -> "used in a function signature or decorator"; used at module or class
  level -> "used at module or class level"; the using function rebinds the name -> "target
  function rebinds the name"; otherwise the function is a move target. Survivors are removed
  at the top and re-inserted into each target function (change line "{line}: move {imp.text}
  -> {sorted function names}"). Returns (drop, add, []) where add maps id(function def node)
  to rebuilt import statement lines.
- plan_hoist: only imports sitting directly in a function body (or, with --force, class
  bodies too; without force, functions not nested inside if/try/with/for/while). Keep-reasons
  in order: KEEP_LOCAL_MARKERS in text -> "marked by comment"; __future__ or side-effect
  module -> "must stay where it is"; same bound name imported with differing signatures ->
  "name is imported in different ways"; name declared global or a builtin -> "global
  declaration or builtin name"; the name is also bound at module level by a different node ->
  "module level already binds the name"; the owning function rebinds it -> "function rebinds
  the name"; a non-top-level module-level import of the same name exists -> "a conditional
  module-level import exists". Reasons are ignored under --force. Survivors are dropped from
  their scope and inserted at the top (dedup by signature; skipped when an identical top-level
  import already exists); change lines "{line}: hoist {imp.text}". Returns (drop, {}, top).
- import_line(node, aliases) rebuilds a standalone cst.SimpleStatementLine from an import node
  and alias subset (commas and semicolons reset to MaybeSentinel.DEFAULT; ImportFrom parens
  removed).
- process(job) with job = (path string, opts dict): reject files over MAX_BYTES ("file is
  larger than the size limit"); read bytes, record sha256; decode with the encoding from
  tokenize.detect_encoding; return early when "import" does not appear in the source; build
  Info; collect Imp objects for every alias of every plain Import/ImportFrom (star imports and
  __future__ from-imports excluded); module_name = parent directory name for __init__.py else
  stem; run the planner; when nothing changes, return; otherwise rewrite via
  Rewriter(drop, add, top), bail out silently if the code is byte-identical, re-encode with
  the original encoding, compile() it (dont_inherit=True) as a syntax gate, and re-analyze:
  newly-unresolved names (Counter difference against the original) abort with "rewrite would
  leave names undefined: {names}". The unified diff is stored on the result. Any exception is
  captured as result.error = "{type name}: {exc}" with changes cleared.
- run_jobs(jobs, workers): ProcessPoolExecutor(max_workers=min(workers, len(jobs))) mapping
  process() when workers > 1 and more than one job; on OSError/ImportError/
  NotImplementedError/RuntimeError prints "warning: process pool unavailable ({exc}); running
  sequentially" to stderr and finishes the remaining jobs in-process.
- scan_project(roots): walks every root (no excludes), collecting local module names
  (directory name for packages, stem otherwise) and cross-module constraints from ImportFrom
  statements: for each, key = last dotted component of the module (or the package directory
  name for relative imports), recording "*" for star imports and the imported names
  otherwise; unparseable files print "warning: cannot scan {path}: {ExceptionType}".
- Journal/undo: state dir is (args.root or cwd).resolve() / STATE_DIR; each apply session is a
  timestamped subfolder holding "{index:05d}.bin" originals, a manifest.json list of
  {"path", "saved", "sha" (sha256 of the new bytes)} written atomically with mode 0o600;
  Journal.write refuses hard-linked targets ("refusing to replace a hard-linked file") and
  files whose hash changed since analysis ("file changed during processing"), optionally
  writes a ".bak" (next free ".bakN" suffix), then atomically replaces the file preserving its
  mode. undo() picks the lexicographically last session folder with a manifest, restores each
  file whose current bytes differ (only when they still hash to the recorded sha), deletes
  blobs as consumed, keeps failed records in the manifest (exit 2), else removes the manifest
  and folder (exit 0).
- atomic_write(path, data, mode): tempfile.mkstemp in the target directory (prefix
  ".{name}.", suffix ".tmp"), write + flush + os.fsync, chmod, os.replace, temp unlinked in a
  finally block.

EDGE CASES & ERROR HANDLING
- Files over 8 MiB, undecodable sources, LibCST parse failures, and rewrite regressions all
  become per-file errors, never abort the run.
- Hard-linked and concurrently-modified files are never overwritten by --apply.
- Symlinked files and directories on SKIP_DIRS are never walked; __init__.py is protected by
  default (relative re-export rule plus --include-init gate).
- Star imports and __future__ imports are never moved or removed.
- --check never writes; --backup only matters with --apply; jobs fall back to sequential
  processing on sandboxed platforms where fork/exec pools are unavailable.
- Output encodings are preserved (PEP 263 detection; re-encoded on write).

NON-FUNCTIONAL
- Determinism: sorted walks, stable change ordering per file, timestamped session folders with
  nanosecond disambiguation.
- Atomicity: every write goes through mkstemp + fsync + os.replace; manifest is written first
  so a crash between manifest and file write is detectable via sha mismatch on undo.
- Analysis never mutates the tree before planning; the rewrite is a single LibCST transform.
- Parallelism: process pool across files (plan/rewrite is CPU-bound); workers default to
  min(4, cpu_count)."""

from __future__ import annotations
import argparse
import builtins
from collections import Counter
import difflib
import fnmatch
from fnmatch import translate
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import time
import tokenize
from typing import TYPE_CHECKING

import libcst as cst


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


VERSION = "3.0.0"
STATE_DIR = ".move_imports"
MAX_BYTES = 8 * 1024 * 1024
SKIP_DIRS = frozenset([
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
    "node_modules",
    "build",
    "dist",
    ".eggs",
    "site-packages",
    ".idea",
    ".vscode",
    ".cache",
]) | {STATE_DIR}
NEVER_LAZY = frozenset({"os", "sys", "pathlib"})
SIDE_EFFECT_MODULES = ("readline", "rlcompleter", "matplotlib.pyplot", "mpl_toolkits.mplot3d", "seaborn")
KEEP_MARKERS = (
    "noqa",
    "side effect",
    "side-effect",
    "side_effect",
    "not lazy",
    "not-lazy",
    "keep at module level",
    "keep-at-module-level",
    "required at import time",
)
KEEP_LOCAL_MARKERS = ("noqa", "circular", "keep local", "lazy import")
DYNAMIC_CALLS = frozenset({"eval", "exec", "globals"})
STDLIB = frozenset(sys.stdlib_module_names)
IDENT = re.compile(r"[A-Za-z_]\w*")
IMPORT_NODES = (cst.Import, cst.ImportFrom)


class Result:
    def __init__(self, path):
        self.path = path
        self.error = None
        self.new_data = None
        self.old_sha = ""
        self.diff = ""
        self.changes = []
        self.kept = []


class Imp:
    # one alias of one import statement
    def __init__(self, node, alias):
        from libcst.helpers import get_full_name_for_node

        self.node = node
        self.alias = alias
        self.full = alias.evaluated_name
        self.asname = alias.evaluated_alias
        self.bound = self.asname or self.full.split(".")[0]
        self.is_from = isinstance(node, cst.ImportFrom)
        self.level = len(node.relative) if self.is_from else 0
        if self.is_from:
            self.module = get_full_name_for_node(node.module) if node.module else ""
        else:
            self.module = self.full
        self.root = self.module.split(".")[0]

    @property
    def signature(self):
        return (self.is_from, self.level, self.module, self.full, self.asname)

    @property
    def text(self):
        tail = f" as {self.asname}" if self.asname else ""
        if self.is_from:
            return f"from {'.' * self.level}{self.module} import {self.full}{tail}"
        return f"import {self.full}{tail}"


class Collector(cst.CSTVisitor):
    def __init__(self, scan_strings):
        self.scan_strings = scan_strings
        self.imports = []
        self.globals = set()
        self.exports = set()
        self.strings = set()
        self.dynamic = False
        self.dynamic_all = False

    def visit_Import(self, node):
        self.imports.append(node)

    def visit_ImportFrom(self, node):
        self.imports.append(node)

    def visit_Global(self, node):
        self.globals.update(item.name.value for item in node.names)

    def visit_SimpleString(self, node):
        if self.scan_strings:
            value = node.evaluated_value
            if isinstance(value, str):
                self.strings.update(IDENT.findall(value))

    def visit_Assign(self, node):
        if any(self._is_all(t.target) for t in node.targets):
            self._export(node.value)

    def visit_AnnAssign(self, node):
        if self._is_all(node.target) and node.value is not None:
            self._export(node.value)

    def visit_AugAssign(self, node):
        if self._is_all(node.target):
            self._export(node.value)

    def visit_Call(self, node):
        from libcst.helpers import get_full_name_for_node

        name = get_full_name_for_node(node.func) or ""
        if name in DYNAMIC_CALLS:
            self.dynamic = True
        elif name in ("__all__.append", "__all__.extend"):
            for arg in node.args:
                self._export(arg.value)

    @staticmethod
    def _is_all(node):
        return isinstance(node, cst.Name) and node.value == "__all__"

    def _export(self, node):
        if isinstance(node, (cst.SimpleString, cst.ConcatenatedString)):
            value = node.evaluated_value
            if isinstance(value, str):
                self.exports.add(value)
        elif isinstance(node, (cst.List, cst.Tuple, cst.Set)):
            for element in node.elements:
                self._export(element.value)
        elif isinstance(node, cst.BinaryOperation):
            self._export(node.left)
            self._export(node.right)
        else:
            self.dynamic_all = True


class Info:
    def __init__(self, source, scan_strings=False):
        from libcst.helpers import get_full_name_for_node
        from libcst.metadata import FunctionScope, MetadataWrapper, ParentNodeProvider, PositionProvider, ScopeProvider

        wrapper = MetadataWrapper(cst.parse_module(source))
        self.tree = wrapper.module
        self.scopes = wrapper.resolve(ScopeProvider)
        self.parents = wrapper.resolve(ParentNodeProvider)
        self.positions = wrapper.resolve(PositionProvider)
        self.lines = re.split(r"\r\n|\r|\n", source)
        self.global_scope = self.scopes[self.tree]
        self.facts = Collector(scan_strings)
        self.tree.visit(self.facts)
        self.uses = {}
        self.unresolved = Counter()
        unique = {id(s): s for s in self.scopes.values() if s is not None}
        for scope in unique.values():
            for access in scope.accesses:
                if not access.referents:
                    self.unresolved[get_full_name_for_node(access.node) or ""] += 1
                for ref in access.referents:
                    node = getattr(ref, "node", None)
                    if isinstance(node, IMPORT_NODES):
                        key = (id(node), ref.name.split(".")[0])
                        self.uses.setdefault(key, []).append(access)

    def ancestors(self, node):
        while node in self.parents:
            parent = self.parents[node]
            yield node, parent
            node = parent

    def text_of(self, node):
        pos = self.positions[node]
        return "\n".join(self.lines[pos.start.line - 1 : pos.end.line]).lower()

    def line_of(self, node):
        return self.positions[node].start.line

    def top_level(self, node):
        line = self.parents.get(node)
        return isinstance(line, cst.SimpleStatementLine) and self.parents.get(line) is self.tree

    def guarded(self, node):
        # conditional or class-level import: never treated as removable
        from libcst.helpers import get_full_name_for_node

        for child, parent in self.ancestors(node):
            if isinstance(parent, cst.FunctionDef):
                return False
            if isinstance(parent, (cst.Try, cst.TryStar, cst.ClassDef)):
                return True
            if isinstance(parent, cst.If):
                test = get_full_name_for_node(parent.test)
                if test not in ("TYPE_CHECKING", "typing.TYPE_CHECKING") or child is not parent.body:
                    return True
        return False

    def in_signature(self, access):
        node = access.node
        if node not in self.parents:
            return access.is_annotation
        return any(isinstance(p, cst.FunctionDef) and c is not p.body for c, p in self.ancestors(node))

    def outer_function(self, scope):
        from libcst.metadata import FunctionScope, MetadataWrapper, ParentNodeProvider, PositionProvider, ScopeProvider

        found = None
        while scope is not None and scope is not self.global_scope:
            if isinstance(scope, FunctionScope) and isinstance(scope.node, cst.FunctionDef):
                found = scope
            scope = scope.parent
        return found


def selected(imp, opts):
    local = imp.level > 0 or imp.root in opts["local"]
    if opts["third_party"]:
        return not local and imp.root not in STDLIB
    if opts["stdlib"]:
        return not local and imp.root in STDLIB
    return True


def protected(info, imp, opts, is_init, module_name):
    # reasons that apply to both lazify and clean
    facts = info.facts
    text = info.text_of(imp.node)
    if any(marker in text for marker in KEEP_MARKERS):
        return "marked by comment"
    dotted = f"{imp.module}.{imp.full}" if imp.is_from else imp.full
    if any(dotted == m or dotted.startswith(m + ".") for m in SIDE_EFFECT_MODULES):
        return "known side-effect module"
    if facts.dynamic:
        return "file uses eval/exec/globals"
    if facts.dynamic_all:
        return "__all__ is dynamic"
    if imp.bound in facts.exports:
        return "exported by __all__"
    if imp.bound in facts.strings:
        return "name appears in a string"
    imported_elsewhere = opts["constraints"].get(module_name, ())
    if "*" in imported_elsewhere or imp.bound in imported_elsewhere:
        return "imported by another module"
    if is_init and imp.level:
        return "relative re-export in __init__.py"
    if imp.asname and imp.asname == imp.full:
        return "explicit re-export"
    return None


def plan_clean(info, imports, opts, is_init, module_name, result):
    drop = {}
    for imp in imports:
        if info.uses.get((id(imp.node), imp.bound)) or not selected(imp, opts):
            continue
        reason = protected(info, imp, opts, is_init, module_name)
        if not reason and info.guarded(imp.node):
            reason = "conditional, try-guarded or class-level"
        line = info.line_of(imp.node)
        if reason:
            result.kept.append(f"{line}: {imp.text}: {reason}")
            continue
        drop.setdefault(id(imp.node), set()).add(id(imp.alias))
        result.changes.append(f"{line}: remove {imp.text}")
    return drop, {}, []


def plan_lazy(info, imports, opts, is_init, module_name, result):
    drop, grouped = {}, {}
    for imp in imports:
        if not info.top_level(imp.node) or not selected(imp, opts):
            continue
        line = info.line_of(imp.node)
        targets = {}
        reason = protected(info, imp, opts, is_init, module_name)
        accesses = info.uses.get((id(imp.node), imp.bound), [])
        if imp.root in NEVER_LAZY:
            reason = "os/sys/pathlib always stay at top"
        elif not reason and len(info.global_scope.assignments[imp.bound]) != 1:
            reason = "name is bound more than once"
        elif not reason and imp.bound in info.facts.globals:
            reason = "declared global somewhere"
        elif not reason and not accesses:
            reason = "no use found (see --clean)"
        for access in accesses:
            if reason:
                break
            if info.in_signature(access):
                reason = "used in a function signature or decorator"
                break
            scope = info.outer_function(access.scope)
            if scope is None:
                reason = "used at module or class level"
            elif imp.bound in scope.assignments:
                reason = "target function rebinds the name"
            else:
                targets[scope.node] = scope.node.name.value
        if reason:
            result.kept.append(f"{line}: {imp.text}: {reason}")
            continue
        drop.setdefault(id(imp.node), set()).add(id(imp.alias))
        for func in targets:
            grouped.setdefault(func, {}).setdefault(imp.node, []).append(imp.alias)
        result.changes.append(f"{line}: move {imp.text} -> {', '.join(sorted(targets.values()))}")
    add = {
        id(func): [import_line(node, aliases) for node, aliases in by_node.items()] for func, by_node in grouped.items()
    }
    return drop, add, []


def import_line(node, aliases):
    names = [a.with_changes(comma=cst.MaybeSentinel.DEFAULT) for a in aliases]
    changes = {"names": names, "semicolon": cst.MaybeSentinel.DEFAULT}
    if isinstance(node, cst.ImportFrom):
        changes.update(lpar=None, rpar=None)
    return cst.SimpleStatementLine(body=[node.with_changes(**changes)])


def direct_in_scope(info, node, force):
    current = info.parents.get(node)
    if isinstance(current, cst.SimpleStatementLine):
        current = info.parents.get(current)
        if not isinstance(current, cst.IndentedBlock):
            return False
    elif not isinstance(current, cst.SimpleStatementSuite):
        return False
    owner = info.parents.get(current)
    if force:
        return isinstance(owner, (cst.FunctionDef, cst.ClassDef))
    if not isinstance(owner, cst.FunctionDef):
        return False
    blockers = (cst.If, cst.Try, cst.TryStar, cst.With, cst.For, cst.While)
    return not any(isinstance(p, blockers) for _, p in info.ancestors(owner))


def plan_hoist(info, imports, opts, is_init, module_name, result):
    by_name = {}
    for imp in imports:
        by_name.setdefault(imp.bound, []).append(imp)
    drop, top, added = {}, [], set()
    for imp in imports:
        if not direct_in_scope(info, imp.node, opts["force"]) or not selected(imp, opts):
            continue
        line = info.line_of(imp.node)
        name = imp.bound
        same = by_name[name]
        scope = info.scopes[imp.node]
        reason = None
        if any(m in info.text_of(imp.node) for m in KEEP_LOCAL_MARKERS):
            reason = "marked by comment"
        elif imp.module == "__future__" or imp.full in SIDE_EFFECT_MODULES:
            reason = "must stay where it is"
        elif any(other.signature != imp.signature for other in same):
            reason = "name is imported in different ways"
        elif name in info.facts.globals or hasattr(builtins, name):
            reason = "global declaration or builtin name"
        elif any(getattr(a, "node", None) not in [o.node for o in same] for a in info.global_scope.assignments[name]):
            reason = "module level already binds the name"
        elif any(getattr(a, "node", None) not in [o.node for o in same] for a in scope.assignments[name]):
            reason = "function rebinds the name"
        elif any(info.scopes[o.node] is info.global_scope and not info.top_level(o.node) for o in same):
            reason = "a conditional module-level import exists"
        if reason and not opts["force"]:
            result.kept.append(f"{line}: {imp.text}: {reason}")
            continue
        drop.setdefault(id(imp.node), set()).add(id(imp.alias))
        at_top = any(o.signature == imp.signature and info.top_level(o.node) for o in same)
        if not at_top and imp.signature not in added:
            added.add(imp.signature)
            top.append(import_line(imp.node, [imp.alias]))
        result.changes.append(f"{line}: hoist {imp.text}")
    return drop, {}, top


def is_docstring(stmt):
    return (
        isinstance(stmt, cst.SimpleStatementLine)
        and bool(stmt.body)
        and isinstance(stmt.body[0], cst.Expr)
        and isinstance(stmt.body[0].value, (cst.SimpleString, cst.ConcatenatedString))
    )


def prune(statements):
    # drop lines emptied by the rewrite, carrying their comments forward
    kept, carry = [], []
    for stmt in statements:
        if isinstance(stmt, cst.SimpleStatementLine) and not stmt.body:
            carry.extend(x for x in stmt.leading_lines if x.comment)
            if stmt.trailing_whitespace.comment:
                carry.append(cst.EmptyLine(comment=stmt.trailing_whitespace.comment))
            continue
        if carry:
            stmt = stmt.with_changes(leading_lines=[*carry, *stmt.leading_lines])
            carry = []
        kept.append(stmt)
    return kept, carry


class Rewriter(cst.CSTTransformer):
    def __init__(self, drop, add, top):
        super().__init__()
        self.drop = drop
        self.add = add
        self.top = top

    def _trim(self, original, updated):
        gone = self.drop.get(id(original))
        if not gone:
            return updated
        kept = [new for old, new in zip(original.names, updated.names) if id(old) not in gone]
        if not kept:
            return cst.RemoveFromParent()
        last = cst.MaybeSentinel.DEFAULT
        if isinstance(updated, cst.ImportFrom) and updated.lpar is not None:
            last = original.names[-1].comma
        kept[-1] = kept[-1].with_changes(comma=last)
        return updated.with_changes(names=kept)

    def leave_Import(self, original_node, updated_node):
        return self._trim(original_node, updated_node)

    def leave_ImportFrom(self, original_node, updated_node):
        return self._trim(original_node, updated_node)

    def _fix_semicolon(self, original, updated):
        if updated.body and len(updated.body) < len(original.body):
            last = updated.body[-1].with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
            return updated.with_changes(body=[*updated.body[:-1], last])
        return updated

    def leave_SimpleStatementLine(self, original_node, updated_node):
        return self._fix_semicolon(original_node, updated_node)

    def leave_SimpleStatementSuite(self, original_node, updated_node):
        return self._fix_semicolon(original_node, updated_node)

    def leave_IndentedBlock(self, original_node, updated_node):
        body, carry = prune(updated_node.body)
        if not body:
            body = [cst.SimpleStatementLine(body=[cst.Pass()])]
        return updated_node.with_changes(body=body, footer=[*carry, *updated_node.footer])

    def leave_FunctionDef(self, original_node, updated_node):
        new = self.add.get(id(original_node))
        if not new:
            return updated_node
        block = updated_node.body
        if isinstance(block, cst.SimpleStatementSuite):
            line = cst.SimpleStatementLine(body=block.body, trailing_whitespace=block.trailing_whitespace)
            block = cst.IndentedBlock(body=[line])
        body = list(block.body)
        index = 0
        if body and is_docstring(body[0]):
            index = 1
            first = body[0]
            if len(first.body) > 1:
                doc = first.body[0].with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
                body[0:1] = [first.with_changes(body=[doc]), first.with_changes(body=first.body[1:], leading_lines=[])]
        body[index:index] = new
        return updated_node.with_changes(body=block.with_changes(body=body))

    def leave_Module(self, original_node, updated_node):
        body, carry = prune(updated_node.body)
        if self.top:
            index = 1 if body and is_docstring(body[0]) else 0
            start = index
            while (
                index < len(body)
                and isinstance(body[index], cst.SimpleStatementLine)
                and all(isinstance(s, IMPORT_NODES) for s in body[index].body)
            ):
                index += 1
            new = list(self.top)
            if index == start and start:
                new[0] = new[0].with_changes(leading_lines=[cst.EmptyLine(indent=False)])
            body[index:index] = new
        return updated_node.with_changes(body=body, footer=[*carry, *updated_node.footer])


PLANNERS = {"lazy": plan_lazy, "reverse": plan_hoist, "clean": plan_clean}


def process(job):
    path_str, opts = job
    path = Path(path_str)
    result = Result(path_str)
    try:
        if path.stat().st_size > MAX_BYTES:
            msg = "file is larger than the size limit"
            raise ValueError(msg)
        data = path.read_bytes()
        result.old_sha = hashlib.sha256(data).hexdigest()
        encoding = tokenize.detect_encoding(io.BytesIO(data).readline)[0]
        source = data.decode(encoding)
        if "import" not in source:
            return result
        info = Info(source, opts["scan_strings"])
        imports = [
            Imp(node, alias)
            for node in info.facts.imports
            if not isinstance(node.names, cst.ImportStar)
            for alias in node.names
        ]
        imports = [i for i in imports if not (i.is_from and i.module == "__future__")]
        module_name = path.parent.name if path.name == "__init__.py" else path.stem
        drop, add, top = PLANNERS[opts["mode"]](info, imports, opts, path.name == "__init__.py", module_name, result)
        if not (drop or add or top):
            return result
        new_source = info.tree.visit(Rewriter(drop, add, top)).code
        if new_source == source:
            result.changes = []
            return result
        new_data = new_source.encode(encoding)
        compile(new_data, path_str, "exec", dont_inherit=True)
        lost = Info(new_source).unresolved - info.unresolved
        if lost:
            msg = f"rewrite would leave names undefined: {', '.join(lost)}"
            raise ValueError(msg)
        result.new_data = new_data
        result.diff = "".join(
            line if line.endswith("\n") else line + "\n"
            for line in difflib.unified_diff(
                source.splitlines(keepends=True),
                new_source.splitlines(keepends=True),
                fromfile=f"a/{path_str}",
                tofile=f"b/{path_str}",
            )
        )
    except Exception as exc:
        result.error = f"{type(exc).__name__}: {exc}"
        result.changes = []
    return result


def run_jobs(jobs, workers):
    from concurrent.futures import ProcessPoolExecutor

    done = 0
    if workers > 1 and len(jobs) > 1:
        try:
            with ProcessPoolExecutor(max_workers=min(workers, len(jobs))) as pool:
                for result in pool.map(process, jobs):
                    yield result
                    done += 1
            return
        except (OSError, ImportError, NotImplementedError, RuntimeError) as exc:
            # workers never write, so finishing sequentially is safe
            print(f"warning: process pool unavailable ({exc}); running sequentially", file=sys.stderr)
    for job in jobs[done:]:
        yield process(job)


def walk(root, excludes):
    for folder, dirs, files in os.walk(root):
        base = Path(folder)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not excluded(base / d, root, excludes))
        for name in sorted(files):
            path = base / name
            if path.suffix in (".py", ".pyw") and not path.is_symlink() and not excluded(path, root, excludes):
                yield path


def excluded(path, root, excludes):
    relative = path.relative_to(root).as_posix()
    return any(fnmatch.fnmatch(relative, g) or fnmatch.fnmatch(path.name, g) for g in excludes)


def scan_project(roots):
    from libcst.helpers import get_full_name_for_node

    constraints, local = {}, set()
    seen = set()
    for root in roots:
        for path in walk(root, []):
            if path in seen:
                continue
            seen.add(path)
            local.add(path.parent.name if path.name == "__init__.py" else path.stem)
            try:
                tree = cst.parse_module(path.read_bytes())
            except Exception as exc:
                print(f"warning: cannot scan {path}: {type(exc).__name__}", file=sys.stderr)
                continue
            found = Collector(False)
            tree.visit(found)
            for node in found.imports:
                if not isinstance(node, cst.ImportFrom):
                    continue
                module = get_full_name_for_node(node.module) if node.module else ""
                key = module.split(".")[-1] if module else path.parent.name
                if isinstance(node.names, cst.ImportStar):
                    constraints.setdefault(key, set()).add("*")
                else:
                    constraints.setdefault(key, set()).update(a.evaluated_name for a in node.names)
    return constraints, local


def atomic_write(path, data, mode):
    import tempfile

    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, mode)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


class Journal:
    def __init__(self, state):
        self.folder = state / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns()}"
        self.records = []

    def write(self, result, side_backup):
        path = Path(result.path)
        stat = path.stat()
        if stat.st_nlink > 1:
            msg = "refusing to replace a hard-linked file"
            raise OSError(msg)
        original = path.read_bytes()
        if hashlib.sha256(original).hexdigest() != result.old_sha:
            msg = "file changed during processing"
            raise OSError(msg)
        mode = stat.st_mode & 0o7777
        self.folder.mkdir(parents=True, exist_ok=True)
        saved = f"{len(self.records):05d}.bin"
        (self.folder / saved).write_bytes(original)
        if side_backup:
            target, number = Path(f"{path}.bak"), 0
            while target.exists():
                number += 1
                target = Path(f"{path}.bak{number}")
            target.write_bytes(original)
        self.records.append({"path": str(path), "saved": saved, "sha": hashlib.sha256(result.new_data).hexdigest()})
        save_manifest(self.folder, self.records)
        atomic_write(path, result.new_data, mode)


def save_manifest(folder, records):
    atomic_write(folder / "manifest.json", json.dumps(records).encode(), 0o600)


def undo(state):
    sessions = sorted(p.parent for p in _scandir_glob(state, "*/manifest.json"))
    if not sessions:
        print("nothing to undo")
        return 1
    folder = sessions[-1]
    records = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    remaining = []
    for record in records:
        path, saved = Path(record["path"]), folder / record["saved"]
        try:
            original, current = saved.read_bytes(), path.read_bytes()
            if current != original:
                if hashlib.sha256(current).hexdigest() != record["sha"]:
                    msg = "edited since it was rewritten; not overwriting"
                    raise OSError(msg)
                atomic_write(path, original, path.stat().st_mode & 0o7777)
                print(f"restored {path}")
            saved.unlink()
        except OSError as exc:
            print(f"error: {path}: {exc}", file=sys.stderr)
            remaining.append(record)
    if remaining:
        save_manifest(folder, remaining)
        return 2
    (folder / "manifest.json").unlink()
    folder.rmdir()
    return 0


def paint(diff):
    codes = (("+++", "1"), ("---", "1"), ("@@", "36"), ("+", "32"), ("-", "31"))
    out = []
    for line in diff.splitlines():
        code = next((c for prefix, c in codes if line.startswith(prefix)), None)
        out.append(f"\033[{code}m{line}\033[0m" if code else line)
    return "\n".join(out)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="move_imports", description="Lazify, hoist or remove Python imports. Previews unless --apply is given."
    )
    add = parser.add_argument
    add("paths", nargs="*", default=["."], help="files or directories (default: .)")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("-r", "--reverse", action="store_true", help="hoist function-level imports to the top")
    action.add_argument("-x", "--clean", action="store_true", help="remove unused imports")
    action.add_argument("-u", "--undo", action="store_true", help="revert the last --apply")
    write = parser.add_mutually_exclusive_group()
    write.add_argument("-a", "--apply", action="store_true", help="write changes")
    write.add_argument("-c", "--check", action="store_true", help="exit 1 if changes are needed")
    add(
        "-f",
        "--force",
        action="store_true",
        help="with --reverse (or --undo): hoist every import found directly in a function "
        "or class body, skipping the safety checks (markers, name clashes, builtins)",
    )
    add("-d", "--diff", action="store_true", help="show unified diffs")
    add("-b", "--backup", action="store_true", help="with --apply, also write .bak files")
    kind = parser.add_mutually_exclusive_group()
    kind.add_argument("-3", "--third-party", action="store_true", help="third-party imports only")
    kind.add_argument("--stdlib", action="store_true", help="stdlib imports only")
    add("-e", "--exclude", action="append", default=[], metavar="GLOB")
    add("-i", "--include-init", action="store_true", help="also process __init__.py")
    add(
        "-s",
        "--scan-strings",
        action="store_true",
        help="keep names that appear inside any string (getattr, mock.patch)",
    )
    add("--root", type=Path, help="project root to scan for cross-module imports")
    add("-j", "--jobs", type=int, default=min(4, os.cpu_count() or 1))
    add("-v", "--verbose", action="store_true", help="explain why imports were kept")
    add("-q", "--quiet", action="store_true", help="errors and summary only")
    add("--json", action="store_true", help="machine-readable report")
    add("--color", choices=("auto", "always", "never"), default="auto")
    add("--version", action="version", version=f"%(prog)s {VERSION}")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_intermixed_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be at least 1")
    if args.backup and not args.apply:
        parser.error("--backup needs --apply")
    if args.force and not (args.reverse or args.undo):
        parser.error("--force needs --reverse or --undo")
    if args.undo and args.force:
        args.undo, args.reverse = False, True
    state = (args.root or Path.cwd()).resolve() / STATE_DIR
    if args.undo:
        return undo(state)

    errors = 0
    files, roots = {}, set()
    if args.root:
        roots.add(args.root.resolve())
    for raw in args.paths:
        path = Path(raw)
        if path.is_dir():
            roots.add(path.resolve())
            found = walk(path.resolve(), args.exclude)
        elif path.is_file() and path.suffix in (".py", ".pyw") and not path.is_symlink():
            roots.add(path.resolve().parent)
            found = [path.resolve()]
        else:
            print(f"error: not a Python file or directory: {raw}", file=sys.stderr)
            errors += 1
            continue
        for item in found:
            if item.name != "__init__.py" or args.include_init:
                files[str(item)] = None

    constraints, local = scan_project(sorted(roots))
    mode = "reverse" if args.reverse else "clean" if args.clean else "lazy"
    opts = {
        "mode": mode,
        "constraints": constraints,
        "local": local,
        "third_party": args.third_party,
        "stdlib": args.stdlib,
        "scan_strings": args.scan_strings,
        "force": args.force,
    }
    color = args.color == "always" or (
        args.color == "auto"
        and sys.stdout.isatty()
        and "NO_COLOR" not in os.environ
        and os.environ.get("TERM") != "dumb"
    )
    journal = Journal(state)
    report, changed, total = [], 0, 0

    try:
        for result in run_jobs([(f, opts) for f in files], args.jobs):
            if result.new_data is not None and args.apply:
                try:
                    journal.write(result, args.backup)
                except OSError as exc:
                    result.error = f"write failed: {exc}"
                    result.changes = []
            if result.error:
                errors += 1
                print(f"error: {result.path}: {result.error}", file=sys.stderr)
            elif result.new_data is not None:
                changed += 1
                total += len(result.changes)
            report.append({"path": result.path, "changes": result.changes, "kept": result.kept, "error": result.error})
            if args.json or args.quiet or result.error:
                continue
            if result.changes or (args.verbose and result.kept):
                print(result.path)
                for line in result.changes:
                    print(f"  {line}")
                if args.verbose:
                    for line in result.kept:
                        print(f"  kept {line}")
            if args.diff and result.diff:
                print(paint(result.diff) if color else result.diff, end="\n")
    except KeyboardInterrupt:
        print("interrupted; files already written can be reverted with --undo", file=sys.stderr)
        return 130

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        verb = "changed" if args.apply else "would change"
        print(f"{len(files)} scanned, {changed} {verb}, {total} import(s), {errors} error(s)")
    if errors:
        return 2
    return 1 if args.check and changed else 0


if __name__ == "__main__":
    sys.exit(main())
