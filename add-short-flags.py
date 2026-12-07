#!/data/data/com.termux/files/usr/bin/env python
"""add_short_flags.py — add one-letter aliases to argparse long flags, in place.

Scans Python files recursively, finds ``add_argument("--long", ...)`` calls
that declare *only* long names, and inserts a short alias (``"-l", ``) right
before the long one — provided that alias is not already used elsewhere in
the same file.  Rewrites are performed with **libcst** so that the original
formatting, comments and string-quote style are preserved.

Every rewrite is **verified** before it touches disk:

1. the result must still parse with both ``ast`` and ``libcst``;
2. every original flag must still be present;
3. every *newly added* flag must be a single-letter short form;
4. the number of ``add_argument`` calls must be unchanged.

If any check fails the file is left untouched and reported as an error.

Files are processed in parallel (``ProcessPoolExecutor``); each worker owns a
single file so writes never contend.

Flags
-----
    --path, -p PATH        Root directory to scan (default: ``.``)
    --backup, -b           Create a ``.bak`` copy before modifying a file
    --backup-suffix SUFFIX Suffix to use for backups (default: ``.bak``)
    --diff, -d             Print a unified diff of each proposed change
    --write, -w            Actually modify files (default: dry-run)
    --dry-run, -r          Never modify anything (default; beats --write)
    --check, -c            CI mode: exit 1 if any file would change
    --list, -l             Only print paths that would change
    --exclude, -e PATTERN  Glob to exclude (repeatable; matches name & path)
    --include PATTERN      Glob of file names to include (default: ``*.py``)
    --jobs, -j N           Parallel workers (default: CPU count)
    --quiet, -q            Suppress non-error output
    --verbose, -v          Report unchanged/skipped files too
    --ignore-errors, -i    Don't exit non-zero on per-file errors
    --fail-fast, -f        Stop at the first error
    --stats, -s            Print aggregate statistics at the end
    --version              Print version and exit

Examples
--------
Preview what would change (safe default)::

    python add_short_flags.py

Show diffs, no writes::

    python add_short_flags.py --diff

Rewrite everything with backups, using 8 workers::

    python add_short_flags.py --write --backup --jobs 8

CI gate — fail if any file lacks a short flag::

    python add_short_flags.py --check --quiet

Given a file ``tool.py``::

    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--backup", action="store_true")
    parser.add_argument("--diff", action="store_true")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")

running ``python add_short_flags.py --write --backup`` rewrites it to::

    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("-b", "--backup", action="store_true")
    parser.add_argument("-d", "--diff", action="store_true")
    parser.add_argument("-w", "--write", action="store_true")
    parser.add_argument("-r", "--dry-run", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import difflib
import fnmatch
import os
import shutil
import sys
from dataclasses import dataclass
from typing import Iterable, Literal, TextIO

try:
    import libcst as cst
except ImportError:  # pragma: no cover
    sys.stderr.write("error: libcst is required. Install with: pip install libcst\n")
    raise SystemExit(2)


__version__ = "2.0.0"


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_EXCLUDE_PATTERNS: tuple[str, ...] = (
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "venv",
    ".venv",
    "env",
    ".env",
    "node_modules",
    "build",
    "dist",
    ".tox",
    ".nox",
    ".eggs",
    "*.egg-info",
)

DEFAULT_INCLUDE_PATTERNS: tuple[str, ...] = ("*.py",)

DEFAULT_BACKUP_SUFFIX: str = ".bak"


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

Status = Literal["unchanged", "would_change", "changed", "error", "skipped"]


@dataclass(frozen=True)
class Options:
    """Picklable snapshot of the CLI options passed to worker processes."""

    write: bool
    backup: bool
    backup_suffix: str
    diff: bool
    list_only: bool
    check: bool
    quiet: bool
    verbose: bool
    ignore_errors: bool
    fail_fast: bool


@dataclass
class FileResult:
    """Outcome of processing a single file."""

    path: str
    status: Status
    added: int = 0
    diff_text: str = ""
    error: str = ""


# ---------------------------------------------------------------------------
# libcst: detection & transformation
# ---------------------------------------------------------------------------


def _is_add_argument_call(node: cst.Call) -> bool:
    """True for ``<anything>.add_argument(...)`` or bare ``add_argument(...)``."""
    fn = node.func
    if isinstance(fn, cst.Attribute):
        return fn.attr.value == "add_argument"
    if isinstance(fn, cst.Name):
        return fn.value == "add_argument"
    return False


def _is_flag_string(expr: cst.BaseExpression) -> bool:
    """True when ``expr`` is a plain string literal beginning with ``-``."""
    if not isinstance(expr, cst.SimpleString):
        return False
    value = expr.evaluated_value
    return isinstance(value, str) and value.startswith("-")


def _pick_alias(long_name: str, used: set[str]) -> str | None:
    """Pick an unused one-letter alias, preferring the first letter of *long_name*.

    Tries the lower-case first, then the upper-case, and walks the rest of the
    name's letters if the first one is taken.
    """
    base = long_name.lstrip("-").replace("_", "-")
    for ch in base:
        if not ch.isalpha():
            continue
        for candidate_letter in (ch.lower(), ch.upper()):
            candidate = "-" + candidate_letter
            if candidate not in used:
                return candidate
    return None


class _FlagCollector(cst.CSTVisitor):
    """Collect every flag literal already declared in the module."""

    def __init__(self) -> None:
        self.flags: set[str] = set()

    def visit_Call(self, node: cst.Call) -> None:
        if not _is_add_argument_call(node):
            return
        for arg in node.args:
            if _is_flag_string(arg.value):
                self.flags.add(arg.value.evaluated_value)


class _ShortFlagAdder(cst.CSTTransformer):
    """Insert ``"-x", `` before each long-only flag; track how many were added."""

    def __init__(self, used_flags: set[str]) -> None:
        self._used: set[str] = used_flags
        self.added: int = 0

    def leave_Call(self, original: cst.Call, updated: cst.Call) -> cst.Call:
        if not _is_add_argument_call(updated):
            return updated

        # Snapshot the flag-string positions on the *original* arg list.
        flag_positions: list[tuple[int, str]] = []
        for i, arg in enumerate(updated.args):
            if _is_flag_string(arg.value):
                flag_positions.append((i, arg.value.evaluated_value))

        longs = [(i, v) for i, v in flag_positions if v.startswith("--")]
        shorts = [(i, v) for i, v in flag_positions if not v.startswith("--")]
        if not longs or shorts:
            return updated  # already has a short form, or no long to alias

        new_args: list[cst.Arg] = list(updated.args)
        insertions: list[tuple[int, cst.Arg]] = []

        for i, long_value in longs:
            alias = _pick_alias(long_value, self._used)
            if alias is None:
                continue
            self._used.add(alias)

            original_arg = updated.args[i]
            quote = original_arg.value.quote  # type: ignore[union-attr]
            if len(quote) > 1:  # triple-quoted — fall back to a safe default
                quote = '"'
            new_arg = cst.Arg(
                value=cst.SimpleString(f"{quote}{alias}{quote}"),
                comma=original_arg.comma,
                whitespace_after_arg=original_arg.whitespace_after_arg,
            )
            insertions.append((i, new_arg))
            self.added += 1

        # Insert in reverse order so earlier indices remain valid.
        for i, new_arg in sorted(insertions, key=lambda x: x[0], reverse=True):
            new_args.insert(i, new_arg)

        return updated.with_changes(args=new_args)


# ---------------------------------------------------------------------------
# stdlib ast: cheap detection & verification
# ---------------------------------------------------------------------------


def _parse_ast(source: str) -> ast.Module | None:
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def _uses_argparse(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name == "argparse" for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if node.module == "argparse":
                return True
    return False


def _iter_add_argument_calls_ast(
    tree: ast.AST,
) -> Iterable[ast.Call]:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if isinstance(fn, ast.Attribute) and fn.attr == "add_argument":
            yield node
        elif isinstance(fn, ast.Name) and fn.id == "add_argument":
            yield node


def _extract_flags(source: str) -> set[str]:
    """Return every literal flag string declared in ``add_argument`` calls."""
    tree = _parse_ast(source)
    if tree is None:
        return set()
    flags: set[str] = set()
    for call in _iter_add_argument_calls_ast(tree):
        for arg in call.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("-"):
                flags.add(arg.value)
    return flags


def _count_add_argument_calls(source: str) -> int:
    tree = _parse_ast(source)
    if tree is None:
        return -1
    return sum(1 for _ in _iter_add_argument_calls_ast(tree))


def _verify_change(original: str, modified: str) -> None:
    """Raise ``ValueError`` if ``modified`` is not a safe rewrite of ``original``."""
    # 1. Syntax must be valid under both parsers.
    ast.parse(modified)
    cst.parse_module(modified)

    # 2. No original flag may be lost.
    orig_flags = _extract_flags(original)
    mod_flags = _extract_flags(modified)
    missing = orig_flags - mod_flags
    if missing:
        raise ValueError(f"lost flags after transform: {sorted(missing)}")

    # 3. Every added flag must be a single-letter short form.
    added = mod_flags - orig_flags
    for flag in added:
        if len(flag) != 2 or flag[0] != "-" or not flag[1].isalpha():
            raise ValueError(f"unexpected new flag: {flag!r}")

    # 4. Call count preserved.
    if _count_add_argument_calls(original) != _count_add_argument_calls(modified):
        raise ValueError("add_argument call count changed")


# ---------------------------------------------------------------------------
# Core: process one file (runs inside a worker process)
# ---------------------------------------------------------------------------


def _process_file(path: str, opts: Options) -> FileResult:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            source = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        return FileResult(path=path, status="error", error=str(exc))

    tree = _parse_ast(source)
    if tree is None or not _uses_argparse(tree):
        return FileResult(path=path, status="unchanged")

    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:  # pragma: no cover - defensive
        return FileResult(path=path, status="error", error=f"libcst: {exc}")

    collector = _FlagCollector()
    module.visit(collector)

    adder = _ShortFlagAdder(collector.flags)
    try:
        modified_module = module.visit(adder)
    except Exception as exc:  # pragma: no cover - defensive
        return FileResult(path=path, status="error", error=f"transform: {exc}")

    if adder.added == 0:
        return FileResult(path=path, status="unchanged")

    modified_source = modified_module.code

    try:
        _verify_change(source, modified_source)
    except Exception as exc:
        return FileResult(path=path, status="error", error=f"verify: {exc}")

    diff_text = ""
    if opts.diff:
        diff_text = "".join(
            difflib.unified_diff(
                source.splitlines(keepends=True),
                modified_source.splitlines(keepends=True),
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
            )
        )

    if not opts.write:
        return FileResult(
            path=path,
            status="would_change",
            added=adder.added,
            diff_text=diff_text,
        )

    try:
        if opts.backup:
            shutil.copy2(path, path + opts.backup_suffix)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(modified_source)
    except OSError as exc:
        return FileResult(path=path, status="error", error=f"write: {exc}")

    return FileResult(path=path, status="changed", added=adder.added, diff_text=diff_text)


# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------


def _matches_any(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(name, pat) for pat in patterns)


def _iter_python_files(
    root: str,
    include: list[str],
    exclude: list[str],
    *,
    skip_self: str | None = None,
) -> Iterable[str]:
    self_abs = os.path.abspath(skip_self) if skip_self else None
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if not _matches_any(d, DEFAULT_EXCLUDE_PATTERNS)
            and not _matches_any(os.path.join(dirpath, d), exclude)
            and not _matches_any(d, exclude)
        )
        for fname in sorted(filenames):
            if not _matches_any(fname, include):
                continue
            full = os.path.join(dirpath, fname)
            if self_abs and os.path.abspath(full) == self_abs:
                continue
            if _matches_any(fname, exclude) or _matches_any(full, exclude):
                continue
            yield full


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

_COLORS: dict[str, str] = {
    "green": "32",
    "yellow": "33",
    "red": "31",
    "cyan": "36",
    "dim": "2",
}


def _colorize(text: str, color: str, stream: TextIO = sys.stderr) -> str:
    if os.environ.get("NO_COLOR") or not stream.isatty():
        return text
    return f"\033[{_COLORS.get(color, '0')}m{text}\033[0m"


def _report(result: FileResult, opts: Options) -> None:
    status = result.status

    if status == "error":
        prefix = _colorize("[error]", "red")
        print(f"{prefix}     {result.path}: {result.error}", file=sys.stderr)
        return

    if status == "unchanged":
        if opts.verbose:
            print(f"{_colorize('[=]', 'dim')}         {result.path}", file=sys.stderr)
        return

    if status == "skipped":
        if opts.verbose:
            print(f"{_colorize('[.]', 'dim')}         {result.path}", file=sys.stderr)
        return

    if opts.list_only:
        print(result.path)
        return

    if opts.diff:
        sys.stdout.write(result.diff_text)
        sys.stdout.flush()
        return

    if status == "would_change":
        prefix = _colorize("[dry-run]", "yellow")
        print(f"{prefix}   {result.path}  (+{result.added} alias)", file=sys.stderr)
    elif status == "changed":
        prefix = _colorize("[updated]", "green")
        print(f"{prefix}   {result.path}  (+{result.added} alias)", file=sys.stderr)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="add_short_flags.py",
        description="Add one-letter aliases to argparse long flags, in place.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("Examples\n--------", 1)[-1].rstrip(),
    )
    ap.add_argument(
        "--path",
        "-p",
        default=".",
        metavar="DIR",
        help="root directory to scan (default: .)",
    )
    ap.add_argument(
        "--backup",
        "-b",
        action="store_true",
        help="write a .bak copy before modifying each file",
    )
    ap.add_argument(
        "--backup-suffix",
        default=DEFAULT_BACKUP_SUFFIX,
        metavar="SUFFIX",
        help=f"suffix for backups (default: {DEFAULT_BACKUP_SUFFIX})",
    )
    ap.add_argument(
        "--diff",
        "-d",
        action="store_true",
        help="print a unified diff for each proposed change",
    )
    ap.add_argument(
        "--write",
        "-w",
        action="store_true",
        help="modify files in place (default is dry-run)",
    )
    ap.add_argument(
        "--dry-run",
        "-r",
        action="store_true",
        help="never modify anything (overrides --write)",
    )
    ap.add_argument(
        "--check",
        "-c",
        action="store_true",
        help="CI mode: exit 1 if any file would change; implies --dry-run",
    )
    ap.add_argument(
        "--list",
        "-l",
        action="store_true",
        help="print only the paths that would change",
    )
    ap.add_argument(
        "--exclude",
        "-e",
        action="append",
        default=[],
        metavar="GLOB",
        help="exclude files/dirs matching GLOB (repeatable)",
    )
    ap.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="GLOB",
        help="include only file names matching GLOB (default: *.py)",
    )
    ap.add_argument(
        "--jobs",
        "-j",
        type=int,
        default=0,
        metavar="N",
        help="number of parallel workers (default: CPU count)",
    )
    ap.add_argument(
        "--quiet",
        "-q",
        action="store_true",
        help="suppress non-error output",
    )
    ap.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="also report unchanged and skipped files",
    )
    ap.add_argument(
        "--ignore-errors",
        "-i",
        action="store_true",
        help="don't exit non-zero on per-file errors",
    )
    ap.add_argument(
        "--fail-fast",
        "-f",
        action="store_true",
        help="stop after the first per-file error",
    )
    ap.add_argument(
        "--stats",
        "-s",
        action="store_true",
        help="print aggregate statistics at the end",
    )
    ap.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return ap


def _run_serial(files: list[str], opts: Options) -> list[FileResult]:
    results: list[FileResult] = []
    for path in files:
        result = _process_file(path, opts)
        results.append(result)
        _report(result, opts)
        if result.status == "error" and opts.fail_fast:
            break
    return results


def _run_parallel(files: list[str], opts: Options, jobs: int) -> list[FileResult]:
    results: list[FileResult] = []
    executor = concurrent.futures.ProcessPoolExecutor(max_workers=jobs)
    try:
        futures = {executor.submit(_process_file, f, opts): f for f in files}
        try:
            for fut in concurrent.futures.as_completed(futures):
                try:
                    result = fut.result()
                except Exception as exc:  # pragma: no cover - defensive
                    result = FileResult(path=futures[fut], status="error", error=str(exc))
                results.append(result)
                _report(result, opts)
                if result.status == "error" and opts.fail_fast:
                    for pending in futures:
                        pending.cancel()
                    break
        finally:
            executor.shutdown(wait=True)
    except KeyboardInterrupt:
        executor.shutdown(wait=False, cancel_futures=True)
        raise
    return results


def main(argv: list[str] | None = None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)

    if args.quiet and args.verbose:
        ap.error("--quiet and --verbose are mutually exclusive")
    if args.jobs < 0:
        ap.error("--jobs must be >= 0")

    # Resolve effective write mode (--dry-run / --check both suppress writes).
    write = args.write and not args.dry_run and not args.check

    opts = Options(
        write=write,
        backup=args.backup,
        backup_suffix=args.backup_suffix,
        diff=args.diff,
        list_only=args.list,
        check=args.check,
        quiet=args.quiet,
        verbose=args.verbose,
        ignore_errors=args.ignore_errors,
        fail_fast=args.fail_fast,
    )

    include = args.include or list(DEFAULT_INCLUDE_PATTERNS)
    files = list(
        _iter_python_files(
            args.path,
            include=include,
            exclude=args.exclude,
            skip_self=os.path.abspath(__file__),
        )
    )

    if not files:
        if not args.quiet:
            print("No matching Python files found.", file=sys.stderr)
        return 0

    jobs = args.jobs if args.jobs > 0 else (os.cpu_count() or 1)

    try:
        if jobs <= 1 or len(files) == 1:
            results = _run_serial(files, opts)
        else:
            results = _run_parallel(files, opts, jobs)
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130

    # ---- Summary ----------------------------------------------------------
    n_changed = sum(1 for r in results if r.status in ("changed", "would_change"))
    n_errors = sum(1 for r in results if r.status == "error")
    n_unchanged = sum(1 for r in results if r.status == "unchanged")
    n_total_aliases = sum(r.added for r in results)

    if not args.quiet:
        verb = "modified" if write else "would modify"
        print(
            f"\nDone. {verb} {n_changed} file(s); {n_unchanged} unchanged; {n_errors} error(s).",
            file=sys.stderr,
        )

    if args.stats and not args.quiet:
        verb = "added" if write else "pending"
        print(
            f"Total aliases {verb}: {n_total_aliases}",
            file=sys.stderr,
        )

    # ---- Exit code --------------------------------------------------------
    if n_errors and not opts.ignore_errors:
        return 2
    if opts.check and n_changed > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
