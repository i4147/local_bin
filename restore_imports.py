#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: restore_imports.py (v2.1.0), a CLI that
moves lazy function/class-level imports of pure stdlib modules back to
module top level in Python files, using ast for safety analysis and
LibCST for formatting-preserving rewrites, with a verification pass that
proves the change is import-only before anything is written.

PURPOSE & SCOPE
- Hard dependency: libcst. loguru is imported lazily inside functions
  (logger used for stderr reporting). rich is optional (only for
  --progress; module flag RICH). Shebang
  '#!/data/data/com.termux/files/usr/bin/env python'; Python 3.11+.
- Only imports of pure stdlib modules (sys.stdlib_module_names) that are
  not shadowed by sibling modules are hoisted; everything else is kept
  lazy with a per-name reason.
- Safety contract: a file is rewritten only when the transformation can
  be proven import-only (same multiset of imports, identical code with
  imports/pass stripped, new source compiles).

CLI SURFACE (argparse, description "Move lazy stdlib imports back to top
level.")
- Positional paths (nargs="*", type=Path, default [Path()]).
- --check ("exit 1 if any file would change"); -d/--diff ("show colored
  diff"); -w/--write ("write verified changes"); --backup ("keep .bak
  copies (with --write)"); -j/--jobs (int, default os.cpu_count() or 1,
  help "worker processes (default: cpus)"); --log (type=Path, default
  Path("restore_imports.log"), help "error log file"); --progress
  ("live rich progress bar (needs rich; off when stderr is not a
  terminal)"); --ordered ("report results in path order instead of
  completion order (still live)"); -f/--force (force-hoist imports
  normally kept lazy for safety: KEEP_LAZY modules (platform-specific /
  side-effecting), would-be builtin shadows, and class-level imports
  used as attributes; genuine name conflicts and enclosing-scope
  rebinds are still blocked; use with care); mutually exclusive -v/
  --verbose ("also report unchanged files") and -q/--quiet ("only
  warnings, errors and the final summary"); --color (choices auto|
  always|never, default auto, help "diff coloring (default: auto)");
  --exclude (repeatable, metavar GLOB, help "skip files matching a glob
  (repeatable; matched against the full path and the path relative to
  any root)"); --version printing "<prog> 2.1.0".
- Validation (ap.error): "--check and --apply are mutually exclusive"
  when --check and --write are combined; "--backup requires --apply"
  when --backup is given without --write (messages intentionally use the
  word --apply).
- Exit codes: 0 clean; 1 --check with files that would change; 2 any
  per-file error; 130 interrupted. __main__ guard: raise
  SystemExit(main()).

CORE MODEL
- Key = tuple (module, name_or_None, asname_or_None); module for
  from-imports includes leading dots for relative imports.
- bound_name(key) -> asname or name or module.split(".")[0].
- target_of(key) -> ("from", module, name) when a name exists, else
  ("import", module if asname else module.split(".")[0]).
- ast_keys(node) -> keys for ast Import / ImportFrom nodes.
- Constants: SKIP_DIRS = {".git", ".hg", ".venv", "venv", "env",
  "__pycache__", "node_modules", "site-packages", "build", "dist"};
  KEEP_LAZY = {"__future__", "this", "antigravity", "msvcrt", "winreg",
  "winsound", "nt", "_winapi", "fcntl", "termios", "tty", "pty", "pwd",
  "grp", "posix", "resource", "syslog", "curses", "_curses", "readline",
  "tkinter", "turtle", "idlelib", "ctypes.wintypes"}; SCOPES =
  (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda);
  LOG_FORMAT = "<level>{level: <8}</level> {message}"; LEVEL_STYLES
  mapping loguru levels to rich colors (DEBUG magenta, INFO cyan,
  SUCCESS green, WARNING yellow, ERROR red).
- _key_in_keep_lazy(key): root module, full module, or module.name in
  KEEP_LAZY.
- is_hoistable_module(key, local, force=False) -> bool: False for
  relative imports and star imports; False for KEEP_LAZY keys unless
  force; True only when the root module is in
  sys.stdlib_module_names and not in local (sibling module names).
- other_bindings(node) -> names bound by non-import constructs: Store/
  Del Names, def/class names, args, except/match-capture names, match
  mapping rest.
- analyze(tree: ast.Module, local: frozenset, force=False) -> (approved
  keys, {blocked name: reason}, forced names): one recursive walk with a
  scope chain (def/class names bind in their parent scope, args in their
  function); records every bound name per scope, "global" declarations
  (blocked "declared global"), attribute names used, and import targets
  per bound name. Candidates are hoistable import keys found in the
  bodies of function/async-function/class scopes (not Lambda). Blocking
  reasons: "same name imported from different sources" (multiple
  targets), "would shadow a builtin module-wide" (unless force, then the
  name is recorded as forced), "also defined at module level",
  "rebound in an enclosing scope" (any scope in the candidate's chains
  below module level rebinds it), "class-level import may be used as an
  attribute" (name imported in a class body and also used as an
  attribute somewhere; unless force). approved = candidate keys whose
  bound name is not blocked; the blocked map is filtered to candidate
  names; forced names are the force-enabled exceptions above.

REWRITE PIPELINE (LibCST)
- dotted(node) -> str: cst Name/Attribute chain as a dotted string.
- alias_key(stmt, alias) -> Key for cst Import/ImportFrom (relative
  dots from stmt.relative).
- clean(aliases): resets trailing commas to MaybeSentinel.DEFAULT.
- class Hoister(cst.CSTTransformer): constructor takes the approved key
  set and records found keys in insertion order. split(stmt) -> the
  statement to keep, or None when fully hoisted: non-import statements
  and star imports pass through; approved aliases are removed (recorded
  in found); a partially hoisted statement is rebuilt from the surviving
  aliases (from-imports also drop their parentheses). strip_block(block)
  rewrites an IndentedBlock body line by line: statements are split,
  fully-emptied lines disappear while their comments are preserved
  (leading comment lines and the trailing comment become pending and are
  re-attached to the next line or the block footer), partially emptied
  lines drop their trailing semicolon, and an emptied block becomes a
  single pass statement carrying the pending comments. One-line suites
  are left untouched. leave_FunctionDef / leave_ClassDef apply
  strip_block to the body.
- add_top(module, keys): finds the insertion point after the module
  docstring and any existing leading import block (a docstring is a
  SimpleStatementLine with a single string Expr); computes the missing
  keys, sorted by (is from-import, module, name, asname); plain imports
  render "import X[ as Y]" first, then one "from M import a, b" line
  per module; statements are parsed with cst.parse_statement and
  inserted after the last __future__ import when one exists, else at the
  top of the import block; when inserting at index 0 the original first
  statement's leading lines (shebang/encoding comments) move onto the
  new first import; interior insertions get one blank EmptyLine above;
  when inserting right before a statement whose leading lines are all
  comments, two blank EmptyLines are prepended to it.
- is_type_checking_test(test) -> bool: matches TYPE_CHECKING, typing.
  TYPE_CHECKING, t.TYPE_CHECKING in any case (Name or Attribute).
- prune_type_checking(module, hoisted): removes hoisted imports that are
  duplicated inside a module-level "if TYPE_CHECKING:" block (exact
  duplicates only); an emptied if without else/elif is dropped entirely
  with its comments preserved onto the next statement or the module
  footer; a non-empty if is stripped via the same block logic, gaining a
  pass only when it must keep a branch.
- verify(old, new, filename): compile(new, filename, "exec",
  dont_inherit=True); parse both with ast; the Counters of ast_keys over
  each tree must have equal key sets (else ValueError "imports lost or
  invented: <symmetric difference>"); ast.dump of both trees visited by
  _Skeleton must be equal (else ValueError "non-import code changed").
  _Skeleton(ast.NodeTransformer) removes Import/ImportFrom/Pass
  statements from every body/orelse/finalbody and drops if-statements
  emptied down to a TYPE_CHECKING test.
- transform(data, filename, local, force=False) -> (new bytes, hoisted
  names list, blocked dict, forced names list): analyze; no approved
  keys or nothing found by the Hoister -> input unchanged; otherwise
  hoist, prune type-checking duplicates, add top-level imports, verify,
  and re-parse the result as a final sanity check.
- @dataclass Result(path, changed=False, names=(), blocked=(), forced=(),
  diff="", error="").
- write_atomic(path, data): mkstemp in the parent dir (suffix ".tmp"),
  write, shutil.copymode, replace, unlink-missing_ok cleanup.
- make_backup(path): first free "<name>.bak" or "<name>.bakN" via
  shutil.copy2.
- process(job): accepts a 5-tuple (path, want_diff, apply, backup,
  force) or a legacy 4-tuple (force False); computes local = frozenset
  of stems of sibling *.py files and sibling package directories
  (directories containing __init__.py); runs transform; on change,
  optionally computes a unified diff (difflib, keepends, fromfile
  "a/<path>" tofile "b/<path>", every line newline-terminated) and
  optionally backs up and writes atomically; any exception returns a
  Result carrying traceback.format_exc() (file left untouched).

DISCOVERY & OUTPUT
- is_excluded(path, root, patterns): fnmatch against the full path
  string and, when possible, the path relative to root.
- collect(paths, excludes=()) -> sorted list: files pass through;
  directories are walked for *.py (os.scandir glob helper) with SKIP_DIRS
  pruned from intermediate components; symlinks, the script itself
  (resolved __file__) and excluded files are skipped; missing paths log
  an error via loguru ("no such path: {}"); dedupe by resolved path.
- colorize(diff, tty=None): per-line ANSI codes - +++/--- bold (1), @@
  cyan (36), + green (32), - red (31), context default (0) - joined with
  newlines plus a trailing newline; tty defaults to stdout isatty and
  NO_COLOR unset.
- should_color(mode, is_terminal): always True / never False / auto =
  terminal and NO_COLOR unset.
- class Reporter: context manager that configures loguru on enter
  (logger.remove(); a file sink at args.log with level ERROR,
  delay=True, rotation "1 MB"; a stderr sink at level INFO with
  LOG_FORMAT and a filter that, in --quiet mode, passes only records at
  level number >= 30 or bound with extra final). start(total) swaps the
  stderr sink for a rich Progress (Spinner, description, Bar, M/N,
  percent, elapsed, remaining, dim status columns; task "imports") on a
  stderr Console honoring --color, only when --progress was requested,
  rich is importable (else logger.warning "--progress ignored: the rich
  package is not available") and stderr is a terminal (else logger.info
  "--progress disabled: stderr is not a terminal"); loguru is then
  routed through a rich sink styled by LEVEL_STYLES. result(r) updates
  the bar status ("error|changed|ok <name>", truncated to 48 chars with
  "..."), counts errors/forced/changed, logs: errors as
  logger.error("<path> (left untouched)\n<traceback>"); blocked names
  as logger.warning("<path>: kept '<name>' lazy: <reason>"); forced
  names as logger.warning("<path>: force-hoisted <names> (verify on
  every target platform)"); changes as logger.info("<fixed|would fix>
  <path>: <sorted names>") followed by the (colored) diff on stdout or
  the rich console; unchanged files logged only with --verbose.
  summary() logs "interrupted after <n> of <m> files" when interrupted,
  then a final record (bound final=True) "<n> files, <c> <changed|to
  change>, <e> errors" plus ", <k> file(s) with force-hoisted imports"
  when any were forced.
- run(jobs, workers, reporter): workers == 1 processes serially via
  map; otherwise multiprocessing.Pool(workers, initializer=_ignore_sigint)
  (children ignore SIGINT so the parent coordinates shutdown), results
  consumed via imap (with --ordered) or imap_unordered, chunksize 4,
  each result reported as it arrives; KeyboardInterrupt marks the
  reporter interrupted and terminates the pool.
- main() -> int: parse; validate; with Reporter: collect files, build
  5-tuple jobs, clamp workers to max(1, min(jobs, len(jobs))), run,
  summary; return 130 when interrupted, 2 when any error, 1 when
  --check and any change, else 0.

EDGE CASES & ERROR HANDLING
- Relative imports, star imports, __future__ imports, KEEP_LAZY modules,
  builtin-shadowing names, class-attribute-style imports, names rebound
  in enclosing scopes and duplicate-module-level definitions are never
  hoisted without --force (and some never).
- Any per-file failure (parse error, verification failure, IO error)
  becomes an error Result; the file is left untouched; exit code 2.
- Diffs and writes only happen for files whose transformation passed
  verification; --backup writes .bak/.bakN copies before writing.
- Ctrl-C: workers ignore it, the parent terminates the pool and exits
  130 with a partial summary.

NON-FUNCTIONAL
- LibCST preserves all formatting/comments; only the necessary lines
  change. Comments attached to hoisted imports are preserved.
- Parallelism via process pool (default cpu_count); deterministic file
  order; --ordered makes reporting deterministic too.
- Atomic writes preserve file mode; the error log rotates at 1 MB."""

from __future__ import annotations
import argparse
import ast
import builtins
from collections import Counter
import contextlib
from dataclasses import dataclass
import difflib
from fnmatch import fnmatch, translate
import os
from pathlib import Path
import re
import shutil
import signal
import sys
import traceback
from typing import TYPE_CHECKING, Any, Self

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


try:  # optional: only needed for --progress
    from rich.console import Console
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        Progress,
        SpinnerColumn,
        TaskProgressColumn,
        TextColumn,
        TimeElapsedColumn,
        TimeRemainingColumn,
    )
    from rich.text import Text

    RICH = True
except ImportError:
    RICH = False

__version__: str = "2.1.0"

SKIP_DIRS: set[str] = {
    ".git",
    ".hg",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    "node_modules",
    "site-packages",
    "build",
    "dist",
}

# Platform-specific, optional or side-effecting: these are often lazy on purpose.
KEEP_LAZY: set[str] = {
    "__future__",
    "this",
    "antigravity",
    "msvcrt",
    "winreg",
    "winsound",
    "nt",
    "_winapi",
    "fcntl",
    "termios",
    "tty",
    "pty",
    "pwd",
    "grp",
    "posix",
    "resource",
    "syslog",
    "curses",
    "_curses",
    "readline",
    "tkinter",
    "turtle",
    "idlelib",
    "ctypes.wintypes",
}

SCOPES: tuple[Any, ...] = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)

# A key is (module, name_or_None, asname_or_None).
Key = tuple


def bound_name(key: Key) -> str:
    module, name, asname = key
    return asname or name or module.split(".")[0]


def target_of(key: Key) -> tuple:
    """What the bound name refers to; equal targets can safely share one name."""
    module, name, asname = key
    if name:
        return ("from", module, name)
    return ("import", module if asname else module.split(".")[0])


def ast_keys(node: ast.AST) -> list[Key]:
    if isinstance(node, ast.Import):
        return [(a.name, None, a.asname) for a in node.names]
    if isinstance(node, ast.ImportFrom):
        module = "." * node.level + (node.module or "")
        return [(module, a.name, a.asname) for a in node.names]
    return []


def _key_in_keep_lazy(key: Key) -> bool:
    module, name, _ = key
    root = module.split(".")[0]
    full = f"{module}.{name}" if name else module
    return root in KEEP_LAZY or module in KEEP_LAZY or full in KEEP_LAZY


def is_hoistable_module(key: Key, local: frozenset, force: bool = False) -> bool:
    module, name, _ = key
    if module.startswith(".") or name == "*":
        return False
    root = module.split(".")[0]
    if not force and _key_in_keep_lazy(key):
        return False
    return root in sys.stdlib_module_names and root not in local


def other_bindings(node: ast.AST) -> list[str]:
    """Names bound by this node through anything except an import."""
    if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
        return [node.id]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.arg):
        return [node.arg]
    if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
        return [node.name]
    if isinstance(node, ast.MatchMapping) and node.rest:
        return [node.rest]
    return []


def analyze(tree: ast.Module, local: frozenset, force: bool = False) -> tuple[set, dict, set]:
    """Return (approved keys, {blocked name: reason}, {forced names}).

    With ``force=True`` imports that would otherwise be kept lazy for
    safety reasons are hoisted anyway: ``KEEP_LAZY`` modules, imports
    that would shadow a builtin, and class-level imports that appear to
    be accessed as class attributes.  Genuine name conflicts (same name
    bound differently, rebinding in an enclosing scope, duplicate
    module-level definition) are still blocked.
    """
    candidates: dict[Key, list] = {}
    targets: dict[str, set] = {}
    binds: dict[int, set] = {}
    blocked: dict[str, str] = {}
    forced: set[str] = set()
    class_imports: set = set()
    attributes: set = set()

    def walk(node: ast.AST, chain: tuple) -> None:
        scope = chain[-1]
        for name in other_bindings(node):
            # a def/class name belongs to the parent scope, args to their function
            binds.setdefault(id(scope), set()).add(name)
        if isinstance(node, ast.Global):
            for name in node.names:
                blocked[name] = "declared global"
        if isinstance(node, ast.Attribute):
            attributes.add(node.attr)
        for key in ast_keys(node):
            if key[1] == "*":
                continue
            targets.setdefault(bound_name(key), set()).add(target_of(key))
        if isinstance(node, SCOPES):
            chain = (*chain, node)
            if not isinstance(node, ast.Lambda):
                for stmt in node.body:
                    for key in ast_keys(stmt):
                        if is_hoistable_module(key, local, force):
                            candidates.setdefault(key, []).append(chain)
                            if force and _key_in_keep_lazy(key):
                                forced.add(bound_name(key))
                            if isinstance(node, ast.ClassDef):
                                class_imports.add(bound_name(key))
        for child in ast.iter_child_nodes(node):
            walk(child, chain)

    walk(tree, (tree,))

    for key, chains in candidates.items():
        name = bound_name(key)
        if len(targets[name]) > 1:
            blocked[name] = "same name imported from different sources"
        elif hasattr(builtins, name):
            if force:
                forced.add(name)
            else:
                blocked[name] = "would shadow a builtin module-wide"
        elif name in binds.get(id(tree), ()):
            blocked[name] = "also defined at module level"
        elif any(name in binds.get(id(s), ()) for c in chains for s in c[1:]):
            blocked[name] = "rebound in an enclosing scope"
        elif name in class_imports and name in attributes:
            if force:
                forced.add(name)
            else:
                blocked[name] = "class-level import may be used as an attribute"
    approved = {k for k in candidates if bound_name(k) not in blocked}
    names = {bound_name(k) for k in candidates}
    return approved, {n: r for n, r in blocked.items() if n in names}, forced


def dotted(node: cst.BaseExpression | None) -> str:
    if node is None:
        return ""
    if isinstance(node, cst.Name):
        return node.value
    return f"{dotted(node.value)}.{node.attr.value}"


def alias_key(stmt: cst.Import | cst.ImportFrom, alias: cst.ImportAlias) -> Key:
    asname = alias.asname.name.value if alias.asname else None
    if isinstance(stmt, cst.Import):
        return (dotted(alias.name), None, asname)
    module = "." * len(stmt.relative) + dotted(stmt.module)
    return (module, dotted(alias.name), asname)


def clean(aliases: list) -> list:
    return [a.with_changes(comma=cst.MaybeSentinel.DEFAULT) for a in aliases]


class Hoister(cst.CSTTransformer):
    def __init__(self, approved: set) -> None:
        super().__init__()
        self.approved = approved
        self.found: dict[Key, None] = {}

    def split(self, stmt: ast.stmt):
        """Return the statement to keep, or None if everything was hoisted."""
        if not isinstance(stmt, (cst.Import, cst.ImportFrom)):
            return stmt
        if isinstance(stmt.names, cst.ImportStar):
            return stmt
        keep = []
        for alias in stmt.names:
            key = alias_key(stmt, alias)
            if key in self.approved:
                self.found[key] = None
            else:
                keep.append(alias)
        if len(keep) == len(stmt.names):
            return stmt
        if not keep:
            return None
        changes = {"names": clean(keep)}
        if isinstance(stmt, cst.ImportFrom):
            changes.update(lpar=None, rpar=None)
        return stmt.with_changes(**changes)

    def strip_block(self, block: Any):
        if not isinstance(block, cst.IndentedBlock):
            return block  # one-line suites are left untouched
        body, pending = [], []
        for line in block.body:
            if isinstance(line, cst.SimpleStatementLine):
                small = [s for s in map(self.split, line.body) if s is not None]
                if not small:
                    pending += [x for x in line.leading_lines if x.comment]
                    if line.trailing_whitespace.comment:
                        pending.append(cst.EmptyLine(comment=line.trailing_whitespace.comment))
                    continue
                if len(small) != len(line.body):
                    small[-1] = small[-1].with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
                line = line.with_changes(body=small)
            if pending:
                line = line.with_changes(leading_lines=[*pending, *line.leading_lines])
                pending = []
            body.append(line)
        if not body:
            body = [cst.SimpleStatementLine([cst.Pass()], leading_lines=pending)]
            pending = []
        changes = {"body": body}
        if pending:
            changes["footer"] = [*pending, *block.footer]
        return block.with_changes(**changes)

    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.CSTNode:
        return updated_node.with_changes(body=self.strip_block(updated_node.body))

    def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef) -> cst.CSTNode:
        return updated_node.with_changes(body=self.strip_block(updated_node.body))


def is_docstring(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, cst.SimpleStatementLine)
        and len(stmt.body) == 1
        and isinstance(stmt.body[0], cst.Expr)
        and isinstance(stmt.body[0].value, (cst.SimpleString, cst.ConcatenatedString))
    )


def is_import_line(stmt: ast.stmt) -> bool:
    return isinstance(stmt, cst.SimpleStatementLine) and all(
        isinstance(s, (cst.Import, cst.ImportFrom)) for s in stmt.body
    )


def add_top(module: cst.Module, keys: list) -> cst.Module:
    body = list(module.body)
    start = 1 if body and is_docstring(body[0]) else 0
    end = start
    while end < len(body) and is_import_line(body[end]):
        end += 1
    present = set()
    for line in body[start:end]:
        for stmt in line.body:
            if not isinstance(stmt.names, cst.ImportStar):
                present.update(alias_key(stmt, a) for a in stmt.names)
    missing = sorted(
        (k for k in keys if k not in present), key=lambda k: (k[1] is not None, k[0], k[1] or "", k[2] or "")
    )
    if not missing:
        return module
    lines, grouped = [], {}
    for mod, name, asname in missing:
        text = (name or mod) + (f" as {asname}" if asname else "")
        if name:
            grouped.setdefault(mod, []).append(text)
        else:
            lines.append(f"import {text}")
    lines += [f"from {m} import {', '.join(n)}" for m, n in grouped.items()]
    new = [cst.parse_statement(x) for x in lines]
    # place after the last __future__ import, otherwise before the other imports
    at = start
    for i in range(start, end):
        if any(isinstance(s, cst.ImportFrom) and dotted(s.module) == "__future__" for s in body[i].body):
            at = i + 1
    if at == 0 and body:
        # keep shebang/header comments above the inserted imports
        new[0] = new[0].with_changes(leading_lines=body[0].leading_lines)
        body[0] = body[0].with_changes(leading_lines=[])
    elif at:
        new[0] = new[0].with_changes(leading_lines=[cst.EmptyLine()])
    if at == end and at < len(body) and not any(not x.comment for x in body[at].leading_lines):
        body[at] = body[at].with_changes(leading_lines=[cst.EmptyLine(), cst.EmptyLine(), *body[at].leading_lines])
    body[at:at] = new
    return module.with_changes(body=body)


def is_type_checking_test(test: cst.BaseExpression) -> bool:
    """Match `TYPE_CHECKING`, `typing.TYPE_CHECKING`, `t.TYPE_CHECKING`, any case."""
    node = test.attr if isinstance(test, cst.Attribute) else test
    return isinstance(node, cst.Name) and node.value.upper() == "TYPE_CHECKING"


def prune_type_checking(module: cst.Module, hoisted: set) -> cst.Module:
    """Remove hoisted imports that are repeated under a module-level `if TYPE_CHECKING:`.

    Only exact duplicates go. An `if` left empty is dropped, or gets `pass`
    when it has an `else`/`elif` branch, which is left as it is.
    """
    pruner = Hoister(hoisted)
    body, pending = [], []
    for stmt in module.body:
        if isinstance(stmt, cst.If) and is_type_checking_test(stmt.test):
            suite = stmt.body
            block = isinstance(suite, cst.IndentedBlock)
            lines = suite.body if block else [suite]
            emptied = all(
                isinstance(line, (cst.SimpleStatementLine, cst.SimpleStatementSuite))
                and all(pruner.split(s) is None for s in line.body)
                for line in lines
            )
            if emptied and stmt.orelse is None:
                # the whole `if` goes; keep its comments
                pending += [x for x in stmt.leading_lines if x.comment]
                nodes = [suite, *lines] if block else [suite]
                for node in nodes:
                    pending += [x for x in getattr(node, "leading_lines", ()) if x.comment]
                    trailing = getattr(node, "trailing_whitespace", getattr(node, "header", None))
                    if trailing is not None and trailing.comment:
                        pending.append(cst.EmptyLine(comment=trailing.comment))
                if block:
                    pending += [x for x in suite.footer if getattr(x, "comment", None)]
                continue
            if block:
                stmt = stmt.with_changes(body=pruner.strip_block(suite))
            else:
                small = [s for s in map(pruner.split, suite.body) if s is not None]
                if small:
                    small[-1] = small[-1].with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
                stmt = stmt.with_changes(body=suite.with_changes(body=small or [cst.Pass()]))
        if pending:
            stmt = stmt.with_changes(leading_lines=[*pending, *stmt.leading_lines])
            pending = []
        body.append(stmt)
    changes = {"body": body}
    if pending:
        changes["footer"] = [*pending, *module.footer]
    return module.with_changes(**changes)


class _Skeleton(ast.NodeTransformer):
    """Drop imports and `pass` so only the real code is compared."""

    def generic_visit(self, node: cst.CSTNode) -> ast.AST | None:
        super().generic_visit(node)
        for field in ("body", "orelse", "finalbody"):
            stmts = getattr(node, field, None)
            if isinstance(stmts, list):
                stmts[:] = [s for s in stmts if not isinstance(s, (ast.Import, ast.ImportFrom, ast.Pass))]
        if isinstance(node, ast.If) and not node.body and not node.orelse:
            test = node.test
            name = getattr(test, "attr", getattr(test, "id", ""))
            if name.upper() == "TYPE_CHECKING":
                return None  # an emptied type-checking block may be removed
        return node


def verify(old: bytes, new: bytes, filename: str) -> None:
    """Raise if the result is not provably an import-only change."""
    compile(new, filename, "exec", dont_inherit=True)
    a, b = ast.parse(old), ast.parse(new)

    def keys(tree: ast.AST):
        return Counter(k for n in ast.walk(tree) for k in ast_keys(n))

    before, after = keys(a), keys(b)
    if set(before) != set(after):
        msg = f"imports lost or invented: {set(before) ^ set(after)}"
        raise ValueError(msg)
    if ast.dump(_Skeleton().visit(a)) != ast.dump(_Skeleton().visit(b)):
        msg = "non-import code changed"
        raise ValueError(msg)


def transform(data: bytes, filename: str, local: frozenset, force: bool = False) -> tuple[bytes, list, dict, list]:
    approved, blocked, forced = analyze(ast.parse(data, filename), local, force)
    if not approved:
        return data, [], blocked, []
    module = cst.parse_module(data)
    hoister = Hoister(approved)
    stripped = module.visit(hoister)
    if not hoister.found:
        return data, [], blocked, []
    stripped = prune_type_checking(stripped, set(hoister.found))
    new = add_top(stripped, list(hoister.found)).bytes
    verify(data, new, filename)
    cst.parse_module(new)
    hoisted_names = {bound_name(k) for k in hoister.found}
    forced_names = sorted(n for n in forced if n in hoisted_names)
    return new, [bound_name(k) for k in hoister.found], blocked, forced_names


@dataclass
class Result:
    path: Path
    changed: bool = False
    names: tuple = ()
    blocked: tuple = ()
    forced: tuple = ()
    diff: str = ""
    error: str = ""


def write_atomic(path: Path, data: bytes) -> None:
    import tempfile

    fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        shutil.copymode(path, tmp)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def make_backup(path: Path) -> Path:
    dest, n = path.with_name(path.name + ".bak"), 1
    while dest.exists():
        dest, n = path.with_name(f"{path.name}.bak{n}"), n + 1
    shutil.copy2(path, dest)
    return dest


def process(job: tuple) -> Result:
    if len(job) == 5:
        path, want_diff, apply, backup, force = job
    else:  # backwards compatibility with 4-tuples
        path, want_diff, apply, backup = job
        force = False
    try:
        data = path.read_bytes()
        local = frozenset(p.stem for p in path.parent.iterdir() if p.suffix == ".py" or (p / "__init__.py").is_file())
        new, names, blocked, forced = transform(data, str(path), local, force)
        res = Result(path, new != data, tuple(names), tuple(blocked.items()), tuple(forced))
        if res.changed and want_diff:
            res.diff = "".join(
                line if line.endswith("\n") else line + "\n"
                for line in difflib.unified_diff(
                    data.decode("utf-8", "replace").splitlines(keepends=True),
                    new.decode("utf-8", "replace").splitlines(keepends=True),
                    f"a/{path}",
                    f"b/{path}",
                )
            )
        if res.changed and apply:
            if backup:
                make_backup(path)
            write_atomic(path, new)
        return res
    except Exception:
        return Result(path, error=traceback.format_exc())


def is_excluded(path: Path, root: Path, patterns: list) -> bool:
    """A --exclude glob matches the full path or the path relative to root."""
    if not patterns:
        return False
    candidates = [str(path)]
    with contextlib.suppress(ValueError):
        candidates.append(str(path.relative_to(root)))
    return any(fnmatch(c, pat) for pat in patterns for c in candidates)


def collect(paths: list, excludes: list = ()) -> list:
    from loguru import logger

    me = Path(__file__).resolve()
    found = {}
    for root in paths:
        if root.is_file():
            files = [root]
        elif root.is_dir():
            files = (
                p
                for p in _scandir_glob(root, "*.py", recursive=True)
                if not SKIP_DIRS.intersection(p.relative_to(root).parts[:-1])
            )
        else:
            logger.error("no such path: {}", root)
            continue
        for f in files:
            if f.is_file() and not f.is_symlink() and f.resolve() != me and not is_excluded(f, root, excludes):
                found[f.resolve()] = f
    return sorted(found.values())


def colorize(diff: str, tty: bool | None = None) -> str:
    if tty is None:  # original behavior: color only on a stdout tty without NO_COLOR
        tty = sys.stdout.isatty() and "NO_COLOR" not in os.environ
    if not tty:
        return diff
    out = []
    for line in diff.splitlines():
        if line.startswith(("+++", "---")):
            code = "1"
        elif line.startswith("@@"):
            code = "36"
        elif line.startswith("+"):
            code = "32"
        elif line.startswith("-"):
            code = "31"
        else:
            code = "0"
        out.append(f"\033[{code}m{line}\033[0m")
    return "\n".join(out) + "\n"


def should_color(mode: str, is_terminal: bool) -> bool:
    if mode == "always":
        return True
    if mode == "never":
        return False
    return is_terminal and "NO_COLOR" not in os.environ


def _ignore_sigint() -> None:
    """Workers ignore Ctrl-C so only the parent coordinates the shutdown."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)


LOG_FORMAT: str = "<level>{level: <8}</level> {message}"

# rich styles used for loguru levels when the progress bar is active.
LEVEL_STYLES: dict[str, str] = {
    "DEBUG": "magenta",
    "INFO": "cyan",
    "SUCCESS": "green",
    "WARNING": "yellow",
    "ERROR": "red",
}


class Reporter:
    """Live per-file reporting.

    Plain mode reproduces the original output exactly (loguru lines on
    stderr, colored diffs on stdout).  Progress mode routes everything
    through the rich console that owns the bar, so lines and diffs appear
    above it without corrupting it.
    """

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.total = 0
        self.done = self.changed = self.errors = self.forced = 0
        self.interrupted = False
        self.progress: Any = None
        self.task: Any = None
        self.diff_colored = should_color(args.color, sys.stdout.isatty())

    def _allow(self, record: dict[str, Any]) -> bool:
        if self.args.quiet:
            return record["level"].no >= 30 or record["extra"].get("final")
        return True

    def _rich_sink(self, message: str) -> None:
        """loguru sink that prints above the progress bar."""
        rec = message.record
        level, body = rec["level"].name, str(rec["message"])
        style = LEVEL_STYLES.get(level, "")
        text = Text.assemble((f"{level:<8} ", f"{style} bold" if style else ""), (body, style))
        self.progress.console.print(text, highlight=False, soft_wrap=True)

    def __enter__(self) -> Self:
        from loguru import logger

        logger.remove()
        logger.add(self.args.log, level="ERROR", delay=True, rotation="1 MB")
        self.plain_sink = logger.add(sys.stderr, level="INFO", format=LOG_FORMAT, filter=self._allow)
        return self

    def start(self, total: int) -> None:
        """Swap in the progress bar once the file count is known."""
        from loguru import logger

        self.total = total
        if not self.args.progress:
            return
        if not RICH:
            logger.warning("--progress ignored: the rich package is not available")
            return
        console = Console(
            stderr=True,
            color_system="standard" if self.args.color == "always" else "auto",
            no_color=False if self.args.color == "always" else (True if self.args.color == "never" else None),
        )
        if not console.is_terminal:
            logger.info("--progress disabled: stderr is not a terminal")
            return
        logger.remove(self.plain_sink)
        self.progress = Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(bar_width=None),
            MofNCompleteColumn(),
            TaskProgressColumn(),
            TimeElapsedColumn(),
            TimeRemainingColumn(),
            TextColumn("[dim]{task.fields[status]}"),
            console=console,
        )
        self.task = self.progress.add_task("imports", total=total, status="")
        self.progress.start()
        logger.add(self._rich_sink, filter=self._allow)
        self.diff_colored = should_color(self.args.color, console.is_terminal)

    def stop(self) -> None:
        if self.progress is not None:
            self.progress.stop()
            self.progress = None

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def result(self, r: Result) -> None:
        from loguru import logger

        self.done += 1
        if self.progress is not None:
            state = "error" if r.error else ("changed" if r.changed else "ok")
            status = f"{state} {r.path.name}"
            self.progress.update(self.task, advance=1, status=status if len(status) <= 48 else status[:45] + "...")
        if r.error:
            self.errors += 1
            logger.error("{} (left untouched)\n{}", r.path, r.error)
            return
        for name, reason in r.blocked:
            logger.warning("{}: kept '{}' lazy: {}", r.path, name, reason)
        if r.forced:
            self.forced += 1
            logger.warning("{}: force-hoisted {} (verify on every target platform)", r.path, ", ".join(r.forced))
        if r.changed:
            self.changed += 1
            verb = "fixed" if self.args.write else "would fix"
            logger.info("{} {}: {}", verb, r.path, ", ".join(sorted(set(r.names))))
            if r.diff:
                self._print_diff(r.diff)
        elif self.args.verbose:
            logger.info("unchanged {}", r.path)

    def _print_diff(self, diff: str) -> None:
        if self.progress is not None:
            self.progress.console.print(
                Text.from_ansi(colorize(diff, tty=self.diff_colored)), highlight=False, soft_wrap=True
            )
        else:
            sys.stdout.write(colorize(diff, tty=self.diff_colored))
            sys.stdout.flush()

    def summary(self) -> None:
        from loguru import logger

        if self.interrupted:
            logger.warning("interrupted after {} of {} files", self.done, self.total)
        msg = "{} files, {} {}, {} errors"
        args: list = [self.done, self.changed, "changed" if self.args.write else "to change", self.errors]
        if self.forced:
            msg += ", {} file(s) with force-hoisted imports"
            args.append(self.forced)
        logger.bind(final=True).info(msg, *args)


def run(jobs: list, workers: int, reporter: Reporter) -> None:
    """Process jobs, reporting each result the moment it arrives."""
    import multiprocessing as mp

    pool = None
    try:
        if workers == 1:
            results = map(process, jobs)
        else:
            # fork the pool before the progress bar starts its refresh thread
            pool = mp.Pool(workers, initializer=_ignore_sigint)
            if reporter.args.ordered:
                results = pool.imap(process, jobs, chunksize=4)
            else:
                results = pool.imap_unordered(process, jobs, chunksize=4)
        reporter.start(len(jobs))
        for r in results:
            reporter.result(r)
        if pool is not None:
            pool.close()
            pool.join()
    except KeyboardInterrupt:
        reporter.interrupted = True
        if pool is not None:
            pool.terminate()
            pool.join()


def main() -> int:
    ap = argparse.ArgumentParser(description="Move lazy stdlib imports back to top level.")
    ap.add_argument("paths", nargs="*", type=Path, default=[Path()])
    ap.add_argument("--check", action="store_true", help="exit 1 if any file would change")
    ap.add_argument("-d", "--diff", action="store_true", help="show colored diff")
    ap.add_argument("-w", "--write", action="store_true", help="write verified changes")
    ap.add_argument("--backup", action="store_true", help="keep .bak copies (with --write)")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1, help="worker processes (default: cpus)")
    ap.add_argument("--log", type=Path, default=Path("restore_imports.log"), help="error log file")
    ap.add_argument(
        "--progress", action="store_true", help="live rich progress bar (needs rich; off when stderr is not a terminal)"
    )
    ap.add_argument(
        "--ordered", action="store_true", help="report results in path order instead of completion order (still live)"
    )
    ap.add_argument(
        "-f",
        "--force",
        action="store_true",
        help=(
            "force-hoist imports normally kept lazy for safety: KEEP_LAZY modules "
            "(platform-specific / side-effecting), would-be builtin shadows, and "
            "class-level imports used as attributes. Genuine name conflicts and "
            "enclosing-scope rebinds are still blocked. Use with care: forced "
            "platform-specific imports can break on other platforms."
        ),
    )
    group = ap.add_mutually_exclusive_group()
    group.add_argument("-v", "--verbose", action="store_true", help="also report unchanged files")
    group.add_argument("-q", "--quiet", action="store_true", help="only warnings, errors and the final summary")
    ap.add_argument(
        "--color", choices=("auto", "always", "never"), default="auto", help="diff coloring (default: auto)"
    )
    ap.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="skip files matching a glob (repeatable; matched against the full path and the path relative to any root)",
    )
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = ap.parse_args()
    if args.check and args.write:
        ap.error("--check and --apply are mutually exclusive")
    if args.backup and not args.write:
        ap.error("--backup requires --apply")

    with Reporter(args) as reporter:
        files = collect(args.paths, args.exclude)
        jobs = [(f, args.diff, args.write, args.backup, args.force) for f in files]
        workers = max(1, min(args.jobs, len(jobs)))
        run(jobs, workers, reporter)
        reporter.summary()
        if reporter.interrupted:
            return 130
        if reporter.errors:
            return 2
        return 1 if args.check and reporter.changed else 0


if __name__ == "__main__":
    raise SystemExit(main())
