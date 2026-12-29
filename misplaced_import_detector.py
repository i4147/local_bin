#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
import argparse
import ast
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
import difflib
import json
from pathlib import Path
import shutil
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import libcst as cst
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn
from rich.text import Text


console = Console()


class ImportRelocator(cst.CSTTransformer):
    """
    CST Transformer that collects imports from nested scopes
    and prepares them to be moved to the module head.
    """

    def __init__(self):
        self.collected_imports = []

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import) -> cst.CSTNode:
        if not self._is_at_module_level(original_node):
            self.collected_imports.append(updated_node)
            return cst.RemoveFromParent()
        return updated_node

    def leave_ImportFrom(self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom) -> cst.CSTNode:
        if not self._is_at_module_level(original_node):
            self.collected_imports.append(updated_node)
            return cst.RemoveFromParent()
        return updated_node

    def _is_at_module_level(self, node: cst.CSTNode) -> bool:
        # Placeholder: logic handled by visitor state
        return False

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        if self.collected_imports:
            new_body = list(self.collected_imports) + list(updated_node.body)
            return updated_node.with_changes(body=new_body)
        return updated_node


def get_nested_imports_ast(file_path: Path) -> bool:
    """Fast check using built-in AST to see if nested imports exist."""
    try:
        tree = ast.parse(file_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for parent in ast.walk(tree):
                    if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        for child in ast.walk(parent):
                            if child is node:
                                return True
    except Exception:
        return False
    return False


def process_file(
    file_path: Path, flags: argparse.Namespace
) -> tuple[Path, bool, Optional[str], Optional[str], Optional[str]]:
    """
    Worker function for parallel processing.
    Returns: (path, found_nested, original_code, modified_code, error_message)
    """
    if not get_nested_imports_ast(file_path):
        return file_path, False, None, None, None

    try:
        original_code = file_path.read_text(encoding="utf-8")
        source_tree = cst.parse_module(original_code)

        transformer = ImportRelocator()
        modified_tree = source_tree.visit(transformer)
        modified_code = modified_tree.code

        # Verify the modification did not break syntax
        ast.parse(modified_code)

        return file_path, True, original_code, modified_code, None
    except Exception as e:
        return file_path, False, None, None, f"{type(e).__name__}: {e}"


def write_json_report(report: dict[str, Any], report_path: Path) -> bool:
    """Serialize the report to disk. Returns True on success."""
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return True
    except OSError as e:
        console.print(f"[red]Failed to write JSON report to {report_path}:[/red] {e}")
        return False


def main():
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
    parser.add_argument("--backup", action="store_true", help="Create a .bak copy of files before writing")
    parser.add_argument(
        "--report",
        metavar="PATH",
        default="import_report.json",
        help="Path for the JSON report (default: import_report.json). Use '-' to print it to stdout instead",
    )

    args = parser.parse_args()

    started_at = datetime.now(timezone.utc)
    start_time = time.perf_counter()

    files = list(Path().rglob("*.py"))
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
            futures = [executor.submit(process_file, f, args) for f in files]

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
                            backup_path = file_path.with_suffix(".py.bak")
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

    if args.check and found_any:
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
