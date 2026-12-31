#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: dedupe-py.py, a duplicate Python definition finder/stripper CLI.

PURPOSE & SCOPE
- Implement dedupe-py.py, a single-file Python 3.11+ CLI that scans Python files for top-level
  functions, classes and constants whose normalized source is identical across multiple files,
  reports the duplicates (rich table + JSON report), and optionally rewrites the affected files
  by deleting the duplicated definitions and inserting an import from a shared module "dh".
- Third-party deps: loguru (stderr logging), rich (console + table), astor (AST -> source, used
  only when applying changes; imported lazily inside refactor_single_file). Shared helper
  module "dh" (deployed next to this script) must provide MAX_WORKERS: int and
  atomic_write(path, text, encoding="utf-8") -> None; import them as
  "from dh import MAX_WORKERS, atomic_write".

LOGGING SETUP (module level, after helpers)
- logger.remove(); logger.add(sys.stderr, level=os.environ.get("LOGURU_LEVEL", "INFO"),
  format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>")
  using loguru; env var LOGURU_LEVEL overrides the level.
- console = rich.Console() module global.

CONSTANTS & TYPES
- REPEATED_JSON_PATH: Final[Path] = Path("repeated.json"); DEFAULT_MIN_FILES: Final[int] = 3;
  REPORT_ROW_LIMIT: Final[int] = 50.
- Type aliases: DefinitionKey = tuple[str, str, str]; DefinitionsMap =
  collections.defaultdict[DefinitionKey, list[str]]; SourceMap = dict[DefinitionKey, str |
  None]; FileMap = dict[Path, list[str]]; Task = tuple[Path, list[str]].
- IGNORED_CONSTANT_BASE_NAMES: Final[frozenset[str]] with exactly these 18 names: LOG,
  HIDE_CURSOR, SHOW_CURSOR, RESET, CWD, GREEN, CHUNK_SIZE, LOGGER, CLEAR, ENTER_ALT, LEAVE_ALT,
  TRANSLATOR, BACKEND, BACKEND_ERROR, HALF_BLOCK, ROOT, REVERSE, __VERSION__.
- _constant_name_variants(name: str) -> set[str]: {name, name.lower(), PascalCase (parts of
  name.lower().split("_") capitalized and joined), camelCase (PascalCase with first char
  lowered)}; IGNORED_CONSTANT_NAMES: Final[frozenset[str]] = union of variants of all base
  names (duplicated definitions of these constants are never reported/stripped).

FILE GLOB HELPER (must use os.scandir, not Path.glob)
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]: a
  drop-in for Path.glob()/Path.rglob() with identical pattern semantics but driven by
  os.scandir. Rules: reject absolute patterns (NotImplementedError "Non-relative patterns are
  unsupported"); split the pattern on "/" discarding empty and "." components, keeping a
  trailing "" when the pattern ends with "/"; with recursive=True prepend "**", otherwise a
  non-empty pattern is required (ValueError f"Unacceptable pattern: {pattern!r}"); "**" is only
  legal as an entire component (ValueError "Invalid pattern: '**' can only be an entire path
  component" otherwise); per-component matchers are re.compile(fnmatch.translate(part)).match
  for every distinct component except "", "**" and "..".
- Directory iteration mirrors Path.glob order: iter_dirs(directory) yields directory itself,
  then (depth-first, children in scandir order) each descendant directory; "**" does not
  descend into symlinked directories (entry.is_dir(follow_symlinks=False)); ".." components
  navigate up; select() recurses per component, only descending into directories when more
  components remain; OSError at any level is swallowed (skips that entry). Yields nothing when
  root is not a directory.
- _iter_target_py_files(root: Path, exclude: list[str]) -> list[Path]: all files below root via
  _scandir_glob(root, "*.py", recursive=True), skipping paths with ".git" in path.parts and
  paths whose string form contains any exclude substring.

ANALYSIS
- get_source(node: ast.AST, content: str) -> str | None: ast.get_source_segment.
  normalize_source(source: str | None) -> str: "" when falsy else "\n".join of
  line.rstrip() over source.strip().splitlines().
- _collect_definitions(file_path, definitions, source_map) -> None: read text as utf-8 and
  ast.parse; any Exception -> return silently. For each TOP-LEVEL statement: FunctionDef/
  AsyncFunctionDef (skip when node.name == "main") and ClassDef -> key = (type(node).__name__,
  node.name, normalized source); Assign -> one key per Name target not in
  IGNORED_CONSTANT_NAMES, key = ("Constant", target.id, normalized); AnnAssign with Name
  target (same "Constant" key, skip ignored names). Append str(file_path) to
  definitions[key]; record source_map[key] = raw source segment when the key is new.
- analyze_files(root: Path, min_files: int, exclude: list[str], files: list[Path] | None =
  None) -> list[dict[str, Any]]: collect definitions over `files` when given (root/exclude
  ignored in that case) else over _iter_target_py_files(root, exclude); repeated = one dict
  per key whose unique file count >= min_files: {"type": key[0], "name": key[1], "source":
  source_map[key], "count": len(unique files), "files": sorted-by-nothing list(set(paths))};
  sort by count descending.
- write_repeated_json(repeated, output: Path) -> None: atomic_write(output, json.dumps(
  repeated, indent=2, ensure_ascii=False), encoding="utf-8").

REFACTORING (applied only with -w/--write)
- build_refactor_map(repeated) -> FileMap: for each repeated item in order, append item["name"]
  to the list of every file Path in item["files"].
- class ASTStripper(ast.NodeTransformer): __init__(self, target_names: list[str]) -> None sets
  self.target_names = set(target_names) and self.removed_something = False. visit_FunctionDef,
  visit_AsyncFunctionDef and visit_ClassDef return None (removing the node, setting
  removed_something) when node.name is targeted, else generic_visit(node); visit_Assign
  removes the statement when any Name target id is targeted, else generic_visit(node).
- refactor_single_file(file_path: Path, objects_to_remove: list[str]) -> bool: import astor
  locally; read + parse, on Exception logger.error(f"{X} Error parsing {file_path.name}: {exc}")
  with X = chr(0x274C) and return False; run ASTStripper, ast.fix_missing_locations; when
  nothing matched print f"{Y} No matching structural nodes found inside {file_path.name}" (Y =
  chr(0x2796)) and return False; build import_statement = "from dh import " + ", ".join(
  sorted(objects_to_remove)) + "\n"; convert with astor.to_source, on Exception logger.error(
  f"{X} Failed to stringify AST for {file_path.name}: {exc}") and return False; split into
  lines and compute the insertion index: 1 when line 0 starts with "#!", plus 1 more when the
  line at that index (stripped) starts with three double-quote or three single-quote
  characters (module docstring); insert the import there; atomic_write(file_path, joined
  lines, encoding="utf-8"); on success print f"{Z} Refactored {file_path.name}: Stripped
  {objects_to_remove} -> added 'dh' import" (Z = chr(0x2705)) and return True; write failures
  log f"{X} Error writing updates back to {file_path.name}: {exc}" and return False.

REPORTING
- print_report(repeated) -> None: rich Table titled "Duplicated Definitions" with columns
  Type (style "cyan"), Name (style "magenta"), Count (justify "right", style "yellow"),
  Files (justify "right"); one row per item in repeated[:REPORT_ROW_LIMIT] (Type, Name,
  str(count), str(len(files))); print via console; when more items exist print
  f"[dim]... and {len(repeated) - REPORT_ROW_LIMIT} more[/]".

CLI SURFACE (exact argparse; description "Find duplicated Python definitions and optionally
strip them.")
- positional paths: nargs="*", default=None, metavar="PATH", help "File(s) and/or
  director(ies) to scan (default: --root, currently the working directory)".
- -w/--write: store_true, help "Apply changes (default: report only, source files are not
  modified)."
- -m/--min-files: type=int, default=DEFAULT_MIN_FILES, metavar="N", help "Minimum number of
  files containing a duplicate (default: 3)."
- -j/--json: type=Path, default=REPEATED_JSON_PATH, metavar="PATH", help "Path to write the
  JSON report (default: repeated.json)."
- -k/--workers: type=int, default=MAX_WORKERS, metavar="N", help "Number of parallel workers
  when applying (default: {MAX_WORKERS})." (Accepted for CLI compatibility; the apply loop is
  sequential and does not use this value.)
- -r/--root: type=Path, default=Path.cwd(), metavar="DIR", help "Root directory to scan
  (default: current directory)."
- -e/--exclude: action="append", default=None, metavar="PATTERN", help "Substring to exclude
  from scanning (repeatable)."
- -q/--quiet: store_true, help "Suppress the summary table."; -n/--no-json: store_true, help
  "Do not write the JSON report."
- -V/--version: action="version", version="dupe-refactor 1.0.0", help "show program's version
  number and exit".

MAIN FLOW (main(argv: list[str] | None = None) -> int)
- Build the selected file list: roots = args.paths entries as Paths when given, else
  [args.root]; per root: a plain file is kept directly, a directory is expanded through
  _iter_target_py_files(root, args.exclude or []), anything else prints
  f"warning: path not found: {root}" to stderr; dedupe by resolved path (falling back to the
  unresolved Path on OSError), preserving order.
- Run analyze_files(args.root, args.min_files, args.exclude or [], files=selected when
  args.paths else None); unless -q print_report; unless -n write_repeated_json(repeated,
  args.json); with -w iterate build_refactor_map(repeated) calling refactor_single_file per
  file (serially). Always return 0.
- Entry point: "if __name__ == '__main__': raise SystemExit(main())".

EDGE CASES & NON-FUNCTIONAL
- Unreadable/unparsable files are skipped during analysis without any output; during refactor
  they log an error and return False; missing CLI paths warn on stderr; JSON output uses
  ensure_ascii=False and indent=2; reports are deterministic given the same input set
  (definition maps keyed by normalized source); no file is modified unless -w is given, and
  modifications go through atomic_write; TYPE_CHECKING block imports Iterator from
  collections.abc."""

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
