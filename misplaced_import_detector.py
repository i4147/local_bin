#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: misplaced_import_detector.py, a LibCST-based CLI that finds
imports nested inside functions or classes, optionally hoists them to the module head, and
writes a JSON report.

PURPOSE & SCOPE
- Implement "inspect_imports": recursively scan the CURRENT WORKING DIRECTORY for *.py
  files (no path arguments exist), detect imports that live inside function or class
  bodies, show them, optionally display a colored diff, optionally rewrite the file with
  those imports hoisted to the top (after the module docstring and any __future__
  imports), optionally keep .bak backups, and always produce a JSON report (file or
  stdout).
- Dependencies: libcst (hard), rich (Console, Progress widgets, Text; hard). Stdlib:
  argparse, ast, datetime (datetime, timezone), difflib, fnmatch.translate, json, os, re,
  shutil, sys, time, pathlib.Path, typing (TYPE_CHECKING, Any).
- Start with `from __future__ import annotations`; collections.abc Iterator import under
  `if TYPE_CHECKING:`. Shebang (first line above the docstring): the Termux env path
  /data/data/com.termux/files/usr/bin/env followed by "python".

PUBLIC INTERFACE (exact)
- console = Console(): module-level rich console.
- _SCOPE_NODES = (cst.FunctionDef, cst.ClassDef): module constant naming the scope nodes.
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  fast os.scandir-based drop-in for Path.glob()/rglob() with identical pattern semantics
  (*, ?, [...]; dotfiles matched; whole-component **; ** never enters symlinked
  directories). Absolute patterns raise NotImplementedError("Non-relative patterns are
  unsupported"); split on "/" dropping empty/"." parts; trailing "/" appends an empty
  part; recursive prepends "**"; non-recursive empty pattern raises
  ValueError(f"Unacceptable pattern: {pattern!r}"); "**" only as a whole component (else
  ValueError "Invalid pattern: '**' can only be an entire path component"); other parts
  are matched with re.compile(fnmatch.translate(part)).match; depth-first walk; nothing
  yields when root is not a directory.
- class NestedImportDetector(cst.CSTVisitor): attribute found (bool, init False) and a
  scope-depth counter incremented in visit_FunctionDef/visit_ClassDef and decremented in
  the matching leave_ hooks; visit_Import and visit_ImportFrom set found = True when the
  depth is positive.
- class ImportRelocator(cst.CSTTransformer): __init__ sets collected_imports:
  list[cst.BaseSmallStatement] and a scope-depth counter (visit_/leave_FunctionDef and
  visit_/leave_ClassDef). leave_Import / leave_ImportFrom return the node unchanged at
  depth 0; otherwise the (updated) import is appended to collected_imports and
  cst.RemoveFromParent() is returned. leave_Module inserts the collected imports as fresh
  cst.SimpleStatementLine entries at the module head: position 0, or 1 when the first
  statement is a docstring (single-statement line whose expression value is a
  SimpleString or ConcatenatedString), then advanced past every consecutive __future__
  from-import (single-statement ImportFrom whose module is the Name "__future__"); no-op
  when nothing was collected. _is_docstring and _is_future_import are @staticmethod
  helpers implementing those two predicates.
- class EnsureNonEmptyBlocks(cst.CSTTransformer): leave_IndentedBlock replaces an empty
  body with [cst.SimpleStatementLine(body=[cst.Pass()])]; leave_SimpleStatementSuite
  replaces an empty body with [cst.Pass()] - keeps the output parseable after import
  removal.
- def process_file(file_path: Path) -> tuple[Path, bool, str | None, str | None,
  str | None]: returns (path, found, original_code, modified_code, error). Read UTF-8 and
  cst.parse_module; on OSError, UnicodeDecodeError or cst.ParserSyntaxError return
  (path, False, None, None, f"{type(e).__name__}: {e}"). Visit with
  NestedImportDetector; when nothing is found return (path, False, None, None, None).
  Otherwise apply source_tree.visit(ImportRelocator()).visit(EnsureNonEmptyBlocks()),
  take .code, and sanity-check with ast.parse; any exception returns
  (path, False, None, None, f"{type(e).__name__}: {e}"); success returns
  (path, True, original_code, modified_code, None).
- def write_json_report(report: dict[str, Any], report_path: Path) -> bool: mkdir the
  parent, write json.dumps(report, indent=2, ensure_ascii=False) as UTF-8, return True;
  on OSError print f"[red]Failed to write JSON report to {report_path}:[/red] {e}" via
  the console and return False.
- def main() -> None: CLI driver; __main__ guard calls main() directly.

CLI SURFACE
- argparse.ArgumentParser(description="Inspect and fix nested imports in Python files.",
  epilog=..., formatter_class=argparse.RawDescriptionHelpFormatter). The epilog is the
  exact multi-line string "Examples:" then three two-space-indented example lines
  invoking "python inspect_imports.py" with: "--dry-run --diff";
  "--write --backup --report reports/run.json"; "--check --report -", and a trailing
  newline.
- Flags (all store_true): --dry-run ("Show what would be done without modifying files");
  --check ("Exit with non-zero status if nested imports are found"); --write ("Move
  nested imports to the top of the file"); --diff ("Show colored diff of changes");
  --backup ("Create a .py.bak copy of files before writing"). --report (metavar "PATH",
  default "import_report.json", help "Path for the JSON report (default:
  import_report.json). Use '-' to print it to stdout instead").
- main() flow: record started_at = datetime.now(timezone.utc) and a perf_counter start;
  files = list(_scandir_glob(Path(), "*.py", recursive=True)); run a rich Progress
  (SpinnerColumn, TextColumn "[progress.description]{task.description}", BarColumn,
  TaskProgressColumn, on the shared console) with task description
  "[cyan]Inspecting files..." and total len(files). Inside, a ProcessPoolExecutor
  submits process_file for every file; futures are consumed IN SUBMISSION ORDER via
  future.result(), advancing the progress bar by one each time.
- Per result, build record {"file": str(path), "nested_imports_found": found, "status":
  "clean", "backup": None, "error": error}. An error prints "[red]Error processing:[/red]
  {path} ({error})" and sets status "error". When found: set found_any, status "found",
  print "[yellow]Found nested imports in:[/yellow] {path}"; with --diff (and both codes
  present) print difflib.unified_diff(original.splitlines(),
  modified.splitlines(), fromfile="original", tofile="modified", lineterm="") with "+"
  lines (excluding "+++") in green Text, "-" lines (excluding "---") in red, others
  plain; with --write and NOT --dry-run: when --backup, shutil.copy to
  file_path.with_name(file_path.name + ".bak") and record it as record["backup"], then
  write the modified code back UTF-8, set status "fixed", print "[green]Fixed:[/green]
  {path}". Append every record.
- Report (always produced): {"tool": "inspect_imports", "started_at": started_at
  .isoformat(), "duration_seconds": round(elapsed, 3), "working_directory":
  str(Path.cwd()), "options": {dry_run, check, write, diff, backup}, "summary":
  {"files_scanned", "files_with_nested_imports" (count of nested_imports_found),
  "files_fixed" (status == "fixed"), "files_with_errors" (status == "error")}, "files":
  records}. With --report "-": print json.dumps(report, indent=2, ensure_ascii=False) to
  stdout; otherwise write_json_report and, on success, print "[cyan]JSON report saved
  to:[/cyan] {report_path}".
- Exit code: sys.exit(1 if args.check and found_any else 0). Write failures of the report
  file do not change the exit code.

TRANSFORMATION INVARIANTS
- Only imports with a positive function/class scope depth move; module-level imports stay
  exactly where they are.
- Hoisted imports keep their original node text; they are inserted one per line, before
  any other module-level statement but after the docstring and __future__ imports.
- Any function/class body (or same-line suite) left empty by removal gets a `pass`
  statement so the file stays valid Python; the result is additionally verified with
  ast.parse before being used.
- --dry-run suppresses writes even when --write is given; --check only influences the
  exit status.

EDGE CASES & NON-FUNCTIONAL
- Unreadable, non-UTF-8, or unparseable files are reported with status "error" and an
  error string "{ExceptionTypeName}: {message}"; processing never aborts.
- The scan always targets the current directory recursively; hidden files are matched by
  the glob semantics (dotfiles included).
- Parallelism: ProcessPoolExecutor with default worker count; results consumed in input
  order so output is deterministic.
- The JSON report uses ensure_ascii=False and indent=2; timestamps are UTC ISO format."""

from __future__ import annotations
import argparse
import ast
from datetime import datetime, timezone
import difflib
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
from typing import TYPE_CHECKING, Any

import libcst as cst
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


console = Console()

_SCOPE_NODES = (cst.FunctionDef, cst.ClassDef)


class NestedImportDetector(cst.CSTVisitor):
    """Set ``found`` to True if any import appears inside a function or class."""

    def __init__(self) -> None:
        self.found = False
        self._scope_depth = 0

    def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
        self._scope_depth += 1

    def leave_FunctionDef(self, original_node: cst.FunctionDef) -> None:
        self._scope_depth -= 1

    def visit_ClassDef(self, node: cst.ClassDef) -> None:
        self._scope_depth += 1

    def leave_ClassDef(self, original_node: cst.ClassDef) -> None:
        self._scope_depth -= 1

    def visit_Import(self, node: cst.Import) -> None:
        if self._scope_depth > 0:
            self.found = True

    def visit_ImportFrom(self, node: cst.ImportFrom) -> None:
        if self._scope_depth > 0:
            self.found = True


class ImportRelocator(cst.CSTTransformer):
    """Collect imports from nested scopes (functions / classes) and hoist
    them to the module head, after the docstring and __future__ imports."""

    def __init__(self) -> None:
        self.collected_imports: list[cst.BaseSmallStatement] = []
        self._scope_depth = 0

    def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
        self._scope_depth += 1

    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.FunctionDef:
        self._scope_depth -= 1
        return updated_node

    def visit_ClassDef(self, node: cst.ClassDef) -> None:
        self._scope_depth += 1

    def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef) -> cst.ClassDef:
        self._scope_depth -= 1
        return updated_node

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import) -> cst.BaseSmallStatement:
        if self._scope_depth == 0:
            return updated_node
        self.collected_imports.append(updated_node)
        return cst.RemoveFromParent()

    def leave_ImportFrom(self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom) -> cst.BaseSmallStatement:
        if self._scope_depth == 0:
            return updated_node
        self.collected_imports.append(updated_node)
        return cst.RemoveFromParent()

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        if not self.collected_imports:
            return updated_node

        body = list(updated_node.body)
        insert_pos = 0

        if body and self._is_docstring(body[0]):
            insert_pos = 1

        while insert_pos < len(body) and self._is_future_import(body[insert_pos]):
            insert_pos += 1

        new_lines = [cst.SimpleStatementLine(body=[imp]) for imp in self.collected_imports]
        return updated_node.with_changes(body=body[:insert_pos] + new_lines + body[insert_pos:])

    @staticmethod
    def _is_docstring(node: cst.BaseStatement) -> bool:
        return (
            isinstance(node, cst.SimpleStatementLine)
            and len(node.body) == 1
            and isinstance(node.body[0], cst.Expr)
            and isinstance(node.body[0].value, (cst.SimpleString, cst.ConcatenatedString))
        )

    @staticmethod
    def _is_future_import(node: cst.BaseStatement) -> bool:
        if not isinstance(node, cst.SimpleStatementLine) or len(node.body) != 1:
            return False
        stmt = node.body[0]
        return (
            isinstance(stmt, cst.ImportFrom) and isinstance(stmt.module, cst.Name) and stmt.module.value == "__future__"
        )


class EnsureNonEmptyBlocks(cst.CSTTransformer):
    """After imports are removed, any block that became empty is illegal
    Python, so a `pass` is put back to keep the file parseable."""

    def leave_IndentedBlock(
        self, original_node: cst.IndentedBlock, updated_node: cst.IndentedBlock
    ) -> cst.IndentedBlock:
        if not updated_node.body:
            return updated_node.with_changes(body=[cst.SimpleStatementLine(body=[cst.Pass()])])
        return updated_node

    def leave_SimpleStatementSuite(
        self, original_node: cst.SimpleStatementSuite, updated_node: cst.SimpleStatementSuite
    ) -> cst.SimpleStatementSuite:
        if not updated_node.body:
            return updated_node.with_changes(body=[cst.Pass()])
        return updated_node


def process_file(file_path: Path) -> tuple[Path, bool, str | None, str | None, str | None]:
    """Return (path, found, original_code, modified_code, error)."""
    try:
        original_code = file_path.read_text(encoding="utf-8")
        source_tree = cst.parse_module(original_code)
    except (OSError, UnicodeDecodeError, cst.ParserSyntaxError) as e:
        return file_path, False, None, None, f"{type(e).__name__}: {e}"

    detector = NestedImportDetector()
    source_tree.visit(detector)
    if not detector.found:
        return file_path, False, None, None, None

    try:
        modified_tree = source_tree.visit(ImportRelocator()).visit(EnsureNonEmptyBlocks())
        modified_code = modified_tree.code
        ast.parse(modified_code)  # sanity check
    except Exception as e:
        return file_path, False, None, None, f"{type(e).__name__}: {e}"

    return file_path, True, original_code, modified_code, None


def write_json_report(report: dict[str, Any], report_path: Path) -> bool:
    """Serialize the report to disk. Returns True on success."""
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return True
    except OSError as e:
        console.print(f"[red]Failed to write JSON report to {report_path}:[/red] {e}")
        return False


def main() -> None:
    from concurrent.futures import ProcessPoolExecutor

    from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn
    from rich.text import Text

    parser = argparse.ArgumentParser(
        description="Inspect and fix nested imports in Python files.",
        epilog=(
            "Examples:\n"
            "  python inspect_imports.py --dry-run --diff\n"
            "  python inspect_imports.py --write --backup --report reports/run.json\n"
            "  python inspect_imports.py --check --report -\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--dry-run", action="store_true", help="Show what would be done without modifying files")
    parser.add_argument("--check", action="store_true", help="Exit with non-zero status if nested imports are found")
    parser.add_argument("--write", action="store_true", help="Move nested imports to the top of the file")
    parser.add_argument("--diff", action="store_true", help="Show colored diff of changes")
    parser.add_argument("--backup", action="store_true", help="Create a .py.bak copy of files before writing")
    parser.add_argument(
        "--report",
        metavar="PATH",
        default="import_report.json",
        help="Path for the JSON report (default: import_report.json). Use '-' to print it to stdout instead",
    )
    args = parser.parse_args()

    started_at = datetime.now(timezone.utc)
    start_time = time.perf_counter()

    files = list(_scandir_glob(Path(), "*.py", recursive=True))
    records: list[dict[str, Any]] = []
    found_any = False

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("[cyan]Inspecting files...", total=len(files))

        with ProcessPoolExecutor() as executor:
            futures = [executor.submit(process_file, f) for f in files]

            for future in futures:
                file_path, found, old_code, new_code, error = future.result()
                progress.update(task, advance=1)

                record: dict[str, Any] = {
                    "file": str(file_path),
                    "nested_imports_found": found,
                    "status": "clean",
                    "backup": None,
                    "error": error,
                }

                if error:
                    console.print(f"[red]Error processing:[/red] {file_path} ({error})")
                    record["status"] = "error"

                if found:
                    found_any = True
                    record["status"] = "found"
                    console.print(f"[yellow]Found nested imports in:[/yellow] {file_path}")

                    if args.diff and old_code and new_code:
                        diff = difflib.unified_diff(
                            old_code.splitlines(),
                            new_code.splitlines(),
                            fromfile="original",
                            tofile="modified",
                            lineterm="",
                        )
                        for line in diff:
                            if line.startswith("+") and not line.startswith("+++"):
                                console.print(Text(line, style="green"))
                            elif line.startswith("-") and not line.startswith("---"):
                                console.print(Text(line, style="red"))
                            else:
                                console.print(line)

                    if args.write and not args.dry_run:
                        if args.backup:
                            backup_path = file_path.with_name(file_path.name + ".bak")
                            shutil.copy(file_path, backup_path)
                            record["backup"] = str(backup_path)
                        file_path.write_text(new_code, encoding="utf-8")
                        record["status"] = "fixed"
                        console.print(f"[green]Fixed:[/green] {file_path}")

                records.append(record)

    duration = time.perf_counter() - start_time
    report: dict[str, Any] = {
        "tool": "inspect_imports",
        "started_at": started_at.isoformat(),
        "duration_seconds": round(duration, 3),
        "working_directory": str(Path.cwd()),
        "options": {
            "dry_run": args.dry_run,
            "check": args.check,
            "write": args.write,
            "diff": args.diff,
            "backup": args.backup,
        },
        "summary": {
            "files_scanned": len(files),
            "files_with_nested_imports": sum(1 for r in records if r["nested_imports_found"]),
            "files_fixed": sum(1 for r in records if r["status"] == "fixed"),
            "files_with_errors": sum(1 for r in records if r["status"] == "error"),
        },
        "files": records,
    }

    if args.report == "-":
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        report_path = Path(args.report)
        if write_json_report(report, report_path):
            console.print(f"[cyan]JSON report saved to:[/cyan] {report_path}")

    sys.exit(1 if args.check and found_any else 0)


if __name__ == "__main__":
    main()
