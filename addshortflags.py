#!/data/data/com.termux/files/usr/bin/env python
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
except ImportError:
    sys.stderr.write("error: libcst is required. Install with: pip install libcst\n")
    raise SystemExit(2)
__version__: str = "2.1.0"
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
CLI_LIBRARIES: frozenset[str] = frozenset({"argparse", "click", "typer"})
FLAG_DECL_NAMES: frozenset[str] = frozenset({"add_argument", "option", "Option"})
Status = Literal["unchanged", "would_change", "changed", "error", "skipped"]


@dataclass(frozen=True)
class Options:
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
    path: str
    status: Status
    added: int = 0
    diff_text: str = ""
    error: str = ""


def _is_flag_decl_call(node: cst.Call) -> bool:
    fn = node.func
    if isinstance(fn, cst.Attribute):
        return fn.attr.value in FLAG_DECL_NAMES
    if isinstance(fn, cst.Name):
        return fn.value in FLAG_DECL_NAMES
    return False


def _is_typer_option_call(node: cst.Call) -> bool:
    fn = node.func
    if isinstance(fn, cst.Attribute):
        return fn.attr.value == "Option"
    if isinstance(fn, cst.Name):
        return fn.value == "Option"
    return False


def _is_flag_string(expr: cst.BaseExpression) -> bool:
    if not isinstance(expr, cst.SimpleString):
        return False
    value = expr.evaluated_value
    return isinstance(value, str) and value.startswith("-")


def _pick_alias(long_name: str, used: set[str]) -> str | None:
    base = long_name.lstrip("-").replace("_", "-")
    for ch in base:
        if not ch.isalpha():
            continue
        for candidate_letter in (ch.lower(), ch.upper()):
            candidate = "-" + candidate_letter
            if candidate not in used:
                return candidate
    return None


def _long_from_param_name(name: str) -> str | None:
    cleaned = name.strip("_")
    if not cleaned or not cleaned[0].isalpha():
        return None
    return "--" + cleaned.replace("_", "-")


def _annotated_elements(sub: cst.Subscript) -> list[cst.BaseExpression]:
    out: list[cst.BaseExpression] = []
    for elem in sub.slice:
        if isinstance(elem.slice, cst.Index):
            out.append(elem.slice.value)
    return out


def _annotation_is_boolish(annotation: cst.Annotation | None) -> bool:
    if annotation is None:
        return False
    inner = annotation.annotation
    if isinstance(inner, cst.Subscript) and isinstance(inner.value, cst.Name) and inner.value.value == "Annotated":
        elements = _annotated_elements(inner)
        if not elements:
            return False
        inner = elements[0]
    if isinstance(inner, cst.Name):
        return inner.value == "bool"
    if isinstance(inner, cst.Subscript):
        return isinstance(inner.value, cst.Name) and inner.value.value in (
            "Optional",
            "Union",
        )
    return False


class _FlagCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.flags: set[str] = set()

    def visit_Call(self, node: cst.Call) -> None:
        if not _is_flag_decl_call(node):
            return
        for arg in node.args:
            if _is_flag_string(arg.value):
                self.flags.add(arg.value.evaluated_value)


class _ShortFlagAdder(cst.CSTTransformer):
    def __init__(self, used_flags: set[str]) -> None:
        self._used: set[str] = used_flags
        self.added: int = 0

    def leave_Call(self, original: cst.Call, updated: cst.Call) -> cst.Call:
        if not _is_flag_decl_call(updated):
            return updated
        flag_positions: list[tuple[int, str]] = []
        for i, arg in enumerate(updated.args):
            if _is_flag_string(arg.value):
                flag_positions.append((i, arg.value.evaluated_value))
        longs = [(i, v) for i, v in flag_positions if v.startswith("--")]
        shorts = [(i, v) for i, v in flag_positions if not v.startswith("--")]
        if not longs or shorts:
            return updated
        new_args: list[cst.Arg] = list(updated.args)
        insertions: list[tuple[int, cst.Arg]] = []
        for i, long_value in longs:
            alias = _pick_alias(long_value, self._used)
            if alias is None:
                continue
            self._used.add(alias)
            original_arg = updated.args[i]
            quote = original_arg.value.quote
            if len(quote) > 1:
                quote = '"'
            comma = original_arg.comma
            if comma is None:
                comma = cst.MaybeSentinel.DEFAULT
            new_arg = cst.Arg(
                value=cst.SimpleString(f"{quote}{alias}{quote}"),
                comma=comma,
                whitespace_after_arg=original_arg.whitespace_after_arg,
            )
            insertions.append((i, new_arg))
            self.added += 1
        for i, new_arg in sorted(insertions, key=lambda x: x[0], reverse=True):
            new_args.insert(i, new_arg)
        return updated.with_changes(args=new_args)

    def _flagless_typer_option(self, param: cst.Param) -> cst.Call | None:
        default = param.default
        if isinstance(default, cst.Call) and _is_typer_option_call(default):
            if not any(_is_flag_string(a.value) for a in default.args):
                return default
        ann = param.annotation
        if ann is not None:
            inner = ann.annotation
            if (
                isinstance(inner, cst.Subscript)
                and isinstance(inner.value, cst.Name)
                and inner.value.value == "Annotated"
            ):
                for value in _annotated_elements(inner):
                    if isinstance(value, cst.Call) and _is_typer_option_call(value):
                        if not any(_is_flag_string(a.value) for a in value.args):
                            return value
        return None

    def leave_Param(self, original: cst.Param, updated: cst.Param) -> cst.Param:
        call = self._flagless_typer_option(updated)
        if call is None:
            return updated
        long_flag = _long_from_param_name(updated.name.value)
        if long_flag is None:
            return updated
        alias = _pick_alias(long_flag, self._used)
        if alias is None:
            return updated
        self._used.add(alias)
        self._used.add(long_flag)
        if _annotation_is_boolish(updated.annotation):
            long_decl = f"{long_flag}/--no-{long_flag[2:]}"
        else:
            long_decl = long_flag
        args = list(call.args)
        insert_at = 0
        for arg in args:
            if arg.keyword is not None or arg.star:
                break
            insert_at += 1
        if insert_at > 0 and args[insert_at - 1].comma is None:
            args[insert_at - 1] = args[insert_at - 1].with_changes(comma=cst.MaybeSentinel.DEFAULT)
        alias_arg = cst.Arg(
            value=cst.SimpleString(f'"{alias}"'),
            comma=cst.MaybeSentinel.DEFAULT,
        )
        long_arg = cst.Arg(
            value=cst.SimpleString(f'"{long_decl}"'),
            comma=cst.MaybeSentinel.DEFAULT if insert_at < len(args) else None,
        )
        args[insert_at:insert_at] = [alias_arg, long_arg]
        self.added += 2
        new_call = call.with_changes(args=args)
        if updated.default is call:
            return updated.with_changes(default=new_call)
        ann = updated.annotation.annotation
        new_slice = [
            elem.with_changes(slice=cst.Index(value=new_call))
            if isinstance(elem.slice, cst.Index) and elem.slice.value is call
            else elem
            for elem in ann.slice
        ]
        new_ann = ann.with_changes(slice=new_slice)
        return updated.with_changes(annotation=updated.annotation.with_changes(annotation=new_ann))


def _parse_ast(source: str) -> ast.Module | None:
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def _uses_cli_lib(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name.split(".", 1)[0] in CLI_LIBRARIES for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".", 1)[0] in CLI_LIBRARIES:
                return True
    return False


def _iter_flag_decl_calls_ast(tree: ast.AST) -> Iterable[ast.Call]:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if isinstance(fn, ast.Attribute) and fn.attr in FLAG_DECL_NAMES:
            yield node
        elif isinstance(fn, ast.Name) and fn.id in FLAG_DECL_NAMES:
            yield node


def _extract_flags(source: str) -> set[str]:
    tree = _parse_ast(source)
    if tree is None:
        return set()
    flags: set[str] = set()
    for call in _iter_flag_decl_calls_ast(tree):
        for arg in call.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("-"):
                flags.add(arg.value)
    return flags


def _count_flag_decl_calls(source: str) -> int:
    tree = _parse_ast(source)
    if tree is None:
        return -1
    return sum(1 for _ in _iter_flag_decl_calls_ast(tree))


def _collect_param_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            a = node.args
            for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg):
                if arg is not None:
                    names.add(arg.arg)
    return names


def _is_short_flag(flag: str) -> bool:
    return len(flag) == 2 and flag[0] == "-" and flag[1].isalpha()


def _verify_change(original: str, modified: str) -> None:
    ast.parse(modified)
    cst.parse_module(modified)
    orig_flags = _extract_flags(original)
    mod_flags = _extract_flags(modified)
    missing = orig_flags - mod_flags
    if missing:
        raise ValueError(f"lost flags after transform: {sorted(missing)}")
    added = mod_flags - orig_flags
    if added:
        param_longs = {_long_from_param_name(n) for n in _collect_param_names(ast.parse(modified))} - {None}
        for flag in sorted(added):
            if _is_short_flag(flag):
                continue
            base, slash, negative = flag.partition("/")
            if slash and negative != "--no-" + base[2:]:
                raise ValueError(f"unexpected new flag: {flag!r}")
            if base.startswith("--") and base in param_longs:
                continue
            raise ValueError(f"unexpected new flag: {flag!r}")
    if _count_flag_decl_calls(original) != _count_flag_decl_calls(modified):
        raise ValueError("flag-decl call count changed")


def _process_file(path: str, opts: Options) -> FileResult:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            source = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        return FileResult(path=path, status="error", error=str(exc))
    tree = _parse_ast(source)
    if tree is None or not _uses_cli_lib(tree):
        return FileResult(path=path, status="unchanged")
    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        return FileResult(path=path, status="error", error=f"libcst: {exc}")
    collector = _FlagCollector()
    module.visit(collector)
    adder = _ShortFlagAdder(collector.flags)
    try:
        modified_module = module.visit(adder)
    except Exception as exc:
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


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="add_short_flags.py",
        description=("Add one-letter aliases to long flags in argparse, click and typer scripts, in place."),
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


def main(argv: list[str] | None = None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)
    if args.quiet and args.verbose:
        ap.error("--quiet and --verbose are mutually exclusive")
    if args.jobs < 0:
        ap.error("--jobs must be >= 0")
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
    if n_errors and not opts.ignore_errors:
        return 2
    if opts.check and n_changed > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
