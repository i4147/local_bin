#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: dfk.py, a multiprocessing CLI ("cleanimports") that finds
and removes unused Python imports using LibCST scope/position metadata, with caching, diffs,
backups, undo, and a check mode.

PURPOSE & SCOPE
- Implement "cleanimports": scan .py files under the given paths, detect imports whose bound
  names are never used (conservatively - dynamic code, __init__.py, try blocks, __future__,
  star imports, noqa comments, and explicit re-exports are never touched), report them, and
  optionally rewrite the files with the unused aliases removed, inserting pass where a block
  would become empty.
- Must use libcst (CSTTransformer, CSTVisitor) with metadata providers (PositionProvider,
  ParentNodeProvider, ExpressionContextProvider, MetadataWrapper) - imports at module top
  level - plus stdlib argparse, contextlib, dataclasses, difflib, fnmatch, io, json, os,
  pathlib, shutil, sys, tokenize, typing. Lazy imports inside functions: multiprocessing.Pool,
  loguru.logger, libcst.helpers.get_full_name_for_node. Entry: main(argv: list[str] | None =
  None) under a __main__ guard raising SystemExit(main()).

CONSTANTS AND SHARED TYPES
- PROG: str = "cleanimports"; DEFAULT_WORKERS: int = 4; CACHE_FILE: str =
  ".cleanimports_cache.json"; CACHE_VERSION: int = 1; BACKUP_SUFFIX: str = ".bak".
- DEFAULT_EXCLUDED_DIRS = frozenset({".git", ".hg", ".svn", ".bzr", "__pycache__",
  ".pytest_cache", ".mypy_cache", ".ruff_cache", ".pytype", "node_modules", "venv", ".venv",
  "env", ".env", "build", "dist", ".eggs", ".tox", ".nox", "site-packages", ".idea",
  ".vscode"}).
- class Style: __init__(self, enabled: bool); _wrap wraps text in ANSI SGR (f"\x1b[{code}m
  {text}\x1b[0m", no-op when disabled); methods bold/dim/red/green/yellow/cyan with codes
  1/2/31/32/33/36. _color_enabled(mode: str): "always" True, "never" False, otherwise False
  when NO_COLOR is set or TERM is "dumb", else sys.stdout.isatty() (exceptions -> False).
- Dataclasses (fields and defaults): _FileTask (frozen, slots): path, display,
  include_init=False; _UnusedImport (frozen, slots): line, name, fixable=True; _FileResult
  (slots): path=None, display=None, unused=list, old_source=None, new_source=None,
  encoding="utf-8", error=None, from_cache=False, properties has_unused (unused non-empty and
  no error) and fixable_count (count of fixable); _Stats (slots): scanned, with_unused,
  unused_found, files_modified, removed, errors, cached, all defaulting 0; _ImportInfo: line,
  col, end_line, aliases, in_try, is_future, has_star.

ANALYSIS ALGORITHM (_analyze_source(source: str, filename: str) -> _FileResult)
- Parse with cst.parse_module; cst.ParserSyntaxError -> error "parse error: {exc}"; any other
  exception -> "unexpected parse failure: {exc!r}".
- Wrap in MetadataWrapper(module, unsafe_skip_copy=True). Usage pass (_UsageVisitor,
  METADATA_DEPENDENCIES = (ExpressionContextProvider,)): every cst.Name in LOAD context (or
  without context) records its value as used; SimpleString contents are parsed as expressions
  via cst.parse_expression and their Name nodes recorded (string annotations); a call whose
  function name is "cast" gets its first argument string parsed the same way; calls to
  globals/locals/eval/exec set a dynamic flag; assignments or augmented assignments to __all__
  record every string element of the assigned list/tuple/set as used. Analysis exceptions ->
  error "analysis failed: {exc!r}". When dynamic is set, return an empty result (file
  untouched, no findings).
- Import collection (_ImportCollector, METADATA_DEPENDENCIES = (PositionProvider,
  ParentNodeProvider)): record every Import and ImportFrom with its start line/column and end
  line from PositionProvider, alias list (empty with has_star=True for star imports),
  is_future=True when importing from __future__, and in_try=True when any ancestor (walked via
  ParentNodeProvider with an id() cycle guard) is a cst.Try. Exceptions -> error "import
  collection failed: {exc!r}".
- Unused detection: skip imports that are in_try, is_future, or has_star; skip when any source
  line from start to end contains "noqa" (case-insensitive); per alias, skip explicit
  re-exports (import X as X) and aliases without a bound name (bound name = asname Name value
  else get_full_name_for_node of the imported name); a bound name absent from the used set is
  unused. Findings sort by (line, name). _has_noqa(source_lines, start_line, end_line) checks
  lines[start-1:min(end, len)].
- Rewriting (_RemoveUnusedImports, METADATA_DEPENDENCIES = (PositionProvider,)): removals are
  keyed by (start line, start column) mapping to the set of bound names to drop; leave_Import
  and leave_ImportFrom drop those aliases (never touching star imports or __future__), remove
  the whole statement via cst.RemoveFromParent when no alias remains, and drop emptied
  SimpleStatementLines. Then _InsertPass replaces an emptied IndentedBlock body with a
  SimpleStatementLine containing Pass and an emptied SimpleStatementSuite body with Pass.
- Validation: the rewritten source must compile with compile(new_source, filename or
  "<source>", "exec") and re-parse with cst.parse_module; any failure (transform exception
  "transform failed: {exc!r}", SyntaxError "result failed to compile: {exc}", re-parse
  "result failed to re-parse: {exc!r}") marks every finding fixable=False and leaves the file
  unmodified; on success the result carries old_source and new_source.

FILE PROCESSING, WALKING, AND CACHE
- _process_file(task): skip __init__.py unless include_init (empty result); read bytes
  (OSError -> "read error: {exc}"); detect encoding with tokenize.detect_encoding and decode
  (SyntaxError/LookupError/UnicodeDecodeError -> "decode error: {exc}"); run _analyze_source
  and attach path, display, encoding.
- _walk_py(root, excludes): a file root yields itself only when its suffix is ".py" and it is
  not excluded; a directory root recurses via _walk_dir (entries sorted by name, skipping
  DEFAULT_EXCLUDED_DIRS, directory names matching an exclude glob, non-.py files, and files
  whose relative posix path or any path part matches an exclude glob via
  fnmatch.fnmatchcase).
- _display_path(path): resolved path relative to resolved cwd as posix when possible, else
  str(path). _cache_key: resolved path string.
- Cache: JSON {"version": CACHE_VERSION, "entries": {path: {"mtime", "size", "encoding",
  "unused": [[line, name, fixable], ...]}}}; _load_cache returns {} on missing/corrupt/version
  mismatch; _cache_lookup requires mtime and size to match a fresh stat; _save_cache writes a
  ".tmp" sibling then os.replace (OSError -> loguru warning "failed to save cache: {exc}");
  _result_from_cache rebuilds a _FileResult (from_cache=True) validating each unused item is a
  (int, str, bool) triple of length >= 3; entries are only cached for results with a path and
  no error.
- Cache is enabled only when not --no-cache, not --write, and not --diff.

CLI (_build_parser, prog PROG, description "Find and remove unused imports using libcst.",
formatter_class argparse.RawDescriptionHelpFormatter, epilog=__doc__ - the module docstring is
reused verbatim as the help epilog)
- paths (nargs="*", default ["."], metavar "PATH"); -x/--exclude (append, metavar "GLOB");
  -i/--include-init (flag, also process __init__.py); -j/--jobs (int, default
  DEFAULT_WORKERS, metavar "N"); -q/--quiet (flag); mutually exclusive -w/--write, -u/--undo,
  -c/--check; -d/--dry-run (flag); -D/--diff (flag); -b/--backup (flag); -n/--no-cache
  (flag); -C/--cache-file (type Path, default None, default path CACHE_FILE);
  -o/--color (choices auto|always|never, default "auto"); -N/--no-color (flag).

RUNTIME BEHAVIOR (main)
- --dry-run combined with --write/--undo/--check -> parser.error("--dry-run cannot be
  combined with --apply, --undo, or --check"); --jobs < 1 -> parser.error("--jobs must be at
  least 1"). Color mode: "never" when --no-color else --color; Style(enabled=...). Reconfigure
  loguru: logger.remove() then logger.add(sys.stderr, level="WARNING", format= the exact
  tag string "<level>{level}: {message}</level>", colorize=_color_enabled(color_mode)).
- --undo: for each existing path, walk .py files, restore from sibling "<name>.bak" via
  copy2 and unlink the backup, printing green "restored {display}" per file; no restores ->
  dim "nothing to undo" and return 1; else bold "restored {n} file(s)" and return 0.
- Targets: union of walks over the given paths, deduplicated by resolved path; nonexistent
  paths log an error and count in stats. No targets: log "no .py files found" (info, only when
  error-free), print summary, return 2 when errors else 0.
- Cached files are reported immediately and re-cached; remaining tasks run in a
  multiprocessing.Pool(processes=args.jobs) with imap_unordered(_process_file, tasks,
  chunksize=4); KeyboardInterrupt prints "\ninterrupted" to stderr and returns 130.
- Per-result output (_print_result): errors log "{display}: {error}"; files without findings
  print dim "ok {display}" only when not quiet/check/write; files with findings print the
  bold display, then per finding "  {line:>5 (cyan)}  {name (red)}" plus yellow "  (manual)"
  when not fixable, then the colored unified diff when --diff (fromfile "a/{display}", tofile
  "b/{display}"; +++/--- bold, @@ cyan, + green, - red), then a blank line. Under --write the
  file is rewritten (see below) and green "  applied" printed unless quiet; write failures log
  "{display}: write failed: {exc}" and count as errors.
- Writes (_apply_write(path, new_source, encoding, backup)): optional copy2 to "<name>.bak";
  encode with the file's detected encoding; write "<name>.cleanimports_tmp" then os.replace
  over the original; on exception unlink the temp (suppressing OSError) and re-raise.
- Summary (_print_summary(stats, style, *, applied, check)): bold "Summary" then rows
  f"  {label:<{width}}  {value:>6}" - Files scanned, Files with unused imports, Unused
  imports found, plus Files modified and Imports removed when applied, Files with errors
  (red when nonzero), and Files served from cache when nonzero. Unused count is yellow when
  nonzero under --check.
- Exit codes: 130 on interrupt; 2 when any errors (or no targets with errors); 1 when
  --check and unused_found > 0; 0 otherwise.

EDGE CASES & ERROR HANDLING
- Never modify files containing dynamic constructs (globals/locals/eval/exec), imports inside
  try blocks, __future__ imports, star imports, noqa-marked lines, explicit re-exports, or
  __init__.py (unless --include-init).
- Rewrite failures leave the original file untouched and downgrade findings to "manual".
- Unreadable/undecodable files become error results; the run continues.
- Encoding is preserved (detected via tokenize, including BOM/cookie handling); atomic
  replace via same-directory temp file.

NON-FUNCTIONAL
- Deterministic: sorted directory iteration, findings sorted by (line, name), cache keyed by
  resolved path with mtime+size validation.
- Performance: parallel analysis via a process pool (default 4 workers, chunksize 4);
  per-file work is one parse plus metadata passes; the cache avoids re-analysis for unchanged
  files in read-only modes.
- Runs on Linux/Termux with Python 3.11+; requires the libcst package."""

from __future__ import annotations
import argparse
import contextlib
from dataclasses import dataclass, field
import difflib
import fnmatch
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tokenize
from typing import Any, Iterable, Iterator, Sequence

import libcst as cst
from libcst import CSTTransformer, CSTVisitor
from libcst.metadata import (
    ExpressionContext,
    ExpressionContextProvider,
    MetadataWrapper,
    ParentNodeProvider,
    PositionProvider,
)


PROG: str = "cleanimports"
DEFAULT_WORKERS: int = 4
CACHE_FILE: str = ".cleanimports_cache.json"
CACHE_VERSION: int = 1
BACKUP_SUFFIX: str = ".bak"
DEFAULT_EXCLUDED_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".bzr",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".pytype",
    "node_modules",
    "venv",
    ".venv",
    "env",
    ".env",
    "build",
    "dist",
    ".eggs",
    ".tox",
    ".nox",
    "site-packages",
    ".idea",
    ".vscode",
})


class Style:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\x1b[{code}m{text}\x1b[0m"

    def bold(self, t: Any) -> str:
        return self._wrap("1", t)

    def dim(self, t: Any) -> str:
        return self._wrap("2", t)

    def red(self, t: Any) -> str:
        return self._wrap("31", t)

    def green(self, t: Any) -> str:
        return self._wrap("32", t)

    def yellow(self, t: Any) -> str:
        return self._wrap("33", t)

    def cyan(self, t: Any) -> str:
        return self._wrap("36", t)


def _color_enabled(mode: str):
    if mode == "always":
        return True
    if mode == "never":
        return False
    if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb":
        return False
    try:
        return sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


@dataclass(frozen=True, slots=True)
class _FileTask:
    include_init = False


@dataclass(frozen=True, slots=True)
class _UnusedImport:
    fixable = True


@dataclass(slots=True)
class _FileResult:
    unused = field(default_factory=list)
    old_source = None
    new_source = None
    encoding = "utf-8"
    error = None
    from_cache = False

    @property
    def has_unused(self) -> bool:
        return bool(self.unused) and self.error is None

    @property
    def fixable_count(self):
        return sum(1 for u in self.unused if u.fixable)


@dataclass(slots=True)
class _Stats:
    scanned = 0
    with_unused = 0
    unused_found = 0
    files_modified = 0
    removed = 0
    errors = 0
    cached = 0


@dataclass(slots=True)
class _ImportInfo:
    pass


def _import_alias_bound_name(alias: Any):

    from libcst.helpers import get_full_name_for_node

    asname = alias.asname
    if asname is not None and isinstance(asname.name, cst.Name):
        return asname.name.value
    return get_full_name_for_node(alias.name) or ""


def _text_literal(node: cst.CSTNode) -> str:
    value = node.evaluated_value
    return value if isinstance(value, str) else value.decode("utf-8", "replace")


def _is_explicit_reexport(alias: Any) -> bool:
    asname = alias.asname
    if asname is None or not isinstance(asname.name, cst.Name):
        return False
    return isinstance(alias.name, cst.Name) and asname.name.value == alias.name.value


def _has_noqa(source_lines: Sequence[Any], start_line: int, end_line: Any) -> bool:
    return any("noqa" in source_lines[ln].lower() for ln in range(start_line - 1, min(end_line, len(source_lines))))


class _StringExprVisitor(CSTVisitor):
    def __init__(self) -> None:
        super().__init__()
        self.names = set()

    def visit_Name(self, node: cst.Name) -> bool | None:
        self.names.add(node.value)


class _UsageVisitor(CSTVisitor):
    METADATA_DEPENDENCIES = (ExpressionContextProvider,)

    def __init__(self) -> None:
        super().__init__()
        self.used = set()
        self.dynamic = False

    def visit_Name(self, node: cst.Name) -> bool | None:

        ctx = self.get_metadata(ExpressionContextProvider, node, None)
        if ctx is None or ctx == ExpressionContext.LOAD:
            self.used.add(node.value)

    def visit_SimpleString(self, node: cst.SimpleString) -> bool | None:
        self._parse_annotation_text(_text_literal(node))

    def visit_Call(self, node: cst.Call) -> bool | None:
        fname = self._call_name(node.func)
        if fname == "cast" and node.args:
            first = node.args[0].value
            if isinstance(first, cst.SimpleString):
                self._parse_annotation_text(_text_literal(first))
        if fname in {"globals", "locals", "eval", "exec"}:
            self.dynamic = True

    def visit_Assign(self, node: cst.Assign) -> bool | None:
        for target in node.targets:
            tgt = target.target
            if isinstance(tgt, cst.Name) and tgt.value == "__all__":
                self._collect_strings(node.value)

    def visit_AugAssign(self, node: cst.AugAssign) -> bool | None:
        if isinstance(node.target, cst.Name) and node.target.value == "__all__":
            self._collect_strings(node.value)

    def _collect_strings(self, node: cst.CSTNode) -> None:
        if isinstance(node, (cst.List, cst.Tuple, cst.Set)):
            for elt in node.elements or ():
                val = elt.value
                if isinstance(val, cst.SimpleString):
                    self.used.add(_text_literal(val))

    @staticmethod
    def _call_name(node: cst.CSTNode):
        if isinstance(node, cst.Name):
            return node.value
        if isinstance(node, cst.Attribute):
            return node.attr.value
        return ""

    def _parse_annotation_text(self, text: str) -> None:
        try:
            expr = cst.parse_expression(text)
        except Exception:
            return
        visitor = _StringExprVisitor()
        expr.visit(visitor)
        self.used.update(visitor.names)


class _ImportCollector(CSTVisitor):
    METADATA_DEPENDENCIES = (PositionProvider, ParentNodeProvider)

    def __init__(self) -> None:
        super().__init__()
        self.imports = []

    def visit_Import(self, node: cst.Import) -> bool | None:
        pos = self.get_metadata(PositionProvider, node)
        self.imports.append(
            _ImportInfo(
                line=pos.start.line,
                col=pos.start.column,
                end_line=pos.end.line,
                aliases=list(node.names),
                in_try=self._in_try(node),
                is_future=False,
                has_star=False,
            )
        )

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool | None:
        pos = self.get_metadata(PositionProvider, node)
        if isinstance(node.names, cst.ImportStar):
            aliases = []
            has_star = True
        else:
            aliases = list(node.names)
            has_star = False
        is_future = node.module is not None and node.module.value == "__future__"
        self.imports.append(
            _ImportInfo(
                line=pos.start.line,
                col=pos.start.column,
                end_line=pos.end.line,
                aliases=aliases,
                in_try=self._in_try(node),
                is_future=is_future,
                has_star=has_star,
            )
        )

    def _in_try(self, node: cst.CSTNode) -> bool:
        current = node
        seen = set()
        while current is not None:
            key = id(current)
            if key in seen:
                return False
            seen.add(key)
            parent = self.get_metadata(ParentNodeProvider, current, None)
            if isinstance(parent, cst.Try):
                return True
            current = parent
        return False


class _RemoveUnusedImports(CSTTransformer):
    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, removals: Any) -> None:
        super().__init__()
        self.removals = removals

    def _key(self, node: cst.CSTNode):
        pos = self.get_metadata(PositionProvider, node)
        return (pos.start.line, pos.start.column)

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import) -> cst.CSTNode:
        remove = self.removals.get(self._key(original_node))
        if not remove:
            return updated_node
        kept = tuple(a for a in updated_node.names if _import_alias_bound_name(a) not in remove)
        if not kept:
            return cst.RemoveFromParent()
        return updated_node.with_changes(names=kept)

    def leave_ImportFrom(self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom) -> cst.CSTNode:
        if isinstance(updated_node.names, cst.ImportStar):
            return updated_node
        if updated_node.module is not None and updated_node.module.value == "__future__":
            return updated_node
        remove = self.removals.get(self._key(original_node))
        if not remove:
            return updated_node
        kept = tuple(a for a in updated_node.names if _import_alias_bound_name(a) not in remove)
        if not kept:
            return cst.RemoveFromParent()
        return updated_node.with_changes(names=kept)

    def leave_SimpleStatementLine(
        self, original_node: cst.SimpleStatementLine, updated_node: cst.SimpleStatementLine
    ) -> cst.CSTNode:
        if not updated_node.body:
            return cst.RemoveFromParent()
        return updated_node


class _InsertPass(CSTTransformer):
    def leave_IndentedBlock(self, original_node: cst.IndentedBlock, updated_node: cst.IndentedBlock) -> cst.CSTNode:
        if updated_node.body:
            return updated_node
        return updated_node.with_changes(body=(cst.SimpleStatementLine(body=(cst.Pass(),)),))

    def leave_SimpleStatementSuite(
        self, original_node: cst.SimpleStatementSuite, updated_node: cst.SimpleStatementSuite
    ) -> cst.CSTNode:
        if updated_node.body:
            return updated_node
        return updated_node.with_changes(body=(cst.Pass(),))


def _analyze_source(source: str, filename: str) -> _FileResult:

    result = _FileResult(path=None, display=filename)
    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        result.error = f"parse error: {exc}"
        return result
    except Exception as exc:
        result.error = f"unexpected parse failure: {exc!r}"
        return result
    try:
        wrapper = MetadataWrapper(module, unsafe_skip_copy=True)
        usage = _UsageVisitor()
        wrapper.visit(usage)
    except Exception as exc:
        result.error = f"analysis failed: {exc!r}"
        return result
    if usage.dynamic:
        return result
    try:
        collector = _ImportCollector()
        wrapper.visit(collector)
    except Exception as exc:
        result.error = f"import collection failed: {exc!r}"
        return result
    used = usage.used
    source_lines = source.splitlines()
    removals = {}
    unused = []
    for info in collector.imports:
        if info.in_try or info.is_future or info.has_star:
            continue
        if _has_noqa(source_lines, info.line, info.end_line):
            continue
        names_to_remove = set()
        for alias in info.aliases:
            if _is_explicit_reexport(alias):
                continue
            bound = _import_alias_bound_name(alias)
            if not bound:
                continue
            if bound in used:
                continue
            names_to_remove.add(bound)
            unused.append(_UnusedImport(line=info.line, name=bound))
        if names_to_remove:
            removals[(info.line, info.col)] = names_to_remove
    unused.sort(key=lambda u: (u.line, u.name))
    result.unused = unused
    if not removals:
        return result
    try:
        remover = _RemoveUnusedImports(removals)
        new_module = wrapper.visit(remover)
        new_module = new_module.visit(_InsertPass())
        new_source = new_module.code
    except Exception as exc:
        result.error = f"transform failed: {exc!r}"
        result.unused = [_UnusedImport(line=u.line, name=u.name, fixable=False) for u in unused]
        return result
    try:
        compile(new_source, filename or "<source>", "exec")
    except SyntaxError as exc:
        result.error = f"result failed to compile: {exc}"
        result.unused = [_UnusedImport(line=u.line, name=u.name, fixable=False) for u in unused]
        return result
    try:
        cst.parse_module(new_source)
    except Exception as exc:
        result.error = f"result failed to re-parse: {exc!r}"
        result.unused = [_UnusedImport(line=u.line, name=u.name, fixable=False) for u in unused]
        return result
    result.old_source = source
    result.new_source = new_source
    return result


def _process_file(task: Any):
    result = _FileResult(path=task.path, display=task.display)
    if not task.include_init and task.path.name == "__init__.py":
        return result
    try:
        data = task.path.read_bytes()
    except OSError as exc:
        result.error = f"read error: {exc}"
        return result
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
        source = data.decode(encoding)
    except (SyntaxError, LookupError, UnicodeDecodeError) as exc:
        result.error = f"decode error: {exc}"
        return result
    analyzed = _analyze_source(source, task.display)
    analyzed.path = task.path
    analyzed.display = task.display
    analyzed.encoding = encoding
    return analyzed


def _walk_py(root: Path, excludes: Any) -> Iterator[Path]:
    if root.is_file():
        if root.suffix == ".py" and not _matches_excludes(root, root.parent, excludes):
            yield root
        return
    if not root.is_dir():
        return
    yield from _walk_dir(root, excludes)


def _walk_dir(directory: Path, excludes: Any):
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name)
    except OSError:
        return
    for entry in entries:
        try:
            is_dir = entry.is_dir()
        except OSError:
            continue
        if is_dir:
            if entry.name in DEFAULT_EXCLUDED_DIRS:
                continue
            if _name_matches_excludes(entry.name, excludes):
                continue
            yield from _walk_dir(entry, excludes)
        else:
            if entry.suffix != ".py":
                continue
            if _matches_excludes(entry, directory, excludes):
                continue
            yield entry


def _matches_excludes(path: Path, base: Path, excludes: Iterable[Any]) -> bool:
    try:
        rel = path.relative_to(base)
    except ValueError:
        rel = path
    rel_str = rel.as_posix()
    for pat in excludes:
        if fnmatch.fnmatchcase(rel_str, pat):
            return True
        for part in rel.parts:
            if fnmatch.fnmatchcase(part, pat):
                return True
    return False


def _name_matches_excludes(name: str, excludes: Iterable[Any]) -> bool:
    return any(fnmatch.fnmatchcase(name, pat) for pat in excludes)


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except (ValueError, OSError):
        return str(path)


def _cache_key(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


def _load_cache(path: Path):
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return {}
    entries = data.get("entries")
    if not isinstance(entries, dict):
        return {}
    return entries


def _save_cache(path: Path, entries: list[Any]) -> None:

    from loguru import logger

    payload = {"version": CACHE_VERSION, "entries": entries}
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning(f"failed to save cache: {exc}")


def _cache_lookup(entries: list[Any], path: Path):
    entry = entries.get(_cache_key(path))
    if not isinstance(entry, dict):
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    if entry.get("mtime") != st.st_mtime or entry.get("size") != st.st_size:
        return None
    return entry


def _make_cache_entry(result: Any) -> dict[str, list[list[Any]]] | None:
    if result.path is None or result.error is not None:
        return None
    try:
        st = result.path.stat()
    except OSError:
        return None
    return {
        "mtime": st.st_mtime,
        "size": st.st_size,
        "encoding": result.encoding,
        "unused": [[u.line, u.name, u.fixable] for u in result.unused],
    }


def _result_from_cache(task: Any, entry: dict[str, Any]) -> _FileResult:
    result = _FileResult(path=task.path, display=task.display, from_cache=True)
    raw = entry.get("unused")
    if isinstance(raw, list):
        for item in raw:
            if (
                isinstance(item, list)
                and len(item) >= 3
                and isinstance(item[0], int)
                and isinstance(item[1], str)
                and isinstance(item[2], bool)
            ):
                result.unused.append(_UnusedImport(line=item[0], name=item[1], fixable=item[2]))
    enc = entry.get("encoding")
    if isinstance(enc, str):
        result.encoding = enc
    return result


def _apply_write(path: Path, new_source: str, encoding: str, backup: Any) -> None:
    if backup:
        bak = path.with_name(path.name + BACKUP_SUFFIX)
        shutil.copy2(path, bak)
    data = new_source.encode(encoding)
    tmp = path.with_name(path.name + ".cleanimports_tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _do_undo(paths: list[Path], excludes: Any, style: Any) -> int:

    from loguru import logger

    count = 0
    for root in paths:
        if not root.exists():
            logger.error(f"path does not exist: {root}")
            continue
        for py in _walk_py(root, excludes):
            bak = py.with_name(py.name + BACKUP_SUFFIX)
            if not bak.exists():
                continue
            try:
                shutil.copy2(bak, py)
                bak.unlink()
                print(f"{style.green('restored')} {_display_path(py)}")
                count += 1
            except OSError as exc:
                logger.error(f"undo failed for {py}: {exc}")
    if count == 0:
        print(style.dim("nothing to undo"))
        return 1
    print(style.bold(f"restored {count} file(s)"))
    return 0


def _make_diff(display: str, old: str, new: str, style: Any) -> str:
    diff = difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True), fromfile=f"a/{display}", tofile=f"b/{display}"
    )
    out = []
    for line in diff:
        stripped = line.rstrip("\n")
        if line.startswith(("+++", "---")):
            out.append(style.bold(stripped))
        elif line.startswith("@@"):
            out.append(style.cyan(stripped))
        elif line.startswith("+"):
            out.append(style.green(stripped))
        elif line.startswith("-"):
            out.append(style.red(stripped))
        else:
            out.append(stripped)
    return "\n".join(out)


def _print_result(result: Any, args: list[Any], style: Any, stats: Any) -> None:

    from loguru import logger

    stats.scanned += 1
    if result.from_cache:
        stats.cached += 1
    if result.error is not None:
        stats.errors += 1
        logger.error(f"{result.display}: {result.error}")
        return
    if not result.unused:
        if not args.quiet and not args.check and not args.write:
            print(f"{style.dim('ok')} {result.display}")
        return
    stats.with_unused += 1
    stats.unused_found += len(result.unused)
    if not args.quiet:
        print(style.bold(result.display))
        for u in result.unused:
            line_label = style.cyan(f"{u.line:>5}")
            name_label = style.red(u.name)
            note = "" if u.fixable else style.yellow("  (manual)")
            print(f"  {line_label}  {name_label}{note}")
        if args.diff and result.old_source is not None and result.new_source is not None:
            rendered = _make_diff(result.display, result.old_source, result.new_source, style)
            if rendered:
                print(rendered)
        print()
    if args.write and result.new_source is not None and result.path is not None:
        try:
            _apply_write(result.path, result.new_source, result.encoding, args.backup)
        except OSError as exc:
            stats.errors += 1
            logger.error(f"{result.display}: write failed: {exc}")
        else:
            stats.files_modified += 1
            stats.removed += result.fixable_count
            if not args.quiet:
                print(f"  {style.green('applied')}")


def _print_summary(stats: Any, style: Any, *, applied: Any, check: bool) -> None:
    rows = [
        ("Files scanned", stats.scanned),
        ("Files with unused imports", stats.with_unused),
        ("Unused imports found", stats.unused_found),
    ]
    if applied:
        rows.append(("Files modified", stats.files_modified))
        rows.append(("Imports removed", stats.removed))
    rows.append(("Files with errors", stats.errors))
    if stats.cached:
        rows.append(("Files served from cache", stats.cached))
    width = max(len(label) for label, _ in rows)
    print()
    print(style.bold("Summary"))
    for label, value in rows:
        colored = f"{value:>6}"
        if label == "Files with errors" and value:
            colored = style.red(colored)
        elif label == "Unused imports found" and value and check:
            colored = style.yellow(colored)
        print(f"  {label:<{width}}  {colored}")


def _build_parser():
    p = argparse.ArgumentParser(
        prog=PROG,
        description="Find and remove unused imports using libcst.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument(
        "paths", nargs="*", default=["."], metavar="PATH", help="Files or directories to scan (default: '.')."
    )
    p.add_argument(
        "-x", "--exclude", action="append", default=[], metavar="GLOB", help="Glob pattern to exclude (repeatable)."
    )
    p.add_argument(
        "-i", "--include-init", action="store_true", help="Also process __init__.py files (skipped by default)."
    )
    p.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=DEFAULT_WORKERS,
        metavar="N",
        help=f"Worker processes (default: {DEFAULT_WORKERS}).",
    )
    p.add_argument("-q", "--quiet", action="store_true", help="Suppress per-file details (only errors and summary).")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("-w", "--write", action="store_true", help="Write changes to disk.")
    mode.add_argument("-u", "--undo", action="store_true", help="Restore from .bak files.")
    mode.add_argument("-c", "--check", action="store_true", help="Exit 1 if any unused imports are found.")
    p.add_argument("-d", "--dry-run", action="store_true", help="Preview only (default when no action is given).")
    p.add_argument("-D", "--diff", action="store_true", help="Show unified diff of proposed changes.")
    p.add_argument("-b", "--backup", action="store_true", help="With --apply, save .bak files next to originals.")
    p.add_argument("-n", "--no-cache", action="store_true", help="Disable cache.")
    p.add_argument("-C", "--cache-file", type=Path, default=None, help=f"Cache file path (default: {CACHE_FILE}).")
    p.add_argument(
        "-o", "--color", choices=("auto", "always", "never"), default="auto", help="Color mode (default: auto)."
    )
    p.add_argument("-N", "--no-color", action="store_true", help="Disable color output.")
    return p


def main(argv: list[str] | None = None):

    from multiprocessing import Pool

    from loguru import logger

    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.dry_run and (args.write or args.undo or args.check):
        parser.error("--dry-run cannot be combined with --apply, --undo, or --check")
    if args.jobs < 1:
        parser.error("--jobs must be at least 1")
    color_mode = "never" if args.no_color else args.color
    style = Style(enabled=_color_enabled(color_mode))
    logger.remove()
    logger.add(
        sys.stderr, level="WARNING", format="<level>{level}: {message}</level>", colorize=_color_enabled(color_mode)
    )
    paths = [Path(p) for p in args.paths] if args.paths else [Path()]
    excludes = list(args.exclude)
    stats = _Stats()
    if args.undo:
        return _do_undo(paths, excludes, style)
    targets = []
    seen = set()
    for root in paths:
        if not root.exists():
            logger.error(f"path does not exist: {root}")
            stats.errors += 1
            continue
        for f in _walk_py(root, excludes):
            try:
                key = f.resolve()
            except OSError:
                key = f
            if key in seen:
                continue
            seen.add(key)
            targets.append(f)
    if not targets:
        if stats.errors == 0:
            logger.info("no .py files found")
        _print_summary(stats, style, applied=False, check=args.check)
        return 2 if stats.errors else 0
    cache_enabled = not args.no_cache and not args.write and not args.diff
    cache_path = args.cache_file or Path(CACHE_FILE)
    old_cache = _load_cache(cache_path) if cache_enabled else {}
    new_cache = {}
    tasks = []
    if cache_enabled:
        for t in targets:
            entry = _cache_lookup(old_cache, t)
            if entry is None:
                tasks.append(_FileTask(path=t, display=_display_path(t), include_init=args.include_init))
                continue
            cached_task = _FileTask(path=t, display=_display_path(t), include_init=args.include_init)
            cached_result = _result_from_cache(cached_task, entry)
            _print_result(cached_result, args, style, stats)
            ce = _make_cache_entry(cached_result)
            if ce is not None:
                new_cache[_cache_key(t)] = ce
    else:
        tasks = [_FileTask(path=t, display=_display_path(t), include_init=args.include_init) for t in targets]
    if tasks:
        try:
            with Pool(processes=args.jobs) as pool:
                for result in pool.imap_unordered(_process_file, tasks, chunksize=4):
                    _print_result(result, args, style, stats)
                    if cache_enabled:
                        entry = _make_cache_entry(result)
                        if entry is not None and result.path is not None:
                            new_cache[_cache_key(result.path)] = entry
        except KeyboardInterrupt:
            print("\ninterrupted", file=sys.stderr)
            return 130
    if cache_enabled:
        _save_cache(cache_path, new_cache)
    _print_summary(stats, style, applied=args.write, check=args.check)
    if stats.errors > 0:
        return 2
    if args.check and stats.unused_found > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
