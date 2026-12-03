#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import argparse
import ast
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypeAlias

from xxhash import xxh64_hexdigest

if TYPE_CHECKING:
    from collections.abc import Iterable

ProcessResult: TypeAlias = tuple[str, str | None, str | None]
ProcessingFailure: TypeAlias = tuple[str, str]

_HAS_TYPE_PARAMS: bool = sys.version_info >= (3, 12)
# Avoid process-spawn overhead on Termux for small file counts.
_PARALLEL_THRESHOLD: int = 32


@dataclass(slots=True)
class DuplicateGroup:
    digest: str
    paths: list[Path]


class SourceNormalizer(ast.NodeTransformer):
    @staticmethod
    def _without_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            return body[1:]
        return body

    def visit_Module(self, node: ast.Module) -> ast.Module:
        self.generic_visit(node)
        node.body = self._without_docstring(node.body)
        node.type_ignores.clear()
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.FunctionDef:
        node.returns = None
        node.type_comment = None
        if _HAS_TYPE_PARAMS:
            node.type_params = []
        self.generic_visit(node)
        node.body = self._without_docstring(node.body)
        return node

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AsyncFunctionDef:
        node.returns = None
        node.type_comment = None
        if _HAS_TYPE_PARAMS:
            node.type_params = []
        self.generic_visit(node)
        node.body = self._without_docstring(node.body)
        return node

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.ClassDef:
        if _HAS_TYPE_PARAMS:
            node.type_params = []
        self.generic_visit(node)
        node.body = self._without_docstring(node.body)
        return node

    def visit_arg(self, node: ast.arg) -> ast.arg:
        node.annotation = None
        node.type_comment = None
        return node

    def visit_Assign(self, node: ast.Assign) -> ast.Assign:
        node.type_comment = None
        self.generic_visit(node)
        return node

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST | None:
        if node.value is None:
            return None
        target = self.visit(node.target)
        value = self.visit(node.value)
        if target is None or value is None:
            return None
        return ast.Assign(targets=[target], value=value, type_comment=None)

    def visit_For(self, node: ast.For) -> ast.For:
        node.type_comment = None
        self.generic_visit(node)
        return node

    def visit_AsyncFor(self, node: ast.AsyncFor) -> ast.AsyncFor:
        node.type_comment = None
        self.generic_visit(node)
        return node

    def visit_With(self, node: ast.With) -> ast.With:
        node.type_comment = None
        self.generic_visit(node)
        return node

    def visit_AsyncWith(self, node: ast.AsyncWith) -> ast.AsyncWith:
        node.type_comment = None
        self.generic_visit(node)
        return node

    def visit_TypeAlias(self, node: ast.AST) -> None:
        return None


def normalize_file(path: Path) -> str:
    # ast.parse handles PEP 263 encoding cookies & BOM in C when given bytes,
    # avoiding the slower Python-level tokenize.open().
    source = path.read_bytes()
    tree = ast.parse(source, filename=str(path), mode="exec", type_comments=False)
    normalized_tree = SourceNormalizer().visit(tree)
    if not isinstance(normalized_tree, ast.Module):
        msg = f"Expected a module AST for {path}"
        raise TypeError(msg)
    return ast.dump(normalized_tree, annotate_fields=False, include_attributes=False)


def process_file(path_text: str) -> ProcessResult:
    try:
        normalized = normalize_file(Path(path_text))
        digest = xxh64_hexdigest(normalized.encode("utf-8"))
        return path_text, digest, None
    except Exception as error:
        return path_text, None, f"{type(error).__name__}: {error}"


def _iter_results(paths: list[Path], workers: int) -> Iterable[ProcessResult]:
    total = len(paths)
    path_strs = [str(p) for p in paths]

    if workers == 1 or total < _PARALLEL_THRESHOLD:
        for path_str in path_strs:
            yield process_file(path_str)
        return

    chunksize = max(1, min(64, total // (workers * 4)))
    with ProcessPoolExecutor(max_workers=workers) as executor:
        yield from executor.map(process_file, path_strs, chunksize=chunksize)


def process_files(
    paths: list[Path],
    workers: int | None,
    show_progress: bool,
) -> list[ProcessResult]:
    total = len(paths)
    if total == 0:
        return []

    available_workers = os.cpu_count() or 1
    worker_count = max(1, min(total, workers if workers is not None else available_workers))

    if not show_progress:
        return list(_iter_results(paths, worker_count))

    try:
        from rich.progress import (
            BarColumn,
            MofNCompleteColumn,
            Progress,
            SpinnerColumn,
            TextColumn,
            TimeRemainingColumn,
        )
    except ImportError:
        results: list[ProcessResult] = []
        step = max(1, total // 100)
        for i, res in enumerate(_iter_results(paths, worker_count), start=1):
            results.append(res)
            if i % step == 0 or i == total:
                print(
                    f"\rScanning: {i}/{total}",
                    end="",
                    file=sys.stderr,
                    flush=True,
                )
        print(file=sys.stderr)
        return results

    results = []
    # Lower refresh rate + transient bar keeps Termux rendering fast and clean.
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(bar_width=None),
        MofNCompleteColumn(),
        TimeRemainingColumn(),
        refresh_per_second=4,
        transient=True,
    ) as progress:
        task_id = progress.add_task("Scanning", total=total)
        batch = 0
        batch_size = max(1, min(16, total // 100))
        for res in _iter_results(paths, worker_count):
            results.append(res)
            batch += 1
            if batch >= batch_size:
                progress.advance(task_id, batch)
                batch = 0
        if batch:
            progress.advance(task_id, batch)

    return results


def identify_duplicates(
    results: list[ProcessResult],
) -> tuple[list[DuplicateGroup], list[ProcessingFailure]]:
    candidates: dict[str, list[Path]] = defaultdict(list)
    failures: list[ProcessingFailure] = []
    for path_text, digest, error in results:
        if error is not None:
            failures.append((path_text, error))
        elif digest is not None:
            candidates[digest].append(Path(path_text))

    duplicate_groups: list[DuplicateGroup] = []
    for digest, paths in sorted(candidates.items()):
        if len(paths) < 2:
            continue
        exact_matches: dict[str, list[Path]] = defaultdict(list)
        for path in sorted(paths, key=str):
            try:
                exact_matches[normalize_file(path)].append(path)
            except Exception as error:
                failures.append((str(path), f"{type(error).__name__}: {error}"))
        for matched_paths in exact_matches.values():
            if len(matched_paths) > 1:
                duplicate_groups.append(DuplicateGroup(digest, sorted(matched_paths, key=str)))

    duplicate_groups.sort(key=lambda group: str(group.paths[0]))
    failures.sort(key=lambda failure: failure[0])
    return duplicate_groups, failures


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Find Python files with identical normalized ASTs.")
    parser.add_argument(
        "roots",
        nargs="*",
        type=Path,
        default=[Path(".")],
        help="directories to scan (default: current directory)",
    )
    parser.add_argument(
        "-r",
        "--remove",
        action="store_true",
        help="remove duplicate files, keeping the first path in each group",
    )
    parser.add_argument(
        "--no-progress",
        dest="progress",
        action="store_false",
        default=True,
        help="disable the progress bar",
    )
    return parser.parse_args(argv)


def _print_failures(failures: list[ProcessingFailure]) -> None:
    for path, error in failures:
        print(f"Skipped {path}: {error}", file=sys.stderr)


def _report_duplicates(groups: list[DuplicateGroup], remove: bool) -> None:
    from dh import cprint

    if not groups:
        cprint("No duplicate files found.", color="green")
        return
    for index, group in enumerate(groups, start=1):
        cprint(f"Duplicate group {index}", color="cyan")
        for path in group.paths:
            cprint(f"  - {path}", color="yellow")
    if not remove:
        cprint("Re-run with -r to remove duplicates.", color="cyan")
        return
    deleted = 0
    for group in groups:
        keeper = group.paths[0]
        for duplicate in group.paths[1:]:
            try:
                duplicate.unlink()
                print(f"{duplicate} removed; kept {keeper}")
                deleted += 1
            except OSError as error:
                print(f"Failed to remove {duplicate}: {error}", file=sys.stderr)
    if deleted:
        cprint(f"{deleted} duplicate files removed.", color="cyan")
    else:
        cprint("No duplicate files were removed.", color="green")


def main(argv: list[str] | None = None) -> int:
    from dh import MAX_WORKERS, cprint, get_pyfiles

    args = _parse_args(argv)
    roots: list[Path] = []
    for raw_root in args.roots:
        root = raw_root.expanduser().resolve()
        if not root.is_dir():
            print(f"Not a directory: {root}", file=sys.stderr)
            return 2
        roots.append(root)

    file_set: set[Path] = set()
    for root in roots:
        for path in get_pyfiles(root):
            file_set.add(Path(path).resolve())
    files = sorted(file_set, key=str)
    if not files:
        cprint("No Python files found.", color="green")
        return 0

    results = process_files(files, MAX_WORKERS, args.progress)
    duplicate_groups, failures = identify_duplicates(results)
    if failures:
        _print_failures(failures)

    _report_duplicates(duplicate_groups, args.remove)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
