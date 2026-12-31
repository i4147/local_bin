#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: yap.py (prog "clean-py"), an auto-linter CLI that runs
autoflake, isort and black over .py/.pyi files and structurally cleans .ipynb notebooks
(magic stripping, cell dedupe, output clearing, metadata stripping) with check/diff/backup,
caching, git-aware filtering, watch mode and rich-console reporting.

PURPOSE & SCOPE
- Single-file CLI, description "Auto-lint .py and .ipynb files with autoflake, isort and black".
- Hard deps: black (DEFAULT_LINE_LENGTH, FileMode, NothingChanged, format_file_contents), loguru
  (logger), rich (Console at module level; Table/Progress imported lazily), and the shared
  sibling helper module dh (atomic_write(path, text, encoding=...)).
- Optional deps with graceful degradation, probed at import time via try/except: black
  TargetVersion (_HAS_TARGET_VERSION), tomllib then tomli (tomllib may end up None), pathspec
  (_pathspec may be None), watchdog Observer/FileSystemEventHandler (_HAS_WATCHDOG;
  FileSystemEventHandler falls back to object). autoflake and isort are imported lazily inside
  the cleaning function; jupyter/nbconvert and git are invoked as subprocesses only when needed.
- Python 3.11+; Termux env-python shebang first line.

FUNCTIONAL REQUIREMENTS - CLI SURFACE (build_parser)
- Positional path (nargs="*", Path, default None): file(s) or director(y/ies) to clean
  (default: current directory, recursive).
- --stdin: read source from stdin, write cleaned result to stdout.
- --py, --ipynb, --autoflake, --isort, --black: argparse.BooleanOptionalAction, default True.
- --verbose; -q/--quiet; --no-color.
- --line-length (int, default black.DEFAULT_LINE_LENGTH); --skip-string-normalization;
  --skip-magic-trailing-comma; --target-version (default None); --isort-profile (default
  "black"); --autoflake-remove-unused-variables (BooleanOptionalAction, default True);
  --autoflake-ignore-init-module-imports (flag, default False).
- --check (do not write; fail if changes needed); --diff (print unified diff); --backup;
  --backup-suffix (default ".bak"); --fail-fast.
- --clear-output (store_true, default True) with inverse --keep-output (store_false, same dest);
  --strip-magics (store_true, default True) with inverse --keep-magics; --dedupe-cells and
  --drop-empty-cells (BooleanOptionalAction, default False); --strip-metadata;
  --normalize-outputs; --strict-cell-errors; --skip-header.
- --add-trailing-newline (BooleanOptionalAction, default True); --remove-trailing-newline
  (flag); --respect-fmt-off (BooleanOptionalAction, default True).
- -j/--jobs (int, default cpu_count()); --no-parallel; --cache (BooleanOptionalAction, default
  False); --include (default None); --exclude (append, default []); --respect-gitignore;
  --follow-symlinks (BooleanOptionalAction, default False); --max-depth (int); --extensions
  (default ".py,.pyi,.ipynb", comma-separated string); --notebook-version (int);
  --config (dest config_path, Path); --profile (default "default"); --stats (dest show_stats);
  --json-report; --progress; --list-files; --show-unchanged; --error-format (default "plain",
  "github" emits "::error file={path}::{message}" workflow commands); --require-changes;
  --since (git revision); --watch; --linters (append, external commands run after cleaning);
  --doctor.
- cli(argv=None) parses sys.argv[1:] (or the given list) and calls main(**vars(namespace)),
  returning 0 unless main raises SystemExit; __main__ guard raises SystemExit(cli()).

FUNCTIONAL REQUIREMENTS - MAIN FLOW (main)
- main must accept keyword arguments mirroring every CLI flag above with the same defaults (the
  parser namespace is splatted in); it returns None, signalling outcomes via SystemExit.
- --doctor prints a rich table "clean-py doctor" with Component/Version rows: clean-py 0.2.0,
  black, isort, autoflake (their __version__ or "?"), pathspec (version or "missing"), tomllib,
  watchdog, TargetVersion ("available"/"missing"), then returns.
- No paths and no --stdin implies [Path()] (cwd). Every path must exist or print "[red]Error:
  Path '{p}' does not exist[/red]" (rich markup) and exit 1.
- Config assembly order: CLI values -> Config dataclass (string_normalization = not
  skip_string_normalization; magic_trailing_comma = not skip_magic_trailing_comma; parallel =
  not no_parallel; extensions = comma-split stripped tuple); then the --profile overrides are
  applied via dataclasses.replace (PROFILES below); then a config file (explicit --config, else
  the first pyproject.toml / .clean-py.toml / clean-py.toml found walking the first path's
  parents) contributes every key that is an existing Config attribute.
- --stdin: clean the stdin text through the code pipeline and write it to stdout, then return.
- Discovery: files are collected from all paths (see ARCHITECTURE); extension filtering also
  drops .py/.pyi when --no-py and .ipynb when --no-ipynb.
- --since REV intersects the discovered files with "git diff --name-only --diff-filter=ACMR
  REV" run in the first path (missing git or failing command yields no files -> "[dim]No changed
  files since revision[/dim]" and a clean exit when not quiet).
- --list-files prints each discovered file and returns.
- Processing loop over discovered files: .py/.pyi -> clean_py; .ipynb -> JSON-validated first
  (invalid JSON prints "[red]Error: Invalid notebook format in {f}[/red]", counts an error,
  optionally emits the github error, re-raises only with --fail-fast) then clean_ipynb; other
  suffixes are skipped. Each file records scanned; a content change counts changed, otherwise
  unchanged ("[dim]Unchanged: {f}[/dim]" with --show-unchanged when not quiet). Errors print
  "[yellow]Warning: Unable to clean {f}: {e}[/yellow]", count as errors, feed the github error
  format, print a traceback with --verbose, and re-raise only with --fail-fast (which exits 1).
- With --progress a rich Progress bar (Spinner, description, Bar, TaskProgress columns, task
  "Cleaning") advances per file; otherwise each file logs "Cleaning file: %s" at info level
  unless quiet.
- --watch: requires watchdog ("[red]watchdog is required for --watch[/red]", exit 1); runs the
  full pass once, then schedules a recursive Observer on each path (parent dir for plain files)
  whose handler ignores directories and non-configured extensions, prints "[dim]Change detected:
  {src}[/dim]" and reruns the pass on any event; prints "[green]Watching for changes (Ctrl+C to
  stop)...[/green]"; Ctrl+C stops and joins the observer.
- --cache: keys are "{path}:{mtime_ns}:{size}"; already-cleaned keys are loaded from
  {tempfile.gettempdir()}/clean-py-cache.json and skipped; successfully processed keys are saved
  back (sorted JSON, atomic) after the run.
- --linters runs each linter command with every processed file ("{linter} {path}", subprocess),
  printing captured stdout/stderr on nonzero exit; a nonzero linter exit bumps the error count.
- Summary: a rich "Summary" table (Metric/Value: Scanned, Changed, Unchanged, Errors) prints
  with --stats or, by default, when not quiet and neither --diff nor --check.
- --json-report PATH atomically writes {"scanned", "changed", "unchanged", "errors", "files":
  [{"path", "status", "error"?}...]} as indent=2 JSON.
- Exit codes: 0 success (final "[green]Cleaning completed successfully![/green]" when not
  quiet); 1 for a missing path, a raised processing error, --check with any changed file
  ("[red]{n} file(s) need formatting[/red]"), or --require-changes with zero changes ("[red]No
  changes made[/red]"); 2 when errors occurred or a linter failed ("[yellow]Cleaning completed
  with some warnings.[/yellow]").

FUNCTIONAL REQUIREMENTS - CODE CLEANING
- clean_python_code(source, config, is_notebook_cell=False): when config.respect_fmt_off and
  the source contains the formatter-disable marker "# yapf: disable", return the source
  unchanged. Notebook-cell mode runs only black (format_file_contents, fast=True, NothingChanged
  suppressed). File mode runs, in order: autoflake.fix_code(expand_star_imports=True,
  remove_all_unused_imports=True, remove_duplicate_keys=True, remove_unused_variables=
  config.autoflake_remove_unused_variables, ignore_init_module_imports=
  config.autoflake_ignore_init_module_imports) when enabled; isort.code(profile=
  config.isort_profile, line_length=config.line_length) when enabled; black
  format_file_contents(fast=True, mode=FileMode) when enabled. The FileMode is built from the
  config: line_length, is_pyi=False, string_normalization, magic_trailing_comma, and
  target_versions={mapped enum} when --target-version maps to a black TargetVersion
  (TARGET_VERSIONS maps lowercased names py33..py313 that exist on the enum).
- clean_py: read utf-8; --skip-header splits a leading shebang ("#!") or coding comment
  ("# -*- coding:" / "# coding:") line out of the cleaned body (first newline wins, header kept
  verbatim including its newline); the final text gets newline normalization: --remove-trailing-
  newline strips all trailing newlines, else (default --add-trailing-newline) exactly one
  trailing newline; empty sources are left alone.
- create_file(file_path, contents, config): no-op returning False when the existing content
  equals the new; with --backup copies the current file to "{name}{suffix}{backup_suffix}"
  first; with --check or --diff nothing is written (--diff prints a unified diff via difflib
  with fromfile/tofile both str(path), rendered through the console without markup/highlight)
  and True is returned; otherwise the file is touched and written atomically (utf-8), returning
  True.

FUNCTIONAL REQUIREMENTS - NOTEBOOK CLEANING
- clean_ipynb: with clear_output (default on) first runs "jupyter nbconvert
  --ClearOutputPreprocessor.enabled=True --inplace {file}" (check=True), warning "Unable to
  clear outputs for %s: %s" on any failure; then loads the JSON.
- --dedupe-cells drops later cells whose joined source duplicates an earlier cell; --
  drop-empty-cells keeps only cells whose source text has more than 2 non-space characters.
- Each code cell is cleaned (in a multiprocessing.dummy thread pool of config.jobs when
  parallel and jobs > 1, else serially): source list joined; magics removed when enabled (every
  line starting with "%" or "?" is dropped, empty lines dropped, rest joined with "\n"); the
  remaining text goes through the notebook-cell cleaning path; the result is stored back as a
  list of lines each suffixed "\n" except the last (a single trailing empty line removed
  first); --normalize-outputs empties "outputs" and nulls "execution_count". Cell errors are
  logged ("Error cleaning cell: %s") and the cell kept unless --strict-cell-errors re-raises.
- --strip-metadata keeps only "kernelspec" and "language_info" in the notebook metadata and
  removes "id" from every cell; --notebook-version N overwrites "nbformat_minor".
- The notebook is re-serialized as json.dumps(indent=1) + "\n" and passed to create_file (so
  --check/--diff/--backup apply to notebooks too).

PUBLIC INTERFACE
- Config dataclass fields (defaults): py=True, ipynb=True, autoflake=True, isort=True,
  black=True, line_length=DEFAULT_LINE_LENGTH, string_normalization=True,
  magic_trailing_comma=True, target_version=None, isort_profile="black",
  autoflake_remove_unused_variables=True, autoflake_ignore_init_module_imports=False,
  check=False, diff=False, backup=False, backup_suffix=".bak", quiet=False, fail_fast=False,
  clear_output=True, strip_magics=True, dedupe_cells=False, drop_empty_cells=False,
  strip_metadata=False, normalize_outputs=False, strict_cell_errors=False, skip_header=False,
  add_trailing_newline=True, remove_trailing_newline=False, respect_fmt_off=True,
  jobs=cpu_count(), parallel=True, verbose=False, cache=False, include=None, exclude=(),
  respect_gitignore=False, follow_symlinks=False, max_depth=None, extensions=(".py", ".pyi",
  ".ipynb"), notebook_version=None.
- Stats dataclass: scanned/changed/unchanged/errors ints (default 0) and files:
  list[dict[str, Any]].
- Top-level functions (exact signatures):
  - _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]
  - setup_logging(verbose: bool, quiet: bool, no_color: Any) -> None
  - _has_fmt_off(source: str) -> bool
  - _build_file_mode(config: Config)
  - remove_duplicate_cells(cells: Iterable[Any]); remove_empty_cells(cells: Iterable[Any])
  - remove_magics(source: str) -> str
  - clean_python_code(source: str, config: Config, is_notebook_cell: bool = False) -> str
  - _print_diff(path: Path, old: str, new: str) -> None
  - _split_header(source: str, config: Config)
  - _finalize_newlines(source: str, config: Config) -> str
  - create_file(file_path: Path, contents: Any, config: Config) -> bool
  - clean_py(py_file_path: Path, config: Config)
  - clear_ipynb_output(ipynb_file_path: Path) -> None
  - clean_ipynb_cell(cell_dict: dict[str, Any], config: Config)
  - clean_ipynb(ipynb_file_path: Path, config: Config)
  - _matches_exclude(rel: Any, patterns: Iterable[Any]) -> bool; _load_gitignore(root: Path)
  - discover_files(paths: list[Path], config: Config) -> list[Path]
  - _cache_key(path: Path) -> str; _load_cache(cache_file: Path); _save_cache(cache_file: Path,
    keys: Iterable[str]) -> None
  - load_config_file(path: Path); find_config_file(start: Path) -> Path | None
  - _git_changed_files(rev: str, root: Path) -> list[Path]
  - _emit_error_github(path: Path, message: str) -> None; run_doctor() -> None
  - run_linters(paths: list[Path], linters: Iterable[Any]) -> int
  - clean_stdin(config: Config) -> None
  - run_watch(paths: list[Path], runner: Any, config: Config) -> None
  - build_parser() -> argparse.ArgumentParser
  - main(<keyword args mirroring every CLI flag, defaults as above>) -> None
  - cli(argv: list[str] | None = None) -> int
- Module constants: TARGET_VERSIONS (dict[str, Any], lowercased enum names); PROFILES: "default"
  -> {}, "strict" -> {line_length 88, string_normalization True, autoflake_remove_unused_
  variables True, strip_magics True, dedupe_cells True, drop_empty_cells True, strip_metadata
  True, normalize_outputs True, add_trailing_newline True}, "minimal" -> {autoflake False,
  isort False, black True, strip_magics False, dedupe_cells False, drop_empty_cells False,
  clear_output False, strip_metadata False, normalize_outputs False}, "notebook-only" ->
  {py False, ipynb True}; console = Console(); log = logger.

ARCHITECTURE & ALGORITHMS
- File discovery (discover_files): direct file arguments pass through; directories are walked
  with the scandir-based _scandir_glob(root, "*", recursive=True), keeping only regular files
  whose suffix is in config.extensions, skipping symlinks unless follow_symlinks, enforcing
  max_depth relative to the root, honoring --exclude (a PurePath.match on the path relative to
  the root, or a pattern equal to any path component), --include (path.match), and - when
  respect_gitignore and pathspec is available - a gitwildmatch PathSpec built from the root's
  .gitignore matched against the posix relative path.
- Config file loading (load_config_file): TOML via tomllib/tomli; the first non-empty dict
  found under "tool.clean-py", "tool.clean_py" or "clean-py" sections wins, else the whole
  file; parse failures warn ("Failed to parse config %s: %s") and yield {}.
- Logging: loguru to stderr, format "{message}", colorize unless --no-color (which also
  rebuilds the rich console with no_color=True); level DEBUG/--verbose, ERROR/--quiet, else
  INFO. All human output besides logs goes through the rich console with explicit markup
  (e.g. [red], [dim], [green], [yellow]) and markup/highlight disabled for diffs, external
  linter output and github error lines.
- Concurrency: notebook cells are cleaned in a thread pool (multiprocessing.dummy.Pool) of
  --jobs workers; files themselves are processed sequentially (a progress bar or per-file info
  log drives the loop).
- The cache lives at {tempdir}/clean-py-cache.json and stores mtime+size keyed paths of
  successfully processed files.

EDGE CASES & ERROR HANDLING
- Files whose content would not change are never rewritten (create_file compares first), making
  repeat runs cheap and --check meaningful.
- --check/--diff never write; --backup copies before the first modification of an existing
  file; the backup path uses with_suffix (e.g. .py.bak).
- Invalid notebooks are detected before cleaning and never crash the run without --fail-fast;
  jupyter nbconvert failures degrade to a warning and the JSON-based path continues.
- Cell-level cleaning failures keep the original cell unless --strict-cell-errors.
- Missing git, watchdog, pathspec, tomllib or TargetVersion each degrade with a message or
  feature no-op rather than crashing (watch --watch without watchdog exits 1 with a message).
- Empty sources, header-only files, and notebooks without code cells all pass through the
  pipeline unchanged where the transforms are no-ops.
- Non-.py/.pyi/.ipynb files (possible via custom --extensions) are discovered but skipped by
  the processing dispatch.

NON-FUNCTIONAL
- Atomic writes for every file mutation, the cache and the JSON report (dh.atomic_write).
- Deterministic ordering: discovery walks are sorted; the cache file stores sorted keys; the
  JSON report lists files in processing order.
- Streaming is per-file (whole files are read); memory use is one notebook or source file at a
  time plus the cache set.
- Exit codes: 0 ok, 1 hard failure / check-failed / no-changes-with-require-changes, 2 warnings
  or linter failures."""

from __future__ import annotations
import argparse
import contextlib
from dataclasses import dataclass, field, replace
import difflib
from fnmatch import translate
from functools import partial
import json
from multiprocessing import cpu_count
import os
from pathlib import Path
import re
import shutil
import sys
import time
from typing import TYPE_CHECKING, Any

from black import DEFAULT_LINE_LENGTH, FileMode, NothingChanged, format_file_contents
from dh import atomic_write
from loguru import logger
from rich.console import Console


try:
    from black import TargetVersion

    _HAS_TARGET_VERSION = True
except ImportError:
    TargetVersion = None
    _HAS_TARGET_VERSION = False
try:
    import tomllib
except ImportError:
    try:
        import tomli as tomllib
    except ImportError:
        tomllib = None
try:
    import pathspec as _pathspec
except ImportError:
    _pathspec = None
if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    _HAS_WATCHDOG: bool = True
else:
    try:
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer

        _HAS_WATCHDOG = True
    except ImportError:
        Observer = None
        FileSystemEventHandler = object
        _HAS_WATCHDOG = False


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


TARGET_VERSIONS: dict[str, Any] = {}
if _HAS_TARGET_VERSION:
    for _name in ("PY33", "PY34", "PY35", "PY36", "PY37", "PY38", "PY39", "PY310", "PY311", "PY312", "PY313"):
        if hasattr(TargetVersion, _name):
            TARGET_VERSIONS[_name.lower()] = getattr(TargetVersion, _name)
PROFILES: dict[str, dict[str, Any]] = {
    "default": {},
    "strict": {
        "line_length": 88,
        "string_normalization": True,
        "autoflake_remove_unused_variables": True,
        "strip_magics": True,
        "dedupe_cells": True,
        "drop_empty_cells": True,
        "strip_metadata": True,
        "normalize_outputs": True,
        "add_trailing_newline": True,
    },
    "minimal": {
        "autoflake": False,
        "isort": False,
        "black": True,
        "strip_magics": False,
        "dedupe_cells": False,
        "drop_empty_cells": False,
        "clear_output": False,
        "strip_metadata": False,
        "normalize_outputs": False,
    },
    "notebook-only": {"py": False, "ipynb": True},
}
console = Console()
log = logger


@dataclass
class Config:
    """Store py, ipynb, autoflake, isort, black and related state."""

    py: bool = True
    ipynb: bool = True
    autoflake: bool = True
    isort: bool = True
    black: bool = True
    line_length: int = DEFAULT_LINE_LENGTH
    string_normalization: bool = True
    magic_trailing_comma: bool = True
    target_version: str | None = None
    isort_profile: str = "black"
    autoflake_remove_unused_variables: bool = True
    autoflake_ignore_init_module_imports: bool = False
    check: bool = False
    diff: bool = False
    backup: bool = False
    backup_suffix: str = ".bak"
    quiet: bool = False
    fail_fast: bool = False
    clear_output: bool = True
    strip_magics: bool = True
    dedupe_cells: bool = False
    drop_empty_cells: bool = False
    strip_metadata: bool = False
    normalize_outputs: bool = False
    strict_cell_errors: bool = False
    skip_header: bool = False
    add_trailing_newline: bool = True
    remove_trailing_newline: bool = False
    respect_fmt_off: bool = True
    jobs: int = cpu_count()
    parallel: bool = True
    verbose: bool = False
    cache: bool = False
    include: str | None = None
    exclude: tuple[str, ...] = ()
    respect_gitignore: bool = False
    follow_symlinks: bool = False
    max_depth: int | None = None
    extensions: tuple[str, ...] = (".py", ".pyi", ".ipynb")
    notebook_version: int | None = None


@dataclass
class Stats:
    """Store scanned, changed, unchanged, errors, files."""

    scanned: int = 0
    changed: int = 0
    unchanged: int = 0
    errors: int = 0
    files: list[dict[str, Any]] = field(default_factory=list)


def setup_logging(verbose: bool, quiet: bool, no_color: Any) -> None:
    """Set up logging."""
    global console

    if no_color:
        console = Console(no_color=True)
    level = "DEBUG" if verbose else ("ERROR" if quiet else "INFO")
    logger.remove()
    logger.add(sys.stderr, level=level, format="{message}", colorize=not no_color)


def _has_fmt_off(source: str) -> bool:
    return "" in source or "# yapf: disable" in source


def _build_file_mode(config: Config):

    tv = TARGET_VERSIONS.get(config.target_version) if config.target_version else None
    return FileMode(
        line_length=config.line_length,
        is_pyi=False,
        string_normalization=config.string_normalization,
        magic_trailing_comma=config.magic_trailing_comma,
        target_versions={tv} if tv is not None else set(),
    )


def remove_duplicate_cells(cells: Iterable[Any]):
    """Remove duplicate cells."""
    seen = set()
    result = []
    for cell in cells:
        src = cell.get("source", "")
        key = "".join(src) if isinstance(src, list) else str(src)
        if key in seen:
            continue
        seen.add(key)
        result.append(cell)
    return result


def remove_empty_cells(cells: Iterable[Any]):
    """Remove empty cells."""
    result = []
    for cell in cells:
        src = cell.get("source", "")
        text = "".join(src) if isinstance(src, list) else str(src)
        if len(text.strip()) > 2:
            result.append(cell)
    return result


def remove_magics(source: str) -> str:
    """Remove magics."""
    invalid = ("%", "?")
    lines = []
    for line in source.split("\n"):
        if not line:
            continue
        if line[0] in invalid:
            continue
        lines.append(line)
    return "\n".join(lines)


def clean_python_code(source: str, config: Config, is_notebook_cell: bool = False) -> str:
    """Clean python code."""

    from autoflake import fix_code
    from isort import code as isort_code

    if config.respect_fmt_off and _has_fmt_off(source):
        return source
    formatted = source
    if is_notebook_cell:
        if config.black:
            mode = _build_file_mode(config)
            with contextlib.suppress(NothingChanged):
                formatted = format_file_contents(formatted, fast=True, mode=mode)
        return formatted
    if config.autoflake:
        formatted = fix_code(
            formatted,
            expand_star_imports=True,
            remove_all_unused_imports=True,
            remove_duplicate_keys=True,
            remove_unused_variables=config.autoflake_remove_unused_variables,
            ignore_init_module_imports=config.autoflake_ignore_init_module_imports,
        )
    if config.isort:
        formatted = isort_code(formatted, profile=config.isort_profile, line_length=config.line_length)
    if config.black:
        mode = _build_file_mode(config)
        with contextlib.suppress(NothingChanged):
            formatted = format_file_contents(formatted, fast=True, mode=mode)
    return formatted


def _print_diff(path: Path, old: str, new: str) -> None:

    diff = difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True), fromfile=str(path), tofile=str(path)
    )
    for line in diff:
        console.print(line.rstrip("\n"), highlight=False, markup=False)


def _split_header(source: str, config: Config):
    if not config.skip_header:
        return "", source
    if source.startswith("#!"):
        nl = source.find("\n")
        if nl != -1:
            return source[: nl + 1], source[nl + 1 :]
    if source.startswith(("# -*- coding:", "# coding:")):
        nl = source.find("\n")
        if nl != -1:
            return source[: nl + 1], source[nl + 1 :]
    return "", source


def _finalize_newlines(source: str, config: Config) -> str:
    if config.remove_trailing_newline:
        return source.rstrip("\n")
    if config.add_trailing_newline and source:
        return source.rstrip("\n") + "\n"
    return source


def create_file(file_path: Path, contents: Any, config: Config) -> bool:
    """Create file."""

    try:
        existing = file_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        existing = None
    if existing == contents:
        return False
    if config.backup and existing is not None:
        backup_path = file_path.with_suffix(file_path.suffix + config.backup_suffix)
        shutil.copy2(file_path, backup_path)
    if config.check or config.diff:
        if config.diff:
            _print_diff(file_path, existing or "", contents)
        return True
    file_path.touch(exist_ok=True)
    atomic_write(file_path, contents, encoding="utf-8")
    return True


def clean_py(py_file_path: Path, config: Config):
    """Clean py."""
    source = py_file_path.read_text(encoding="utf-8")
    header, body = _split_header(source, config)
    cleaned_body = clean_python_code(body, config)
    result = _finalize_newlines(header + cleaned_body, config)
    return create_file(py_file_path, result, config)


def clear_ipynb_output(ipynb_file_path: Path) -> None:
    """Clear ipynb output."""

    from subprocess import run

    run(
        ("jupyter", "nbconvert", "--ClearOutputPreprocessor.enabled=True", "--inplace", str(ipynb_file_path)),
        check=True,
    )


def clean_ipynb_cell(cell_dict: dict[str, Any], config: Config):
    """Clean ipynb cell."""
    if cell_dict.get("cell_type") != "code":
        return cell_dict
    try:
        source = cell_dict.get("source", "")
        if isinstance(source, list):
            source = "".join(source)
        if config.strip_magics:
            source = remove_magics(source)
        clean_source = clean_python_code(source, config, is_notebook_cell=True)
        clean_lines = clean_source.split("\n")
        if clean_lines and clean_lines[-1] == "":
            clean_lines = clean_lines[:-1]
        if clean_lines:
            clean_lines = [line + "\n" for line in clean_lines[:-1]] + [clean_lines[-1]]
        cell_dict["source"] = clean_lines
        if config.normalize_outputs:
            cell_dict["outputs"] = []
            cell_dict["execution_count"] = None
        return cell_dict
    except Exception as e:
        if config.strict_cell_errors:
            raise
        log.error("Error cleaning cell: %s", e)
        return cell_dict


def clean_ipynb(ipynb_file_path: Path, config: Config):
    """Clean ipynb."""

    from multiprocessing.dummy import Pool

    if config.clear_output:
        try:
            clear_ipynb_output(ipynb_file_path)
        except Exception as e:
            log.warning("Unable to clear outputs for %s: %s", ipynb_file_path, e)
    with open(ipynb_file_path, encoding="utf-8") as fh:
        ipynb_dict = json.load(fh)
    if config.dedupe_cells:
        ipynb_dict["cells"] = remove_duplicate_cells(ipynb_dict["cells"])
    if config.drop_empty_cells:
        ipynb_dict["cells"] = remove_empty_cells(ipynb_dict["cells"])
    cell_fn = partial(clean_ipynb_cell, config=config)
    if config.parallel and config.jobs > 1:
        with Pool(config.jobs) as pool:
            processed = pool.map(cell_fn, ipynb_dict["cells"])
    else:
        processed = [cell_fn(c) for c in ipynb_dict["cells"]]
    ipynb_dict["cells"] = list(processed)
    if config.strip_metadata:
        metadata = ipynb_dict.get("metadata", {})
        ipynb_dict["metadata"] = {k: v for k, v in metadata.items() if k in ("kernelspec", "language_info")}
        for cell in ipynb_dict["cells"]:
            cell.pop("id", None)
    if config.notebook_version is not None:
        ipynb_dict["nbformat_minor"] = config.notebook_version
    new_text = json.dumps(ipynb_dict, indent=1) + "\n"
    return create_file(ipynb_file_path, new_text, config)


def _matches_exclude(rel: Any, patterns: Iterable[Any]) -> bool:
    for pat in patterns:
        if rel.match(pat):
            return True
        if pat in rel.parts:
            return True
    return False


def _load_gitignore(root: Path):
    if _pathspec is None:
        return None
    gi = root / ".gitignore"
    if not gi.exists():
        return None
    lines = gi.read_text(encoding="utf-8", errors="ignore").splitlines()
    return _pathspec.PathSpec.from_lines("gitwildmatch", lines)


def discover_files(paths: list[Path], config: Config) -> list[Path]:
    """Discover files."""
    result = []
    for root in paths:
        if root.is_file():
            result.append(root)
            continue
        spec = _load_gitignore(root) if config.respect_gitignore else None
        root_depth = len(root.parts)
        for path in _scandir_glob(root, "*", recursive=True):
            if path.is_symlink() and not config.follow_symlinks:
                continue
            if not path.is_file():
                continue
            if config.max_depth is not None and len(path.parts) - root_depth > config.max_depth:
                continue
            if path.suffix not in config.extensions:
                continue
            rel = path.relative_to(root)
            if config.exclude and _matches_exclude(rel, config.exclude):
                continue
            if config.include and not path.match(config.include):
                continue
            if spec is not None and spec.match_file(rel.as_posix()):
                continue
            result.append(path)
    return result


def _cache_key(path: Path) -> str:
    st = path.stat()
    return f"{path}:{st.st_mtime_ns}:{st.st_size}"


def _load_cache(cache_file: Path):

    if not cache_file.exists():
        return set()
    try:
        return set(json.loads(cache_file.read_text(encoding="utf-8")))
    except Exception:
        return set()


def _save_cache(cache_file: Path, keys: Iterable[str]) -> None:

    try:
        atomic_write(cache_file, json.dumps(sorted(keys)), encoding="utf-8")
    except Exception as e:
        log.warning("Unable to save cache: %s", e)


def load_config_file(path: Path):
    """Load config file."""
    if tomllib is None or not path.exists():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        log.warning("Failed to parse config %s: %s", path, e)
        return {}
    for section in ("tool.clean-py", "tool.clean_py", "clean-py"):
        node = data
        for part in section.split("."):
            if not isinstance(node, dict):
                break
            node = node.get(part, {})
        if isinstance(node, dict) and node:
            return node
    return data if isinstance(data, dict) else {}


def find_config_file(start: Path) -> Path | None:
    """Find config file."""
    for name in ("pyproject.toml", ".clean-py.toml", "clean-py.toml"):
        for parent in [start] + list(start.parents):
            candidate = parent / name
            if candidate.exists():
                return candidate
    return None


def _git_changed_files(rev: str, root: Path) -> list[Path]:

    from subprocess import run

    try:
        result = run(
            ["git", "-C", str(root), "diff", "--name-only", "--diff-filter=ACMR", rev],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return []
    if result.returncode != 0:
        return []
    return [(root / line).resolve() for line in result.stdout.splitlines() if line and (root / line).exists()]


def _emit_error_github(path: Path, message: str) -> None:
    console.print(f"::error file={path}::{message}", highlight=False, markup=False)


def run_doctor() -> None:
    """Run doctor."""

    import autoflake as _autoflake
    import black as _black
    import isort as _isort
    from rich.table import Table

    table = Table(title="clean-py doctor")
    table.add_column("Component")
    table.add_column("Version")
    table.add_row("clean-py", "0.2.0")
    table.add_row("black", getattr(_black, "__version__", "?"))
    table.add_row("isort", getattr(_isort, "__version__", "?"))
    table.add_row("autoflake", getattr(_autoflake, "__version__", "?"))
    table.add_row("pathspec", getattr(_pathspec, "__version__", "?") if _pathspec else "missing")
    table.add_row("tomllib", "available" if tomllib else "missing")
    table.add_row("watchdog", "available" if _HAS_WATCHDOG else "missing")
    table.add_row("TargetVersion", "available" if _HAS_TARGET_VERSION else "missing")
    console.print(table)


def run_linters(paths: list[Path], linters: Iterable[Any]) -> int:
    """Run linters."""

    from subprocess import run

    rc = 0
    for path in paths:
        for linter in linters:
            result = run([linter, str(path)], capture_output=True, text=True, check=False)
            if result.returncode != 0:
                if result.stdout:
                    console.print(result.stdout.rstrip(), highlight=False, markup=False)
                if result.stderr:
                    console.print(result.stderr.rstrip(), highlight=False, markup=False)
                rc = result.returncode
    return rc


def clean_stdin(config: Config) -> None:
    """Clean stdin."""

    source = sys.stdin.read()
    result = clean_python_code(source, config)
    sys.stdout.write(result)


def run_watch(paths: list[Path], runner: Any, config: Config) -> None:
    """Run watch."""

    if not _HAS_WATCHDOG:
        console.print("[red]watchdog is required for --watch[/red]")
        raise SystemExit(1)

    class _Handler(FileSystemEventHandler):
        def on_any_event(self, event: Any) -> None:
            if getattr(event, "is_directory", False):
                return
            src = getattr(event, "src_path", "")
            if not src.endswith(tuple(config.extensions)):
                return
            console.print(f"[dim]Change detected: {src}[/dim]")
            runner()

    runner()
    observer = Observer()
    for p in paths:
        target = p if p.is_dir() else p.parent
        observer.schedule(_Handler(), str(target), recursive=True)
    observer.start()
    console.print("[green]Watching for changes (Ctrl+C to stop)...[/green]")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        observer.stop()
    observer.join()


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog="clean-py", description="Auto-lint .py and .ipynb files with autoflake, isort and black"
    )
    parser.add_argument(
        "path",
        nargs="*",
        type=Path,
        default=None,
        help="File(s) or director(y/ies) to clean (default: current directory, recursive)",
    )
    parser.add_argument(
        "--stdin", dest="stdin", action="store_true", default=False, help="Read source from stdin, write to stdout"
    )
    parser.add_argument(
        "--py", dest="py", action=argparse.BooleanOptionalAction, default=True, help="Apply to .py source"
    )
    parser.add_argument(
        "--ipynb", dest="ipynb", action=argparse.BooleanOptionalAction, default=True, help="Apply to .ipynb source"
    )
    parser.add_argument(
        "--autoflake",
        dest="autoflake",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Apply autoflake to source",
    )
    parser.add_argument(
        "--isort", dest="isort", action=argparse.BooleanOptionalAction, default=True, help="Apply isort to source"
    )
    parser.add_argument(
        "--black", dest="black", action=argparse.BooleanOptionalAction, default=True, help="Apply black to source"
    )
    parser.add_argument("--verbose", dest="verbose", action="store_true", default=False, help="Enable verbose output")
    parser.add_argument("-q", "--quiet", dest="quiet", action="store_true", default=False, help="Suppress info output")
    parser.add_argument("--no-color", dest="no_color", action="store_true", default=False, help="Disable color output")
    parser.add_argument("--line-length", dest="line_length", default=DEFAULT_LINE_LENGTH, type=int, help="Line length")
    parser.add_argument(
        "--skip-string-normalization", dest="skip_string_normalization", action="store_true", default=False
    )
    parser.add_argument(
        "--skip-magic-trailing-comma", dest="skip_magic_trailing_comma", action="store_true", default=False
    )
    parser.add_argument("--target-version", dest="target_version", default=None)
    parser.add_argument("--isort-profile", dest="isort_profile", default="black")
    parser.add_argument(
        "--autoflake-remove-unused-variables",
        dest="autoflake_remove_unused_variables",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    parser.add_argument(
        "--autoflake-ignore-init-module-imports",
        dest="autoflake_ignore_init_module_imports",
        action="store_true",
        default=False,
    )
    parser.add_argument(
        "--check", dest="check", action="store_true", default=False, help="Do not write; fail if changes needed"
    )
    parser.add_argument("--diff", dest="diff", action="store_true", default=False, help="Print unified diff")
    parser.add_argument(
        "--backup", dest="backup", action="store_true", default=False, help="Backup files before writing"
    )
    parser.add_argument("--backup-suffix", dest="backup_suffix", default=".bak")
    parser.add_argument("--fail-fast", dest="fail_fast", action="store_true", default=False)
    parser.add_argument("--clear-output", dest="clear_output", action="store_true", default=True)
    parser.add_argument("--keep-output", dest="clear_output", action="store_false")
    parser.add_argument("--strip-magics", dest="strip_magics", action="store_true", default=True)
    parser.add_argument("--keep-magics", dest="strip_magics", action="store_false")
    parser.add_argument("--dedupe-cells", dest="dedupe_cells", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument(
        "--drop-empty-cells", dest="drop_empty_cells", action=argparse.BooleanOptionalAction, default=False
    )
    parser.add_argument("--strip-metadata", dest="strip_metadata", action="store_true", default=False)
    parser.add_argument("--normalize-outputs", dest="normalize_outputs", action="store_true", default=False)
    parser.add_argument("--strict-cell-errors", dest="strict_cell_errors", action="store_true", default=False)
    parser.add_argument("--skip-header", dest="skip_header", action="store_true", default=False)
    parser.add_argument(
        "--add-trailing-newline", dest="add_trailing_newline", action=argparse.BooleanOptionalAction, default=True
    )
    parser.add_argument("--remove-trailing-newline", dest="remove_trailing_newline", action="store_true", default=False)
    parser.add_argument(
        "--respect-fmt-off", dest="respect_fmt_off", action=argparse.BooleanOptionalAction, default=True
    )
    parser.add_argument("-j", "--jobs", dest="jobs", default=cpu_count(), type=int)
    parser.add_argument("--no-parallel", dest="no_parallel", action="store_true", default=False)
    parser.add_argument("--cache", dest="cache", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--include", dest="include", default=None)
    parser.add_argument("--exclude", dest="exclude", action="append", default=[])
    parser.add_argument("--respect-gitignore", dest="respect_gitignore", action="store_true", default=False)
    parser.add_argument(
        "--follow-symlinks", dest="follow_symlinks", action=argparse.BooleanOptionalAction, default=False
    )
    parser.add_argument("--max-depth", dest="max_depth", default=None, type=int)
    parser.add_argument("--extensions", dest="extensions", default=".py,.pyi,.ipynb")
    parser.add_argument("--notebook-version", dest="notebook_version", default=None, type=int)
    parser.add_argument("--config", dest="config_path", default=None, type=Path)
    parser.add_argument("--profile", dest="profile", default="default")
    parser.add_argument("--stats", dest="show_stats", action="store_true", default=False)
    parser.add_argument("--json-report", dest="json_report", default=None)
    parser.add_argument("--progress", dest="progress", action="store_true", default=False)
    parser.add_argument("--list-files", dest="list_files", action="store_true", default=False)
    parser.add_argument("--show-unchanged", dest="show_unchanged", action="store_true", default=False)
    parser.add_argument("--error-format", dest="error_format", default="plain")
    parser.add_argument("--require-changes", dest="require_changes", action="store_true", default=False)
    parser.add_argument("--since", dest="since", default=None)
    parser.add_argument("--watch", dest="watch", action="store_true", default=False)
    parser.add_argument("--linters", dest="linters", action="append", default=[])
    parser.add_argument("--doctor", dest="doctor", action="store_true", default=False)
    return parser


def main(
    path: list[Path] | None = None,
    stdin: Any = False,
    py: Any = True,
    ipynb: Any = True,
    autoflake: Any = True,
    isort: Any = True,
    black: Any = True,
    verbose: bool = False,
    quiet: bool = False,
    no_color: Any = False,
    line_length: Any = DEFAULT_LINE_LENGTH,
    skip_string_normalization: Any = False,
    skip_magic_trailing_comma: Any = False,
    target_version: str | None = None,
    isort_profile: Any = "black",
    autoflake_remove_unused_variables: Any = True,
    autoflake_ignore_init_module_imports: Any = False,
    check: bool = False,
    diff: Any = False,
    backup: Any = False,
    backup_suffix: str = ".bak",
    fail_fast: Any = False,
    clear_output: Any = True,
    strip_magics: Any = True,
    dedupe_cells: Any = False,
    drop_empty_cells: Any = False,
    strip_metadata: Any = False,
    normalize_outputs: Any = False,
    strict_cell_errors: Any = False,
    skip_header: Any = False,
    add_trailing_newline: Any = True,
    remove_trailing_newline: Any = False,
    respect_fmt_off: Any = True,
    jobs: Any = cpu_count(),
    no_parallel: Any = False,
    cache: bool = False,
    include: Any = None,
    exclude: list[str] | None = None,
    respect_gitignore: Any = False,
    follow_symlinks: Any = False,
    max_depth: int | None = None,
    extensions: str = ".py,.pyi,.ipynb",
    notebook_version: int | None = None,
    config_path: Path | None = None,
    profile: Any = "default",
    show_stats: Any = False,
    json_report: Any = None,
    progress: Any = False,
    list_files: bool = False,
    show_unchanged: Any = False,
    error_format: str = "plain",
    require_changes: Any = False,
    since: Any = None,
    watch: Any = False,
    linters: Any = None,
    doctor: Any = False,
) -> None:
    """Run the command-line interface."""

    import tempfile

    from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn
    from rich.table import Table

    if linters is None:
        linters = []
    if exclude is None:
        exclude = []
    setup_logging(verbose, quiet, no_color)
    if doctor:
        run_doctor()
        return
    paths = list(path or [])
    if not paths and not stdin:
        paths = [Path()]
    cfg = Config(
        py=py,
        ipynb=ipynb,
        autoflake=autoflake,
        isort=isort,
        black=black,
        line_length=line_length,
        string_normalization=not skip_string_normalization,
        magic_trailing_comma=not skip_magic_trailing_comma,
        target_version=target_version,
        isort_profile=isort_profile,
        autoflake_remove_unused_variables=autoflake_remove_unused_variables,
        autoflake_ignore_init_module_imports=autoflake_ignore_init_module_imports,
        check=check,
        diff=diff,
        backup=backup,
        backup_suffix=backup_suffix,
        quiet=quiet,
        fail_fast=fail_fast,
        clear_output=clear_output,
        strip_magics=strip_magics,
        dedupe_cells=dedupe_cells,
        drop_empty_cells=drop_empty_cells,
        strip_metadata=strip_metadata,
        normalize_outputs=normalize_outputs,
        strict_cell_errors=strict_cell_errors,
        skip_header=skip_header,
        add_trailing_newline=add_trailing_newline,
        remove_trailing_newline=remove_trailing_newline,
        respect_fmt_off=respect_fmt_off,
        jobs=jobs,
        parallel=not no_parallel,
        verbose=verbose,
        cache=cache,
        include=include,
        exclude=tuple(exclude),
        respect_gitignore=respect_gitignore,
        follow_symlinks=follow_symlinks,
        max_depth=max_depth,
        extensions=tuple(e.strip() for e in extensions.split(",") if e.strip()),
        notebook_version=notebook_version,
    )
    profile_overrides = PROFILES.get(profile)
    if profile_overrides:
        cfg = replace(cfg, **profile_overrides)
    if config_path is None:
        start = paths[0].resolve() if paths else Path.cwd()
        config_path = find_config_file(start)
    if config_path and config_path.exists():
        file_cfg = load_config_file(config_path)
        if file_cfg:
            valid = {k: v for k, v in file_cfg.items() if hasattr(cfg, k)}
            if valid:
                cfg = replace(cfg, **valid)
    if stdin:
        clean_stdin(cfg)
        return
    for p in paths:
        if not p.exists():
            console.print(f"[red]Error: Path '{p}' does not exist[/red]")
            raise SystemExit(1)
    exts = list(cfg.extensions)
    if not cfg.py:
        exts = [e for e in exts if e not in (".py", ".pyi")]
    if not cfg.ipynb:
        exts = [e for e in exts if e != ".ipynb"]
    cfg = replace(cfg, extensions=tuple(exts))
    files = discover_files(paths, cfg)
    if since:
        changed_set = set(_git_changed_files(since, paths[0].resolve()))
        if not changed_set:
            if not cfg.quiet:
                console.print("[dim]No changed files since revision[/dim]")
            return
        files = [f for f in files if f.resolve() in changed_set]
    if list_files:
        for f in files:
            console.print(str(f))
        return
    cache_file = Path(tempfile.gettempdir()) / "clean-py-cache.json"
    cached_keys = _load_cache(cache_file) if cfg.cache else set()
    new_keys = set()
    stats = Stats()

    def process_file(f: Path) -> None:
        stats.scanned += 1
        key = _cache_key(f)
        if cfg.cache and key in cached_keys:
            return
        try:
            if f.suffix in (".py", ".pyi"):
                changed = clean_py(f, cfg)
            elif f.suffix == ".ipynb":
                try:
                    with f.open(encoding="utf-8") as fh:
                        json.load(fh)
                except json.JSONDecodeError:
                    console.print(f"[red]Error: Invalid notebook format in {f}[/red]")
                    stats.errors += 1
                    stats.files.append({"path": str(f), "status": "error", "error": "invalid json"})
                    if error_format == "github":
                        _emit_error_github(f, "Invalid notebook format")
                    if cfg.fail_fast:
                        raise
                    return
                changed = clean_ipynb(f, cfg)
            else:
                return
            if changed:
                stats.changed += 1
                stats.files.append({"path": str(f), "status": "changed"})
            else:
                stats.unchanged += 1
                if show_unchanged and not cfg.quiet:
                    console.print(f"[dim]Unchanged: {f}[/dim]")
            new_keys.add(key)
        except Exception as e:
            stats.errors += 1
            msg = f"Unable to clean {f}: {e}"
            console.print(f"[yellow]Warning: {msg}[/yellow]")
            stats.files.append({"path": str(f), "status": "error", "error": str(e)})
            if error_format == "github":
                _emit_error_github(f, str(e))
            if verbose:
                log.exception("Detailed error:")
            if cfg.fail_fast:
                raise

    def run_all() -> None:

        stats.scanned = 0
        stats.changed = 0
        stats.unchanged = 0
        stats.errors = 0
        stats.files = []
        if progress:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TaskProgressColumn(),
                console=console,
            ) as bar:
                task = bar.add_task("Cleaning", total=len(files))
                for f in files:
                    process_file(f)
                    bar.advance(task)
        else:
            for f in files:
                if not cfg.quiet:
                    log.info("Cleaning file: %s", f)
                process_file(f)

    if watch:
        run_watch(paths, run_all, cfg)
        return
    try:
        run_all()
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        if verbose:
            log.exception("Detailed error:")
        raise SystemExit(1)
    if cfg.cache:
        _save_cache(cache_file, new_keys)
    linter_rc = 0
    if linters:
        linter_rc = run_linters(files, linters)
        if linter_rc != 0 and stats.errors == 0:
            stats.errors += 1
    if show_stats or (not cfg.quiet and not cfg.diff and not cfg.check):
        table = Table(title="Summary")
        table.add_column("Metric")
        table.add_column("Value")
        table.add_row("Scanned", str(stats.scanned))
        table.add_row("Changed", str(stats.changed))
        table.add_row("Unchanged", str(stats.unchanged))
        table.add_row("Errors", str(stats.errors))
        console.print(table)
    if json_report:
        atomic_write(
            json_report,
            json.dumps(
                {
                    "scanned": stats.scanned,
                    "changed": stats.changed,
                    "unchanged": stats.unchanged,
                    "errors": stats.errors,
                    "files": stats.files,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    if check and stats.changed > 0:
        console.print(f"[red]{stats.changed} file(s) need formatting[/red]")
        raise SystemExit(1)
    if require_changes and stats.changed == 0:
        console.print("[red]No changes made[/red]")
        raise SystemExit(1)
    if stats.errors > 0 or linter_rc != 0:
        console.print("[yellow]Cleaning completed with some warnings.[/yellow]")
        raise SystemExit(2)
    if not cfg.quiet:
        console.print("[green]Cleaning completed successfully![/green]")


def cli(argv: list[str] | None = None) -> int:
    """CLI entry point."""

    parser = build_parser()
    raw = sys.argv[1:] if argv is None else list(argv)
    ns = parser.parse_args(raw)
    main(**vars(ns))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
