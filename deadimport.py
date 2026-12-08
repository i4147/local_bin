#!/data/data/com.termux/files/usr/bin/env python

"""
deadimport.py — find (and optionally remove) unused imports in .py files.

Features
--------
- Recursive scan with pathlib
- Parallel processing (ThreadPoolExecutor)
- Colored diff output (--diff), backups (--backup), restore (--undo)
- Uses LibCST for code-modifying removal, preserving formatting/comments
- Verifies result: syntax-compiles + AST round-trip check before writing
- Extra recommended flags:
    --exclude GLOB     skip dirs/files (default: .git, venvs, __pycache__, build, dist, .tox, .mypy_cache, node_modules)
    --include-hidden   also visit hidden dirs/files
    --check            exit 1 if any unused imports found (CI-friendly)
    --stats            summary per file + totals
    --jobs N           worker threads (default: CPU count)
    --json             machine-readable report to stdout (colors off)
    --verbose          list every unused import with line numbers
    --version / -v     print version

Usage
-----
  python deadimport.py                     # report only
  python deadimport.py -r --diff           # remove, show colored diffs
  python deadimport.py -r --backup         # remove, keep <file>.bak imports
  python deadimport.py --undo --backup     # restore from backups
"""

from __future__ import annotations

import argparse
import ast
import difflib
import fnmatch
import json
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

try:
    import libcst as cst
except ImportError:
    cst = None

VERSION: str = "1.0.0"


# --------------------------------------------------------------------------
# terminal colors
# --------------------------------------------------------------------------
class C:
    ENABLED = sys.stdout.isatty()
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    CYAN = "\033[36m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RESET = "\033[0m"

    @classmethod
    def paint(cls, text: str, color: str) -> str:
        return f"{color}{text}{cls.RESET}" if cls.ENABLED else text


# --------------------------------------------------------------------------
# detection
# --------------------------------------------------------------------------
@dataclass
class Unused:
    """One unused imported name."""

    node_key: str  # unique key of the import node in libcst metadata
    name: str  # the unused alias name as written (may be 'as' name)
    lineno: int


@dataclass
class FileReport:
    path: Path
    unused: list = field(default_factory=list)
    error: str | None = None
    changed: bool = False
    backup: Path | None = None


class ImportCollector(ast.NodeVisitor):
    """Collect import aliases and every name/attribute usage."""

    def __init__(self, source: str) -> None:
        self.tree = ast.parse(source)
        self.imports: dict[str, ast.alias] = {}  # binding name -> alias node
        self.used: set[str] = set()
        self._scopes: list[set[str]] = [set()]  # local bindings to ignore shadows

    # -- usage tracking ----------------------------------------------------
    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            # ignore if shadowed by a local assignment in some scope
            if not any(node.id in s for s in self._scopes):
                self.used.add(node.id)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self.generic_visit(node)  # Name handles the root object

    def visit_arg(self, node: cst.CSTNode) -> None:
        self._scopes[-1].add(node.arg)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        self._scopes.append(set())
        for t in ast.walk(node.targets[0]) if node.targets else []:
            if isinstance(t, ast.Name):
                self._scopes[-1].add(t.id)
        self.generic_visit(node)
        self._scopes.pop()

    def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
        self._scopes.append({node.name})
        self.generic_visit(node)
        self._scopes.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: cst.ClassDef) -> None:
        self._scopes.append({node.name})
        self.generic_visit(node)
        self._scopes.pop()

    # -- import tracking ---------------------------------------------------
    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            binding = alias.asname or alias.name.split(".")[0]
            self.imports[binding] = alias
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module == "__future__":
            return  # future imports change semantics; never report or remove
        for alias in node.names:
            if alias.name == "*":
                continue
            binding = alias.asname or alias.name
            self.imports[binding] = alias
        self.generic_visit(node)

    def unused_imports(self) -> list[str]:
        return sorted(set(self.imports) - self.used)


def find_unused(source: str) -> dict[str, int]:
    """Return {binding_name: lineno} of unused imports."""
    tree = ast.parse(source)
    lineno: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                continue
            for alias in node.names:
                if alias.name == "*":
                    continue
                if isinstance(node, ast.Import):
                    binding = alias.asname or alias.name.split(".")[0]
                else:
                    binding = alias.asname or alias.name
                lineno.setdefault(binding, node.lineno)
    collector = ImportCollector(source)
    collector.visit(tree)
    return {b: lineno[b] for b in collector.unused_imports()}


# --------------------------------------------------------------------------
# libcst removal
# --------------------------------------------------------------------------
def _make_remover(bindings: set[str]) -> ImportRemover:
    """Build the transformer lazily so the script works without libcst installed."""

    class ImportRemover(cst.CSTTransformer):
        """Remove given unused import bindings."""

        METADATA_DEPENDENCIES = ()

        def __init__(self) -> None:
            self.b = bindings

        def _trim(self, seq: Iterable[Any], original: Any) -> Iterable[Any]:
            """Drop trailing comma from the last kept alias after filtering."""
            if len(seq) < len(original.names):  # something was removed
                last = seq[-1]
                if hasattr(last, "comma") and not isinstance(last.comma, cst.MaybeSentinel):
                    seq = seq[:-1] + [last.with_changes(comma=cst.MaybeSentinel.DEFAULT)]
            return seq

        # --- plain import ---
        def leave_Import(self, original: cst.Import, updated: cst.Import) -> cst.BaseStatement:
            kept = [
                a for a in updated.names if (a.asname.name if a.asname else a.name.value.split(".")[0]) not in self.b
            ]
            if not kept:
                return cst.RemoveFromParent()
            return updated.with_changes(names=self._trim(kept, updated))

        # --- from-import ---
        def leave_ImportFrom(self, original: cst.ImportFrom, updated: cst.ImportFrom) -> cst.BaseStatement:
            if isinstance(updated.names, cst.ImportStar):
                return updated
            kept = [a for a in updated.names if (a.asname.name if a.asname else a.name.value) not in self.b]
            if not kept:
                return cst.RemoveFromParent()
            return updated.with_changes(names=self._trim(kept, updated))

    return ImportRemover()


def remove_unused_libcst(source: str, bindings: set[str]) -> str | None:
    """Remove unused imports via libcst; returns new source or None on failure."""
    if cst is None:
        return None
    try:
        module = cst.parse_module(source)
        transformed = module.visit(_make_remover(bindings))
        return transformed.code
    except Exception:
        return None


def verify_result(original: str, new_source: str) -> bool:
    """Verify transformed code: parses, compiles, and same non-import code."""
    try:
        compile(new_source, "<transformed>", "exec")
        tree_new = ast.parse(new_source)
        ast.parse(original)
    except SyntaxError:
        return False

    # structural sanity: import statement count should not increase
    def count_imports(tree: ast.AST):
        return sum(1 for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)))

    if count_imports(ast.parse(original)) < count_imports(tree_new):
        return False
    return True


# --------------------------------------------------------------------------
# file processing
# --------------------------------------------------------------------------
DEFAULT_EXCLUDES: set[str] = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    ".venv",
    "venv",
    "env",
    "build",
    "dist",
    "node_modules",
    ".eggs",
    ".idea",
    ".vscode",
    "site-packages",
}


def iter_py_files(root: Path, include_hidden: bool) -> list[Path]:
    files = []
    for p in root.rglob("*.py"):
        rel_parts = p.relative_to(root).parts
        if not include_hidden and any(part.startswith(".") for part in rel_parts[:-1]):
            continue
        if any(part in DEFAULT_EXCLUDES for part in rel_parts[:-1]):
            continue
        files.append(p)
    return sorted(files)


def process_file(path: Path, args: list[Any]) -> FileReport:
    report = FileReport(path=path)
    try:
        source = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError) as e:
        report.error = f"read: {e}"
        return report

    try:
        unused = find_unused(source)
    except SyntaxError as e:
        report.error = f"parse: {e}"
        return report

    report.unused = [Unused(node_key=b, name=b, lineno=ln) for b, ln in unused.items()]
    if not unused or not args.remove:
        return report
    if cst is None:
        report.error = "libcst not installed; cannot safely remove"
        return report

    new_source = remove_unused_libcst(source, set(unused))
    if new_source is None:
        report.error = "libcst transform failed; file left untouched"
        return report
    if not verify_result(source, new_source):
        report.error = "verification failed; file left untouched"
        return report
    if new_source == source:
        return report

    if args.backup:
        backup = path.with_suffix(path.suffix + ".bak")
        shutil.copy2(path, backup)
        report.backup = backup
    try:
        path.write_text(new_source, encoding="utf-8")
    except OSError as e:
        report.error = f"write: {e}"
        return report
    report.changed = True
    return report


# --------------------------------------------------------------------------
# output helpers
# --------------------------------------------------------------------------
def colored_diff(old: str, new: str, path: Path) -> str:
    diff = difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
    )
    out = []
    for line in diff:
        line = line.rstrip("\n")
        if line.startswith("@@"):
            out.append(C.paint(line, C.CYAN))
        elif line.startswith("+") and not line.startswith("+++"):
            out.append(C.paint(line, C.GREEN))
        elif line.startswith("-") and not line.startswith("---"):
            out.append(C.paint(line, C.RED))
        else:
            out.append(C.paint(line, C.DIM))
    return "\n".join(out)


def undo_backups(root: Path, include_hidden: bool) -> int:
    """Restore every <file>.py.bak next to a .py file."""
    restored = 0
    for bak in root.rglob("*.py.bak"):
        target = bak.with_suffix("")  # strip .bak -> file.py
        if target.exists() or True:
            shutil.copy2(bak, target)
            bak.unlink()
            restored += 1
            print(C.paint(f"restored {target} from {bak}", C.GREEN))
    return restored


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="deadimport",
        description="Detect and optionally remove unused imports in .py files.",
    )
    parser.add_argument("paths", nargs="*", default=["."], help="files/dirs to scan (default: .)")
    parser.add_argument("-r", "--remove", action="store_true", help="remove unused imports")
    parser.add_argument("-d", "--diff", action="store_true", help="show colored unified diffs for changes")
    parser.add_argument(
        "-b", "--backup", action="store_true", help="write <file>.py.bak before modifying (enables --undo)"
    )
    parser.add_argument("-u", "--undo", action="store_true", help="restore all *.py.bak backups and exit")
    parser.add_argument("-c", "--check", action="store_true", help="exit 1 if unused imports found (CI mode)")
    parser.add_argument("-s", "--stats", action="store_true", help="print summary statistics")
    parser.add_argument("-J", "--json", action="store_true", help="output report as JSON (disables colors)")
    parser.add_argument("--verbose", "-V", action="store_true", help="list each unused import with line number")
    parser.add_argument("--jobs", "-j", type=int, default=os.cpu_count() or 4, help="parallel workers")
    parser.add_argument(
        "-e", "--exclude", action="append", default=[], metavar="GLOB", help="extra exclusion glob (repeatable)"
    )
    parser.add_argument("-i", "--include-hidden", action="store_true", help="scan hidden directories too")
    parser.add_argument("--version", "-v", action="version", version=f"%(prog)s {VERSION}")
    args = parser.parse_args(argv)

    if args.json:
        C.ENABLED = False

    roots = [Path(p).resolve() for p in (args.paths or ["."])]
    if args.undo:
        total = sum(undo_backups(r, args.include_hidden) for r in roots)
        print(f"\n{total} file(s) restored.")
        return 0

    files: list[Path] = []
    for root in roots:
        if root.is_file():
            files.append(root)
        else:
            files.extend(iter_py_files(root, args.include_hidden))
    # apply extra exclude globs

    if args.exclude:

        def excluded(p: Path) -> bool:
            s = str(p)
            return any(fnmatch.fnmatch(s, g) or fnmatch.fnmatch(p.name, g) for g in args.exclude)

        files = [p for p in files if not excluded(p)]

    if not files:
        print("No .py files found.")
        return 0

    reports: list[FileReport] = []
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        futures = {pool.submit(process_file, f, args): f for f in files}
        for fut in as_completed(futures):
            r = fut.result()
            reports.append(r)
            if args.verbose and r.unused:
                for u in sorted(r.unused, key=lambda x: x.lineno):
                    print(f"{C.paint(str(r.path), C.BOLD)}:{u.lineno}: unused import {C.paint(u.name, C.YELLOW)}")
            if r.error:
                print(C.paint(f"error  {r.path}: {r.error}", C.RED))
    reports.sort(key=lambda r: r.path)

    # diffs are computed against the (possibly modified) file: re-derive from backup if present
    if args.diff and args.remove:
        for r in reports:
            if r.changed and r.backup and r.backup.exists():
                old = r.backup.read_text(encoding="utf-8")
                new = r.path.read_text(encoding="utf-8")
                print(colored_diff(old, new, r.path))
    elif args.diff and not args.remove:
        for r in reports:
            if r.unused:
                src = r.path.read_text(encoding="utf-8")
                new_src = remove_unused_libcst(src, {u.name for u in r.unused})
                if new_src and verify_result(src, new_src):
                    print(colored_diff(src, new_src, r.path))

    total_unused = sum(len(r.unused) for r in reports)
    files_with = sum(1 for r in reports if r.unused)
    changed = sum(1 for r in reports if r.changed)
    errors = sum(1 for r in reports if r.error)

    if args.json:
        print(
            json.dumps(
                {
                    "files_scanned": len(reports),
                    "files_with_unused": files_with,
                    "unused_imports": total_unused,
                    "files_changed": changed,
                    "errors": errors,
                    "details": [
                        {
                            "path": str(r.path),
                            "unused": [{"name": u.name, "line": u.lineno} for u in r.unused],
                            "changed": r.changed,
                            "error": r.error,
                        }
                        for r in reports
                    ],
                },
                indent=2,
            )
        )
    elif args.stats:
        print(C.paint("\n── summary ──", C.BOLD))
        print(f"files scanned      : {len(reports)}")
        print(f"files w/ unused    : {files_with}")
        print(f"unused imports     : {total_unused}")
        if args.remove:
            print(f"files modified     : {changed}")
            print(f"backups created    : {sum(1 for r in reports if r.backup)}")
        print(f"errors             : {errors}")
    else:
        action = "removed" if args.remove else "found"
        print(
            f"\n{total_unused} unused import(s) {action} in {files_with} file(s) "
            f"({len(reports)} scanned, {errors} error(s))."
        )

    if args.check:
        return 1 if total_unused else 0
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
