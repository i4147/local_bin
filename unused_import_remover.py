#!/data/data/com.termux/files/usr/bin/env python

from __future__ import annotations

import multiprocessing as mp
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import libcst as cst


class ColorProtocol(Protocol):
    def red(self, text: str) -> str: ...

    def green(self, text: str) -> str: ...

    def yellow(self, text: str) -> str: ...

    def cyan(self, text: str) -> str: ...

    def bold(self, text: str) -> str: ...


@dataclass(slots=True)
class ImportInfo:
    """Information about a single import statement."""

    node: cst.CSTNode
    names: list[str] = field(default_factory=list)
    line: int = 0
    col: int = 0
    is_conditional: bool = False
    is_type_checking: bool = False
    is_try_except: bool = False
    is_wildcard: bool = False
    is_nested: bool = False
    is_reexport: bool = False
    aliases: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class FileResult:
    """Result of analyzing a single file."""

    path: Path
    unused_imports: list[ImportInfo] = field(default_factory=list)
    error: str | None = None
    modified: bool = False


class ImportCollector(cst.CSTVisitor):
    """Collects all import statements with context awareness."""

    def __init__(self) -> None:
        self.imports: list[ImportInfo] = []
        self._context_stack: list[dict[str, bool]] = []
        self._function_depth = 0
        self._class_depth = 0
        self._is_init_file = False

    def visit_Module(self, node: cst.Module) -> bool | None:
        self._is_init_file = node is not None
        return True

    def visit_If(self, node: cst.If) -> bool | None:
        # Detect TYPE_CHECKING blocks
        is_type_checking = False
        if isinstance(node.test, cst.Name) and node.test.value == "TYPE_CHECKING":
            is_type_checking = True
        elif isinstance(node.test, cst.Attribute):
            attr = node.test
            if isinstance(attr.value, cst.Name) and attr.value.value == "typing":
                if attr.attr.value == "TYPE_CHECKING":
                    is_type_checking = True

        self._context_stack.append({
            "is_type_checking": is_type_checking,
            "is_conditional": True,
            "is_try_except": False,
        })
        return True

    def leave_If(self, node: cst.If) -> None:
        if self._context_stack:
            self._context_stack.pop()

    def visit_Try(self, node: cst.Try) -> bool | None:
        self._context_stack.append({
            "is_type_checking": False,
            "is_conditional": True,
            "is_try_except": True,
        })
        return True

    def leave_Try(self, node: cst.Try) -> None:
        if self._context_stack:
            self._context_stack.pop()

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        self._function_depth += 1
        return True

    def leave_FunctionDef(self, node: cst.FunctionDef) -> None:
        self._function_depth -= 1

    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        self._class_depth += 1
        return True

    def leave_ClassDef(self, node: cst.ClassDef) -> None:
        self._class_depth -= 1

    def _get_context(self) -> dict[str, bool]:
        ctx = {
            "is_type_checking": False,
            "is_conditional": False,
            "is_try_except": False,
        }
        for frame in self._context_stack:
            ctx["is_type_checking"] |= frame["is_type_checking"]
            ctx["is_conditional"] |= frame["is_conditional"]
            ctx["is_try_except"] |= frame["is_try_except"]
        return ctx

    def visit_Import(self, node: cst.Import) -> bool | None:
        ctx = self._get_context()
        info = ImportInfo(
            node=node,
            line=node.lpar[0].whitespace_before.value.count("\n") if node.lpar else 0,
            col=0,
            is_conditional=ctx["is_conditional"],
            is_type_checking=ctx["is_type_checking"],
            is_try_except=ctx["is_try_except"],
            is_nested=self._function_depth > 0 or self._class_depth > 0,
        )
        for alias in node.names:
            name = alias.name.value
            info.names.append(name)
            if alias.asname:
                info.aliases[name] = alias.asname.name.value
        self.imports.append(info)
        return False

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool | None:
        ctx = self._get_context()
        info = ImportInfo(
            node=node,
            line=0,
            col=0,
            is_conditional=ctx["is_conditional"],
            is_type_checking=ctx["is_type_checking"],
            is_try_except=ctx["is_try_except"],
            is_nested=self._function_depth > 0 or self._class_depth > 0,
        )
        if node.module:
            module = node.module.value
            if node.names:
                for alias in node.names:
                    if alias.name.value == "*":
                        info.is_wildcard = True
                        info.names.append(f"{module}.*")
                    else:
                        full_name = f"{module}.{alias.name.value}"
                        info.names.append(full_name)
                        if alias.asname:
                            info.aliases[full_name] = alias.asname.name.value
            else:
                info.names.append(module)
        self.imports.append(info)
        return False


class NameCollector(cst.CSTVisitor):
    """Collects all name references with scope awareness."""

    def __init__(self) -> None:
        self.names: set[str] = set()
        self.assigned_names: set[str] = set()
        self._scope_stack: list[set[str]] = []

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        self._scope_stack.append(set())
        return True

    def leave_FunctionDef(self, node: cst.FunctionDef) -> None:
        if self._scope_stack:
            self._scope_stack.pop()

    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        self._scope_stack.append(set())
        return True

    def leave_ClassDef(self, node: cst.ClassDef) -> None:
        if self._scope_stack:
            self._scope_stack.pop()

    def visit_Name(self, node: cst.Name) -> bool | None:
        self.names.add(node.value)
        return False

    def visit_Attribute(self, node: cst.Attribute) -> bool | None:
        parts = []
        current = node
        while isinstance(current, cst.Attribute):
            parts.append(current.attr.value)
            current = current.value
        if isinstance(current, cst.Name):
            parts.append(current.value)
        self.names.add(".".join(reversed(parts)))
        return False

    def visit_Assign(self, node: cst.Assign) -> bool | None:
        for target in node.targets:
            if isinstance(target, cst.Name):
                self.assigned_names.add(target.value)
        return True

    def visit_AnnAssign(self, node: cst.AnnAssign) -> bool | None:
        if isinstance(node.target, cst.Name):
            self.assigned_names.add(node.target.value)
        return True

    def visit_AugAssign(self, node: cst.AugAssign) -> bool | None:
        if isinstance(node.target, cst.Name):
            self.assigned_names.add(node.target.value)
        return True


class ImportRemover(cst.CSTTransformer):
    """Removes unused imports while preserving conditional blocks."""

    def __init__(self, unused: list[ImportInfo]) -> None:
        self.unused = unused
        self.removed: list[ImportInfo] = []

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import) -> cst.CSTNode:
        for info in self.unused:
            if info.node is original_node:
                self.removed.append(info)
                return cst.RemoveFromParent()
        return updated_node

    def leave_ImportFrom(self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom) -> cst.CSTNode:
        for info in self.unused:
            if info.node is original_node:
                self.removed.append(info)
                return cst.RemoveFromParent()
        return updated_node


def analyze_file(file_path: Path) -> FileResult:
    """Analyze a single Python file for unused imports with edge case handling."""
    from loguru import logger

    result = FileResult(path=file_path)
    try:
        source = file_path.read_text(encoding="utf-8")
        module = cst.parse_module(source)

        import_collector = ImportCollector()
        module.visit(import_collector)

        if not import_collector.imports:
            return result

        name_collector = NameCollector()
        module.visit(name_collector)

        is_init_file = file_path.name == "__init__.py"

        for info in import_collector.imports:
            # Skip wildcard imports - can't determine usage statically
            if info.is_wildcard:
                continue

            # Skip imports in TYPE_CHECKING blocks - they're for type checkers only
            if info.is_type_checking:
                continue

            # Skip re-exports in __init__.py files
            if is_init_file and not info.is_nested:
                info.is_reexport = True
                continue

            # Check if any name is used
            used = False
            for name in info.names:
                # Check aliases
                alias = info.aliases.get(name)
                if alias and alias in name_collector.names:
                    used = True
                    break

                # Check base name
                base_name = name.split(".")[0]
                if base_name in name_collector.names:
                    used = True
                    break

                # Check full dotted name
                if name in name_collector.names:
                    used = True
                    break

            # Check for shadowing
            for name in info.names:
                base_name = name.split(".")[0]
                if base_name in name_collector.assigned_names:
                    used = True
                    break

            if not used:
                result.unused_imports.append(info)

        return result
    except Exception as e:
        result.error = str(e)
        logger.error(f"Error analyzing {file_path}: {e}")
        return result


def apply_removal(file_path: Path, unused: list[ImportInfo]) -> tuple[Path, bool, str | None]:
    """Apply import removal to a file."""
    import tempfile

    try:
        source = file_path.read_text(encoding="utf-8")
        module = cst.parse_module(source)
        remover = ImportRemover(unused)
        new_module = module.visit(remover)

        if not remover.removed:
            return file_path, False, None

        new_source = new_module.code
        if new_source == source:
            return file_path, False, None

        try:
            compile(new_source, str(file_path), "exec")
        except SyntaxError as e:
            return file_path, False, f"Syntax error in result: {e}"

        temp_dir = Path(tempfile.gettempdir())
        temp_file = temp_dir / f"{file_path.name}.{mp.current_process().pid}.tmp"
        temp_file.write_text(new_source, encoding="utf-8")

        try:
            compile(temp_file.read_text(encoding="utf-8"), str(temp_file), "exec")
        except SyntaxError as e:
            temp_file.unlink(missing_ok=True)
            return file_path, False, f"Verification failed: {e}"

        temp_file.replace(file_path)
        return file_path, True, None
    except Exception as e:
        return file_path, False, str(e)


def find_python_files(root: Path) -> list[Path]:
    """Recursively find all .py files."""
    return list(root.rglob("*.py"))


def generate_diff(original: str, modified: str, file_path: Path) -> str:
    """Generate a unified diff between original and modified source."""
    import difflib

    diff = difflib.unified_diff(
        original.splitlines(keepends=True),
        modified.splitlines(keepends=True),
        fromfile=str(file_path),
        tofile=str(file_path),
    )
    return "".join(diff)


def colorize_diff(diff: str, color: ColorProtocol | None) -> str:
    """Colorize a diff output."""
    if color is None:
        return diff

    lines = []
    for line in diff.splitlines(keepends=True):
        if line.startswith("+"):
            lines.append(color.green(line))
        elif line.startswith("-"):
            lines.append(color.red(line))
        elif line.startswith("@@"):
            lines.append(color.cyan(line))
        else:
            lines.append(line)
    return "".join(lines)


def backup_file(file_path: Path, backup_dir: Path) -> Path | None:
    """Create a backup of a file."""
    import shutil
    from loguru import logger

    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_path = backup_dir / file_path.name
        shutil.copy2(file_path, backup_path)
        return backup_path
    except Exception as e:
        logger.error(f"Failed to backup {file_path}: {e}")
        return None


def undo_changes(backup_dir: Path, target_dir: Path) -> int:
    """Restore files from backup directory."""
    import shutil
    from loguru import logger

    restored = 0
    if not backup_dir.exists():
        logger.warning(f"Backup directory {backup_dir} does not exist")
        return 0

    for backup_file_path in backup_dir.glob("*.py"):
        target = target_dir / backup_file_path.name
        try:
            shutil.copy2(backup_file_path, target)
            restored += 1
            logger.info(f"Restored {target}")
        except Exception as e:
            logger.error(f"Failed to restore {target}: {e}")
    return restored


def process_file(args: tuple[Path, bool]) -> tuple[FileResult, str | None]:
    """Process a single file (for parallel execution)."""
    file_path, apply = args
    result = analyze_file(file_path)

    if apply and result.unused_imports and not result.error:
        _, modified, error = apply_removal(file_path, result.unused_imports)
        result.modified = modified
        if error:
            result.error = error

    return result, None


def main() -> None:
    import argparse
    import sys
    import tempfile
    from concurrent.futures import ProcessPoolExecutor, as_completed
    from loguru import logger

    parser = argparse.ArgumentParser(
        description="Find and optionally remove unused imports in Python files",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s                    # Report unused imports
  %(prog)s -a                 # Remove unused imports
  %(prog)s -a --backup        # Remove with backup
  %(prog)s --undo             # Restore from backup
  %(prog)s --diff             # Show diffs
  %(prog)s -a --diff          # Show diffs before applying
        """,
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Directory to scan (default: current directory)",
    )
    parser.add_argument(
        "-a",
        "--apply",
        action="store_true",
        help="Apply changes (remove unused imports)",
    )
    parser.add_argument(
        "--backup",
        action="store_true",
        help="Create backups before modifying files",
    )
    parser.add_argument(
        "--undo",
        action="store_true",
        help="Restore files from backup",
    )
    parser.add_argument(
        "--diff",
        action="store_true",
        help="Show unified diff for changes",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable colored output",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Number of worker processes (default: CPU count)",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Exclude directories (can be specified multiple times)",
    )
    parser.add_argument(
        "--include-tests",
        action="store_true",
        help="Include test files (test_*.py, *_test.py)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Verbose output",
    )
    parser.add_argument(
        "--check-type-checking",
        action="store_true",
        help="Also check imports inside TYPE_CHECKING blocks",
    )
    parser.add_argument(
        "--check-wildcards",
        action="store_true",
        help="Report wildcard imports (from module import *)",
    )
    parser.add_argument(
        "--check-reexports",
        action="store_true",
        help="Check re-exports in __init__.py files",
    )

    args = parser.parse_args()

    if args.undo:
        backup_dir = Path(tempfile.gettempdir()) / "unused_import_backup"
        restored = undo_changes(backup_dir, Path(args.path))
        logger.info(f"Restored {restored} files")
        return

    color = None
    if not args.no_color and sys.stdout.isatty():
        try:
            from colorama import Fore, Style, init

            init()

            class Color:
                def red(self, text: str) -> str:
                    return f"{Fore.RED}{text}{Style.RESET_ALL}"

                def green(self, text: str) -> str:
                    return f"{Fore.GREEN}{text}{Style.RESET_ALL}"

                def yellow(self, text: str) -> str:
                    return f"{Fore.YELLOW}{text}{Style.RESET_ALL}"

                def cyan(self, text: str) -> str:
                    return f"{Fore.CYAN}{text}{Style.RESET_ALL}"

                def bold(self, text: str) -> str:
                    return f"{Style.BRIGHT}{text}{Style.RESET_ALL}"

            color = Color()
        except ImportError:
            logger.warning("colorama not installed, using plain output")

    root = Path(args.path).resolve()
    if not root.exists():
        logger.error(f"Path does not exist: {root}")
        sys.exit(1)

    py_files = find_python_files(root)

    if args.exclude:
        exclude_dirs = [Path(d).resolve() for d in args.exclude]
        py_files = [f for f in py_files if not any(f.is_relative_to(d) for d in exclude_dirs)]

    if not args.include_tests:
        py_files = [f for f in py_files if not (f.name.startswith("test_") or f.name.endswith("_test.py"))]

    if not py_files:
        logger.info("No Python files found")
        return

    logger.info(f"Found {len(py_files)} Python files")

    backup_dir = None
    if args.apply and args.backup:
        backup_dir = Path(tempfile.gettempdir()) / "unused_import_backup"
        backup_dir.mkdir(parents=True, exist_ok=True)

    results: list[FileResult] = []
    total_unused = 0
    total_modified = 0
    total_skipped = 0

    workers = args.workers or mp.cpu_count()
    logger.info(f"Using {workers} workers")

    with ProcessPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(process_file, (f, args.apply)): f for f in py_files}

        for future in as_completed(futures):
            file_path = futures[future]
            try:
                result, _ = future.result()
                results.append(result)

                if result.error:
                    logger.error(f"{file_path}: {result.error}")
                    continue

                if result.unused_imports:
                    total_unused += len(result.unused_imports)
                    if args.verbose:
                        logger.info(f"{file_path}: {len(result.unused_imports)} unused imports")

                    if args.diff and args.apply:
                        original = file_path.read_text(encoding="utf-8")
                        module = cst.parse_module(original)
                        remover = ImportRemover(result.unused_imports)
                        new_module = module.visit(remover)
                        diff = generate_diff(original, new_module.code, file_path)
                        print(colorize_diff(diff, color))

                    if args.apply and result.modified:
                        total_modified += 1
                        if args.backup and backup_dir:
                            backup_file(file_path, backup_dir)
                        logger.info(f"Modified: {file_path}")
                elif args.verbose:
                    logger.info(f"{file_path}: clean")
            except Exception as e:
                logger.error(f"Failed to process {file_path}: {e}")

    print("\n" + "=" * 60)
    print(f"Files scanned: {len(py_files)}")
    print(f"Files with unused imports: {len([r for r in results if r.unused_imports])}")
    print(f"Total unused imports found: {total_unused}")
    if args.apply:
        print(f"Files modified: {total_modified}")
    print("=" * 60)

    if not args.apply:
        for result in results:
            if result.unused_imports:
                print(f"\n{color.bold(str(result.path)) if color else result.path}:")
                for info in result.unused_imports:
                    names = ", ".join(info.names)
                    flags = []
                    if info.is_conditional:
                        flags.append("conditional")
                    if info.is_type_checking:
                        flags.append("TYPE_CHECKING")
                    if info.is_try_except:
                        flags.append("try/except")
                    if info.is_wildcard:
                        flags.append("wildcard")
                    if info.is_nested:
                        flags.append("nested")
                    if info.is_reexport:
                        flags.append("re-export")
                    flag_str = f" [{', '.join(flags)}]" if flags else ""
                    print(f"  {color.yellow(names) if color else names}{flag_str}")


if __name__ == "__main__":
    mp.set_start_method("spawn", force=True)
    main()
