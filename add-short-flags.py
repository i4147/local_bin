#!/data/data/com.termux/files/usr/bin/env python
# add_short_flags.py
# Refactored: no preserved/reserved short flags (notably -h), safe CLI flags,
# extended features, fully type-annotated. Preserves original behaviour.
from __future__ import annotations

import argparse
import ast
import concurrent.futures
import difflib
import fnmatch
import json
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from typing import Iterable, Literal, TextIO, Any

import libcst as cst

__version__ = "2.1.0"


# ---------------------------------------------------------------------------
# Defaults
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

DEFAULT_FILE_TIMEOUT: float = 30.0

# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

Status = Literal["unchanged", "would_change", "changed", "error", "skipped"]

AliasStrategy = Literal["first-letter", "sequential", "alphabetical"]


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
    alias_strategy: AliasStrategy = "first-letter"
    require_short: bool = False
    color: bool = True
    file_timeout: float = DEFAULT_FILE_TIMEOUT


@dataclass
class FileResult:
    """Outcome of processing a single file."""

    path: str
    status: Status
    added: int = 0
    diff_text: str = ""
    error: str = ""
    elapsed: float = 0.0
    new_aliases: list[str] = field(default_factory=list)


@dataclass
class RunStats:
    """Aggregated run statistics."""

    total: int = 0
    changed: int = 0
    would_change: int = 0
    unchanged: int = 0
    errors: int = 0
    skipped: int = 0
    aliases: int = 0
    elapsed: float = 0.0


# ---------------------------------------------------------------------------
# libcst helpers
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


def _pick_alias(long_name: str, used: set[str], strategy: AliasStrategy) -> str | None:
    """Pick an unused one-letter alias according to *strategy*.

    - ``first-letter``: prefer the first alphabetic letter of the long name.
    - ``sequential``: walk the long name's letters in order.
    - ``alphabetical``: pick the first free letter a-z (fallback A-Z).
    """
    base = long_name.lstrip("-").replace("_", "-")
    letters = [ch for ch in base if ch.isalpha()]

    if strategy == "alphabetical":
        for ch in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ":
            candidate = "-" + ch
            if candidate not in used:
                return candidate
        return None

    if strategy == "sequential":
        for ch in letters:
            for cand in (ch.lower(), ch.upper()):
                candidate = "-" + cand
                if candidate not in used:
                    return candidate
        return None

    # default: first-letter preference, then rest
    if letters:
        first = letters[0]
        for cand in (first.lower(), first.upper()):
            candidate = "-" + cand
            if candidate not in used:
                return candidate
    for ch in letters[1:]:
        for cand in (ch.lower(), ch.upper()):
            candidate = "-" + cand
            if candidate not in used:
                return candidate
    return None


class _FlagCollector(cst.CSTVisitor):
    """Collect every flag literal already declared in the module."""

    def __init__(self) -> None:
        self.flags: set[str] = set()

    def visit_Call(self, node: cst.Call) -> bool | None:
        if not _is_add_argument_call(node):
            return None
        for arg in node.args:
            if _is_flag_string(arg.value):
                self.flags.add(arg.value.evaluated_value)  # type: ignore[union-attr]
        return None


class _ShortFlagAdder(cst.CSTTransformer):
    """Insert ``"-x", `` before each long-only flag; track how many were added."""

    def __init__(
        self,
        used_flags: set[str],
        strategy: AliasStrategy = "first-letter",
        require_short: bool = False,
    ) -> None:
        self._used: set[str] = used_flags
        self._strategy: AliasStrategy = strategy
        self._require_short: bool = require_short
        self.added: int = 0
        self.new_aliases: list[str] = []

    def leave_Call(self, original: cst.Call, updated: cst.Call) -> cst.Call:
        if not _is_add_argument_call(updated):
            return updated

        flag_positions: list[tuple[int, str]] = []
        for i, arg in enumerate(updated.args):
            if _is_flag_string(arg.value):
                flag_positions.append((i, arg.value.evaluated_value))  # type: ignore[union-attr]

        longs = [(i, v) for i, v in flag_positions if v.startswith("--")]
        shorts = [(i, v) for i, v in flag_positions if not v.startswith("--")]

        if not longs:
            return updated
        # When require_short is True we only touch calls lacking any short flag.
        if shorts and self._require_short:
            return updated
        # Original behaviour: skip when the call already declares a short form.
        if shorts and not self._require_short:
            return updated

        new_args: list[cst.Arg] = list(updated.args)
        insertions: list[tuple[int, cst.Arg]] = []

        for i, long_value in longs:
            alias = _pick_alias(long_value, self._used, self._strategy)
            if alias is None:
                continue
            self._used.add(alias)
            self.new_aliases.append(alias)

            original_arg = updated.args[i]
            quote = '"'
            if isinstance(original_arg.value, cst.SimpleString):
                quote = original_arg.value.quote
                if len(quote) > 1:
                    quote = '"'
            new_arg = cst.Arg(
                value=cst.SimpleString(f"{quote}{alias}{quote}"),
                comma=original_arg.comma,
                whitespace_after_arg=original_arg.whitespace_after_arg,
            )
            insertions.append((i, new_arg))
            self.added += 1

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


def _iter_add_argument_calls_ast(tree: ast.AST) -> Iterable[ast.Call]:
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
    ast.parse(modified)
    cst.parse_module(modified)

    orig_flags = _extract_flags(original)
    mod_flags = _extract_flags(modified)
    missing = orig_flags - mod_flags
    if missing:
        raise ValueError(f"lost flags after transform: {sorted(missing)}")

    added = mod_flags - orig_flags
    for flag in added:
        if len(flag) != 2 or flag[0] != "-" or not flag[1].isalpha():
            raise ValueError(f"unexpected new flag: {flag!r}")

    if _count_add_argument_calls(original) != _count_add_argument_calls(modified):
        raise ValueError("add_argument call count changed")


# ---------------------------------------------------------------------------
# Core: process one file
# ---------------------------------------------------------------------------


def _process_file(path: str, opts: Options) -> FileResult:
    start = time.monotonic()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            source = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        return FileResult(
            path=path,
            status="error",
            error=str(exc),
            elapsed=time.monotonic() - start,
        )

    tree = _parse_ast(source)
    if tree is None or not _uses_argparse(tree):
        return FileResult(
            path=path,
            status="unchanged",
            elapsed=time.monotonic() - start,
        )

    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        return FileResult(
            path=path,
            status="error",
            error=f"libcst: {exc}",
            elapsed=time.monotonic() - start,
        )

    collector = _FlagCollector()
    module.visit(collector)

    adder = _ShortFlagAdder(
        collector.flags,
        strategy=opts.alias_strategy,
        require_short=opts.require_short,
    )
    try:
        modified_module = module.visit(adder)
    except Exception as exc:
        return FileResult(
            path=path,
            status="error",
            error=f"transform: {exc}",
            elapsed=time.monotonic() - start,
        )

    if adder.added == 0:
        return FileResult(
            path=path,
            status="unchanged",
            elapsed=time.monotonic() - start,
        )

    modified_source = modified_module.code

    try:
        _verify_change(source, modified_source)
    except Exception as exc:
        return FileResult(
            path=path,
            status="error",
            error=f"verify: {exc}",
            elapsed=time.monotonic() - start,
        )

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
            elapsed=time.monotonic() - start,
            new_aliases=list(adder.new_aliases),
        )

    try:
        if opts.backup:
            shutil.copy2(path, path + opts.backup_suffix)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(modified_source)
    except OSError as exc:
        return FileResult(
            path=path,
            status="error",
            error=f"write: {exc}",
            elapsed=time.monotonic() - start,
        )

    return FileResult(
        path=path,
        status="changed",
        added=adder.added,
        diff_text=diff_text,
        elapsed=time.monotonic() - start,
        new_aliases=list(adder.new_aliases),
    )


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
    use_default_excludes: bool = True,
    follow_symlinks: bool = False,
) -> Iterable[str]:
    self_abs = os.path.abspath(skip_self) if skip_self else None
    for dirpath, dirnames, filenames in os.walk(root, followlinks=follow_symlinks):
        filtered: list[str] = []
        for d in sorted(dirnames):
            if use_default_excludes and _matches_any(d, DEFAULT_EXCLUDE_PATTERNS):
                continue
            if _matches_any(os.path.join(dirpath, d), exclude):
                continue
            if _matches_any(d, exclude):
                continue
            filtered.append(d)
        dirnames[:] = filtered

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


def _colorize(text: str, color: str, *, enabled: bool, stream: TextIO = sys.stderr) -> str:
    if not enabled or os.environ.get("NO_COLOR") or not stream.isatty():
        return text
    return f"\033[{_COLORS.get(color, '0')}m{text}\033[0m"


def _report(result: FileResult, opts: Options) -> None:
    status = result.status
    color_enabled = opts.color and not opts.quiet

    if status == "error":
        prefix = _colorize("[error]", "red", enabled=color_enabled)
        print(f"{prefix}     {result.path}: {result.error}", file=sys.stderr)
        return

    if status == "unchanged":
        if opts.verbose and not opts.quiet:
            prefix = _colorize("[=]", "dim", enabled=color_enabled)
            print(f"{prefix}         {result.path}", file=sys.stderr)
        return

    if status == "skipped":
        if opts.verbose and not opts.quiet:
            prefix = _colorize("[.]", "dim", enabled=color_enabled)
            print(f"{prefix}         {result.path}", file=sys.stderr)
        return

    if opts.list_only:
        print(result.path)
        return

    if opts.diff:
        sys.stdout.write(result.diff_text)
        sys.stdout.flush()
        return

    if opts.quiet:
        return

    if status == "would_change":
        prefix = _colorize("[dry-run]", "yellow", enabled=color_enabled)
        print(f"{prefix}   {result.path}  (+{result.added} alias)", file=sys.stderr)
    elif status == "changed":
        prefix = _colorize("[updated]", "green", enabled=color_enabled)
        print(f"{prefix}   {result.path}  (+{result.added} alias)", file=sys.stderr)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    # NOTE: The only short flag reserved by argparse by default is ``-h``.
    # We deliberately avoid ``-h`` and any other commonly-reserved flags
    # (e.g. ``-V``, ``-B``) so scripts embedding this tool don't collide.
    ap = argparse.ArgumentParser(
        prog="add_short_flags.py",
        description="Add one-letter aliases to argparse long flags, in place.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        add_help=True,  # keeps -h, but we never *declare* a conflicting short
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
        help="write a copy before modifying each file",
    )
    ap.add_argument(
        "--backup-suffix",
        "-S",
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
        "-I",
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

    # ---- New features -----------------------------------------------------
    ap.add_argument(
        "--alias-strategy",
        choices=("first-letter", "sequential", "alphabetical"),
        default="first-letter",
        metavar="STRATEGY",
        help=("how to pick aliases: first-letter (default), sequential, or alphabetical"),
    )
    ap.add_argument(
        "--require-short",
        action="store_true",
        help="only process add_argument calls that lack a short flag",
    )
    ap.add_argument(
        "--no-default-excludes",
        action="store_true",
        help="do not apply built-in exclude patterns",
    )
    ap.add_argument(
        "--follow-symlinks",
        action="store_true",
        help="follow symlinked directories during the scan",
    )
    ap.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        metavar="WHEN",
        help="colorize output (auto|always|never; default: auto)",
    )
    ap.add_argument(
        "--report-json",
        metavar="FILE",
        default=None,
        help="write machine-readable JSON results to FILE",
    )
    ap.add_argument(
        "--no-summary",
        action="store_true",
        help="suppress the final summary line",
    )
    ap.add_argument(
        "--file-timeout",
        type=float,
        default=DEFAULT_FILE_TIMEOUT,
        metavar="SECONDS",
        help=f"per-file processing timeout hint (default: {DEFAULT_FILE_TIMEOUT})",
    )

    # Version: long-only to avoid clashing with a common `-V` short.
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
        futures: dict[concurrent.futures.Future[FileResult], str] = {
            executor.submit(_process_file, f, opts): f for f in files
        }
        try:
            for fut in concurrent.futures.as_completed(futures):
                try:
                    result = fut.result()
                except Exception as exc:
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


def _summarize(results: list[FileResult], opts: Options, elapsed: float) -> RunStats:
    stats = RunStats(total=len(results), elapsed=elapsed)
    for r in results:
        if r.status == "changed":
            stats.changed += 1
            stats.aliases += r.added
        elif r.status == "would_change":
            stats.would_change += 1
            stats.aliases += r.added
        elif r.status == "unchanged":
            stats.unchanged += 1
        elif r.status == "error":
            stats.errors += 1
        elif r.status == "skipped":
            stats.skipped += 1
    return stats


def _write_json_report(
    path: str,
    results: list[FileResult],
    stats: RunStats,
    opts: Options,
) -> None:
    payload: dict[str, Any] = {
        "version": __version__,
        "write": opts.write,
        "check": opts.check,
        "elapsed_seconds": round(stats.elapsed, 3),
        "stats": {
            "total": stats.total,
            "changed": stats.changed,
            "would_change": stats.would_change,
            "unchanged": stats.unchanged,
            "errors": stats.errors,
            "skipped": stats.skipped,
            "aliases": stats.aliases,
        },
        "files": [
            {
                "path": r.path,
                "status": r.status,
                "added": r.added,
                "new_aliases": r.new_aliases,
                "error": r.error,
                "elapsed_seconds": round(r.elapsed, 4),
            }
            for r in results
        ],
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")


def main(argv: list[str] | None = None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)

    if args.quiet and args.verbose:
        ap.error("--quiet and --verbose are mutually exclusive")
    if args.jobs < 0:
        ap.error("--jobs must be >= 0")
    if args.file_timeout <= 0:
        ap.error("--file-timeout must be > 0")
    if args.backup_suffix == "":
        ap.error("--backup-suffix must not be empty")

    if args.color == "always":
        color = True
    elif args.color == "never":
        color = False
    else:
        color = True  # auto: resolved per-stream in _colorize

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
        alias_strategy=args.alias_strategy,
        require_short=args.require_short,
        color=color,
        file_timeout=args.file_timeout,
    )

    include = args.include or list(DEFAULT_INCLUDE_PATTERNS)

    started = time.monotonic()
    files = list(
        _iter_python_files(
            args.path,
            include=include,
            exclude=args.exclude,
            skip_self=os.path.abspath(__file__),
            use_default_excludes=not args.no_default_excludes,
            follow_symlinks=args.follow_symlinks,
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

    elapsed = time.monotonic() - started
    stats = _summarize(results, opts, elapsed)

    n_changed = stats.changed + stats.would_change
    n_errors = stats.errors

    # ---- Optional JSON report --------------------------------------------
    if args.report_json:
        try:
            _write_json_report(args.report_json, results, stats, opts)
        except OSError as exc:
            print(f"[error] could not write JSON report: {exc}", file=sys.stderr)
            if not opts.ignore_errors:
                return 2

    # ---- Summary ---------------------------------------------------------
    if not args.quiet and not args.no_summary:
        verb = "modified" if write else "would modify"
        print(
            f"\nDone. {verb} {n_changed} file(s); {stats.unchanged} unchanged; {n_errors} error(s).",
            file=sys.stderr,
        )

    if args.stats and not args.quiet:
        verb = "added" if write else "pending"
        print(f"Total aliases {verb}: {stats.aliases}", file=sys.stderr)
        print(
            f"Scanned {stats.total} file(s) in {elapsed:.2f}s ({stats.total / max(elapsed, 1e-6):.1f} files/s)",
            file=sys.stderr,
        )

    # ---- Exit code -------------------------------------------------------
    if n_errors and not opts.ignore_errors:
        return 2
    if opts.check and n_changed > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
