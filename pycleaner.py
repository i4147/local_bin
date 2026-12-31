#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: pycleaner.py, a Termux-friendly multi-subcommand Python
code-hygiene CLI that detects and optionally removes unused imports (including inside .whl and
.tar.zst archives), finds/removes/extracts unused functions, classes and constants, applies
fixes parsed from vulture linter output, and bulk-replaces a known function or an arbitrary
code block across many files.

PURPOSE & SCOPE
- Single-file executable with shebang "#!/data/data/com.termux/files/usr/bin/env python";
  Python 3.11+; Linux and Termux/Android; no GNU-tool assumptions.
- Subcommands: imports, defs, vulture, replace (replace nests subcommands func and block).
- Requires a sibling helper module dh, imported at top as
  "from dh import MAX_WORKERS, SKIP_DIRS, atomic_write": MAX_WORKERS is an int process-pool
  size, SKIP_DIRS a collection of directory names never descended into, atomic_write(path,
  text, encoding=...) an atomic temp-file write. All file writes in this tool go through it.
- Third-party: loguru (configured at import, see ARCHITECTURE) and optional zstandard
  (try/except ImportError -> _HAS_ZSTD flag; only affects .tar.zst reading).

FUNCTIONAL REQUIREMENTS - GLOBAL CLI
- argparse.ArgumentParser(prog="pycleaner", description=__doc__, formatter_class=
  argparse.RawDescriptionHelpFormatter); global flag -n/--no-color (store_true);
  subparsers with dest="command", required=True.
- Colour via module global _USE_COLOR (default True) and helper _c(code, text) which returns
  plain text when colour is off, else "\x1b[{code}m{text}\x1b[0m". Public wrappers:
  bold (1), cyan (36), yellow (33), red (31), green (32), dim (2).
- main(argv: list[str] | None = None) -> int parses args, sets _USE_COLOR = False when
  --no-color was given or stdout is not a tty, then dispatches args.func(args).
  Entry guard: if __name__ == "__main__": raise SystemExit(main()).

FUNCTIONAL REQUIREMENTS - imports
- Flags: paths nargs="*" metavar PATH; -b/--backend choices [ast, autoflake] default ast;
  -a/--autofix; -d/--dry-run; -v/--verbose; -e/--exclude (append, metavar PATTERN, regex);
  -I/--ignore-init; -D/--diff (autoflake backend only).
- Default paths ["."]. An invalid --exclude regex prints (red, stderr)
  "error: invalid --exclude pattern {pat!r}: {exc}" and returns 2.
- ast backend: collect targets, then analyze with multiprocessing.Pool(processes=MAX_WORKERS,
  initializer=_init_worker_imports, initargs=(ignore_init,)) using imap_unordered over plain
  files then archive members; reports sorted by path.
- Target collection: missing paths warn on stderr (red) "warning: path does not exist: {p}";
  suffix .py analyzed directly; .whl scanned as zip; name ending .tar.zst scanned as tar
  (zstandard stream_reader into tarfile when _HAS_ZSTD, else plain tarfile.open); directories
  walked with sorted(_scandir_glob(p, "*", recursive=True)); other files warn (yellow)
  "warning: skipping unrecognised file: {p}"; --exclude patterns use pat.search(str(path)).
  Archive members get keys "{archive-name}::{member-name}"; read errors become report errors;
  archive members are never autofixed (verbose note "[skip fix - archive member: {path}]").
- Detection (per unit): ast.parse with filename; SyntaxError -> _ImportReport(error=...).
  Skip an import stmt when: any line inside an "if TYPE_CHECKING:" block (collect all
  linenos of such If subtrees, test being Name or Attribute "TYPE_CHECKING"); from __future__;
  star import; with ignore_init, a relative import (level > 0). With ignore_init and an
  __init__.py file the whole file reports clean.
- A bound name counts as used when it appears as an ast.Name in Load context, as the root Name
  of an attribute chain, as any identifier token matching [A-Za-z_]\w* inside a string
  constant, in top-level __all__ (list/tuple of str constants), or in the module docstring.
  Bound name = asname or first dotted component. Unused names per stmt are collected into
  UnusedImport(lineno, col_offset, original_stmt (joined source lines), unused_names).
- Output: bold banner "\nScanning {len(paths)} path(s) with {MAX_WORKERS} worker(s)
  {chr(0x2026)}\n"; "  {n_py} .py file(s), {n_arc} archive member(s) queued.\n" (counts in
  cyan); "No files to analyse." (yellow) + exit 0 when nothing queued. Verbose progress over
  files prints dim "  [{i}/{n_py}] analysed {display}" with end="\r" and a final newline.
- Per finding: "  {path}  -->  line {lineno:>4}  {first stmt line}" (path bold, "line N"
  cyan, stmt yellow) then a line of 50 leading spaces + "  [unused: {names joined ', '}]"
  (names red). Clean files in verbose print "  {chr(0x2713)} {path}" (check green, path dim).
  Errors print "  error {path}: {err}" (error label and message red). Display paths are
  relative to cwd when possible (unchanged otherwise; "::" keys shown verbatim).
- Fixing (only with --autofix or --dry-run): rewrite via _rewrite_source; result must
  ast.parse or print "  SKIP autofix {path} - result failed to parse: {exc}" (SKIP red);
  dry-run prints "  would fix {path}" (cyan); autofix stats the file, atomic_writes, restores
  mode with os.chmod, prints "  fixed {path}" (green) and counts it.
- Summary: no findings -> "No unused imports found." (green, prefixed chr(0x2713)); else
  "Found {N} unused import(s) across {M} file(s)." (N/M red, whole line bold) and, when
  autofix and not dry-run, "Fixed {K} file(s)." (green). Exit 0 when no unused imports, 1
  otherwise.
- autoflake backend: gather .py files from explicit file args plus recursive dir globs; for
  each run the external binary "autoflake --remove-all-unused-imports
  --ignore-init-module-imports {path}" plus --in-place (autofix) or --check. FileNotFoundError
  prints "Error: `autoflake` is not installed. Run `pip install autoflake`." returncode 0 ->
  silent; returncode 1 with autofix prints "Successfully removed unused imports from
  `{path}`."; with --diff re-runs autoflake with "-" input feeding the original text and
  prints a unified diff (fromfile "a/{path}", tofile "b/{path}"); otherwise prints each
  non-empty stdout/stderr line prefixed "{path}: ". Always returns 0.

FUNCTIONAL REQUIREMENTS - defs
- Flags: paths nargs="*"; -r/--dir default "."; -s/--scope choices [global, file] default
  global; -k/--kind choices [all, func, class, const] default all; -R/--remove; -B/--backup;
  -y/--dry-run; -E/--extract; -x/--extract-dir default None.
- Roots: explicit paths or [Path(args.dir)]; the first root resolved is the display base.
  Candidates: a root that is a file itself, else _iter_py_files(root, SKIP_DIRS) (rglob
  "*.py", files only, no path part in SKIP_DIRS); deduped by resolved path.
- Scan per file in a Pool(MAX_WORKERS): read utf-8 errors=replace, ast.parse;
  SyntaxError/UnicodeDecodeError/OSError -> error result, later printed as yellow
  "[WARN] Failed to parse {file}: {err}".
- Collect defs with an ast.NodeVisitor: FunctionDef/AsyncFunctionDef -> kind "func";
  ClassDef -> "class"; Assign/AnnAssign targets that are UPPERCASE non-dunder Names -> "const"
  (name.isupper() and not startswith "__"). Collect used names as all ast.Name ids plus all
  ast.Attribute attrs (any context).
- global scope: union of used names over error-free scans; a def is unused when its name is
  absent from that union, its kind passes the filter, and it is not in _NEVER_UNUSED =
  {"__all__", "__version__", "__author__"}, not a dunder, and not "main". file scope: per
  scan, defs not starting with "_", passing the kind filter, and absent from that scan's
  used names.
- Output: bold "Scanning {N} file(s) with {MAX_WORKERS} worker(s)..."; nothing found ->
  green "\nNo unused functions/classes/constants found." + exit 0; else bold
  "\nFound {N} unused object(s):\n" then per item (sorted by (file, lineno)):
  "  [{kind:5}] {name:30} {rel}:{lineno}" with rel relative to the first root (full path on
  ValueError).
- --extract: base = --extract-dir resolved, else <first root>/output; Pool.starmap writes
  each item into subdir by _EXTRACT_DIRS = {"func": "func", "class": "classes",
  "const": "const"} as "{stem with '.' -> '_'}__{name}.py" containing header
  "# Extracted: {kind} '{name}'\n# Source: {file}\n# Lines: {lineno}-{end_lineno}\n\n" plus
  the source lines lineno..end_lineno and a trailing newline (atomic_write); prints
  "  wrote {out}" per file, then green "\nExtraction complete.".
- Removal requires --remove (dry-run alone does not remove; it only suppresses writes):
  group names per file; rewrite by rebuilding tree.body without matching top-level
  FunctionDef/AsyncFunctionDef/ClassDef nodes and Assign nodes with any matching Name
  target, then ast.unparse; re-parse or print red "[ERROR] {path}: {exc}" and skip;
  --dry-run prints cyan "[DRY-RUN] Would remove {sorted names} from {path}"; --backup first
  copies path to path + ".bak" (shutil.copy2); write via atomic_write and print green
  "Removed {sorted names} from {path}" (+ " (backup created)"); finish with green
  "\nRemoved unused objects from {N} file(s)." when not dry-run. Returns 0.

FUNCTIONAL REQUIREMENTS - vulture
- Positional file nargs="?" (default stdin, announced with dim "Reading vulture output from
  stdin..."); missing file prints red-to-stderr "Error: file not found: {file}" -> 2; empty
  input prints yellow "No input provided." -> 0.
- Flags: -m/--mode choices [comment-vars, comment-all, remove-all, skip-dirs] default
  comment-vars; -A/--write; -c/--backup; -Y/--yes; -S/--summary.
- Parsing: comment-vars matches (case-insensitive) "^{path}:{lineno}: unused variable
  '{var}'"; skip-dirs matches "^{path}:{lineno}: unused variable ['\"]SKIP_DIRS['\"]"; other
  modes use a general vulture regex matching "unused (function|variable|class|attribute|
  method|import) 'name'", "unreachable code after 'word'", "redundant if-condition",
  "unreachable 'else' block", and "unused import 'name' (N% confidence)". Matches become
  (lineno, kind, name) tuples grouped by path. No matches -> yellow "No matching vulture
  entries found." -> 0.
- Fixes: all modes comment lines out (remove-all does NOT delete lines). comment-vars and
  skip-dirs prefix "# "; comment-all and remove-all prefix "# REMOVED: "; indentation is
  preserved, already-commented lines are untouched, whitespace-only lines become "#\n";
  fixes are applied sorted descending by line number; out-of-range line numbers are ignored.
- With --write and not --yes, prompt "\nProceed with fixes? (y/N): " (input(); EOFError
  counts as "n"); any answer other than y/yes prints "Aborted." and returns 0.
- Per file: missing file -> yellow "  [!] file not found: {path}, skipping"; unchanged ->
  dim "  no changes for {path}"; changed -> print unified diff (lineterm="") of original vs
  new lines; when --write, optionally back up to path + ".bak", rewrite the file (plain open,
  utf-8) and print green "  [written] {path}"; write failure prints red "  [!] failed to
  write {path}: {exc}".
- Header: bold "Found issues in {N} file(s)." plus "  {path}: {K} issue(s)" per file.
  --summary prints a blank line, bold "Summary: {processed} file(s) processed, {modified}
  modified." and, without --write, dim "Dry-run mode - use --apply to write changes."
  (message says --apply though the flag is --write; reproduce verbatim). Returns 0.

FUNCTIONAL REQUIREMENTS - replace (nested subparsers, dest="replace_mode", required)
- func: paths nargs="*"; --dir default "."; -i/--inspect. Replaces top-level functions named
  format_size with the import "from dh import format_size". The canonical body is a size
  formatter: coerce float(size_bytes); loop units B, KB, MB, GB, TB returning
  f"{size:.2f} {unit}" while size < 1024.0, dividing by 1024.0 each step; final return
  f"{size:.2f} PB". Default matching compares ast.dump(node) against ast.dump of the parsed
  canonical function (module constants _REPLACE_FUNC_NAME = "format_size",
  _REPLACE_FUNC_NARGS = 1, _REPLACE_FUNC_BODY, _REPLACE_FUNC_AST); --inspect relaxes to name
  plus exactly one positional arg.
- Per file (skipping any file literally named pycleaner.py, and the tool's own file by
  resolved Path(__file__)): read utf-8 and parse (errors -> skip with message); delete target
  lines from the first decorator's line through end_lineno; insert the import line
  immediately after the last top-level import, or right after the module docstring when
  there are no imports, or at index 0 as fallback; the result must re-parse (else "Validation
  failed: ..." skip); write with atomic_write.
- Driver: bold "Mode: NAME/ARGUMENT CHECK" or "Mode: EXACT BODY CHECK"; "Found {N} Python
  files. Processing with {MAX_WORKERS} workers..."; "Changes will be applied automatically."
  plus blank line; Pool.starmap over files; print green "[UPDATED] {path}: Successfully
  updated" or yellow "[SKIPPED] {path}: {reason}" (results "Target function not found" are
  silent). File discovery uses _scandir_glob "*.py" recursive (no SKIP_DIRS filtering).
  Returns 0.
- block: files nargs="*"; -l/--block-file default str(Path.home() / "lic"); -M/--import-line
  default "from dh import cprint". Reads the block file as utf-8, lines rstripped (read
  failure prints red "Failed to read {path}: {exc}" to stderr and raises). Targets: explicit
  entries (directories via _iter_py_files with SKIP_DIRS, others taken as files) or, with no
  files, _iter_py_files(Path.cwd(), SKIP_DIRS). Per file (never the tool itself): locate the
  block by comparing rstripped lines; absorb at most one adjacent blank line before and
  after; delete; re-parse to validate (yellow skip message on syntax break); import name is
  the last whitespace token of --import-line; when "from dh import {name}" or
  "import {name}" already exists just write the removal (message "Removed block: {path}
  (import already present)"), else insert the import line after the leading top-level import
  block (_top_import_end), or after the shebang when body[0] startswith "#!" and there are no
  imports, else at line 0 (message "Removed block and added import: {path}"); writes use
  atomic_write; per-file exceptions print red "Error processing {f}: {exc}". Returns 0.

PUBLIC INTERFACE (exact names and signatures)
- Shared helpers: _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]; _c(code: str, text: str) -> str; bold/cyan/yellow/red/green/dim
  (s: str) -> str; _safe_read(path: Path) -> str; _display_path(p: str) -> str;
  _iter_py_files(root: Path, skip_dirs: set[str] | frozenset[str]) -> list[Path].
- Dataclasses: UnusedImport(lineno: int, col_offset: int, original_stmt: str,
  unused_names: list[str]); _ImportReport(path: str, unused: list[UnusedImport] =
  field(default_factory=list), error: str | None = None); DefItem(name: str, kind: str,
  file: Path, lineno: int, end_lineno: int); _DefScanResult(file: Path, defs:
  list[DefItem] = field(default_factory=list), used_names: set[str] =
  field(default_factory=set), source: str = "", error: str | None = None).
- Import analysis group: _collect_type_checking_lines(tree: ast.Module) -> set[int];
  _collect_all_exports(tree: ast.Module) -> set[str]; _collect_used_names(tree: ast.Module)
  -> set[str]; _parse_import_names(node: ast.Import | ast.ImportFrom) ->
  list[tuple[str, str]]; _analyse_imports(source: str, path: str, *, is_init: bool = False,
  ignore_init: bool = False) -> _ImportReport; _bound_name(segment: str) -> str;
  _rewrite_simple_import(stmt: str, unused: set[str]) -> str | None;
  _rewrite_multiline_import(stmt: str, unused: set[str]) -> str | None;
  _rewrite_source(source: str, unused: list[UnusedImport]) -> str; _autoflake_one(path: Path,
  *, autofix: bool, diff: bool) -> None; _scan_zip(path: Path) -> Iterator[tuple[str, str]];
  _scan_tar(path: Path) -> Iterator[tuple[str, str]]; _init_worker_imports(ignore_init: bool)
  -> None; _worker_file(p: str) -> _ImportReport; _worker_archive(item: tuple[str, str]) ->
  _ImportReport; _collect_import_targets(paths: Iterable[Path], excludes:
  list[re.Pattern[str]]) -> tuple[list[str], list[tuple[str, str]]]; _print_report(rep:
  _ImportReport, *, verbose: bool) -> int.
- Defs group: _is_const_name(name: str) -> bool; _scan_one_defs(path: Path) ->
  _DefScanResult; _filter_unused_global(scans: list[_DefScanResult], kind_filter: str) ->
  list[DefItem]; _filter_unused_per_file(scan: _DefScanResult, kind_filter: str) ->
  list[DefItem]; _remove_defs_from_source(source: str, names: set[str], only_top_level:
  bool) -> str; _extract_one(item: DefItem, base: Path) -> str; class _DefCollector(
  ast.NodeVisitor) with __init__(self, file: Path) and _add(name: str, kind: str, node:
  ast.stmt) -> None plus the visit_* methods described above; class _UsedNameCollector(
  ast.NodeVisitor) recording Name ids and Attribute attrs.
- Vulture group: _parse_vulture_lines(lines: list[str], mode: str) -> dict[str,
  list[tuple[int, str, str]]]; _comment_out(line: str, *, marker: bool = False) -> str;
  _apply_vulture_fixes(path: str, fixes: list[tuple[int, str, str]], mode: str) ->
  tuple[list[str], list[str]].
- Replace group: _is_target_func(node: ast.AST, inspect_only: bool) -> bool;
  _replace_func_in_file(path: Path, inspect_only: bool) -> tuple[Path, bool, str];
  _read_block(path: Path) -> list[str]; _find_block(lines: list[str], block: list[str]) ->
  tuple[int, int] | None; _already_has_import(tree: ast.Module, name: str) -> bool;
  _top_import_end(tree: ast.Module) -> int; _replace_block_in_file(path: Path, block:
  list[str], import_line: str) -> None.
- Commands and entry point: _cmd_imports(args: argparse.Namespace) -> int;
  _cmd_imports_autoflake(args: argparse.Namespace) -> int; _cmd_defs / _cmd_vulture /
  _cmd_replace_func / _cmd_replace_block (same shape); _build_parser() ->
  argparse.ArgumentParser; main(argv: list[str] | None = None) -> int; the __main__ guard.

ARCHITECTURE & ALGORITHMS
- Stdlib: argparse, ast, difflib, io, os, re, shutil, sys, tarfile, textwrap,
  collections.defaultdict, dataclasses (dataclass, field), fnmatch.translate, pathlib.Path,
  typing.TYPE_CHECKING (collections.abc Iterable/Iterator only under TYPE_CHECKING).
- At import time: logger.remove() then logger.add(sys.stderr, level=
  os.environ.get("LOGURU_LEVEL", "INFO"), format "<green>{time:HH:mm:ss}</green> |
  <level>{level: <8}</level> | <level>{message}</level>"). No log calls are made; the
  configured logger is the logging facade. Then the guarded "import zstandard as zstd".
- _scandir_glob is a drop-in replacement for Path.glob()/Path.rglob() built on os.scandir:
  supports *, ?, [...] and whole-component **; matches dotfiles; does not descend into
  symlinked directories for **; absolute patterns raise NotImplementedError; an empty
  non-recursive pattern raises ValueError; "**" is only valid as an entire component.
  All discovery goes through it.
- Concurrency: each command imports "from multiprocessing import Pool" lazily inside the
  command function; worker functions are module-level and take picklable args (paths as
  str); worker configuration travels through the Pool initializer mutating the module
  global _WORKER_IGNORE_INIT.
- Import rewriting: group UnusedImport by lineno; stmt end = lineno + count of "\n" in
  original_stmt; statements containing "(" and "\n" use the multiline rewriter (regex head
  "^\s*from\s+[\w.]+\s+import\s*$" with DOTALL body/tail; body split on ",\s*"; comments
  stripped; zero kept segments -> delete the stmt; exactly one kept and no newline in the
  original -> inline single-line form; otherwise rejoin as head + "\n    a,\n    b,\n" +
  tail). Simple stmts keep comma-separated segments whose bound name is not unused
  ("X as Y" binds Y; otherwise first dotted component; from-import bodies strip trailing
  comments and backslash continuations first). Every rewrite is validated with ast.parse
  before any write.
- def removal (only_top_level=True) rebuilds tree.body dropping FunctionDef/
  AsyncFunctionDef/ClassDef by name and Assign nodes with any matching Name target, then
  ast.unparse; the nested variant uses an ast.NodeTransformer over Module and ClassDef
  bodies (kept for API completeness).

EDGE CASES & ERROR HANDLING
- Analysis reads use utf-8 with errors="replace"; replace-func/replace-block read strict
  utf-8 and skip files that fail (yellow/red messages, never a traceback).
- Missing paths, unrecognised file types, and unparsable files warn and continue; zero
  eligible targets print a friendly yellow message and return 0.
- Any rewritten source that fails ast.parse is never written to disk.
- Self-modification guards: replace-func skips files named pycleaner.py; replace-func and
  replace-block skip the file whose resolved path equals Path(__file__).resolve().
- vulture stdin contract: with no file argument read sys.stdin.readlines() to EOF; the
  confirmation prompt treats EOF as "n" so non-interactive runs never hang.
- Duplicate fix line numbers are effectively idempotent because commenting an
  already-commented line is a no-op.
- Non-ASCII literals in output: the imports banner ends with chr(0x2026) (horizontal
  ellipsis) and clean-file markers use chr(0x2713) (check mark); every other message is
  ASCII. Colour is disabled automatically when stdout is not a tty.

NON-FUNCTIONAL
- Determinism: reports sorted by path; glob results sorted; unused def items sorted by
  (file, lineno); pool output order is normalized by sorting before display.
- Performance: analysis parallelized over MAX_WORKERS processes; archives streamed member by
  member through the same pool; os.scandir classification avoids per-entry stat calls.
- Safety: all writes atomic via dh.atomic_write; optional .bak backups (defs --backup,
  vulture --backup) via shutil.copy2; mode preservation on autofix; dry-run flags for
  imports and defs; vulture without --write only prints diffs.
- Exit codes: 0 success/no findings; 1 unused imports found; 2 invalid --exclude regex or
  missing vulture input file. Everything else returns 0 even when individual files failed."""

from __future__ import annotations
import argparse
import ast
from collections import defaultdict
from dataclasses import dataclass, field
import difflib
from fnmatch import translate
import io
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import textwrap
from typing import TYPE_CHECKING

from dh import MAX_WORKERS, SKIP_DIRS, atomic_write
from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator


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


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

try:
    import zstandard as zstd

    _HAS_ZSTD = True
except ImportError:
    _HAS_ZSTD = False
_USE_COLOR: bool = True

_SKIPDIRS_RE = re.compile(r"^(.+?):(\d+):\s+unused variable\s+['\"]SKIP_DIRS['\"]")


def _c(code: str, text: str) -> str:
    return text if not _USE_COLOR else f"\x1b[{code}m{text}\x1b[0m"


def bold(s: str) -> str:
    return _c("1", s)


def cyan(s: str) -> str:
    return _c("36", s)


def yellow(s: str) -> str:
    return _c("33", s)


def red(s: str) -> str:
    return _c("31", s)


def green(s: str) -> str:
    return _c("32", s)


def dim(s: str) -> str:
    return _c("2", s)


def _safe_read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _display_path(p: str) -> str:
    if "::" in p:
        return p
    try:
        return str(Path(p).relative_to(Path.cwd()))
    except ValueError:
        return p


def _iter_py_files(root: Path, skip_dirs: set[str] | frozenset[str]) -> list[Path]:
    return [
        p
        for p in _scandir_glob(root, "*.py", recursive=True)
        if p.is_file() and not any(part in skip_dirs for part in p.parts)
    ]


@dataclass
class UnusedImport:
    "Store lineno, col_offset, original_stmt, unused_names."

    lineno: int
    col_offset: int
    original_stmt: str
    unused_names: list[str]


@dataclass
class _ImportReport:
    path: str
    unused: list[UnusedImport] = field(default_factory=list)
    error: str | None = None


def _collect_type_checking_lines(tree: ast.Module) -> set[int]:
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        is_tc = (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
            isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
        )
        if is_tc:
            for sub in ast.walk(node):
                lineno = getattr(sub, "lineno", None)
                if isinstance(lineno, int):
                    lines.add(lineno)
    return lines


def _collect_all_exports(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "__all__":
                if isinstance(node.value, (ast.List, ast.Tuple)):
                    for elt in node.value.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            names.add(elt.value)
    return names


def _collect_used_names(tree: ast.Module) -> set[str]:
    used: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            used.add(node.id)
        elif isinstance(node, ast.Attribute):
            head = node
            while isinstance(head, ast.Attribute):
                head = head.value
            if isinstance(head, ast.Name):
                used.add(head.id)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            for tok in re.findall(r"\b([A-Za-z_]\w*)\b", node.value):
                used.add(tok)
    return used


def _parse_import_names(node: ast.Import | ast.ImportFrom) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for alias in node.names:
        full = alias.name
        bound = alias.asname or full.split(".")[0]
        pairs.append((full, bound))
    return pairs


def _analyse_imports(source: str, path: str, *, is_init: bool = False, ignore_init: bool = False) -> _ImportReport:
    report = _ImportReport(path=path)
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        report.error = f"SyntaxError: {exc}"
        return report
    if ignore_init and is_init:
        return report
    tc_lines = _collect_type_checking_lines(tree)
    all_exports = _collect_all_exports(tree)
    used = _collect_used_names(tree)
    docstring = ""
    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(tree.body[0].value, ast.Constant)
        and isinstance(tree.body[0].value.value, str)
    ):
        docstring = tree.body[0].value.value
    src_lines = source.splitlines()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if node.lineno in tc_lines:
            continue
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue
        if any(alias.name == "*" for alias in node.names):
            continue
        if ignore_init and isinstance(node, ast.ImportFrom) and (node.level or 0) > 0:
            continue
        unused_names: list[str] = []
        for _full, bound in _parse_import_names(node):
            if bound in used or bound in all_exports or bound in docstring:
                continue
            unused_names.append(bound)
        if not unused_names:
            continue
        start = node.lineno - 1
        end = node.end_lineno or node.lineno
        stmt_src = "\n".join(src_lines[start:end])
        report.unused.append(
            UnusedImport(
                lineno=node.lineno, col_offset=node.col_offset, original_stmt=stmt_src, unused_names=unused_names
            )
        )
    return report


def _bound_name(segment: str) -> str:
    m = re.match(r"^\s*[\w.]+\s+as\s+(\w+)\s*$", segment)
    if m:
        return m.group(1)
    return segment.strip().split(".")[0].strip()


def _rewrite_simple_import(stmt: str, unused: set[str]) -> str | None:
    m = re.match(r"^(\s*import\s+)(.+)$", stmt)
    if m:
        head, body = m.group(1), m.group(2)
        kept = [seg.strip() for seg in body.split(",") if _bound_name(seg.strip()) not in unused]
        if not kept:
            return None
        return head + ", ".join(kept)
    m = re.match(r"^(\s*from\s+[\w.]+\s+import\s+)(.+)$", stmt)
    if m:
        head, body = m.group(1), m.group(2)
        body = re.sub(r"\s*#.*$", "", body).rstrip(" \\")
        kept = [seg.strip() for seg in body.split(",") if seg.strip() and _bound_name(seg.strip()) not in unused]
        if not kept:
            return None
        return head + ", ".join(kept)
    return stmt


def _rewrite_multiline_import(stmt: str, unused: set[str]) -> str | None:
    m = re.match(r"^(\s*from\s+[\w.]+\s+import\s*$)(.*?)($.*)", stmt, re.DOTALL)
    if not m:
        return None
    head, body, tail = m.group(1), m.group(2), m.group(3)
    kept: list[str] = []
    for seg in re.split(r",\s*", body):
        clean = re.sub(r"#.*", "", seg).strip()
        if not clean:
            continue
        if _bound_name(clean) not in unused:
            kept.append(clean)
    if not kept:
        return None
    if len(kept) == 1 and "\n" not in stmt:
        return f"{head[:-1]}{kept[0]}{tail[1:]}"
    joined = ",\n    ".join(kept)
    return f"{head}\n    {joined},\n{tail}"


def _rewrite_source(source: str, unused: list[UnusedImport]) -> str:
    by_line: dict[int, set[str]] = {}
    end_of: dict[int, int] = {}
    for item in unused:
        by_line.setdefault(item.lineno, set()).update(item.unused_names)
        end_of[item.lineno] = item.lineno + item.original_stmt.count("\n")
    lines = source.splitlines(keepends=True)
    out: list[str] = []
    skip_until = -1
    i = 0
    while i < len(lines):
        lineno = i + 1
        if lineno <= skip_until:
            i += 1
            continue
        if lineno not in by_line:
            out.append(lines[i])
            i += 1
            continue
        names = by_line[lineno]
        end = end_of[lineno]
        stmt = "".join(lines[i:end])
        if "(" in stmt and "\n" in stmt:
            new = _rewrite_multiline_import(stmt, names)
        else:
            plain = stmt.strip("\n")
            new = _rewrite_simple_import(plain, names)
            if new is not None:
                new += "\n" if stmt.endswith("\n") else ""
        if new is not None:
            out.append(new)
        skip_until = end
        i += 1
    return "".join(out)


def _autoflake_one(path: Path, *, autofix: bool, diff: bool) -> None:
    import subprocess

    if not path.exists():
        print(f"Error: The file `{path}` does not exist.")
        return
    cmd = ["autoflake", "--remove-all-unused-imports", "--ignore-init-module-imports", str(path)]
    cmd.append("--in-place" if autofix else "--check")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        print("Error: `autoflake` is not installed. Run `pip install autoflake`.")
        return
    if proc.returncode == 0:
        return
    if proc.returncode == 1:
        if autofix:
            print(f"Successfully removed unused imports from `{path}`.")
        elif diff:
            original = path.read_text()
            fixed = subprocess.run(
                ["autoflake", "--remove-all-unused-imports", "--ignore-init-module-imports", "-"],
                input=original,
                capture_output=True,
                text=True,
            )
            if fixed.returncode == 0 and fixed.stdout != original:
                udiff = difflib.unified_diff(
                    original.splitlines(keepends=True),
                    fixed.stdout.splitlines(keepends=True),
                    fromfile=f"a/{path}",
                    tofile=f"b/{path}",
                )
                print("".join(udiff), end="")
        else:
            for line in ((proc.stdout or "") + (proc.stderr or "")).splitlines():
                if line.strip():
                    print(f"{path}: {line}")


def _scan_zip(path: Path) -> Iterator[tuple[str, str]]:
    import zipfile

    try:
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if not name.endswith(".py"):
                    continue
                key = f"{path.name}::{name}"
                try:
                    yield key, zf.read(name).decode("utf-8", errors="replace")
                except Exception as exc:
                    yield key, f"__ERROR__:{exc}"
    except zipfile.BadZipFile as exc:
        yield f"{path.name}::?", f"__ERROR__:Bad zip: {exc}"


def _scan_tar(path: Path) -> Iterator[tuple[str, str]]:

    def _inner(tf: tarfile.TarFile) -> Iterator[tuple[str, str]]:
        for member in tf.getmembers():
            if not member.name.endswith(".py"):
                continue
            key = f"{path.name}::{member.name}"
            try:
                fobj = tf.extractfile(member)
                if fobj is None:
                    continue
                yield key, fobj.read().decode("utf-8", errors="replace")
            except Exception as exc:
                yield key, f"__ERROR__:{exc}"

    try:
        if _HAS_ZSTD:
            decomp = zstd.ZstdDecompressor()
            with open(path, "rb") as fh:
                stream = decomp.stream_reader(fh)
                with tarfile.open(fileobj=io.BytesIO(stream.read())) as tf:
                    yield from _inner(tf)
        else:
            with tarfile.open(path) as tf:
                yield from _inner(tf)
    except Exception as exc:
        yield f"{path.name}::?", f"__ERROR__:Archive error: {exc}"


_WORKER_IGNORE_INIT: bool = False


def _init_worker_imports(ignore_init: bool) -> None:
    global _WORKER_IGNORE_INIT
    _WORKER_IGNORE_INIT = ignore_init


def _worker_file(p: str) -> _ImportReport:
    path = Path(p)
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return _ImportReport(path=p, error=f"OSError: {exc}")
    is_init = path.name == "__init__.py"
    return _analyse_imports(src, p, is_init=is_init, ignore_init=_WORKER_IGNORE_INIT)


def _worker_archive(item: tuple[str, str]) -> _ImportReport:
    key, src = item
    if src.startswith("__ERROR__:"):
        return _ImportReport(path=key, error=src[len("__ERROR__:") :])
    is_init = key.endswith(("/__init__.py", "\\__init__.py"))
    return _analyse_imports(src, key, is_init=is_init, ignore_init=_WORKER_IGNORE_INIT)


def _collect_import_targets(
    paths: Iterable[Path], excludes: list[re.Pattern[str]]
) -> tuple[list[str], list[tuple[str, str]]]:

    def _is_excluded(p: Path) -> bool:
        s = str(p)
        return any(pat.search(s) for pat in excludes)

    py_files: list[str] = []
    archive_members: list[tuple[str, str]] = []
    for p in paths:
        if not p.exists():
            print(red(f"warning: path does not exist: {p}"), file=sys.stderr)
            continue
        if p.is_file():
            if p.suffix == ".py":
                if not _is_excluded(p):
                    py_files.append(str(p))
            elif p.suffix == ".whl":
                if not _is_excluded(p):
                    archive_members.extend(_scan_zip(p))
            elif p.name.endswith(".tar.zst"):
                if not _is_excluded(p):
                    archive_members.extend(_scan_tar(p))
            else:
                print(yellow(f"warning: skipping unrecognised file: {p}"), file=sys.stderr)
        elif p.is_dir():
            for f in sorted(_scandir_glob(p, "*", recursive=True)):
                if _is_excluded(f) or not f.is_file():
                    continue
                if f.suffix == ".py":
                    py_files.append(str(f))
                elif f.suffix == ".whl":
                    archive_members.extend(_scan_zip(f))
                elif f.name.endswith(".tar.zst"):
                    archive_members.extend(_scan_tar(f))
    return py_files, archive_members


def _print_report(rep: _ImportReport, *, verbose: bool) -> int:
    disp = _display_path(rep.path)
    if rep.error:
        print(f"  {red('error')} {bold(disp)}: {red(rep.error)}")
        return 0
    if not rep.unused:
        if verbose:
            print(f"  {green('✓')} {dim(disp)}")
        return 0
    for item in rep.unused:
        loc = cyan(f"line {item.lineno:>4}")
        first = yellow(item.original_stmt.splitlines()[0])
        print(f"  {bold(disp)}  -->  {loc}  {first}")
        print(f"{'':>50}  [unused: {red(', '.join(item.unused_names))}]")
    return len(rep.unused)


def _cmd_imports(args: argparse.Namespace) -> int:
    from multiprocessing import Pool

    if args.backend == "autoflake":
        return _cmd_imports_autoflake(args)
    paths = [Path(p) for p in (args.paths or ["."])]
    excludes: list[re.Pattern[str]] = []
    for pat in args.exclude:
        try:
            excludes.append(re.compile(pat))
        except re.error as exc:
            print(red(f"error: invalid --exclude pattern {pat!r}: {exc}"), file=sys.stderr)
            return 2
    print(bold(f"\nScanning {len(paths)} path(s) with {MAX_WORKERS} worker(s) …\n"))
    py_files, archive_members = _collect_import_targets(paths, excludes)
    n_py, n_arc = len(py_files), len(archive_members)
    print(f"  {cyan(str(n_py))} .py file(s), {cyan(str(n_arc))} archive member(s) queued.\n")
    if n_py + n_arc == 0:
        print(yellow("No files to analyse."))
        return 0
    reports: list[_ImportReport] = []
    with Pool(processes=MAX_WORKERS, initializer=_init_worker_imports, initargs=(args.ignore_init,)) as pool:
        for i, rep in enumerate(pool.imap_unordered(_worker_file, py_files), 1):
            reports.append(rep)
            if args.verbose:
                print(dim(f"  [{i}/{n_py}] analysed {_display_path(rep.path)}"), end="\r")
        if args.verbose and n_py:
            print()
        for rep in pool.imap_unordered(_worker_archive, archive_members):
            reports.append(rep)
    reports.sort(key=lambda r: r.path)
    total_unused = 0
    touched: set[str] = set()
    fixed_files = 0
    for rep in reports:
        n = _print_report(rep, verbose=args.verbose)
        total_unused += n
        if n:
            touched.add(rep.path)
        if (args.autofix or args.dry_run) and n and not rep.error:
            if "::" in rep.path:
                if args.verbose:
                    print(dim(f"  [skip fix — archive member: {rep.path}]"))
                continue
            p = Path(rep.path)
            try:
                src = p.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                print(f"  {red('SKIP autofix')} {bold(rep.path)} — {exc}")
                continue
            new_src = _rewrite_source(src, rep.unused)
            try:
                ast.parse(new_src, filename=rep.path)
            except SyntaxError as exc:
                print(f"  {red('SKIP autofix')} {bold(rep.path)} — result failed to parse: {exc}")
                continue
            if args.dry_run:
                print(f"  {cyan('would fix')} {bold(rep.path)}")
            else:
                st = p.stat()
                atomic_write(p, new_src, encoding="utf-8")
                os.chmod(p, st.st_mode)
                print(f"  {green('fixed')} {bold(rep.path)}")
                fixed_files += 1
    print()
    if total_unused == 0:
        print(green("✓ No unused imports found."))
    else:
        print(bold(f"Found {red(str(total_unused))} unused import(s) across {red(str(len(touched)))} file(s)."))
        if args.autofix and not args.dry_run:
            print(green(f"Fixed {fixed_files} file(s)."))
    return 0 if total_unused == 0 else 1


def _cmd_imports_autoflake(args: argparse.Namespace) -> int:
    paths = [Path(p) for p in (args.paths or ["."])]
    files: list[Path] = []
    for p in paths:
        if p.is_file() and p.suffix == ".py":
            files.append(p)
        elif p.is_dir():
            files.extend(sorted(_scandir_glob(p, "*.py", recursive=True)))
    if not files:
        print(yellow("No .py files found."))
        return 0
    for f in files:
        _autoflake_one(f, autofix=args.autofix, diff=args.diff)
    return 0


@dataclass
class DefItem:
    "Store name, kind, file, lineno, end_lineno."

    name: str
    kind: str
    file: Path
    lineno: int
    end_lineno: int


@dataclass
class _DefScanResult:
    file: Path
    defs: list[DefItem] = field(default_factory=list)
    used_names: set[str] = field(default_factory=set)
    source: str = ""
    error: str | None = None


_NEVER_UNUSED: set[str] = {"__all__", "__version__", "__author__"}


def _is_const_name(name: str) -> bool:
    return name.isupper() and not name.startswith("__")


class _DefCollector(ast.NodeVisitor):
    def __init__(self, file: Path) -> None:
        "Initialize the instance state from the supplied arguments."
        self.file = file
        self.defs: list[DefItem] = []

    def _add(self, name: str, kind: str, node: ast.stmt) -> None:
        self.defs.append(
            DefItem(
                name=name,
                kind=kind,
                file=self.file,
                lineno=node.lineno,
                end_lineno=getattr(node, "end_lineno", node.lineno),
            )
        )

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._add(node.name, "func", node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._add(node.name, "func", node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._add(node.name, "class", node)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            if isinstance(target, ast.Name) and _is_const_name(target.id):
                self._add(target.id, "const", node)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if isinstance(node.target, ast.Name) and _is_const_name(node.target.id):
            self._add(node.target.id, "const", node)
        self.generic_visit(node)


class _UsedNameCollector(ast.NodeVisitor):
    def __init__(self) -> None:
        "Initialize the instance state from the supplied arguments."
        self.used: set[str] = set()

    def visit_Name(self, node: ast.Name) -> None:
        self.used.add(node.id)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self.used.add(node.attr)
        self.generic_visit(node)


def _scan_one_defs(path: Path) -> _DefScanResult:
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=str(path))
    except (SyntaxError, UnicodeDecodeError, OSError) as exc:
        return _DefScanResult(file=path, error=str(exc))
    collector = _DefCollector(path)
    collector.visit(tree)
    user = _UsedNameCollector()
    user.visit(tree)
    return _DefScanResult(file=path, defs=collector.defs, used_names=user.used, source=src)


def _filter_unused_global(scans: list[_DefScanResult], kind_filter: str) -> list[DefItem]:
    all_defs: list[DefItem] = []
    all_used: set[str] = set()
    for s in scans:
        if s.error:
            continue
        all_defs.extend(s.defs)
        all_used |= s.used_names
    result: list[DefItem] = []
    for d in all_defs:
        if d.name in _NEVER_UNUSED:
            continue
        if d.name.startswith("__") and d.name.endswith("__"):
            continue
        if d.name == "main":
            continue
        if kind_filter not in ("all", d.kind):
            continue
        if d.name not in all_used:
            result.append(d)
    return result


def _filter_unused_per_file(scan: _DefScanResult, kind_filter: str) -> list[DefItem]:
    if scan.error:
        return []
    result: list[DefItem] = []
    for d in scan.defs:
        if d.name.startswith("_"):
            continue
        if kind_filter not in ("all", d.kind):
            continue
        if d.name not in scan.used_names:
            result.append(d)
    return result


def _remove_defs_from_source(source: str, names: set[str], only_top_level: bool) -> str:
    tree = ast.parse(source)
    if only_top_level:
        new_body = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in names:
                continue
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in node.targets):
                continue
            new_body.append(node)
        tree.body = new_body
        return ast.unparse(tree)

    class _Remover(ast.NodeTransformer):
        def _maybe_drop(self, body: list[ast.stmt]) -> list[ast.stmt]:
            out: list[ast.stmt] = []
            for n in body:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name in names:
                    continue
                out.append(self.visit(n))
            return out

        def visit_Module(self, node: ast.Module) -> ast.Module:
            node.body = self._maybe_drop(node.body)
            return node

        def visit_ClassDef(self, node: ast.ClassDef) -> ast.ClassDef:
            node.body = self._maybe_drop(node.body)
            return node

    return ast.unparse(_Remover().visit(tree))


_EXTRACT_DIRS: dict[str, str] = {"func": "func", "class": "classes", "const": "const"}


def _extract_one(item: DefItem, base: Path) -> str:
    target = base / _EXTRACT_DIRS[item.kind]
    target.mkdir(parents=True, exist_ok=True)
    src_lines = item.file.read_text(encoding="utf-8", errors="replace").splitlines()
    snippet = "\n".join(src_lines[item.lineno - 1 : item.end_lineno])
    stem = item.file.stem.replace(".", "_")
    out = target / f"{stem}__{item.name}.py"
    header = (
        f"# Extracted: {item.kind} '{item.name}'\n# Source: {item.file}\n# Lines: {item.lineno}-{item.end_lineno}\n\n"
    )
    atomic_write(out, header + snippet + "\n", encoding="utf-8")
    return str(out)


def _cmd_defs(args: argparse.Namespace) -> int:
    from multiprocessing import Pool

    roots = [Path(p) for p in args.paths] or [Path(args.dir)]
    root = roots[0].resolve()
    files: list[Path] = []
    seen: set[Path] = set()
    for scan_root in roots:
        scan_root = scan_root.resolve()
        candidates = [scan_root] if scan_root.is_file() else _iter_py_files(scan_root, SKIP_DIRS)
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved not in seen:
                seen.add(resolved)
                files.append(candidate)
    if not files:
        print(yellow("No .py files found."))
        return 0
    print(bold(f"Scanning {len(files)} file(s) with {MAX_WORKERS} worker(s)..."))
    with Pool(processes=MAX_WORKERS) as pool:
        scans = list(pool.imap_unordered(_scan_one_defs, files))
    for s in scans:
        if s.error:
            print(yellow(f"[WARN] Failed to parse {s.file}: {s.error}"))
    if args.scope == "global":
        unused_items = _filter_unused_global(scans, args.kind)
    else:
        unused_items = []
        for s in scans:
            unused_items.extend(_filter_unused_per_file(s, args.kind))
    if not unused_items:
        print(green("\nNo unused functions/classes/constants found."))
        return 0
    unused_items.sort(key=lambda d: (str(d.file), d.lineno))
    print(bold(f"\nFound {len(unused_items)} unused object(s):\n"))
    for d in unused_items:
        try:
            rel = d.file.relative_to(root)
        except ValueError:
            rel = d.file
        print(f"  [{d.kind:5}] {d.name:30} {rel}:{d.lineno}")
    if args.extract:
        out_base = Path(args.extract_dir).resolve() if args.extract_dir else root / "output"
        print(bold(f"\nExtracting {len(unused_items)} object(s) into {out_base} ..."))
        with Pool(processes=MAX_WORKERS) as pool:
            written = list(pool.starmap(_extract_one, [(d, out_base) for d in unused_items]))
        for p in written:
            print(f"  wrote {p}")
        print(green("\nExtraction complete."))
    if args.remove:
        by_file: dict[Path, set[str]] = defaultdict(set)
        for d in unused_items:
            by_file[d.file].add(d.name)
        removed_count = 0
        for path, names in by_file.items():
            src = path.read_text(encoding="utf-8")
            try:
                new_src = _remove_defs_from_source(src, names, only_top_level=True)
                ast.parse(new_src)
            except Exception as exc:
                print(red(f"[ERROR] {path}: {exc}"))
                continue
            if args.dry_run:
                print(cyan(f"[DRY-RUN] Would remove {sorted(names)} from {path}"))
            else:
                if args.backup:
                    shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
                atomic_write(path, new_src, encoding="utf-8")
                print(green(f"Removed {sorted(names)} from {path}") + (" (backup created)" if args.backup else ""))
                removed_count += 1
        if not args.dry_run:
            print(green(f"\nRemoved unused objects from {removed_count} file(s)."))
    return 0


_UNUSED_VAR_RE = re.compile(r"^(?P<path>.*?):(?P<lineno>\d+):\s*unused variable '(?P<var>[^']+)'", re.IGNORECASE)
_VULTURE_RE = re.compile(
    r"^(.+?):(\d+):\s+"
    r"(unused\s+(function|variable|class|attribute|method|import)\s+'([^']+)'"
    r"|unreachable code after '(\w+)'"
    r"|redundant if-condition"
    r"|unreachable 'else' block"
    r"|unused import '([^']+)'\s+\(\d+% confidence\))$"
)


def _parse_vulture_lines(lines: list[str], mode: str) -> dict[str, list[tuple[int, str, str]]]:
    issues: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
    if mode == "skip-dirs":
        for raw in lines:
            m = _SKIPDIRS_RE.match(raw.strip())
            if m:
                issues[m.group(1)].append((int(m.group(2)), "unused_variable", "SKIP_DIRS"))
        return dict(issues)
    if mode == "comment-vars":
        for raw in lines:
            m = _UNUSED_VAR_RE.match(raw.rstrip("\n"))
            if m:
                issues[m.group("path")].append((int(m.group("lineno")), "unused_variable", m.group("var")))
        return dict(issues)
    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        m = _VULTURE_RE.match(s)
        if not m:
            continue
        path, lineno = m.group(1), int(m.group(2))
        if m.group(4):
            kind = "unused_" + m.group(4)
            name = m.group(5)
        elif m.group(6):
            kind, name = "unreachable_after", m.group(6)
        elif "redundant if-condition" in s:
            kind, name = "redundant_if", ""
        elif "unreachable 'else' block" in s:
            kind, name = "unreachable_else", ""
        elif m.group(7):
            kind, name = "unused_import", m.group(7)
        else:
            kind, name = "other", ""
        issues[path].append((lineno, kind, name))
    return dict(issues)


def _comment_out(line: str, *, marker: bool = False) -> str:
    stripped = line.lstrip()
    indent = line[: len(line) - len(stripped)]
    if not stripped:
        return indent + "#\n"
    if stripped.startswith("#"):
        return line
    prefix = "# REMOVED: " if marker else "# "
    return indent + prefix + stripped


def _apply_vulture_fixes(path: str, fixes: list[tuple[int, str, str]], mode: str) -> tuple[list[str], list[str]]:
    p = Path(path)
    with p.open("r", encoding="utf-8") as f:
        original = f.readlines()
    lines = list(original)
    skip_indices: set[int] = set()
    for lineno, kind, _name in sorted(fixes, key=lambda x: x[0], reverse=True):
        idx = lineno - 1
        if idx < 0 or idx >= len(lines) or idx in skip_indices:
            continue
        if mode in {"comment-vars", "skip-dirs"}:
            lines[idx] = _comment_out(lines[idx])
        elif mode in {"comment-all", "remove-all"}:
            lines[idx] = _comment_out(lines[idx], marker=True)
    return original, lines


def _cmd_vulture(args: argparse.Namespace) -> int:
    src_file = args.file
    if src_file:
        try:
            with open(src_file, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except FileNotFoundError:
            print(red(f"Error: file not found: {src_file}"), file=sys.stderr)
            return 2
    else:
        print(dim("Reading vulture output from stdin..."))
        lines = sys.stdin.readlines()
    if not lines:
        print(yellow("No input provided."))
        return 0
    issues = _parse_vulture_lines(lines, args.mode)
    if not issues:
        print(yellow("No matching vulture entries found."))
        return 0
    print(bold(f"Found issues in {len(issues)} file(s)."))
    for path, items in issues.items():
        print(f"  {path}: {len(items)} issue(s)")
    if not args.yes and args.write:
        try:
            ans = input("\nProceed with fixes? (y/N): ").strip().lower()
        except EOFError:
            ans = "n"
        if ans not in ("y", "yes"):
            print("Aborted.")
            return 0
    processed = 0
    modified = 0
    for path, fixes in issues.items():
        if not Path(path).exists():
            print(yellow(f"  [!] file not found: {path}, skipping"))
            continue
        orig, new = _apply_vulture_fixes(path, fixes, args.mode)
        processed += 1
        if orig == new:
            print(dim(f"  no changes for {path}"))
            continue
        modified += 1
        udiff = difflib.unified_diff(orig, new, fromfile=path, tofile=path, lineterm="")
        print("".join(line + "\n" for line in udiff))
        if args.write:
            if args.backup:
                shutil.copy2(path, path + ".bak")
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.writelines(new)
                print(green(f"  [written] {path}"))
            except Exception as exc:
                print(red(f"  [!] failed to write {path}: {exc}"))
    if args.summary:
        print()
        print(bold(f"Summary: {processed} file(s) processed, {modified} modified."))
        if not args.write:
            print(dim("Dry-run mode — use --apply to write changes."))
    return 0


_REPLACE_FUNC_NAME: str = "format_size"
_REPLACE_FUNC_NARGS: int = 1
_REPLACE_FUNC_BODY = textwrap.dedent("""
    def format_size(size_bytes: int) -> str:
        size = float(size_bytes)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if size < 1024.0:
                return f"{size:.2f} {unit}"
            size /= 1024.0
        return f"{size:.2f} PB"
""").lstrip("\n")
_REPLACE_FUNC_AST = ast.dump(ast.parse(_REPLACE_FUNC_BODY).body[0])


def _is_target_func(node: ast.AST, inspect_only: bool) -> bool:
    if not isinstance(node, ast.FunctionDef):
        return False
    if node.name != _REPLACE_FUNC_NAME:
        return False
    if inspect_only:
        return len(node.args.args) == _REPLACE_FUNC_NARGS
    return ast.dump(node) == _REPLACE_FUNC_AST


def _replace_func_in_file(path: Path, inspect_only: bool) -> tuple[Path, bool, str]:
    if path.name == "pycleaner.py":
        return path, False, "Skipped by filename"
    try:
        src = path.read_text(encoding="utf-8")
    except Exception as exc:
        return path, False, f"Read error: {exc}"
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return path, False, "Original file has a syntax error"
    targets = [n for n in tree.body if isinstance(n, ast.FunctionDef) and _is_target_func(n, inspect_only)]
    if not targets:
        return path, False, "Target function not found"
    drop_lines: set[int] = set()
    for t in targets:
        start = t.lineno - 1
        if t.decorator_list:
            start = t.decorator_list[0].lineno - 1
        drop_lines.update(range(start, t.end_lineno or t.lineno))
    last_import = -1
    for n in tree.body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            last_import = max(last_import, (n.end_lineno or n.lineno) - 1)
    docstring_end = 0
    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(tree.body[0].value, ast.Constant)
        and isinstance(tree.body[0].value.value, str)
    ):
        docstring_end = tree.body[0].end_lineno or tree.body[0].lineno
    new_lines: list[str] = []
    inserted = False
    for i, line in enumerate(src.splitlines(keepends=True)):
        if i in drop_lines:
            continue
        new_lines.append(line)
        if inserted:
            continue
        if (last_import != -1 and i == last_import) or (last_import == -1 and i == docstring_end - 1):
            new_lines.append(f"from dh import {_REPLACE_FUNC_NAME}\n")
            inserted = True
    if not inserted:
        new_lines.insert(0, f"from dh import {_REPLACE_FUNC_NAME}\n")
    new_src = "".join(new_lines)
    try:
        ast.parse(new_src)
    except SyntaxError as exc:
        return path, False, f"Validation failed: {exc}"
    try:
        atomic_write(path, new_src, encoding="utf-8")
    except Exception as exc:
        return path, False, f"Write error: {exc}"
    return path, True, "Successfully updated"


def _cmd_replace_func(args: argparse.Namespace) -> int:
    from multiprocessing import Pool

    roots = [Path(p) for p in args.paths] or [Path(args.dir)]
    files: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        candidates = (
            [root] if root.is_file() else (p for p in _scandir_glob(root, "*.py", recursive=True) if p.is_file())
        )
        for p in candidates:
            resolved = p.resolve()
            if resolved != Path(__file__).resolve() and resolved not in seen:
                seen.add(resolved)
                files.append(p)
    if not files:
        print(yellow("No Python files found."))
        return 0
    mode = "NAME/ARGUMENT CHECK" if args.inspect else "EXACT BODY CHECK"
    print(bold(f"Mode: {mode}"))
    print(f"Found {len(files)} Python files. Processing with {MAX_WORKERS} workers...")
    print("Changes will be applied automatically.\n")
    with Pool(MAX_WORKERS) as pool:
        for path, ok, msg in pool.starmap(_replace_func_in_file, [(f, args.inspect) for f in files]):
            if ok:
                print(green(f"[UPDATED] {path}: {msg}"))
            elif msg != "Target function not found":
                print(yellow(f"[SKIPPED] {path}: {msg}"))
    return 0


def _read_block(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(red(f"Failed to read {path}: {exc}"), file=sys.stderr)
        raise
    return [line.rstrip() for line in text.strip("\n").splitlines()]


def _find_block(lines: list[str], block: list[str]) -> tuple[int, int] | None:
    stripped = [line.rstrip("\n").rstrip() for line in lines]
    n, m = len(stripped), len(block)
    for i in range(n - m + 1):
        if stripped[i : i + m] == block:
            return i, i + m
    return None


def _already_has_import(tree: ast.Module, name: str) -> bool:
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "dh" and any(a.name == name for a in node.names):
            return True
        if isinstance(node, ast.Import) and any(a.name == name for a in node.names):
            return True
    return False


def _top_import_end(tree: ast.Module) -> int:
    end = 0
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if node.end_lineno:
                end = max(end, node.end_lineno)
        else:
            break
    return end


def _replace_block_in_file(path: Path, block: list[str], import_line: str) -> None:
    if path.resolve() == Path(__file__).resolve():
        return
    try:
        src = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError) as exc:
        print(yellow(f"Skipping {path}: {exc}"))
        return
    lines = src.splitlines(keepends=True)
    match = _find_block(lines, block)
    if match is None:
        return
    start, end = match
    if start > 0 and lines[start - 1].strip() == "":
        start -= 1
    if end < len(lines) and lines[end].strip() == "":
        end += 1
    del lines[start:end]
    new_src = "".join(lines)
    try:
        tree = ast.parse(new_src)
    except SyntaxError as exc:
        print(yellow(f"Skipping write for {path} (would break syntax): {exc}"))
        return
    import_name = import_line.strip().split()[-1]
    if _already_has_import(tree, import_name):
        if new_src != src:
            atomic_write(path, new_src, encoding="utf-8")
            print(green(f"Removed block: {path} (import already present)"))
        return
    body = new_src.splitlines(keepends=True)
    top = _top_import_end(tree)
    insert_at = top if top > 0 else (1 if body and body[0].startswith("#!") else 0)
    body.insert(insert_at, import_line if import_line.endswith("\n") else import_line + "\n")
    atomic_write(path, "".join(body), encoding="utf-8")
    print(green(f"Removed block and added import: {path}"))


def _cmd_replace_block(args: argparse.Namespace) -> int:
    block_path = Path(args.block_file).expanduser()
    block = _read_block(block_path)
    if args.files:
        files: list[Path] = []
        for raw in args.files:
            path = Path(raw)
            if path.is_dir():
                files.extend(_iter_py_files(path, SKIP_DIRS))
            else:
                files.append(path)
    else:
        files = _iter_py_files(Path.cwd(), SKIP_DIRS)
    for f in files:
        try:
            _replace_block_in_file(f, block, args.import_line)
        except Exception as exc:
            print(red(f"Error processing {f}: {exc}"))
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pycleaner", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("-n", "--no-color", action="store_true", help="Disable ANSI colour output.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_imp = sub.add_parser("imports", help="Detect (and optionally remove) unused imports.")
    p_imp.add_argument("paths", nargs="*", metavar="PATH", help="Files, dirs, .whl, .tar.zst (default: current dir).")
    p_imp.add_argument(
        "-b", "--backend", choices=["ast", "autoflake"], default="ast", help="Detection engine (default: ast)."
    )
    p_imp.add_argument("-a", "--autofix", action="store_true", help="Remove unused imports in-place.")
    p_imp.add_argument("-d", "--dry-run", action="store_true", help="Preview changes without writing.")
    p_imp.add_argument("-v", "--verbose", action="store_true")
    p_imp.add_argument(
        "-e", "--exclude", action="append", default=[], metavar="PATTERN", help="Regex to exclude files (repeatable)."
    )
    p_imp.add_argument("-I", "--ignore-init", action="store_true", help="Treat all imports in __init__.py as used.")
    p_imp.add_argument("-D", "--diff", action="store_true", help="(autoflake backend) show unified diff of changes.")
    p_imp.set_defaults(func=_cmd_imports)
    p_def = sub.add_parser("defs", help="Detect/remove/extract unused functions, classes, constants.")
    p_def.add_argument(
        "paths", nargs="*", metavar="PATH", help="files or directories to scan (default: --dir, current dir)"
    )
    p_def.add_argument("-r", "--dir", default=".", help="Root directory to scan (default: current dir).")
    p_def.add_argument(
        "-s",
        "--scope",
        choices=["global", "file"],
        default="global",
        help="'global' (cross-file, detect_unused.py) or 'file' (per-file, rmunused*). Default: global.",
    )
    p_def.add_argument(
        "-k",
        "--kind",
        choices=["all", "func", "class", "const"],
        default="all",
        help="Which symbol kinds to report/remove.",
    )
    p_def.add_argument(
        "-R", "--remove", action="store_true", help="Remove unused top-level functions/classes in-place."
    )
    p_def.add_argument("-B", "--backup", action="store_true", help="Create .bak copies when removing.")
    p_def.add_argument("-y", "--dry-run", action="store_true", help="Show what would be removed (implies --remove).")
    p_def.add_argument(
        "-E", "--extract", action="store_true", help="Extract unused objects into ./output/{func,classes,const}/."
    )
    p_def.add_argument(
        "-x", "--extract-dir", default=None, help="Override extraction root dir (default: <dir>/output)."
    )
    p_def.set_defaults(func=_cmd_defs)
    p_vul = sub.add_parser("vulture", help="Process vulture output file and fix/annotate findings.")
    p_vul.add_argument("file", nargs="?", help="Vulture output file (default: stdin).")
    p_vul.add_argument(
        "-m",
        "--mode",
        choices=["comment-vars", "comment-all", "remove-all", "skip-dirs"],
        default="comment-vars",
        help="Which kind of fix to apply.",
    )
    p_vul.add_argument("-A", "--write", action="store_true", help="Actually write changes (default: show diff only).")
    p_vul.add_argument("-c", "--backup", action="store_true", help="Save .bak copies before writing.")
    p_vul.add_argument("-Y", "--yes", action="store_true", help="Do not prompt for confirmation.")
    p_vul.add_argument("-S", "--summary", action="store_true", help="Print summary at the end.")
    p_vul.set_defaults(func=_cmd_vulture)
    p_rep = sub.add_parser("replace", help="Replace/patch functions or code blocks across files.")
    rep_sub = p_rep.add_subparsers(dest="replace_mode", required=True)
    p_rf = rep_sub.add_parser("func", help="Replace `format_size` function with an import.")
    p_rf.add_argument(
        "paths", nargs="*", metavar="PATH", help="files or directories to process (default: --dir, current dir)"
    )
    p_rf.add_argument("--dir", default=".")
    p_rf.add_argument(
        "-i", "--inspect", action="store_true", help="Match by name+argcount only (skip full body check)."
    )
    p_rf.set_defaults(func=_cmd_replace_func)
    p_rb = rep_sub.add_parser("block", help="Remove a fixed block of code from many files.")
    p_rb.add_argument("files", nargs="*", help="Target .py files (default: cwd rglob).")
    p_rb.add_argument(
        "-l",
        "--block-file",
        default=str(Path.home() / "lic"),
        help="Path to file containing the block to remove (default: ~/lic).",
    )
    p_rb.add_argument(
        "-M",
        "--import-line",
        default="from dh import cprint",
        help="Import line to ensure exists after removal (default: 'from dh import cprint').",
    )
    p_rb.set_defaults(func=_cmd_replace_block)
    return parser


def main(argv: list[str] | None = None) -> int:
    "Run the command-line interface."
    global _USE_COLOR
    parser = _build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "no_color", False) or not sys.stdout.isatty():
        _USE_COLOR = False
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
