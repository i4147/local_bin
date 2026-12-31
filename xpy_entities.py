#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: xpy_entities.py, a unified Python code-entity extractor CLI
built on libcst that pulls functions, methods, classes and UPPER_CASE constants out of source
files, directory trees and zip/tar/wheel archives, and emits them as runnable .py snippets, txt
listings, JSON, or SQLite rows.

PURPOSE & SCOPE
- Single-file CLI with five subcommands: extract, nodes, sexpr, funcnames, constants.
- Extraction must use libcst (never the ast module); requires libcst >= 1.0.
- Optional dependency zstandard: import as zstd in a module-level try/except setting HAS_ZSTD
  (zstd = None on ImportError); needed only for .tar.zst/.zst archives.
- Must import from the shared sibling helper module dh: SKIP_DIRS (set of directory names pruned
  from walks) and atomic_write(path, text, encoding=...) (atomic text-file write).
- Target Linux and Termux/Android, Python 3.11+; first line is the Termux env-python shebang.

FUNCTIONAL REQUIREMENTS - SUBCOMMAND extract
- Options: paths (nargs="*", Path, default cwd); --backend (choices ast|libcst|tree-sitter,
  default None, help suppressed; any value other than None or "libcst" logs
  "[warn] --backend is deprecated; libcst is always used"); --layout (by-type|by-folder|by-file|
  flat, default by-type); --format (py|txt|json|db|py+json, default py); --kinds (type=parse_kinds,
  default parse_kinds("function,class,constant,method")); --scope (all|top-level, default all);
  -o/--output (Path, default "output"); --db-path (Path, default "ext.db"); --db-reset;
  --global-imports; --archives; --toc; --name-filter REGEX (type=compile_regex, default None);
  --exclude-private; --no-imports; -j/--jobs (int, default 1, 0 = all CPUs); --dry-run; --strict.
- Common flags on every subcommand: -q/--quiet, -v/--verbose; extract, nodes and constants also
  take --skip-dir NAME (repeatable, default []).
- Resolve input paths (default [Path.cwd()]), drop non-existent ones; if none remain print
  "No valid input paths." to stderr and return 1.
- Discovery: direct file arguments classified by suffix (.py, or archive when --archives);
  directories walked with os.walk pruning dirnames in the skip set (sorted), filenames sorted;
  collect .py paths plus archive paths whose lowercased name ends in ARCHIVE_SUFFIXES. Log
  "Discovered %d python file(s), %d archive(s)."
- Workers: --jobs 0 -> os.cpu_count() or 1, else max(1, jobs). With jobs == 1 parse lazily
  in-process; otherwise a concurrent.futures.ProcessPoolExecutor (imported lazily inside the
  command handler) maps _parse_job over the materialized job list with chunksize=8.
- Per-file parse failures log "[warn] cannot parse %s: %s" and count as errors; successes log
  debug "%s: %d entities".
- Filter entities by kinds set, by --name-filter (re.search on entity name, when given), and by
  --exclude-private. Log "Extracted %d entities."
- --dry-run prints f"{e.type:9} {e.full_name}   ({e.path}:{e.line_start})" per entity, logs
  "Dry run: nothing written.", and writes nothing.
- Otherwise mkdir the resolved output dir and write by --format: py -> one file per entity
  (py+json additionally writes a sidecar JSON per entity); txt -> write_txt_entities; json ->
  entities.json containing json.dumps([asdict(e) for e in ...], indent=2, ensure_ascii=False)
  written atomically; db -> write_db then log "Wrote %d rows to %s" with args.db_path.
- --global-imports also writes output/global_imports.py (log "Global imports -> %s"); --toc
  writes output/TOC.txt with one f"{e.type:9} {e.full_name}   ({e.path})" line per entity sorted
  by (type, full_name) (log "TOC -> %s").
- Unless --quiet, print to stdout: "=" * 40, "EXTRACTION SUMMARY", "-" * 40, one
  f"  {kind:<12}: {n}" line per kind sorted, f"  {'total':<12}: {count}", then
  f"  {'parse errors':<12}: {n}" only when errors occurred, then "-" * 40.
- Exit 0 normally; exit 2 when --strict and any parse error occurred.

FUNCTIONAL REQUIREMENTS - SUBCOMMAND nodes
- Options: paths (nargs="*"); --kind (class|func|docstrings|comments|all, default func);
  -o/--output (Path, default "output"); --filename (default "imports.py").
- Walk directories (never archives) pruning skip dirs; per .py file read utf-8 with
  errors="replace" (OSError -> skip silently), then extract_nodes(src, kind); parse failures log
  "[warn] cannot parse %s: %s" and skip the file.
- Group per source folder: append "\n\n".join(nodes) to that folder's chunk list, then write
  out_dir/safe_name(folder.name or "root")/args.filename containing "\n\n".join(chunks) via
  atomic_write. Log "Done. kind=%s processed %d folder(s) -> %s/". Always returns 0.

FUNCTIONAL REQUIREMENTS - SUBCOMMAND sexpr
- Options: paths (nargs="*", default cwd; directories scanned recursively for *.py); --pretty;
  --max-depth (int, default 0 = unlimited); --with-trivia.
- No files -> "No input files." on stderr, return 1. Must first raise the recursion limit to at
  least 20000 via sys.setrecursionlimit(max(sys.getrecursionlimit(), 20000)).
- Per file: read strict utf-8; OSError/UnicodeDecodeError -> "Error: cannot read '{path}': {exc}"
  on stderr, status 1; any other exception -> "Error: cannot parse '{path}': {first-line message}".
- With more than one file print a f"{path}:" header line; then print the render_sexpr output for
  the whole module. Return the accumulated status (0 or 1).

FUNCTIONAL REQUIREMENTS - SUBCOMMAND funcnames
- Options: paths (nargs="*", default cwd, directories scanned recursively); --skip-main
  (argparse.BooleanOptionalAction, default True); --include-async; --lines.
- Same file collection as sexpr; error handling: FileNotFoundError -> "Error: file '{path}' not
  found."; OSError/UnicodeDecodeError -> "Error: cannot read '{path}': {exc}"; other exceptions ->
  "Error: syntax error in '{path}': {first-line message}"; each sets status 1 and continues.
- Collect (name, start line) for every FunctionDef (nested included) where --include-async or the
  def is not asynchronous; drop the literal name "main" while --skip-main is on.
- Print f"{path}:" header when multiple files; "No functions found." when the filtered list is
  empty (still a success); otherwise "Functions found{label}:" where label is " (excluding
  'main')" when skipping main, then one f"  - {name}" line plus f" (line {line})" when --lines.

FUNCTIONAL REQUIREMENTS - SUBCOMMAND constants
- Options: paths (nargs="*"); --format (py|list, default py); -o/--output (Path, default
  "output"); --exclude-private.
- Walk directories (never archives); per file run extract_entities(scope="top-level",
  infer=False); parse failures log "[warn] syntax error in %s: %s"; keep entities of type
  "constant"; optionally drop private names.
- --format list: print f"{e.name} = {e.value}   # {e.path}:{e.line_start}" per constant, then a
  blank line and "Total constants found: {n}"; return 0.
- --format py: write out_dir/const.py starting with the line "# Automatically generated constants
  file" followed by a blank line; iterate constants sorted by name, skip empty values and
  duplicate "NAME = VALUE" lines, writing f"# From: {e.path}:{e.line_start}" then the assignment
  then a blank line each time; print "Wrote {n} unique constants to {out}"; return 0.

PUBLIC INTERFACE
- Dataclasses (both @dataclass(slots=True)):
  - Entity(name: str, full_name: str, type: str, source: str, path: str, imports: list[str] =
    field(default_factory=list), line_start: int = 0, line_end: int = 0, docstring: str = "",
    parent: str = "", decorators: list[str] = field(default_factory=list), value: str = "") -
    one extracted definition or constant.
  - ParseResult(path: str, entities: list[Entity] = field(default_factory=list), imports:
    list[str] = field(default_factory=list), error: str = "") - per-source outcome; error holds
    the first-line message of a parse failure.
- Command handlers, each (args: argparse.Namespace) -> int: cmd_extract, cmd_nodes, cmd_sexpr,
  cmd_funcnames, cmd_constants.
- Small helpers: _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
    Iterator[Path]; _from(module: str, *names: str) -> dict[str, str]; _imp(*mods: str) ->
    dict[str, str]; infer_imports(source: str) -> list[str]; safe_name(s: str) -> str;
    unique_path(base: Path) -> Path; parse_kinds(spec: str) -> set[str]; compile_regex(spec: str)
    -> re.Pattern[str]; is_private(name: str) -> bool; raw_docstring(node: cst.FunctionDef |
    cst.ClassDef, module: cst.Module) -> str | None; _parse_job(job: tuple[str, str, str, bool])
    -> ParseResult; _collect_py_inputs(paths: Sequence[Path]) -> list[Path].
- Extraction and IO: extract_entities(source: str, path: str, scope: str = "all", infer: bool =
  True) -> ParseResult; find_python_files(roots: Iterable[Path], include_archives: bool = False,
  skip_dirs: set[str] | None = None) -> tuple[list[Path], list[Path]]; read_zip_members /
  read_tar_members / read_archive_members (each (path: Path) -> Iterator[tuple[str, str]]);
  iter_sources(pys: Sequence[Path], archives: Sequence[Path]) -> Iterator[tuple[str, str]];
  write_py_entity(entity: Entity, out_dir: Path, layout: str, include_imports: bool = True) ->
  Path; write_json_metadata(entity: Entity, py_path: Path) -> Path; write_txt_entities(entities:
  list[Entity], out_dir: Path) -> None; write_db(entities: list[Entity], db_path: Path, reset:
  bool = False) -> None; write_global_imports(imports: Iterable[str], out_dir: Path) -> Path;
  extract_nodes(source: str, kind: str) -> list[str]; render_sexpr(module: cst.Module, node:
  cst.CSTNode, *, with_trivia: bool, max_depth: int, pretty: bool, level: int = 0) -> str.
- CLI: build_parser() -> argparse.ArgumentParser; configure_logging(quiet: bool, verbose: bool)
  -> None; main(argv: Sequence[str] | None = None) -> int.
- Visitor classes: EntityCollector(cst.CSTVisitor) (METADATA_DEPENDENCIES = (PositionProvider,);
  __init__(module, path, scope="all", infer=True); helpers _code, _span, _def_source,
  _decorators, _imports_for, _record_import, _add_constant; visitors visit_Import,
  visit_ImportFrom, visit_ClassDef, leave_ClassDef, visit_FunctionDef, visit_Assign,
  visit_AnnAssign); _DocstringCollector(cst.CSTVisitor); _FuncNameCollector(cst.CSTVisitor)
  (METADATA_DEPENDENCIES = (PositionProvider,); __init__(include_async: bool)).
- Module constants: log = logging.getLogger("merged"); UPPER_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$");
  VALID_KINDS = frozenset({"function", "method", "class", "constant"}); ARCHIVE_SUFFIXES =
  (".whl", ".zip", ".tar", ".tar.gz", ".tgz", ".tar.zst", ".tar.xz", ".zst"); STDLIB_IMPORTS:
  dict[str, str]; _STDLIB_RE; NODE_KIND_MAP = {"class": {"class"}, "func": {"func"}, "comments":
  {"comment"}, "all": {"class", "func", "comment"}}; _TRIVIA (trivia node types).
- __main__ guard: raise SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Pipeline: iter_sources yields (label, text) for each .py file (str(path), read utf-8
  errors="replace") then each archive member (label f"{archive-name}::{member-name}");
  extract_entities parses with cst.parse_module and visits through
  MetadataWrapper(module, unsafe_skip_copy=True).
- EntityCollector semantics:
  - Records the rendered source of every Import/ImportFrom encountered (deduplicated, in order)
    into ParseResult.imports; the visit methods return False so import children are skipped.
  - ClassDef -> Entity(type="class"); FunctionDef -> "method" when inside a class body, else
    "function"; full_name joins enclosing class names with "_" (e.g. "Outer_Inner"); parent is the
    immediate enclosing class name or "".
  - scope="all": class bodies are descended into (class name stack pushed in visit_ClassDef,
    popped in leave_ClassDef) and top-level function bodies are descended into (nested defs become
    entities too), but method bodies are never descended. scope="top-level": class and function
    bodies are not descended, so only module-level defs are recorded.
  - Entity source is module.code_for_node with leading_lines and decorators stripped (decorators
    captured separately as "@" + rendered decorator); small statements are rendered with the
    semicolon reset to MaybeSentinel.DEFAULT; docstring via node.get_docstring() or "".
  - Line span from PositionProvider: (start.line, end.line), with end decremented by 1 when the
    node ends at column 0 of a following line.
  - Constants: only at module level (empty class stack), only single-target Assign or AnnAssign
    whose target is a cst.Name matching UPPER_RE; value is the rendered right-hand side ("" when
    absent); imports/docstring/decorators left empty.
  - infer=True: per-entity imports = infer_imports(rendered source of that entity).
- infer_imports: regex-scan the snippet for the curated stdlib names and emit the corresponding
  import statement per matched name, in STDLIB_IMPORTS insertion order, deduplicated.
- STDLIB_IMPORTS content: "from typing import X" entries for List, Dict, Optional, Tuple, Set,
  Any, Union, Callable, Type, ClassVar, Final, Literal, Generator, Iterator, Iterable, Sequence,
  Mapping, TypeVar, overload, cast, TYPE_CHECKING, Protocol, runtime_checkable; from-imports for
  dataclasses (dataclass, field), pathlib (Path), datetime (datetime, date, timedelta), enum
  (Enum, auto, IntEnum), abc (ABC, abstractmethod), collections (defaultdict, OrderedDict,
  Counter, deque, namedtuple), contextlib (contextmanager, asynccontextmanager), functools
  (partial, wraps, lru_cache, cached_property), io (StringIO, BytesIO); plus "import m" entries
  for re, json, os, sys, math, time, copy, abc, functools, itertools, collections, logging,
  traceback, threading, asyncio, subprocess, tempfile, hashlib, base64, struct, io, socket, uuid,
  warnings, weakref, inspect, textwrap, string, random, heapq, bisect, array, pickle, shelve,
  sqlite3, csv, configparser, argparse, shutil, glob, fnmatch, stat, platform, signal, atexit,
  pprint, unittest, dataclasses. _STDLIB_RE is a word-boundary alternation of all keys
  (each re.escape'd).
- Archives: zip via zipfile (skip directory entries and non-.py members, decode utf-8
  errors="replace", per-member failures skipped silently, BadZipFile/OSError logs "[warn] bad zip
  %s: %s"); tar via tarfile mode "r:*", or streaming "r|" over a
  zstd.ZstdDecompressor().stream_reader for .tar.zst/.zst (zstd missing -> "[warn] zstd missing,
  skipping %s"); only regular-file .py members; overall tar failure logs "[warn] cannot open tar
  %s: %s". read_archive_members dispatches by lowercased suffix: .whl/.zip -> zip reader, else
  tar reader.
- write_py_entity layout: by-type -> out_dir/<entity.type>; by-folder -> out_dir/safe_name(parent
  directory name or "root"); by-file -> out_dir/safe_name(file stem); flat -> out_dir. Target file
  f"{safe_name(entity.full_name)}.py" made unique via unique_path (inserts _1, _2, ... before the
  suffix). Body: entity imports (only when include_imports and entity.imports non-empty and
  entity.parent == "") then a blank line, then decorator lines, then the source rstripped of
  trailing newlines; joined with "\n" plus one trailing "\n"; written atomically.
- write_json_metadata: sidecar named py_path.stem + "_metadata.json" holding exactly the keys
  name, full_name, type, path, line_start, line_end, docstring, parent, imports, decorators
  (json.dumps indent=2, ensure_ascii=False, atomic write).
- write_txt_entities: for each kind present, out_dir/<kind>/<safe stem>.txt listing
  f"{e.name} (line {e.line_start})" for that source file's entities sorted by name, plus
  out_dir/<kind>/unique.txt with all unique names of that kind sorted.
- write_db: sqlite3 with contextlib.closing; table entities (id INTEGER PRIMARY KEY
  AUTOINCREMENT, name TEXT, full_name TEXT, type TEXT, source TEXT, path TEXT, parent TEXT,
  line_start INTEGER, line_end INTEGER, docstring TEXT, value TEXT); reset drops the table first;
  rows inserted with executemany.
- write_global_imports: out_dir/global_imports.py = header line "# Global imports collected from
  all processed files", blank line, then sorted unique imports.
- extract_nodes: kind "docstrings" collects the raw docstring literal text (quotes included,
  via raw_docstring) of every function/class in visit order; other kinds map through
  NODE_KIND_MAP (unknown kinds fall back to the "func" set) and walk only module-level
  statements: comments from module header/footer and each statement's leading lines, the code
  (leading lines stripped, trailing newlines rstripped) of top-level ClassDef/FunctionDef, and
  trailing comments on simple statement lines.
- render_sexpr: recursive printer. kind = type(node).__name__; children are node.children minus
  trivia (cst.BaseParenthesizableWhitespace, cst.TrailingWhitespace, cst.EmptyLine, cst.Newline)
  unless with_trivia. Childless nodes render as (Kind json.dumps(code, ensure_ascii=False));
  depth cut renders (Kind ...); pretty mode indents each child line by two spaces per level,
  otherwise children join with single spaces.
- _scandir_glob: os.scandir-based drop-in for Path.glob/rglob (same pattern semantics: *, ?, [...]
  classes, whole-component **, dotfiles matched, symlinked directories not descended); used only
  to collect *.py under directory arguments for sexpr/funcnames.
- Parser wiring: prog="merged.py", RawDescriptionHelpFormatter, subparsers dest="command"
  required=True, each subcommand sets func=<handler> via set_defaults. configure_logging uses
  logging.basicConfig(format="%(message)s", stream=sys.stderr) with level WARNING (quiet), DEBUG
  (verbose), else INFO. main parses, configures logging, returns args.func(args).

EDGE CASES & ERROR HANDLING
- Syntax errors never abort a run: per-file failures are warned and counted; extract exits 2 only
  under --strict; sexpr/funcnames mark status 1 per bad file but keep going.
- Private-name rule: --exclude-private drops names starting with "_" except dunders (leading and
  trailing "__" both required to be kept).
- parse_kinds: comma-split spec, empty parts dropped; unknown kinds raise argparse.ArgumentTypeError
  "unknown kind(s): {sorted unknown} (valid: {sorted VALID_KINDS})"; "function" in the set implies
  "method" is added. compile_regex: invalid regex raises argparse.ArgumentTypeError
  "invalid regex {spec!r}: {exc}".
- safe_name: replace every character outside [A-Za-z0-9_\-.] with "_", strip leading/trailing "."
  and spaces, return "unnamed" if empty. unique_path never overwrites existing files.
- funcnames with no matching functions prints "No functions found." and does not fail.
- Unicode: extract/nodes/constants read .py sources with errors="replace"; sexpr/funcnames read
  strict utf-8 and report UnicodeDecodeError as a read error.
- Missing paths: extract drops them and fails only when nothing valid remains; _collect_py_inputs
  prints "warning: path not found: {path}" to stderr and continues.
- Walk pruning uses the union of dh.SKIP_DIRS and all --skip-dir values.
- sexpr must raise sys recursion limit to >= 20000 before printing deep trees.

NON-FUNCTIONAL
- Determinism: directory entries visited in sorted order; TOC, unique.txt, global imports and the
  constants file sorted; summary block sorted by kind.
- Atomicity: entity .py files, metadata sidecars, entities.json, global_imports.py and nodes
  outputs go through atomic_write; txt listings, TOC.txt and const.py use plain open("w").
- Performance: parallel parsing with ProcessPoolExecutor chunksize 8 and a lazy in-function
  import; serial path avoids process spawn; tar members streamed (mode "r|"); os.walk pruning
  avoids descending skip dirs.
- Portability: pure Python plus libcst (plus optional zstandard); no GNU-specific tools; only the
  shebang references Termux paths. Exit codes: 0 success, 1 invalid/unreadable inputs, 2 strict
  parse failures."""

from __future__ import annotations
import argparse
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass, field
from fnmatch import translate
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import sys
import tarfile
import textwrap
from typing import Any, Callable, Iterable, Iterator, Sequence

from dh import SKIP_DIRS, atomic_write
import libcst as cst
from libcst.metadata import CodeRange, MetadataWrapper, PositionProvider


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


try:
    import zstandard as zstd

    HAS_ZSTD = True
except ImportError:
    zstd = None  # type: ignore[assignment]
    HAS_ZSTD = False

log = logging.getLogger("merged")

UPPER_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
VALID_KINDS: frozenset[str] = frozenset({"function", "method", "class", "constant"})
ARCHIVE_SUFFIXES: tuple[str, ...] = (".whl", ".zip", ".tar", ".tar.gz", ".tgz", ".tar.zst", ".tar.xz", ".zst")


def _from(module: str, *names: str) -> dict[str, str]:
    return {n: f"from {module} import {n}" for n in names}


def _imp(*mods: str) -> dict[str, str]:
    return {m: f"import {m}" for m in mods}


STDLIB_IMPORTS: dict[str, str] = {
    **_from(
        "typing",
        "List",
        "Dict",
        "Optional",
        "Tuple",
        "Set",
        "Any",
        "Union",
        "Callable",
        "Type",
        "ClassVar",
        "Final",
        "Literal",
        "Generator",
        "Iterator",
        "Iterable",
        "Sequence",
        "Mapping",
        "TypeVar",
        "overload",
        "cast",
        "TYPE_CHECKING",
        "Protocol",
        "runtime_checkable",
    ),
    **_from("dataclasses", "dataclass", "field"),
    **_from("pathlib", "Path"),
    **_from("datetime", "datetime", "date", "timedelta"),
    **_from("enum", "Enum", "auto", "IntEnum"),
    **_from("abc", "ABC", "abstractmethod"),
    **_from("collections", "defaultdict", "OrderedDict", "Counter", "deque", "namedtuple"),
    **_from("contextlib", "contextmanager", "asynccontextmanager"),
    **_from("functools", "partial", "wraps", "lru_cache", "cached_property"),
    **_from("io", "StringIO", "BytesIO"),
    **_imp(
        "re",
        "json",
        "os",
        "sys",
        "math",
        "time",
        "copy",
        "abc",
        "functools",
        "itertools",
        "collections",
        "logging",
        "traceback",
        "threading",
        "asyncio",
        "subprocess",
        "tempfile",
        "hashlib",
        "base64",
        "struct",
        "io",
        "socket",
        "uuid",
        "warnings",
        "weakref",
        "inspect",
        "textwrap",
        "string",
        "random",
        "heapq",
        "bisect",
        "array",
        "pickle",
        "shelve",
        "sqlite3",
        "csv",
        "configparser",
        "argparse",
        "shutil",
        "glob",
        "fnmatch",
        "stat",
        "platform",
        "signal",
        "atexit",
        "pprint",
        "unittest",
        "dataclasses",
    ),
}
_STDLIB_RE = re.compile(r"\b(" + "|".join(re.escape(n) for n in STDLIB_IMPORTS) + r")\b")


@dataclass(slots=True)
class Entity:
    name: str
    full_name: str
    type: str
    source: str
    path: str
    imports: list[str] = field(default_factory=list)
    line_start: int = 0
    line_end: int = 0
    docstring: str = ""
    parent: str = ""
    decorators: list[str] = field(default_factory=list)
    value: str = ""


@dataclass(slots=True)
class ParseResult:
    path: str
    entities: list[Entity] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)
    error: str = ""


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def infer_imports(source: str) -> list[str]:
    found = set(_STDLIB_RE.findall(source))
    out: list[str] = []
    seen: set[str] = set()
    for name, imp in STDLIB_IMPORTS.items():
        if name in found and imp not in seen:
            out.append(imp)
            seen.add(imp)
    return out


def safe_name(s: str) -> str:
    s = re.sub(r"[^\w\-.]", "_", s)
    s = s.strip(". ")
    return s or "unnamed"


def unique_path(base: Path) -> Path:
    if not base.exists():
        return base
    stem, suf = base.stem, base.suffix
    i = 1
    while True:
        p = base.with_name(f"{stem}_{i}{suf}")
        if not p.exists():
            return p
        i += 1


def parse_kinds(spec: str) -> set[str]:
    kinds = {k.strip() for k in spec.split(",") if k.strip()}
    unknown = kinds - VALID_KINDS
    if unknown:
        msg = f"unknown kind(s): {', '.join(sorted(unknown))} (valid: {', '.join(sorted(VALID_KINDS))})"
        raise argparse.ArgumentTypeError(msg)
    if "function" in kinds:
        kinds.add("method")
    return kinds


def compile_regex(spec: str) -> re.Pattern[str]:
    try:
        return re.compile(spec)
    except re.error as exc:
        msg = f"invalid regex {spec!r}: {exc}"
        raise argparse.ArgumentTypeError(msg) from exc


def is_private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _first_line(exc: BaseException) -> str:
    lines = str(exc).strip().splitlines()
    return f"{type(exc).__name__}: {lines[0]}" if lines else type(exc).__name__


def raw_docstring(node: cst.FunctionDef | cst.ClassDef, module: cst.Module) -> str | None:
    """Raw source text (quotes included) of the docstring literal, if any."""
    stmts = node.body.body
    if not stmts:
        return None
    first: cst.CSTNode | None = stmts[0]
    if isinstance(first, cst.SimpleStatementLine):
        first = first.body[0] if first.body else None
    if isinstance(first, cst.Expr) and isinstance(first.value, (cst.SimpleString, cst.ConcatenatedString)):
        return module.code_for_node(first.value)
    return None


# --------------------------------------------------------------------------- #
# Extraction (libcst)
# --------------------------------------------------------------------------- #
class EntityCollector(cst.CSTVisitor):
    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, module: cst.Module, path: str, scope: str = "all", infer: bool = True) -> None:
        super().__init__()
        self.module = module
        self.path = path
        self.scope = scope
        self.infer = infer
        self.entities: list[Entity] = []
        self.imports: list[str] = []
        self._class_stack: list[str] = []

    # -- helpers ----------------------------------------------------------- #
    def _code(self, node: cst.CSTNode) -> str:
        if isinstance(node, cst.BaseSmallStatement):
            node = node.with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
        return self.module.code_for_node(node)

    def _span(self, node: cst.CSTNode) -> tuple[int, int]:
        pos: CodeRange = self.get_metadata(PositionProvider, node)
        end = pos.end.line
        if pos.end.column == 0 and end > pos.start.line:
            end -= 1
        return pos.start.line, end

    def _def_source(self, node: cst.FunctionDef | cst.ClassDef) -> str:
        return self._code(node.with_changes(leading_lines=[], decorators=[]))

    def _decorators(self, node: cst.FunctionDef | cst.ClassDef) -> list[str]:
        return ["@" + self.module.code_for_node(d.decorator) for d in node.decorators]

    def _imports_for(self, src: str) -> list[str]:
        return infer_imports(src) if self.infer else []

    def _record_import(self, node: cst.Import | cst.ImportFrom) -> None:
        src = self._code(node)
        if src not in self.imports:
            self.imports.append(src)

    # -- imports ----------------------------------------------------------- #
    def visit_Import(self, node: cst.Import) -> bool:
        self._record_import(node)
        return False

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool:
        self._record_import(node)
        return False

    # -- classes / functions ----------------------------------------------- #
    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        parent = self._class_stack[-1] if self._class_stack else ""
        name = node.name.value
        src = self._def_source(node)
        start, end = self._span(node)
        self.entities.append(
            Entity(
                name=name,
                full_name=f"{parent}_{name}" if parent else name,
                type="class",
                source=src,
                path=self.path,
                imports=self._imports_for(src),
                line_start=start,
                line_end=end,
                docstring=node.get_docstring() or "",
                parent=parent,
                decorators=self._decorators(node),
            )
        )
        if self.scope == "all":
            self._class_stack.append(name)
            return True
        return False

    def leave_ClassDef(self, original_node: cst.ClassDef) -> None:
        if self.scope == "all":
            self._class_stack.pop()

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        in_class = bool(self._class_stack)
        parent = self._class_stack[-1] if in_class else ""
        name = node.name.value
        src = self._def_source(node)
        start, end = self._span(node)
        self.entities.append(
            Entity(
                name=name,
                full_name=f"{parent}_{name}" if parent else name,
                type="method" if in_class else "function",
                source=src,
                path=self.path,
                imports=self._imports_for(src),
                line_start=start,
                line_end=end,
                docstring=node.get_docstring() or "",
                parent=parent,
                decorators=self._decorators(node),
            )
        )
        return self.scope == "all" and not in_class

    # -- constants --------------------------------------------------------- #
    def _add_constant(self, node: cst.Assign | cst.AnnAssign, name: str, value: str) -> None:
        start, end = self._span(node)
        self.entities.append(
            Entity(
                name=name,
                full_name=name,
                type="constant",
                source=self._code(node),
                path=self.path,
                line_start=start,
                line_end=end,
                value=value,
            )
        )

    def visit_Assign(self, node: cst.Assign) -> bool:
        if self._class_stack or len(node.targets) != 1:
            return False
        target = node.targets[0].target
        if isinstance(target, cst.Name) and UPPER_RE.match(target.value):
            self._add_constant(node, target.value, self.module.code_for_node(node.value))
        return False

    def visit_AnnAssign(self, node: cst.AnnAssign) -> bool:
        if self._class_stack:
            return False
        target = node.target
        if isinstance(target, cst.Name) and UPPER_RE.match(target.value):
            value = self.module.code_for_node(node.value) if node.value is not None else ""
            self._add_constant(node, target.value, value)
        return False


def extract_entities(source: str, path: str, scope: str = "all", infer: bool = True) -> ParseResult:

    try:
        module = cst.parse_module(source)
        wrapper = MetadataWrapper(module, unsafe_skip_copy=True)
        collector = EntityCollector(wrapper.module, path, scope=scope, infer=infer)
        wrapper.visit(collector)
    except Exception as exc:  # noqa: BLE001 - report any parser failure per-file
        return ParseResult(path, error=_first_line(exc))
    return ParseResult(path, collector.entities, collector.imports)


def _parse_job(job: tuple[str, str, str, bool]) -> ParseResult:
    name, text, scope, infer = job
    return extract_entities(text, name, scope, infer)


# --------------------------------------------------------------------------- #
# Discovery / archives
# --------------------------------------------------------------------------- #
def _is_archive(p: Path) -> bool:
    return str(p).lower().endswith(ARCHIVE_SUFFIXES)


def find_python_files(
    roots: Iterable[Path], include_archives: bool = False, skip_dirs: set[str] | None = None
) -> tuple[list[Path], list[Path]]:

    skip = skip_dirs if skip_dirs is not None else set(SKIP_DIRS)
    pys: list[Path] = []
    archives: list[Path] = []
    for root in roots:
        if root.is_file():
            if root.suffix == ".py":
                pys.append(root)
            elif include_archives and _is_archive(root):
                archives.append(root)
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in skip)
            for fn in sorted(filenames):
                p = Path(dirpath) / fn
                if p.suffix == ".py":
                    pys.append(p)
                elif include_archives and _is_archive(p):
                    archives.append(p)
    return pys, archives


def read_zip_members(path: Path) -> Iterator[tuple[str, str]]:

    import zipfile

    try:
        with zipfile.ZipFile(path, "r") as zf:
            for info in zf.infolist():
                if info.filename.endswith("/") or not info.filename.endswith(".py"):
                    continue
                try:
                    text = zf.read(info).decode("utf-8", errors="replace")
                except Exception:  # noqa: BLE001
                    continue
                yield f"{path.name}::{info.filename}", text
    except (zipfile.BadZipFile, OSError) as exc:
        log.warning("[warn] bad zip %s: %s", path, exc)


def _iter_tar(tf: tarfile.TarFile, label: str) -> Iterator[tuple[str, str]]:
    for m in tf:
        if not m.isfile() or not m.name.endswith(".py"):
            continue
        try:
            fh = tf.extractfile(m)
            if fh is None:
                continue
            text = fh.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            continue
        yield f"{label}::{m.name}", text


def read_tar_members(path: Path) -> Iterator[tuple[str, str]]:
    try:
        if path.name.lower().endswith((".tar.zst", ".zst")):
            if zstd is None:
                log.warning("[warn] zstd missing, skipping %s", path)
                return
            with (
                path.open("rb") as fh,
                zstd.ZstdDecompressor().stream_reader(fh) as reader,
                tarfile.open(fileobj=reader, mode="r|") as tf,
            ):
                yield from _iter_tar(tf, path.name)
        else:
            with tarfile.open(path, mode="r:*") as tf:
                yield from _iter_tar(tf, path.name)
    except Exception as exc:  # noqa: BLE001
        log.warning("[warn] cannot open tar %s: %s", path, exc)


def read_archive_members(path: Path) -> Iterator[tuple[str, str]]:
    if path.name.lower().endswith((".whl", ".zip")):
        yield from read_zip_members(path)
    else:
        yield from read_tar_members(path)


def iter_sources(pys: Sequence[Path], archives: Sequence[Path]) -> Iterator[tuple[str, str]]:
    for p in pys:
        try:
            yield str(p), p.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            log.warning("[warn] cannot read %s: %s", p, exc)
    for a in archives:
        yield from read_archive_members(a)


# --------------------------------------------------------------------------- #
# Writers
# --------------------------------------------------------------------------- #
def write_py_entity(entity: Entity, out_dir: Path, layout: str, include_imports: bool = True) -> Path:

    if layout == "by-type":
        target_dir = out_dir / entity.type
    elif layout == "by-folder":
        folder = Path(entity.path).parent.name or "root"
        target_dir = out_dir / safe_name(folder)
    elif layout == "by-file":
        target_dir = out_dir / safe_name(Path(entity.path).stem)
    else:
        target_dir = out_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = unique_path(target_dir / f"{safe_name(entity.full_name)}.py")
    lines: list[str] = []
    if include_imports and entity.imports and not entity.parent:
        lines.extend(entity.imports)
        lines.append("")
    lines.extend(entity.decorators)
    lines.append(entity.source.rstrip("\n"))
    atomic_write(out_path, "\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def write_json_metadata(entity: Entity, py_path: Path) -> Path:

    meta_path = py_path.with_name(py_path.stem + "_metadata.json")
    payload = {
        "name": entity.name,
        "full_name": entity.full_name,
        "type": entity.type,
        "path": entity.path,
        "line_start": entity.line_start,
        "line_end": entity.line_end,
        "docstring": entity.docstring,
        "parent": entity.parent,
        "imports": entity.imports,
        "decorators": entity.decorators,
    }
    atomic_write(meta_path, json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return meta_path


def write_txt_entities(entities: list[Entity], out_dir: Path) -> None:

    by_kind: dict[str, dict[str, list[Entity]]] = {
        k: defaultdict(list) for k in ("function", "method", "class", "constant")
    }
    for e in entities:
        by_kind.setdefault(e.type, defaultdict(list))[e.path].append(e)
    for kind, files in by_kind.items():
        if not files:
            continue
        kdir = out_dir / kind
        kdir.mkdir(parents=True, exist_ok=True)
        unique: set[str] = set()
        for path_str, ents in files.items():
            fname = safe_name(Path(path_str).stem) + ".txt"
            with (kdir / fname).open("w", encoding="utf-8") as f:
                for e in sorted(ents, key=lambda x: x.name):
                    f.write(f"{e.name} (line {e.line_start})\n")
                    unique.add(e.name)
        with (kdir / "unique.txt").open("w", encoding="utf-8") as f:
            for name in sorted(unique):
                f.write(name + "\n")


def write_db(entities: list[Entity], db_path: Path, reset: bool = False) -> None:

    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        if reset:
            conn.execute("DROP TABLE IF EXISTS entities")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS entities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT, full_name TEXT, type TEXT, source TEXT,
                path TEXT, parent TEXT, line_start INTEGER, line_end INTEGER,
                docstring TEXT, value TEXT
            )
            """)
        conn.executemany(
            "INSERT INTO entities "
            "(name, full_name, type, source, path, parent, line_start, line_end, docstring, value) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    e.name,
                    e.full_name,
                    e.type,
                    e.source,
                    e.path,
                    e.parent,
                    e.line_start,
                    e.line_end,
                    e.docstring,
                    e.value,
                )
                for e in entities
            ],
        )


def write_global_imports(imports: Iterable[str], out_dir: Path) -> Path:

    out = out_dir / "global_imports.py"
    header = "# Global imports collected from all processed files\n\n"
    atomic_write(out, header + "\n".join(sorted(set(imports))) + "\n", encoding="utf-8")
    return out


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def _skip_dirs(args: argparse.Namespace) -> set[str]:

    return set(SKIP_DIRS) | set(getattr(args, "skip_dir", None) or [])


def _filter_entities(
    entities: Iterable[Entity], kinds: set[str], name_re: re.Pattern[str] | None, exclude_private: bool
) -> list[Entity]:
    out: list[Entity] = []
    for e in entities:
        if e.type not in kinds:
            continue
        if name_re is not None and not name_re.search(e.name):
            continue
        if exclude_private and is_private(e.name):
            continue
        out.append(e)
    return out


def cmd_extract(args: argparse.Namespace) -> int:

    from concurrent.futures import ProcessPoolExecutor

    if args.backend not in (None, "libcst"):
        log.warning("[warn] --backend is deprecated; libcst is always used")
    roots = [p.resolve() for p in (args.paths or [Path.cwd()])]
    roots = [p for p in roots if p.exists()]
    if not roots:
        print("No valid input paths.", file=sys.stderr)
        return 1
    pys, archives = find_python_files(roots, include_archives=args.archives, skip_dirs=_skip_dirs(args))
    log.info("Discovered %d python file(s), %d archive(s).", len(pys), len(archives))

    infer = not args.no_imports
    jobs = (os.cpu_count() or 1) if args.jobs == 0 else max(1, args.jobs)
    work = ((n, t, args.scope, infer) for n, t in iter_sources(pys, archives))
    results: Iterable[ParseResult]
    if jobs == 1:
        results = (_parse_job(j) for j in work)
    else:
        with ProcessPoolExecutor(max_workers=jobs) as ex:
            results = list(ex.map(_parse_job, list(work), chunksize=8))

    raw_entities: list[Entity] = []
    all_imports: list[str] = []
    errors = 0
    for r in results:
        if r.error:
            errors += 1
            log.warning("[warn] cannot parse %s: %s", r.path, r.error)
            continue
        log.debug("%s: %d entities", r.path, len(r.entities))
        raw_entities.extend(r.entities)
        all_imports.extend(r.imports)

    all_entities = _filter_entities(raw_entities, args.kinds, args.name_filter, args.exclude_private)
    log.info("Extracted %d entities.", len(all_entities))

    out_dir: Path = args.output.resolve()
    if args.dry_run:
        for e in all_entities:
            print(f"{e.type:9} {e.full_name}   ({e.path}:{e.line_start})")
        log.info("Dry run: nothing written.")
    else:
        out_dir.mkdir(parents=True, exist_ok=True)
        if args.format in ("py", "py+json"):
            for e in all_entities:
                py_path = write_py_entity(e, out_dir, args.layout, include_imports=infer)
                if args.format == "py+json":
                    write_json_metadata(e, py_path)
        if args.format == "txt":
            write_txt_entities(all_entities, out_dir)
        if args.format == "json":
            atomic_write(
                out_dir / "entities.json",
                json.dumps([asdict(e) for e in all_entities], indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        if args.format == "db":
            write_db(all_entities, args.db_path, reset=args.db_reset)
            log.info("Wrote %d rows to %s", len(all_entities), args.db_path)
        if args.global_imports:
            log.info("Global imports -> %s", write_global_imports(all_imports, out_dir))
        if args.toc:
            toc = out_dir / "TOC.txt"
            with toc.open("w", encoding="utf-8") as f:
                for e in sorted(all_entities, key=lambda x: (x.type, x.full_name)):
                    f.write(f"{e.type:9} {e.full_name}   ({e.path})\n")
            log.info("TOC -> %s", toc)

    if not args.quiet:
        counts: dict[str, int] = defaultdict(int)
        for e in all_entities:
            counts[e.type] += 1
        print("=" * 40)
        print("EXTRACTION SUMMARY")
        print("-" * 40)
        for kind, n in sorted(counts.items()):
            print(f"  {kind:<12}: {n}")
        print(f"  {'total':<12}: {len(all_entities)}")
        if errors:
            print(f"  {'parse errors':<12}: {errors}")
        print("-" * 40)
    return 2 if (args.strict and errors) else 0


NODE_KIND_MAP: dict[str, set[str]] = {
    "class": {"class"},
    "func": {"func"},
    "comments": {"comment"},
    "all": {"class", "func", "comment"},
}


class _DocstringCollector(cst.CSTVisitor):
    def __init__(self, module: cst.Module) -> None:
        super().__init__()
        self.module = module
        self.items: list[str] = []

    def _add(self, node: cst.FunctionDef | cst.ClassDef) -> bool:
        doc = raw_docstring(node, self.module)
        if doc is not None:
            self.items.append(doc)
        return True

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        return self._add(node)

    def visit_ClassDef(self, node: cst.ClassDef) -> bool:
        return self._add(node)


def extract_nodes(source: str, kind: str) -> list[str]:
    module = cst.parse_module(source)
    if kind == "docstrings":
        collector = _DocstringCollector(module)
        module.visit(collector)
        return collector.items

    wanted = NODE_KIND_MAP.get(kind, NODE_KIND_MAP["func"])
    out: list[str] = []

    def comments(lines: Sequence[cst.EmptyLine]) -> None:
        if "comment" in wanted:
            out.extend(ln.comment.value for ln in lines if ln.comment is not None)

    comments(module.header)
    for stmt in module.body:
        comments(stmt.leading_lines)
        if isinstance(stmt, cst.ClassDef) and "class" in wanted:
            out.append(module.code_for_node(stmt.with_changes(leading_lines=[])).rstrip("\n"))
        elif isinstance(stmt, cst.FunctionDef) and "func" in wanted:
            out.append(module.code_for_node(stmt.with_changes(leading_lines=[])).rstrip("\n"))
        elif isinstance(stmt, cst.SimpleStatementLine) and "comment" in wanted:
            tail = stmt.trailing_whitespace.comment
            if tail is not None:
                out.append(tail.value)
    comments(module.footer)
    return out


def cmd_nodes(args: argparse.Namespace) -> int:

    roots = [p.resolve() for p in (args.paths or [Path.cwd()])]
    pys, _ = find_python_files(roots, skip_dirs=_skip_dirs(args))
    out_dir: Path = args.output.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    by_folder: dict[Path, list[str]] = defaultdict(list)
    for p in pys:
        try:
            src = p.read_text(encoding="utf-8", errors="replace")
            nodes = extract_nodes(src, args.kind)
        except OSError:
            continue
        except Exception as exc:  # noqa: BLE001
            log.warning("[warn] cannot parse %s: %s", p, _first_line(exc))
            continue
        if nodes:
            by_folder[p.parent].append("\n\n".join(nodes))
    for folder, chunks in by_folder.items():
        target = out_dir / safe_name(folder.name or "root") / args.filename
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(target, "\n\n".join(chunks), encoding="utf-8")
    log.info("Done. kind=%s processed %d folder(s) -> %s/", args.kind, len(by_folder), out_dir)
    return 0


_TRIVIA: tuple[Any, ...] = (cst.BaseParenthesizableWhitespace, cst.TrailingWhitespace, cst.EmptyLine, cst.Newline)


def render_sexpr(
    module: cst.Module, node: cst.CSTNode, *, with_trivia: bool, max_depth: int, pretty: bool, level: int = 0
) -> str:

    kind = type(node).__name__
    kids = [c for c in node.children if with_trivia or not isinstance(c, _TRIVIA)]
    if not kids:
        return f"({kind} {json.dumps(module.code_for_node(node), ensure_ascii=False)})"
    if max_depth and level >= max_depth:
        return f"({kind} ...)"
    parts = [
        render_sexpr(module, c, with_trivia=with_trivia, max_depth=max_depth, pretty=pretty, level=level + 1)
        for c in kids
    ]
    if pretty:
        pad = "  " * (level + 1)
        return f"({kind}\n" + "\n".join(pad + p for p in parts) + ")"
    return f"({kind} " + " ".join(parts) + ")"


def _collect_py_inputs(paths: Sequence[Path]) -> list[Path]:
    """Collect Python files from the given paths (directories are walked recursively)."""
    out: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        if path.is_dir():
            candidates: Sequence[Path] = sorted(_scandir_glob(path, "*.py", recursive=True))
        elif path.is_file():
            candidates = [path]
        else:
            print(f"warning: path not found: {path}", file=sys.stderr)
            continue
        for candidate in candidates:
            resolved = str(candidate.resolve())
            if resolved not in seen:
                seen.add(resolved)
                out.append(candidate)
    return out


def cmd_sexpr(args: argparse.Namespace) -> int:

    files = _collect_py_inputs(list(args.paths) if args.paths else [Path.cwd()])
    if not files:
        print("No input files.", file=sys.stderr)
        return 1
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 20000))
    show_name = len(files) > 1
    status = 0
    for path in files:
        try:
            module = cst.parse_module(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            print(f"Error: cannot read '{path}': {exc}", file=sys.stderr)
            status = 1
            continue
        except Exception as exc:  # noqa: BLE001
            print(f"Error: cannot parse '{path}': {_first_line(exc)}", file=sys.stderr)
            status = 1
            continue
        if show_name:
            print(f"{path}:")
        print(render_sexpr(module, module, with_trivia=args.with_trivia, max_depth=args.max_depth, pretty=args.pretty))
    return status


class _FuncNameCollector(cst.CSTVisitor):
    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, include_async: bool) -> None:
        super().__init__()
        self.include_async = include_async
        self.items: list[tuple[str, int]] = []

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        if self.include_async or node.asynchronous is None:
            self.items.append((node.name.value, self.get_metadata(PositionProvider, node).start.line))
        return True


def cmd_funcnames(args: argparse.Namespace) -> int:

    files = _collect_py_inputs(list(args.paths) if args.paths else [Path.cwd()])
    if not files:
        print("No input files.", file=sys.stderr)
        return 1
    show_name = len(files) > 1
    status = 0
    for path in files:
        try:
            module = cst.parse_module(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            print(f"Error: file '{path}' not found.", file=sys.stderr)
            status = 1
            continue
        except (OSError, UnicodeDecodeError) as exc:
            print(f"Error: cannot read '{path}': {exc}", file=sys.stderr)
            status = 1
            continue
        except Exception as exc:  # noqa: BLE001
            print(f"Error: syntax error in '{path}': {_first_line(exc)}", file=sys.stderr)
            status = 1
            continue
        collector = _FuncNameCollector(args.include_async)
        MetadataWrapper(module).visit(collector)
        items = [(n, ln) for n, ln in collector.items if not (args.skip_main and n == "main")]
        if show_name:
            print(f"{path}:")
        if not items:
            print("No functions found.")
            continue
        label = " (excluding 'main')" if args.skip_main else ""
        print(f"Functions found{label}:")
        for name, line in items:
            print(f"  - {name}" + (f" (line {line})" if args.lines else ""))
    return status


def cmd_constants(args: argparse.Namespace) -> int:
    roots = [p.resolve() for p in (args.paths or [Path.cwd()])]
    pys, _ = find_python_files(roots, skip_dirs=_skip_dirs(args))
    found: list[Entity] = []
    for p in pys:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        res = extract_entities(text, str(p), scope="top-level", infer=False)
        if res.error:
            log.warning("[warn] syntax error in %s: %s", p, res.error)
            continue
        found.extend(e for e in res.entities if e.type == "constant")
    if args.exclude_private:
        found = [e for e in found if not is_private(e.name)]
    if args.format == "list":
        for e in found:
            print(f"{e.name} = {e.value}   # {e.path}:{e.line_start}")
        print(f"\nTotal constants found: {len(found)}")
        return 0
    out_dir: Path = args.output.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "const.py"
    seen: set[str] = set()
    with out.open("w", encoding="utf-8") as f:
        f.write("# Automatically generated constants file\n\n")
        for e in sorted(found, key=lambda x: x.name):
            if not e.value:
                continue
            line = f"{e.name} = {e.value}"
            if line in seen:
                continue
            seen.add(line)
            f.write(f"# From: {e.path}:{e.line_start}\n")
            f.write(line + "\n\n")
    print(f"Wrote {len(seen)} unique constants to {out}")
    return 0


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="merged.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=textwrap.dedent("""\
            Unified Python code-entity extractor (libcst).
            Subcommands
            -----------
              extract     Extract functions / classes / constants (files, dirs, archives).
              nodes       Extract top-level node bodies (functions / classes / comments / docstrings).
              sexpr       Print an S-expression of the libcst tree for one file.
              funcnames   List function names defined in one file.
              constants   Extract only module-level UPPER_CASE constants.
            """),
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-q", "--quiet", action="store_true", help="Only warnings/errors on stderr")
    common.add_argument("-v", "--verbose", action="store_true", help="Debug logging (per-file stats)")
    scan = argparse.ArgumentParser(add_help=False)
    scan.add_argument(
        "--skip-dir",
        action="append",
        default=[],
        metavar="NAME",
        help="Extra directory name to skip while walking (repeatable)",
    )

    sub = ap.add_subparsers(dest="command", required=True)

    ep = sub.add_parser("extract", parents=[common, scan], help="Extract entities from files/dirs/archives")
    ep.add_argument("paths", nargs="*", type=Path, help="Files or directories (default: cwd)")
    ep.add_argument("--backend", choices=["ast", "libcst", "tree-sitter"], default=None, help=argparse.SUPPRESS)
    ep.add_argument(
        "--layout",
        choices=["by-type", "by-folder", "by-file", "flat"],
        default="by-type",
        help="Output directory layout (default: by-type)",
    )
    ep.add_argument(
        "--format", choices=["py", "txt", "json", "db", "py+json"], default="py", help="Output format (default: py)"
    )
    ep.add_argument(
        "--kinds",
        type=parse_kinds,
        default=parse_kinds("function,class,constant,method"),
        help="Comma-separated entity types to keep (function implies method)",
    )
    ep.add_argument(
        "--scope",
        choices=["all", "top-level"],
        default="all",
        help="'all' records methods + nested; 'top-level' only module level",
    )
    ep.add_argument("-o", "--output", type=Path, default=Path("output"), help="Output directory (default: ./output)")
    ep.add_argument("--db-path", type=Path, default=Path("ext.db"), help="SQLite path for --format db")
    ep.add_argument("--db-reset", action="store_true", help="Drop the entities table before writing (--format db)")
    ep.add_argument("--global-imports", action="store_true", help="Also write output/global_imports.py")
    ep.add_argument("--archives", action="store_true", help="Also scan .zip/.whl/.tar/.tar.gz/.tar.zst archives")
    ep.add_argument("--toc", action="store_true", help="Also write TOC.txt summarising extracted entities")
    ep.add_argument(
        "--name-filter",
        type=compile_regex,
        default=None,
        metavar="REGEX",
        help="Keep only entities whose name matches REGEX (re.search)",
    )
    ep.add_argument(
        "--exclude-private", action="store_true", help="Skip names starting with '_' (dunder names are kept)"
    )
    ep.add_argument(
        "--no-imports", action="store_true", help="Don't infer/prepend stdlib imports to extracted entity files"
    )
    ep.add_argument("-j", "--jobs", type=int, default=1, help="Parallel parse workers (0 = all CPUs; default: 1)")
    ep.add_argument("--dry-run", action="store_true", help="List what would be extracted; write nothing")
    ep.add_argument("--strict", action="store_true", help="Exit with status 2 if any file failed to parse")
    ep.set_defaults(func=cmd_extract)

    np_ = sub.add_parser("nodes", parents=[common, scan], help="Extract top-level node bodies")
    np_.add_argument("paths", nargs="*", type=Path)
    np_.add_argument("--kind", choices=["class", "func", "docstrings", "comments", "all"], default="func")
    np_.add_argument("-o", "--output", type=Path, default=Path("output"))
    np_.add_argument("--filename", default="imports.py", help="Output file name per folder (default: imports.py)")
    np_.set_defaults(func=cmd_nodes)

    sp = sub.add_parser("sexpr", parents=[common], help="Print libcst S-expression")
    sp.add_argument(
        "paths", nargs="*", type=Path, help="Python file(s); directories are scanned recursively (default: cwd)"
    )
    sp.add_argument("--pretty", action="store_true", help="Indent one node per line")
    sp.add_argument("--max-depth", type=int, default=0, help="Truncate below this depth (0 = unlimited)")
    sp.add_argument("--with-trivia", action="store_true", help="Include whitespace/newline nodes")
    sp.set_defaults(func=cmd_sexpr)

    fp = sub.add_parser("funcnames", parents=[common], help="List function names in a file")
    fp.add_argument(
        "paths", nargs="*", type=Path, help="Python file(s); directories are scanned recursively (default: cwd)"
    )
    fp.add_argument(
        "--skip-main",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Exclude a function literally named 'main' (default: on; --no-skip-main to disable)",
    )
    fp.add_argument("--include-async", action="store_true", help="Also list 'async def' functions")
    fp.add_argument("--lines", action="store_true", help="Show line numbers")
    fp.set_defaults(func=cmd_funcnames)

    cp = sub.add_parser("constants", parents=[common, scan], help="Extract module-level UPPER_CASE constants")
    cp.add_argument("paths", nargs="*", type=Path)
    cp.add_argument("--format", choices=["py", "list"], default="py")
    cp.add_argument("-o", "--output", type=Path, default=Path("output"))
    cp.add_argument("--exclude-private", action="store_true", help="Skip constants starting with '_'")
    cp.set_defaults(func=cmd_constants)
    return ap


def configure_logging(quiet: bool, verbose: bool) -> None:
    level = logging.WARNING if quiet else logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(level=level, format="%(message)s", stream=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(args.quiet, args.verbose)
    func: Callable[[argparse.Namespace], int] = args.func
    return func(args)


if __name__ == "__main__":
    raise SystemExit(main())
