#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import argparse
import dataclasses
import difflib
import fnmatch
import json
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from typing import Any, Iterator

import libcst as cst
from dh import SKIP_DIRS

__version__: str = "0.2.0"
DEFAULT_INCLUDES: tuple[str, ...] = ("*.py",)
DEFAULT_BACKUP_SUFFIX: str = ".bak"
DEFAULT_FILE_TIMEOUT: float = 30.0
DEFAULT_DIFF_CONTEXT: int = 3
SUPPORTED_FRAMEWORKS: frozenset[str] = frozenset({"argparse", "click", "typer"})
OPTION_CALL_NAMES: frozenset[str] = frozenset({"add_argument", "option", "Option"})
ALIAS_STRATEGIES: tuple[str, ...] = ("first-letter", "sequential", "alphabetical")
ANSI_COLORS: dict[str, str] = {
    "green": "32",
    "yellow": "33",
    "red": "31",
    "cyan": "36",
    "dim": "2",
}


@dataclasses.dataclass(frozen=True)
class ScanOptions:
    write: bool = False
    backup: bool = False
    backup_suffix: str = DEFAULT_BACKUP_SUFFIX
    diff: bool = False
    diff_context: int = DEFAULT_DIFF_CONTEXT
    list_only: bool = False
    check: bool = False
    quiet: bool = False
    verbose: bool = False
    ignore_errors: bool = False
    fail_fast: bool = False
    alias_strategy: str = "first-letter"
    require_short: bool = False
    color: bool = True
    file_timeout: float = DEFAULT_FILE_TIMEOUT
    no_verify: bool = False


@dataclasses.dataclass
class FileResult:
    path: str
    status: str
    added: int = 0
    diff_text: str = ""
    error: str = ""
    elapsed: float = 0.0
    new_aliases: list[str] = dataclasses.field(default_factory=list)
    output_source: str = ""


@dataclasses.dataclass
class AggregateStats:
    total: int = 0
    changed: int = 0
    would_change: int = 0
    unchanged: int = 0
    errors: int = 0
    skipped: int = 0
    aliases: int = 0
    elapsed: float = 0.0


def _call_name(node: cst.Call) -> str | None:
    func = node.func
    if isinstance(func, cst.Attribute):
        return func.attr.value
    if isinstance(func, cst.Name):
        return func.value
    return None


def _is_option_call(node: cst.Call) -> bool:
    return _call_name(node) in OPTION_CALL_NAMES


def _is_typer_option_call(node: cst.Call) -> bool:
    return _call_name(node) == "Option"


def _flag_string_value(expr: cst.BaseExpression) -> str | None:
    if isinstance(expr, cst.SimpleString):
        val = expr.evaluated_value
        if isinstance(val, str) and val.startswith("-"):
            return val
    return None


def _pick_short_flag(long_flag: str, used: set[str], strategy: str = "first-letter") -> str | None:
    cleaned = long_flag.lstrip("-").replace("_", "-")
    letters = [ch for ch in cleaned if ch.isalpha()]
    if strategy == "alphabetical":
        for ch in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ":
            candidate = f"-{ch}"
            if candidate not in used:
                return candidate
        return None
    if strategy == "sequential":
        for ch in letters:
            for variant in (ch.lower(), ch.upper()):
                candidate = f"-{variant}"
                if candidate not in used:
                    return candidate
        return None
    # Default: "first-letter"
    if letters:
        first = letters[0]
        for variant in (first.lower(), first.upper()):
            candidate = f"-{variant}"
            if candidate not in used:
                return candidate
    for ch in letters[1:]:
        for variant in (ch.lower(), ch.upper()):
            candidate = f"-{variant}"
            if candidate not in used:
                return candidate
    return None


def _param_name_to_long_flag(param_name: str) -> str | None:
    stripped = param_name.strip("_")
    if not stripped or not stripped[0].isalpha():
        return None
    return "--" + stripped.replace("_", "-")


def _subscript_slice_nodes(sub: cst.Subscript) -> list[cst.BaseExpression]:
    items: list[cst.BaseExpression] = []
    for elem in sub.slice:
        if isinstance(elem.slice, cst.Index):
            items.append(elem.slice.value)
    return items


def _is_bool_annotation(param: cst.Param) -> bool:
    if param.annotation is None:
        return False
    ann: cst.BaseExpression = param.annotation.annotation
    if isinstance(ann, cst.Subscript) and isinstance(ann.value, cst.Name) and ann.value.value == "Annotated":
        args = _subscript_slice_nodes(ann)
        if not args:
            return False
        ann = args[0]
    if isinstance(ann, cst.Name):
        return ann.value == "bool"
    if isinstance(ann, cst.Subscript):
        return isinstance(ann.value, cst.Name) and ann.value.value in ("Optional", "Union")
    return False


class _UsedFlagCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.flags: set[str] = set()

    def visit_Call(self, node: cst.Call) -> None:
        if not _is_option_call(node):
            return
        for arg in node.args:
            flag = _flag_string_value(arg.value)
            if flag is not None:
                self.flags.add(flag)


class _ShortFlagTransformer(cst.CSTTransformer):
    def __init__(
        self,
        used_flags: set[str],
        strategy: str = "first-letter",
        require_short: bool = False,
    ) -> None:
        self._used = used_flags
        self._strategy = strategy
        self._require_short = require_short
        self.added = 0
        self.new_aliases: list[str] = []

    def leave_Call(self, original_node: cst.Call, updated_node: cst.Call) -> cst.BaseExpression:
        if not _is_option_call(updated_node):
            return updated_node
        flag_args: list[tuple[int, str]] = []
        for idx, arg in enumerate(updated_node.args):
            flag = _flag_string_value(arg.value)
            if flag is not None:
                flag_args.append((idx, flag))
        long_flags = [(idx, f) for idx, f in flag_args if f.startswith("--")]
        short_flags = [(idx, f) for idx, f in flag_args if not f.startswith("--")]
        if not long_flags or short_flags:
            return updated_node
        if self._require_short and short_flags:
            return updated_node
        new_args = list(updated_node.args)
        insertions: list[tuple[int, cst.Arg]] = []
        for idx, long_flag in long_flags:
            short = _pick_short_flag(long_flag, self._used, self._strategy)
            if short is None:
                continue
            self._used.add(short)
            self.new_aliases.append(short)
            orig_arg = updated_node.args[idx]
            quote = '"'
            if isinstance(orig_arg.value, cst.SimpleString):
                quote = orig_arg.value.quote
                if len(quote) > 1:
                    quote = '"'
            comma = orig_arg.comma if orig_arg.comma is not None else cst.MaybeSentinel.DEFAULT
            new_arg = cst.Arg(
                value=cst.SimpleString(f"{quote}{short}{quote}"),
                comma=comma,
                whitespace_after_arg=orig_arg.whitespace_after_arg,
            )
            insertions.append((idx, new_arg))
            self.added += 1
        for idx, new_arg in sorted(insertions, key=lambda item: item[0], reverse=True):
            new_args.insert(idx, new_arg)
        return updated_node.with_changes(args=new_args)

    def _find_flagless_typer_option(self, param: cst.Param) -> cst.Call | None:
        default = param.default
        if isinstance(default, cst.Call) and _is_typer_option_call(default):
            if not any(_flag_string_value(arg.value) is not None for arg in default.args):
                return default
        if param.annotation is not None:
            ann = param.annotation.annotation
            if isinstance(ann, cst.Subscript) and isinstance(ann.value, cst.Name) and ann.value.value == "Annotated":
                for sub_node in _subscript_slice_nodes(ann):
                    if isinstance(sub_node, cst.Call) and _is_typer_option_call(sub_node):
                        if not any(_flag_string_value(arg.value) is not None for arg in sub_node.args):
                            return sub_node
        return None

    def leave_Param(self, original_node: cst.Param, updated_node: cst.Param) -> cst.Param:
        opt_call = self._find_flagless_typer_option(updated_node)
        if opt_call is None:
            return updated_node
        long_flag = _param_name_to_long_flag(updated_node.name.value)
        if long_flag is None:
            return updated_node
        short_flag = _pick_short_flag(long_flag, self._used, self._strategy)
        if short_flag is None:
            return updated_node
        self._used.add(short_flag)
        self._used.add(long_flag)
        if _is_bool_annotation(updated_node):
            long_spec = f"{long_flag}/--no-{long_flag[2:]}"
        else:
            long_spec = long_flag
        args_list = list(opt_call.args)
        pos_count = 0
        for arg in args_list:
            if arg.keyword is not None or arg.star:
                break
            pos_count += 1
        if pos_count > 0 and args_list[pos_count - 1].comma is None:
            args_list[pos_count - 1] = args_list[pos_count - 1].with_changes(comma=cst.MaybeSentinel.DEFAULT)
        short_arg = cst.Arg(
            value=cst.SimpleString(f'"{short_flag}"'),
            comma=cst.MaybeSentinel.DEFAULT,
        )
        long_arg = cst.Arg(
            value=cst.SimpleString(f'"{long_spec}"'),
            comma=cst.MaybeSentinel.DEFAULT if pos_count < len(args_list) else None,
        )
        args_list[pos_count:pos_count] = [short_arg, long_arg]
        self.added += 2
        new_opt_call = opt_call.with_changes(args=args_list)
        if updated_node.default is opt_call:
            return updated_node.with_changes(default=new_opt_call)
        if updated_node.annotation is not None and isinstance(updated_node.annotation.annotation, cst.Subscript):
            outer_sub = updated_node.annotation.annotation
            new_slice = [
                elem.with_changes(slice=cst.Index(value=new_opt_call))
                if isinstance(elem.slice, cst.Index) and elem.slice.value is opt_call
                else elem
                for elem in outer_sub.slice
            ]
            new_outer_sub = outer_sub.with_changes(slice=new_slice)
            return updated_node.with_changes(annotation=updated_node.annotation.with_changes(annotation=new_outer_sub))
        return updated_node


def _uses_supported_cli(source: str) -> bool:
    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError:
        return False
    for stmt in module.body:
        if isinstance(stmt, cst.Import):
            for alias in stmt.names:
                if isinstance(alias, cst.ImportAlias):
                    root = alias.name.value.split(".", 1)[0]
                    if root in SUPPORTED_FRAMEWORKS:
                        return True
        elif isinstance(stmt, cst.ImportFrom) and stmt.module is not None:
            root = stmt.module.value.split(".", 1)[0]
            if root in SUPPORTED_FRAMEWORKS:
                return True
    return False


def _is_short_flag(flag: str) -> bool:
    return len(flag) == 2 and flag[0] == "-" and flag[1].isalpha()


def _extract_declared_flags(source: str) -> set[str]:
    try:
        mod = cst.parse_module(source)
    except cst.ParserSyntaxError:
        return set()
    collector = _UsedFlagCollector()
    mod.visit(collector)
    return collector.flags


def _extract_param_names(source: str) -> set[str]:
    try:
        mod = cst.parse_module(source)
    except cst.ParserSyntaxError:
        return set()
    names: set[str] = set()

    class ParamVisitor(cst.CSTVisitor):
        def visit_Param(self, node: cst.Param) -> None:
            names.add(node.name.value)

    mod.visit(ParamVisitor())
    return names


def _verify_transform(original_src: str, transformed_src: str) -> None:
    cst.parse_module(transformed_src)
    orig_flags = _extract_declared_flags(original_src)
    new_flags = _extract_declared_flags(transformed_src)
    lost = orig_flags - new_flags
    if lost:
        raise ValueError(f"lost flags after transform: {sorted(lost)}")
    added_flags = new_flags - orig_flags
    if added_flags:
        param_longs = {_param_name_to_long_flag(p) for p in _extract_param_names(transformed_src)} - {None}
        for flag in sorted(added_flags):
            if _is_short_flag(flag):
                continue
            head, sep, tail = flag.partition("/")
            if sep and tail != f"--no-{head[2:]}":
                raise ValueError(f"unexpected new flag: {flag!r}")
            if head.startswith("--") and head in param_longs:
                continue
            raise ValueError(f"unexpected new flag: {flag!r}")


def process_source(
    source: str,
    path: str,
    opts: ScanOptions,
    *,
    capture_output: bool = False,
    start: float | None = None,
) -> FileResult:
    if start is None:
        start = time.monotonic()
    if not _uses_supported_cli(source):
        return FileResult(path=path, status="unchanged", elapsed=time.monotonic() - start)
    try:
        tree = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        return FileResult(
            path=path,
            status="error",
            error=f"libcst: {exc}",
            elapsed=time.monotonic() - start,
        )
    collector = _UsedFlagCollector()
    tree.visit(collector)
    transformer = _ShortFlagTransformer(
        used_flags=collector.flags,
        strategy=opts.alias_strategy,
        require_short=opts.require_short,
    )
    try:
        updated_tree = tree.visit(transformer)
    except Exception as exc:
        return FileResult(
            path=path,
            status="error",
            error=f"transform: {exc}",
            elapsed=time.monotonic() - start,
        )
    if transformer.added == 0:
        return FileResult(path=path, status="unchanged", elapsed=time.monotonic() - start)
    updated_source = updated_tree.code
    if not opts.no_verify:
        try:
            _verify_transform(source, updated_source)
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
                updated_source.splitlines(keepends=True),
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
                n=opts.diff_context,
            )
        )
    captured = updated_source if capture_output else ""
    if not opts.write:
        return FileResult(
            path=path,
            status="would_change",
            added=transformer.added,
            diff_text=diff_text,
            elapsed=time.monotonic() - start,
            new_aliases=list(transformer.new_aliases),
            output_source=captured,
        )
    try:
        if opts.backup:
            shutil.copy2(path, path + opts.backup_suffix)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(updated_source)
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
        added=transformer.added,
        diff_text=diff_text,
        elapsed=time.monotonic() - start,
        new_aliases=list(transformer.new_aliases),
        output_source=captured,
    )


def process_file(path: str, opts: ScanOptions) -> FileResult:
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
    return process_source(source, path, opts, start=start)


def _matches_any(name: str, patterns: list[str] | tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(name, pat) for pat in patterns)


def iter_python_files(
    root: str,
    includes: list[str] | tuple[str, ...],
    excludes: list[str] | tuple[str, ...],
    *,
    exclude_dirs: list[str] | tuple[str, ...] = (),
    self_path: str | None = None,
    use_default_excludes: bool = True,
    follow_symlinks: bool = False,
    max_depth: int | None = None,
) -> Iterator[str]:
    abs_self = os.path.abspath(self_path) if self_path else None
    default_ex = SKIP_DIRS if use_default_excludes else ()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=follow_symlinks):
        if max_depth is not None:
            rel = os.path.relpath(dirpath, root)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            if depth > max_depth:
                dirnames[:] = []
                continue
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            full_d = os.path.join(dirpath, d)
            if _matches_any(d, default_ex):
                continue
            if _matches_any(d, exclude_dirs) or _matches_any(full_d, exclude_dirs):
                continue
            if _matches_any(d, excludes) or _matches_any(full_d, excludes):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            if not _matches_any(fname, includes):
                continue
            full_path = os.path.join(dirpath, fname)
            if abs_self and os.path.abspath(full_path) == abs_self:
                continue
            if _matches_any(fname, excludes) or _matches_any(full_path, excludes):
                continue
            yield full_path


def iter_input_paths(
    paths: list[str],
    includes: list[str] | tuple[str, ...],
    excludes: list[str] | tuple[str, ...],
    *,
    exclude_dirs: list[str] | tuple[str, ...] = (),
    self_path: str | None = None,
    use_default_excludes: bool = True,
    follow_symlinks: bool = False,
    max_depth: int | None = None,
    warn: bool = True,
) -> Iterator[str]:
    seen: set[str] = set()
    abs_self = os.path.abspath(self_path) if self_path else None
    for path in paths:
        if os.path.isfile(path):
            abs_path = os.path.abspath(path)
            if abs_self and abs_path == abs_self:
                continue
            fname = os.path.basename(path)
            if not _matches_any(fname, includes):
                continue
            if _matches_any(fname, excludes) or _matches_any(path, excludes):
                continue
            if abs_path not in seen:
                seen.add(abs_path)
                yield path
        elif os.path.isdir(path):
            for found in iter_python_files(
                path,
                includes,
                excludes,
                exclude_dirs=exclude_dirs,
                self_path=self_path,
                use_default_excludes=use_default_excludes,
                follow_symlinks=follow_symlinks,
                max_depth=max_depth,
            ):
                abs_f = os.path.abspath(found)
                if abs_f not in seen:
                    seen.add(abs_f)
                    yield found
        elif warn:
            print(f"[warning] path does not exist: {path}", file=sys.stderr)


def _colorize(text: str, color: str, *, enabled: bool, stream: Any = sys.stderr) -> str:
    if not enabled or os.environ.get("NO_COLOR") or not getattr(stream, "isatty", lambda: False)():
        return text
    code = ANSI_COLORS.get(color, "0")
    return f"\x1b[{code}m{text}\x1b[0m"


def report_result(result: FileResult, opts: ScanOptions) -> None:
    use_color = opts.color and not opts.quiet
    status = result.status
    if status == "error":
        badge = _colorize("[error]", "red", enabled=use_color, stream=sys.stderr)
        print(f"{badge}     {result.path}: {result.error}", file=sys.stderr)
        return
    if status == "unchanged":
        if opts.verbose and not opts.quiet:
            badge = _colorize("[=]", "dim", enabled=use_color, stream=sys.stderr)
            print(f"{badge}         {result.path}", file=sys.stderr)
        return
    if status == "skipped":
        if opts.verbose and not opts.quiet:
            badge = _colorize("[.]", "dim", enabled=use_color, stream=sys.stderr)
            print(f"{badge}         {result.path}", file=sys.stderr)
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
        badge = _colorize("[dry-run]", "yellow", enabled=use_color, stream=sys.stderr)
        print(f"{badge}   {result.path}  (+{result.added} alias)", file=sys.stderr)
    elif status == "changed":
        badge = _colorize("[updated]", "green", enabled=use_color, stream=sys.stderr)
        print(f"{badge}   {result.path}  (+{result.added} alias)", file=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="add_short_flags.py",
        description=(
            "Add one-letter short flag aliases to argparse, click, and typer CLI definitions in place. "
            "Accepts one or more file or directory paths; if none are given, the current directory is scanned."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "paths",
        nargs="*",
        metavar="PATH",
        help="files or directories to scan (default: current directory when no paths are given)",
    )
    parser.add_argument(
        "--path",
        "-p",
        action="append",
        default=None,
        metavar="PATH",
        help="additional path to scan (repeatable; combined with positional PATHs)",
    )
    parser.add_argument("--backup", "-b", action="store_true", help="write a backup copy before modifying each file")
    parser.add_argument(
        "--backup-suffix",
        "-S",
        default=DEFAULT_BACKUP_SUFFIX,
        metavar="SUFFIX",
        help=f"suffix for backups (default: {DEFAULT_BACKUP_SUFFIX})",
    )
    parser.add_argument("--diff", "-d", action="store_true", help="print a unified diff for each proposed change")
    parser.add_argument(
        "--diff-context",
        "-C",
        type=int,
        default=DEFAULT_DIFF_CONTEXT,
        metavar="N",
        help=f"lines of context in unified diffs (default: {DEFAULT_DIFF_CONTEXT})",
    )
    parser.add_argument("--write", "-w", action="store_true", help="modify files in place (default is dry-run)")
    parser.add_argument("--dry-run", "-r", action="store_true", help="never modify anything (overrides --write)")
    parser.add_argument(
        "--check", "-c", action="store_true", help="CI mode: exit 1 if any file would change; implies --dry-run"
    )
    parser.add_argument("--list", "-l", action="store_true", help="print only the paths that would change")
    parser.add_argument(
        "--exclude",
        "-e",
        action="append",
        default=[],
        metavar="GLOB",
        help="exclude files/dirs matching GLOB (repeatable)",
    )
    parser.add_argument(
        "--exclude-dir",
        action="append",
        default=[],
        metavar="GLOB",
        help="exclude only directories matching GLOB (repeatable)",
    )
    parser.add_argument(
        "--include",
        "-I",
        action="append",
        default=[],
        metavar="GLOB",
        help="include only file names matching GLOB (default: *.py)",
    )
    parser.add_argument(
        "--ext",
        "-E",
        action="append",
        default=[],
        metavar="EXT",
        help="include file extensions, comma-separated (e.g. py,pyi or .py,.pyi); combined with --include",
    )
    parser.add_argument(
        "--jobs", "-j", type=int, default=0, metavar="N", help="number of parallel workers (default: CPU count)"
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=0,
        metavar="N",
        help="process at most N files (0 = no limit)",
    )
    parser.add_argument(
        "--depth",
        type=int,
        default=None,
        metavar="N",
        help="maximum directory recursion depth (default: unlimited)",
    )
    parser.add_argument("--quiet", "-q", action="store_true", help="suppress non-error output")
    parser.add_argument("--verbose", "-v", action="store_true", help="also report unchanged and skipped files")
    parser.add_argument("--ignore-errors", "-i", action="store_true", help="don't exit non-zero on per-file errors")
    parser.add_argument("--fail-fast", "-f", action="store_true", help="stop after the first per-file error")
    parser.add_argument("--stats", "-s", action="store_true", help="print aggregate statistics at the end")
    parser.add_argument(
        "--alias-strategy",
        choices=ALIAS_STRATEGIES,
        default="first-letter",
        metavar="STRATEGY",
        help="how to pick aliases: first-letter (default), sequential, or alphabetical",
    )
    parser.add_argument("--require-short", action="store_true", help="only process option calls that lack a short flag")
    parser.add_argument("--no-verify", action="store_true", help="skip post-transform verification")
    parser.add_argument("--no-default-excludes", action="store_true", help="do not apply built-in exclude patterns")
    parser.add_argument("--follow-symlinks", action="store_true", help="follow symlinked directories during the scan")
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        metavar="WHEN",
        help="colorize output (auto|always|never; default: auto)",
    )
    parser.add_argument("--no-color", action="store_true", help="shortcut for --color=never")
    parser.add_argument(
        "--stdin",
        action="store_true",
        help="read a single source from stdin and print the transformed result to stdout",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="with exactly one matching input file, print the transformed result to stdout instead of writing",
    )
    parser.add_argument(
        "--report-json", metavar="FILE", default=None, help="write machine-readable JSON results to FILE"
    )
    parser.add_argument("--no-summary", action="store_true", help="suppress the final summary line")
    parser.add_argument(
        "--file-timeout",
        type=float,
        default=DEFAULT_FILE_TIMEOUT,
        metavar="SECONDS",
        help=f"per-file processing timeout hint (default: {DEFAULT_FILE_TIMEOUT})",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _run_sequential(files: list[str], opts: ScanOptions) -> list[FileResult]:
    results: list[FileResult] = []
    for path in files:
        res = process_file(path, opts)
        results.append(res)
        report_result(res, opts)
        if res.status == "error" and opts.fail_fast:
            break
    return results


def _run_parallel(files: list[str], opts: ScanOptions, workers: int) -> list[FileResult]:
    results: list[FileResult] = []
    executor = ProcessPoolExecutor(max_workers=workers)
    try:
        futures = {executor.submit(process_file, path, opts): path for path in files}
        try:
            for fut in as_completed(futures):
                try:
                    res = fut.result()
                except Exception as exc:
                    res = FileResult(path=futures[fut], status="error", error=str(exc))
                results.append(res)
                report_result(res, opts)
                if res.status == "error" and opts.fail_fast:
                    for pending in futures:
                        pending.cancel()
                    break
        finally:
            executor.shutdown(wait=True)
    except KeyboardInterrupt:
        executor.shutdown(wait=False, cancel_futures=True)
        raise
    return results


def _aggregate(results: list[FileResult], elapsed: float) -> AggregateStats:
    stats = AggregateStats(total=len(results), elapsed=elapsed)
    for res in results:
        if res.status == "changed":
            stats.changed += 1
            stats.aliases += res.added
        elif res.status == "would_change":
            stats.would_change += 1
            stats.aliases += res.added
        elif res.status == "unchanged":
            stats.unchanged += 1
        elif res.status == "error":
            stats.errors += 1
        elif res.status == "skipped":
            stats.skipped += 1
    return stats


def _write_json_report(report_path: str, results: list[FileResult], stats: AggregateStats, opts: ScanOptions) -> None:
    payload = {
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
    with open(report_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")


def _expand_exts(ext_args: list[str]) -> list[str]:
    out: list[str] = []
    for chunk in ext_args:
        for piece in chunk.split(","):
            piece = piece.strip()
            if not piece:
                continue
            if not piece.startswith("."):
                piece = "." + piece
            out.append("*" + piece)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.quiet and args.verbose:
        parser.error("--quiet and --verbose are mutually exclusive")
    if args.jobs < 0:
        parser.error("--jobs must be >= 0")
    if args.file_timeout <= 0:
        parser.error("--file-timeout must be > 0")
    if args.diff_context < 0:
        parser.error("--diff-context must be >= 0")
    if args.max_files < 0:
        parser.error("--max-files must be >= 0")
    if args.depth is not None and args.depth < 0:
        parser.error("--depth must be >= 0")
    if args.backup_suffix == "":
        parser.error("--backup-suffix must not be empty")

    if args.no_color:
        color_enabled = False
    elif args.color == "always":
        color_enabled = True
    elif args.color == "never":
        color_enabled = False
    else:
        color_enabled = True

    effective_write = bool(args.write and not args.dry_run and not args.check)

    opts = ScanOptions(
        write=effective_write,
        backup=args.backup,
        backup_suffix=args.backup_suffix,
        diff=args.diff,
        diff_context=args.diff_context,
        list_only=args.list,
        check=args.check,
        quiet=args.quiet,
        verbose=args.verbose,
        ignore_errors=args.ignore_errors,
        fail_fast=args.fail_fast,
        alias_strategy=args.alias_strategy,
        require_short=args.require_short,
        color=color_enabled,
        file_timeout=args.file_timeout,
        no_verify=args.no_verify,
    )

    # ---------------------------------------------------------------
    # --stdin mode: read source from stdin, write transformed to stdout
    # ---------------------------------------------------------------
    if args.stdin:
        if args.paths or args.path:
            parser.error("--stdin cannot be combined with positional PATHs or --path")
        if args.stdout:
            # --stdin already implies stdout-style output.
            pass
        if args.backup:
            parser.error("--stdin cannot be combined with --backup")
        if args.write:
            parser.error("--stdin cannot be combined with --write")
        if args.list:
            parser.error("--stdin cannot be combined with --list")
        if args.report_json:
            parser.error("--stdin cannot be combined with --report-json")
        if args.stats:
            parser.error("--stdin cannot be combined with --stats")
        if sys.stdin.isatty():
            parser.error("--stdin requires piped input (stdin is a tty)")

        source = sys.stdin.read()
        stdin_opts = dataclasses.replace(opts, write=False)
        res = process_source(source, "<stdin>", stdin_opts, capture_output=True)
        if res.status == "error":
            print(f"[error] {res.error}", file=sys.stderr)
            return 2
        if res.status == "would_change":
            if opts.diff and res.diff_text:
                sys.stderr.write(res.diff_text)
            sys.stdout.write(res.output_source)
            if opts.check:
                return 1
        else:
            sys.stdout.write(source)
        return 0

    # ---------------------------------------------------------------
    # Combine positional paths and --path (both optional, default ".")
    # ---------------------------------------------------------------
    input_paths: list[str] = []
    if args.path:
        input_paths.extend(args.path)
    if args.paths:
        input_paths.extend(args.paths)
    if not input_paths:
        input_paths = ["."]

    includes: list[str] = list(args.include) if args.include else []
    if args.ext:
        includes.extend(_expand_exts(args.ext))
    if not includes:
        includes = list(DEFAULT_INCLUDES)

    t0 = time.monotonic()
    files = list(
        iter_input_paths(
            input_paths,
            includes=includes,
            excludes=args.exclude,
            exclude_dirs=args.exclude_dir,
            self_path=os.path.abspath(__file__),
            use_default_excludes=not args.no_default_excludes,
            follow_symlinks=args.follow_symlinks,
            max_depth=args.depth,
        )
    )

    if args.max_files > 0 and len(files) > args.max_files:
        if not args.quiet:
            print(
                f"[info] limiting to {args.max_files} of {len(files)} matching file(s)",
                file=sys.stderr,
            )
        files = files[: args.max_files]

    if not files:
        if not args.quiet:
            print("No matching Python files found.", file=sys.stderr)
        return 0

    # ---------------------------------------------------------------
    # --stdout mode: exactly one file, write transformed source to stdout
    # ---------------------------------------------------------------
    if args.stdout:
        if args.write:
            parser.error("--stdout cannot be combined with --write")
        if args.backup:
            parser.error("--stdout cannot be combined with --backup")
        if args.list:
            parser.error("--stdout cannot be combined with --list")
        if args.report_json:
            parser.error("--stdout cannot be combined with --report-json")
        if len(files) != 1:
            parser.error(f"--stdout requires exactly one matching file; found {len(files)}")
        file_path = files[0]
        try:
            with open(file_path, "r", encoding="utf-8") as fh:
                source = fh.read()
        except (OSError, UnicodeDecodeError) as exc:
            print(f"[error] {file_path}: {exc}", file=sys.stderr)
            return 2
        stdout_opts = dataclasses.replace(opts, write=False)
        res = process_source(source, file_path, stdout_opts, capture_output=True)
        if res.status == "error":
            print(f"[error] {file_path}: {res.error}", file=sys.stderr)
            return 2
        if res.status == "would_change":
            if opts.diff and res.diff_text:
                sys.stderr.write(res.diff_text)
            sys.stdout.write(res.output_source)
            if opts.check:
                return 1
        else:
            sys.stdout.write(source)
        return 0

    workers = args.jobs if args.jobs > 0 else (os.cpu_count() or 1)
    try:
        if workers <= 1 or len(files) == 1:
            results = _run_sequential(files, opts)
        else:
            results = _run_parallel(files, opts, workers)
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130

    elapsed = time.monotonic() - t0
    stats = _aggregate(results, elapsed)
    modified_count = stats.changed + stats.would_change
    error_count = stats.errors

    if args.report_json:
        try:
            _write_json_report(args.report_json, results, stats, opts)
        except OSError as exc:
            print(f"[error] could not write JSON report: {exc}", file=sys.stderr)
            if not opts.ignore_errors:
                return 2

    if not args.quiet and not args.no_summary:
        verb = "modified" if effective_write else "would modify"
        print(
            f"\nDone. {verb} {modified_count} file(s); {stats.unchanged} unchanged; {error_count} error(s).",
            file=sys.stderr,
        )
    if args.stats and not args.quiet:
        noun = "added" if effective_write else "pending"
        print(f"Total aliases {noun}: {stats.aliases}", file=sys.stderr)
        print(
            f"Scanned {stats.total} file(s) in {elapsed:.2f}s ({stats.total / max(elapsed, 1e-6):.1f} files/s)",
            file=sys.stderr,
        )

    if error_count and not opts.ignore_errors:
        return 2
    if opts.check and modified_count > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
