#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: flatten_imports.py, a TYPE_CHECKING import hoister CLI.

PURPOSE & SCOPE
- Implement flatten_imports.py (argparse prog "move-type-checking-imports"), a single-file
  Python 3.11+ CLI that rewrites Python sources with libcst: imports inside top-level
  "if TYPE_CHECKING:" blocks (with no else branch) are moved to ordinary top-level imports
  directly after the existing import block, the result is verified to compile, and files
  are rewritten only in --write mode (dry-run with diffs is the safe default).
- Dependency: libcst (CST parsing preserves formatting); difflib for diffs;
  concurrent.futures.ProcessPoolExecutor for parallelism.

FILE GLOB HELPER (must use os.scandir, not Path.glob)
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]: a
  drop-in for Path.glob()/Path.rglob() with the same pattern semantics but driven by
  os.scandir. Rules: reject absolute patterns (NotImplementedError "Non-relative patterns
  are unsupported"); split on "/" discarding empty and "." components, keeping a trailing
  "" when the pattern ends with "/"; recursive=True prepends "**", otherwise a non-empty
  pattern is required (ValueError f"Unacceptable pattern: {pattern!r}"); "**" only as an
  entire component (ValueError "Invalid pattern: '**' can only be an entire path
  component" otherwise); per-component matchers re.compile(fnmatch.translate(part)).match
  for distinct components except "", "**" and "..". iter_dirs yields a directory then
  descendants depth-first in scandir order; "**" never descends into symlinked directories
  (is_dir(follow_symlinks=False)); ".." components navigate up; select() recurses per
  component, requiring directories while components remain; OSError is swallowed per
  entry; nothing is yielded when root is not a directory.

DISCOVERY
- EXCLUDE_DIRS: set[str] with exactly: "__pycache__", ".git", ".hg", ".svn", ".tox",
  ".nox", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".ruff_cache", "node_modules",
  "site-packages", "build", "dist", ".eggs".
- _is_excluded(path: Path) -> bool: any path part is in EXCLUDE_DIRS.
- discover_files(paths: list[Path]) -> list[Path]: plain files kept when suffix == ".py"
  (deduplicated by resolved path, original path kept in the list); directories expanded
  via sorted(_scandir_glob(p, "*.py", recursive=True)) skipping excluded paths and
  resolve() failures, deduplicated by resolved path; other inputs silently ignored.
- discover_undo_targets(paths) -> list[Path]: subset of discover_files whose sibling
  "{path}.bak" file exists.

CST HELPERS & TRANSFORM
- _is_type_checking(node: cst.BaseExpression) -> bool: a Name "TYPE_CHECKING", or an
  Attribute whose .attr satisfies the same test recursively (covers typing.TYPE_CHECKING,
  t.TYPE_CHECKING, ...).
- _is_import_line(stmt): a SimpleStatementLine with a non-empty body where every small
  statement is an Import or ImportFrom.
- _is_docstring(stmt): a SimpleStatementLine with exactly one statement that is an Expr of
  a SimpleString or ConcatenatedString.
- _is_future_import(stmt): a SimpleStatementLine with exactly one ImportFrom whose module
  is the Name "__future__".
- _extract_from_if(stmt: cst.If, collected: list) -> list of replacement statements:
  for an IndentedBlock body, move inner import lines into collected and rebuild the if
  with the remaining statements; drop the if entirely (return []) when nothing remains;
  for a SimpleStatementSuite body, wrap each bare Import/ImportFrom into a
  SimpleStatementLine for collected and rebuild similarly; any other body shape returns
  [stmt] unchanged.
- transform_source(source: str) -> str | None: parse with cst.parse_module; walk module
  body: every top-level If whose test is TYPE_CHECKING and whose orelse is None is
  replaced by _extract_from_if(stmt, collected) (if/else forms are kept intact); no
  collected imports -> None. Insertion point: index 1 after a leading docstring, then
  past consecutive __future__ imports, then past the following run of import lines
  (insert directly after the last top-level import, or after the docstring/futures when
  none); splice collected there; return module.with_changes(body=new_body).code.

WORKERS
- process_file(task: Any) -> tuple[str, str, str | None] with task = (path_str, mode,
  backup): read utf-8 (OSError -> ("error", f"read error: {exc}")); transform
  (cst.ParserSyntaxError -> f"parse error: {exc}"; any other Exception -> f"transform
  error: {exc}"); None or identical source -> ("unchanged", None); compile(new_source,
  path_str, "exec") must succeed else ("error", f"result does not compile: {exc}");
  mode "check" -> ("changed", None); mode "dry-run" -> ("changed", unified diff of
  source vs new source with keepends lines, fromfile=tofile=path_str); mode "write" ->
  optionally shutil.copy2 to "{path}.bak" when backup is set and no .bak exists yet, then
  path.write_text(new_source, encoding="utf-8") (OSError -> f"write error: {exc}"),
  status "written"; unknown mode -> ("error", f"unknown mode: {mode}").
- undo_file(path_str: str) -> tuple[str, str, None]: missing .bak -> ("no-backup",
  None); otherwise copy the .bak over the file and unlink the .bak (OSError ->
  f"undo error: {exc}"); success -> ("restored", None).

CLI SURFACE (exact argparse; prog "move-type-checking-imports"; description "Move imports
out of `if TYPE_CHECKING:` blocks to top-level imports. Safe default is --dry-run.")
- positional paths: nargs="*", help "Files or directories to scan (default: current
  directory)".
- Mutually exclusive group: -c/--check store_true help "List files that would change;
  exit 1 if any"; -d/--dry-run store_true help "Print unified diff of changes; do not
  write"; -w/--write store_true help "Rewrite files in place"; -u/--undo store_true help
  "Restore files from their .bak backups".
- -b/--backup: store_true, help "Create .bak backups before writing (implies --write)".
- -j/--jobs: type=int, default=None, help "Number of parallel worker processes (default:
  CPU count)".

MAIN FLOW (main(argv: list[str] | None = None) -> int)
- paths = args.paths or ["."].
- --undo: targets = discover_undo_targets(paths); none -> stderr "No .bak files found."
  and return 0; run undo_file over a ProcessPoolExecutor(max_workers=args.jobs), printing
  f"restored: {path_str}" per restore and f"error: {path_str}: {info}" to stderr per
  error; return 1 when any error else 0 ("no-backup" results are silent).
- Mode selection: --check -> "check"; --dry-run -> "dry-run"; --write or --backup ->
  "write"; otherwise "dry-run" (safe default; note --backup implies write mode).
- discover_files; none -> stderr "No Python files found." and return 0.
- Run process_file((str(f), mode, args.backup)) per file over a
  ProcessPoolExecutor(max_workers=args.jobs), collecting results in submission order.
- Reporting: status "error" -> f"error: {path_str}: {info}" to stderr, errors counter;
  "written" -> print f"changed: {path_str}" (counts as changed); "changed" -> counts as
  changed, printing the bare path in check mode or writing the diff to stdout in dry-run
  mode.
- Exit codes: check mode -> 1 when any file would change else 0; other modes -> 2 when
  any error occurred else 0.
- Entry point: "if __name__ == '__main__': raise SystemExit(main())".

EDGE CASES & NON-FUNCTIONAL
- Only module-level "if TYPE_CHECKING:" blocks without an else are transformed; nested or
  guarded forms are untouched; moved imports keep their original text; the if block is
  removed entirely when it contained nothing but imports; rewritten sources must compile
  before anything is written; writes are plain (not atomic) but --backup keeps a .bak
  first (never overwriting an existing .bak); --undo restores and removes the .bak;
  unreadable, unparsable and uncompilable files are reported per file and never abort the
  batch; discovery prunes VCS/cache/venv directories and dedupes by resolved path;
  TYPE_CHECKING imports placed directly under "from typing import TYPE_CHECKING" remain
  valid because the test itself is unaffected."""

from __future__ import annotations
import argparse
import difflib
from fnmatch import translate
import os
from pathlib import Path
import re
import shutil
import sys
from typing import TYPE_CHECKING, Any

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


# ---------------------------------------------------------------------------
# Directory traversal
# ---------------------------------------------------------------------------

EXCLUDE_DIRS: set[str] = {
    "__pycache__",
    ".git",
    ".hg",
    ".svn",
    ".tox",
    ".nox",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "node_modules",
    "site-packages",
    "build",
    "dist",
    ".eggs",
}


def _is_excluded(path: Path) -> bool:
    return any(part in EXCLUDE_DIRS for part in path.parts)


def discover_files(paths: list[Path]) -> list[Path]:
    """Return a de-duplicated list of ``.py`` files under *paths*."""
    files: list[Path] = []
    seen: set[Path] = set()

    for entry in paths:
        p = Path(entry)
        if p.is_file():
            if p.suffix == ".py":
                rp = p.resolve()
                if rp not in seen:
                    seen.add(rp)
                    files.append(p)
            continue
        if p.is_dir():
            for f in sorted(_scandir_glob(p, "*.py", recursive=True)):
                if _is_excluded(f):
                    continue
                try:
                    rp = f.resolve()
                except OSError:
                    continue
                if rp in seen:
                    continue
                seen.add(rp)
                files.append(f)

    return files


def discover_undo_targets(paths: list[Path]):
    """Return files under *paths* that have a sibling ``.bak`` file."""
    return [f for f in discover_files(paths) if Path(str(f) + ".bak").exists()]


# ---------------------------------------------------------------------------
# CST helpers
# ---------------------------------------------------------------------------


def _is_type_checking(node: cst.BaseExpression) -> bool:
    """Match ``TYPE_CHECKING``, ``typing.TYPE_CHECKING``, ``t.TYPE_CHECKING``…"""
    if isinstance(node, cst.Name):
        return node.value == "TYPE_CHECKING"
    if isinstance(node, cst.Attribute):
        return _is_type_checking(node.attr)
    return False


def _is_import_line(stmt: cst.CSTNode) -> bool:
    if not isinstance(stmt, cst.SimpleStatementLine):
        return False
    return bool(stmt.body) and all(isinstance(n, (cst.Import, cst.ImportFrom)) for n in stmt.body)


def _is_docstring(stmt: cst.CSTNode) -> bool:
    if not isinstance(stmt, cst.SimpleStatementLine) or len(stmt.body) != 1:
        return False
    expr = stmt.body[0]
    return isinstance(expr, cst.Expr) and isinstance(expr.value, (cst.SimpleString, cst.ConcatenatedString))


def _is_future_import(stmt: cst.CSTNode) -> bool:
    if not isinstance(stmt, cst.SimpleStatementLine) or len(stmt.body) != 1:
        return False
    imp = stmt.body[0]
    return isinstance(imp, cst.ImportFrom) and isinstance(imp.module, cst.Name) and imp.module.value == "__future__"


def _extract_from_if(stmt: cst.If, collected: list[cst.SimpleStatementLine]) -> list[cst.If]:
    """Pull import lines out of a ``TYPE_CHECKING`` ``if`` block.

    Returns the list of statements to replace the original ``if`` with
    (empty list means "drop the if entirely").
    """
    body = stmt.body

    if isinstance(body, cst.IndentedBlock):
        remaining = []
        for inner in body.body:
            if _is_import_line(inner):
                collected.append(inner)
            else:
                remaining.append(inner)
        if not remaining:
            return []
        return [stmt.with_changes(body=body.with_changes(body=remaining))]

    if isinstance(body, cst.SimpleStatementSuite):
        remaining = []
        for small in body.body:
            if isinstance(small, (cst.Import, cst.ImportFrom)):
                collected.append(cst.SimpleStatementLine(body=[small]))
            else:
                remaining.append(small)
        if not remaining:
            return []
        return [stmt.with_changes(body=body.with_changes(body=remaining))]

    return [stmt]


def transform_source(source: str) -> str | None:
    """Return transformed source, or ``None`` if nothing changed."""
    module = cst.parse_module(source)
    collected: list[cst.SimpleStatementLine] = []
    new_body: list[cst.CSTNode] = []

    for stmt in module.body:
        # keep the if/else form intact
        if isinstance(stmt, cst.If) and _is_type_checking(stmt.test) and stmt.orelse is None:
            new_body.extend(_extract_from_if(stmt, collected))
        else:
            new_body.append(stmt)

    if not collected:
        return None

    # --- Find insertion point: after docstring, __future__ imports, and
    #     any existing top-level imports. --------------------------------
    idx = 0
    if new_body and _is_docstring(new_body[0]):
        idx = 1
    while idx < len(new_body) and _is_future_import(new_body[idx]):
        idx += 1

    last_import = idx - 1
    j = idx
    while j < len(new_body):
        if _is_import_line(new_body[j]):
            last_import = j
            j += 1
            continue
        break
    pos = last_import + 1

    new_body = new_body[:pos] + collected + new_body[pos:]

    return module.with_changes(body=new_body).code


# ---------------------------------------------------------------------------
# Per-file workers (run inside worker processes)
# ---------------------------------------------------------------------------


def process_file(task: Any):
    path_str, mode, backup = task
    path = Path(path_str)

    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        return (path_str, "error", f"read error: {exc}")

    try:
        new_source = transform_source(source)
    except cst.ParserSyntaxError as exc:
        return (path_str, "error", f"parse error: {exc}")
    except Exception as exc:  # noqa: BLE001 - report & continue
        return (path_str, "error", f"transform error: {exc}")

    if new_source is None or new_source == source:
        return (path_str, "unchanged", None)

    # Verify the transformed source before doing anything destructive.
    try:
        compile(new_source, path_str, "exec")
    except SyntaxError as exc:
        return (path_str, "error", f"result does not compile: {exc}")

    if mode == "check":
        return (path_str, "changed", None)

    if mode == "dry-run":
        diff = "".join(
            difflib.unified_diff(
                source.splitlines(keepends=True),
                new_source.splitlines(keepends=True),
                fromfile=path_str,
                tofile=path_str,
            )
        )
        return (path_str, "changed", diff)

    if mode == "write":
        bak = Path(path_str + ".bak")
        try:
            if backup and not bak.exists():
                shutil.copy2(path, bak)
            path.write_text(new_source, encoding="utf-8")
        except OSError as exc:
            return (path_str, "error", f"write error: {exc}")
        return (path_str, "written", None)

    return (path_str, "error", f"unknown mode: {mode}")


def undo_file(path_str: str):
    path = Path(path_str)
    bak = Path(path_str + ".bak")
    if not bak.exists():
        return (path_str, "no-backup", None)
    try:
        shutil.copy2(bak, path)
        bak.unlink()
    except OSError as exc:
        return (path_str, "error", f"undo error: {exc}")
    return (path_str, "restored", None)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="move-type-checking-imports",
        description=("Move imports out of `if TYPE_CHECKING:` blocks to top-level imports. Safe default is --dry-run."),
    )
    p.add_argument("paths", nargs="*", help="Files or directories to scan (default: current directory)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("-c", "--check", action="store_true", help="List files that would change; exit 1 if any")
    g.add_argument("-d", "--dry-run", action="store_true", help="Print unified diff of changes; do not write")
    g.add_argument("-w", "--write", action="store_true", help="Rewrite files in place")
    g.add_argument("-u", "--undo", action="store_true", help="Restore files from their .bak backups")
    p.add_argument("-b", "--backup", action="store_true", help="Create .bak backups before writing (implies --write)")
    p.add_argument(
        "-j", "--jobs", type=int, default=None, help="Number of parallel worker processes (default: CPU count)"
    )
    return p


def main(argv: list[str] | None = None) -> int:
    from concurrent.futures import ProcessPoolExecutor

    args = _build_parser().parse_args(argv)
    paths = args.paths or ["."]

    # --undo ---------------------------------------------------------------
    if args.undo:
        targets = discover_undo_targets(paths)
        if not targets:
            print("No .bak files found.", file=sys.stderr)
            return 0
        errors = 0
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            futures = [pool.submit(undo_file, str(t)) for t in targets]
            for fut in futures:
                path_str, status, info = fut.result()
                if status == "restored":
                    print(f"restored: {path_str}")
                elif status == "error":
                    print(f"error: {path_str}: {info}", file=sys.stderr)
                    errors += 1
        return 1 if errors else 0

    # --mode ---------------------------------------------------------------
    if args.check:
        mode = "check"
    elif args.dry_run:
        mode = "dry-run"
    elif args.write or args.backup:
        mode = "write"
    else:
        mode = "dry-run"  # safe default

    files = discover_files(paths)
    if not files:
        print("No Python files found.", file=sys.stderr)
        return 0

    # --run ----------------------------------------------------------------
    results = []
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(process_file, (str(f), mode, args.backup)) for f in files]
        for fut in futures:
            results.append(fut.result())

    errors = 0
    changed = 0

    for path_str, status, info in results:
        if status == "error":
            print(f"error: {path_str}: {info}", file=sys.stderr)
            errors += 1
        elif status == "written":
            print(f"changed: {path_str}")
            changed += 1
        elif status == "changed":
            changed += 1
            if mode == "check":
                print(path_str)
            elif mode == "dry-run" and info:
                sys.stdout.write(info)

    if mode == "check":
        return 1 if changed else 0
    return 2 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
