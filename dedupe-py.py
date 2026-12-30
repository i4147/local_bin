#!/data/data/com.termux/files/usr/bin/env python

"""
Find duplicated Python definitions and optionally strip them.

"""

from __future__ import annotations
import argparse
import ast
import collections
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any, Final, cast

from dh import MAX_WORKERS, atomic_write
from loguru import logger
from rich.console import Console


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


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

REPEATED_JSON_PATH: Final[Path] = Path("repeated.json")
DEFAULT_MIN_FILES: Final[int] = 3
REPORT_ROW_LIMIT: Final[int] = 50
DefinitionKey = tuple[str, str, str]
DefinitionsMap = collections.defaultdict[DefinitionKey, list[str]]
SourceMap = dict[DefinitionKey, str | None]
FileMap = dict[Path, list[str]]
Task = tuple[Path, list[str]]
console = Console()
IGNORED_CONSTANT_BASE_NAMES: Final[frozenset[str]] = frozenset({
    "LOG",
    "HIDE_CURSOR",
    "SHOW_CURSOR",
    "RESET",
    "CWD",
    "GREEN",
    "CHUNK_SIZE",
    "LOGGER",
    "CLEAR",
    "ENTER_ALT",
    "LEAVE_ALT",
    "TRANSLATOR",
    "BACKEND",
    "BACKEND_ERROR",
    "HALF_BLOCK",
    "ROOT",
    "REVERSE",
    "__VERSION__",
})


def _constant_name_variants(name: str) -> set[str]:
    parts = name.lower().split("_")
    pascal_case = "".join(part.capitalize() for part in parts)
    camel_case = pascal_case[:1].lower() + pascal_case[1:]
    return {name, name.lower(), pascal_case, camel_case}


IGNORED_CONSTANT_NAMES: Final[frozenset[str]] = frozenset(
    variant for name in IGNORED_CONSTANT_BASE_NAMES for variant in _constant_name_variants(name)
)


def get_source(node: ast.AST, content: str) -> str | None:
    "Return source."
    return ast.get_source_segment(content, node)


def normalize_source(source: str | None) -> str:
    "Normalize source."
    if not source:
        return ""
    return "\n".join(line.rstrip() for line in source.strip().splitlines())


def _iter_target_py_files(root: Path, exclude: list[str]) -> list[Path]:
    files: list[Path] = []
    for path in _scandir_glob(root, "*.py", recursive=True):
        if ".git" in path.parts:
            continue
        if any(pat in str(path) for pat in exclude):
            continue
        files.append(path)
    return files


def _collect_definitions(file_path: Path, definitions: DefinitionsMap, source_map: SourceMap) -> None:
    try:
        content: str = file_path.read_text(encoding="utf-8")
        tree: ast.Module = ast.parse(content)
    except Exception:
        return
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == "main":
                continue
            source = get_source(node, content)
            norm = normalize_source(source)
            key: DefinitionKey = (type(node).__name__, node.name, norm)
            definitions[key].append(str(file_path))
            if key not in source_map:
                source_map[key] = source
        elif isinstance(node, ast.ClassDef):
            source = get_source(node, content)
            norm = normalize_source(source)
            key = (type(node).__name__, node.name, norm)
            definitions[key].append(str(file_path))
            if key not in source_map:
                source_map[key] = source
        elif isinstance(node, ast.Assign):
            source = get_source(node, content)
            norm = normalize_source(source)
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id not in IGNORED_CONSTANT_NAMES:
                    key = ("Constant", target.id, norm)
                    definitions[key].append(str(file_path))
                    if key not in source_map:
                        source_map[key] = source
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id in IGNORED_CONSTANT_NAMES:
                continue
            source = get_source(node, content)
            norm = normalize_source(source)
            key = ("Constant", node.target.id, norm)
            definitions[key].append(str(file_path))
            if key not in source_map:
                source_map[key] = source


def analyze_files(
    root: Path, min_files: int, exclude: list[str], files: list[Path] | None = None
) -> list[dict[str, Any]]:
    """Analyze files."""
    definitions: DefinitionsMap = collections.defaultdict(list)
    source_map: SourceMap = {}
    for py_file in files if files is not None else _iter_target_py_files(root, exclude):
        _collect_definitions(py_file, definitions, source_map)
    repeated: list[dict[str, Any]] = []
    for key, paths in definitions.items():
        unique_paths: list[str] = list(set(paths))
        if len(unique_paths) >= min_files:
            repeated.append({
                "type": key[0],
                "name": key[1],
                "source": source_map[key],
                "count": len(unique_paths),
                "files": unique_paths,
            })
    repeated.sort(key=lambda item: item["count"], reverse=True)
    return repeated


def write_repeated_json(repeated: list[dict[str, Any]], output: Path) -> None:
    "Write repeated json."

    atomic_write(output, json.dumps(repeated, indent=2, ensure_ascii=False), encoding="utf-8")


def build_refactor_map(repeated: list[dict[str, Any]]) -> FileMap:
    "Build refactor map."
    file_to_objects: collections.defaultdict[Path, list[str]] = collections.defaultdict(list)
    for item in repeated:
        obj_name: str = item["name"]
        for file_path_str in item["files"]:
            file_to_objects[Path(file_path_str)].append(obj_name)
    return dict(file_to_objects)


class ASTStripper(ast.NodeTransformer):
    def __init__(self, target_names: list[str]) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__()
        self.target_names: set[str] = set(target_names)
        self.removed_something: bool = False

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.FunctionDef | None:
        """Visit FunctionDef nodes."""

        if node.name in self.target_names:
            self.removed_something = True
            return None
        return cast("ast.FunctionDef", self.generic_visit(node))

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AsyncFunctionDef | None:
        """Visit AsyncFunctionDef nodes."""

        if node.name in self.target_names:
            self.removed_something = True
            return None
        return cast("ast.AsyncFunctionDef", self.generic_visit(node))

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.ClassDef | None:
        """Visit ClassDef nodes."""

        if node.name in self.target_names:
            self.removed_something = True
            return None
        return cast("ast.ClassDef", self.generic_visit(node))

    def visit_Assign(self, node: ast.Assign) -> ast.Assign | None:
        """Visit Assign nodes."""

        for target in node.targets:
            if isinstance(target, ast.Name) and target.id in self.target_names:
                self.removed_something = True
                return None
        return cast("ast.Assign", self.generic_visit(node))


def refactor_single_file(file_path: Path, objects_to_remove: list[str]) -> bool:
    """Return whether refactor single file."""

    import astor

    try:
        source_code: str = file_path.read_text(encoding="utf-8")
        tree: ast.Module = ast.parse(source_code)
    except Exception as exc:
        logger.error(f"❌ Error parsing {file_path.name}: {exc}")
        return False
    stripper: ASTStripper = ASTStripper(objects_to_remove)
    modified_tree: ast.AST = stripper.visit(tree)
    ast.fix_missing_locations(modified_tree)
    if not stripper.removed_something:
        print(f"➖ No matching structural nodes found inside {file_path.name}")
        return False
    import_names: str = ", ".join(sorted(objects_to_remove))
    import_statement: str = f"from dh import {import_names}\n"
    try:
        cleaned_source: str = astor.to_source(modified_tree)
    except Exception as exc:
        logger.error(f"❌ Failed to stringify AST for {file_path.name}: {exc}")
        return False
    lines: list[str] = cleaned_source.splitlines(keepends=True)
    insert_idx: int = 0
    if lines and lines[0].startswith("#!"):
        insert_idx = 1
    if len(lines) > insert_idx and (
        lines[insert_idx].strip().startswith('"""') or lines[insert_idx].strip().startswith("'''")
    ):
        insert_idx += 1
    lines.insert(insert_idx, import_statement)
    try:
        atomic_write(file_path, "".join(lines), encoding="utf-8")
        print(f"✅ Refactored {file_path.name}: Stripped {objects_to_remove} -> added 'dh' import")
        return True
    except Exception as exc:
        logger.error(f"❌ Error writing updates back to {file_path.name}: {exc}")
        return False


def print_report(repeated: list[dict[str, Any]]) -> None:
    "Print report."

    from rich.table import Table

    table = Table(title="Duplicated Definitions")
    table.add_column("Type", style="cyan")
    table.add_column("Name", style="magenta")
    table.add_column("Count", justify="right", style="yellow")
    table.add_column("Files", justify="right")
    for item in repeated[:REPORT_ROW_LIMIT]:
        table.add_row(item["type"], item["name"], str(item["count"]), str(len(item["files"])))
    console.print(table)
    if len(repeated) > REPORT_ROW_LIMIT:
        console.print(f"[dim]... and {len(repeated) - REPORT_ROW_LIMIT} more[/]")


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(description="Find duplicated Python definitions and optionally strip them.")
    parser.add_argument(
        "paths",
        nargs="*",
        default=None,
        metavar="PATH",
        help="File(s) and/or director(ies) to scan (default: --root, currently the working directory)",
    )
    parser.add_argument(
        "-w",
        "--write",
        action="store_true",
        help="Apply changes (default: report only, source files are not modified).",
    )
    parser.add_argument(
        "-m",
        "--min-files",
        type=int,
        default=DEFAULT_MIN_FILES,
        metavar="N",
        help=f"Minimum number of files containing a duplicate (default: {DEFAULT_MIN_FILES}).",
    )
    parser.add_argument(
        "-j",
        "--json",
        type=Path,
        default=REPEATED_JSON_PATH,
        metavar="PATH",
        help=f"Path to write the JSON report (default: {REPEATED_JSON_PATH}).",
    )
    parser.add_argument(
        "-k",
        "--workers",
        type=int,
        default=MAX_WORKERS,
        metavar="N",
        help=f"Number of parallel workers when applying (default: {MAX_WORKERS}).",
    )
    parser.add_argument(
        "-r",
        "--root",
        type=Path,
        default=Path.cwd(),
        metavar="DIR",
        help="Root directory to scan (default: current directory).",
    )
    parser.add_argument(
        "-e",
        "--exclude",
        action="append",
        default=None,
        metavar="PATTERN",
        help="Substring to exclude from scanning (repeatable).",
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="Suppress the summary table.")
    parser.add_argument("-n", "--no-json", action="store_true", help="Do not write the JSON report.")
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version="dupe-refactor 1.0.0",
        help="show program's version number and exit",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    "Run the command-line interface."
    args = build_parser().parse_args(argv)
    selected: list[Path] = []
    seen_paths: set = set()
    roots = [Path(p) for p in args.paths] if args.paths else [args.root]
    for root in roots:
        if root.is_file():
            candidates = [root]
        elif root.is_dir():
            candidates = _iter_target_py_files(root, args.exclude or [])
        else:
            print(f"warning: path not found: {root}", file=sys.stderr)
            continue
        for f in candidates:
            try:
                key = f.resolve()
            except OSError:
                key = f
            if key in seen_paths:
                continue
            seen_paths.add(key)
            selected.append(f)
    if args.paths:
        repeated = analyze_files(args.root, args.min_files, args.exclude or [], files=selected)
    else:
        repeated = analyze_files(args.root, args.min_files, args.exclude or [])
    if not args.quiet:
        print_report(repeated)
    if not args.no_json:
        write_repeated_json(repeated, args.json)
    if args.write:
        for file_path, objects in build_refactor_map(repeated).items():
            refactor_single_file(file_path, objects)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
