#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import multiprocessing as mp
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import libcst as cst
from libcst.metadata import PositionProvider, ScopeProvider


class ColorProtocol(Protocol):
    def red(self, text: str) -> str: ...

    def green(self, text: str) -> str: ...

    def yellow(self, text: str) -> str: ...

    def cyan(self, text: str) -> str: ...

    def bold(self, text: str) -> str: ...


@dataclass(slots=True)
class ImportAliasInfo:
    """Represents a single imported binding within an import statement."""

    bound_name: str
    imported_name: str
    is_wildcard: bool = False
    is_reexport: bool = False
    in_type_checking: bool = False
    in_conditional: bool = False
    line: int = 0
    col: int = 0


@dataclass(slots=True)
class UnusedImportEntry:
    """Represents an unused alias (or full statement) to remove."""

    statement_node: cst.CSTNode
    bound_name: str
    display_name: str
    is_full_statement: bool = False
    line: int = 0
    col: int = 0


@dataclass(slots=True)
class FileResult:
    """Result of analyzing a single file."""

    path: Path
    unused_imports: list[UnusedImportEntry] = field(default_factory=list)
    error: str | None = None
    modified: bool = False


def _is_type_checking_test(test_node: cst.BaseExpression) -> bool:
    """Return True if a conditional test is `TYPE_CHECKING` or `typing.TYPE_CHECKING`."""
    full_name = cst.helpers.get_full_name_for_node(test_node)
    return full_name in {"TYPE_CHECKING", "typing.TYPE_CHECKING"}


def _is_import_error_handler(except_node: cst.ExceptHandler) -> bool:
    """Return True if an `except` handler catches ImportError/ModuleNotFoundError/Exception."""
    if except_node.type is None:
        return True
    full_name = cst.helpers.get_full_name_for_node(except_node.type)
    if full_name in {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}:
        return True
    if isinstance(except_node.type, cst.Tuple):
        for el in except_node.type.elements:
            el_name = cst.helpers.get_full_name_for_node(el.value)
            if el_name in {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}:
                return True
    return False


class ImportAnalyzer(cst.CSTVisitor):
    """Context-aware collector for imports, scopes, re-exports, and symbol references."""

    METADATA_DEPENDENCIES = (PositionProvider, ScopeProvider)

    def __init__(self, is_init_file: bool) -> None:
        self.is_init_file = is_init_file
        self.type_checking_depth = 0
        self.conditional_depth = 0
        self.scope_depth = 0

        # Track collected imports and where they live
        self.collected_imports: list[tuple[cst.CSTNode, ImportAliasInfo, int]] = []
        # Track references: (scope_depth, name, in_annotation)
        self.references: list[tuple[int, str, bool]] = []
        # Track explicit reassignments/bindings per scope_depth: (scope_depth, name)
        self.rebindings: set[tuple[int, str]] = set()
        # Track names listed in __all__
        self.dunder_all_names: set[str] = set()
        self.has_dynamic_all = False

        self._annotation_depth = 0
        self._function_depth = 0
        self._class_depth = 0

    # --- Context helpers ---

    def _in_type_checking(self) -> bool:
        return self.type_checking_depth > 0

    def _in_conditional(self) -> bool:
        return self.conditional_depth > 0 or self.type_checking_depth > 0

    def _in_annotation(self) -> bool:
        return self._annotation_depth > 0

    # --- Scope & control-flow tracking ---

    def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
        self._function_depth += 1
        self.scope_depth += 1

    def leave_FunctionDef(self, node: cst.FunctionDef) -> None:
        self.scope_depth -= 1
        self._function_depth -= 1

    def visit_ClassDef(self, node: cst.ClassDef) -> None:
        self._class_depth += 1
        self.scope_depth += 1

    def leave_ClassDef(self, node: cst.ClassDef) -> None:
        self.scope_depth -= 1
        self._class_depth -= 1

    def visit_If(self, node: cst.If) -> None:
        if _is_type_checking_test(node.test):
            self.type_checking_depth += 1
        else:
            self.conditional_depth += 1

    def leave_If(self, node: cst.If) -> None:
        if _is_type_checking_test(node.test):
            self.type_checking_depth -= 1
        else:
            self.conditional_depth -= 1

    def visit_Try(self, node: cst.Try) -> None:
        for handler in node.handlers:
            if _is_import_error_handler(handler):
                self.conditional_depth += 1
                break

    def leave_Try(self, node: cst.Try) -> None:
        for handler in node.handlers:
            if _is_import_error_handler(handler):
                self.conditional_depth -= 1
                break

    def visit_ExceptHandler(self, node: cst.ExceptHandler) -> None:
        if _is_import_error_handler(node):
            self.conditional_depth += 1

    def leave_ExceptHandler(self, node: cst.ExceptHandler) -> None:
        if _is_import_error_handler(node):
            self.conditional_depth -= 1

    # --- Annotations ---

    def visit_Annotation(self, node: cst.Annotation) -> None:
        self._annotation_depth += 1

    def leave_Annotation(self, node: cst.Annotation) -> None:
        self._annotation_depth -= 1

    def visit_Param(self, node: cst.Param) -> None:
        if node.annotation:
            self._annotation_depth += 1

    def leave_Param(self, node: cst.Param) -> None:
        if node.annotation:
            self._annotation_depth -= 1

    def visit_FunctionDef_returns(self, node: cst.FunctionDef) -> None:
        if node.returns:
            self._annotation_depth += 1

    def leave_FunctionDef_returns(self, node: cst.FunctionDef) -> None:
        if node.returns:
            self._annotation_depth -= 1

    # --- Imports ---

    def visit_Import(self, node: cst.Import) -> bool | None:
        pos = self.get_metadata(PositionProvider, node).start
        for alias in node.names:
            imported_full = cst.helpers.get_full_name_for_node(alias.name) or alias.name.value
            if alias.asname and isinstance(alias.asname.name, cst.Name):
                bound = alias.asname.name.value
            else:
                bound = imported_full.split(".")[0]

            # PEP 484 explicit re-export (`import x as x` at module top-level)
            explicit_reexport = (
                self.scope_depth == 0
                and alias.asname is not None
                and isinstance(alias.asname.name, cst.Name)
                and alias.asname.name.value == imported_full
            )
            info = ImportAliasInfo(
                bound_name=bound,
                imported_name=imported_full,
                is_reexport=explicit_reexport or (self.is_init_file and self.scope_depth == 0),
                in_type_checking=self._in_type_checking(),
                in_conditional=self._in_conditional(),
                line=pos.line,
                col=pos.column,
            )
            self.collected_imports.append((node, info, self.scope_depth))
        return False

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool | None:
        pos = self.get_metadata(PositionProvider, node).start
        module_name = cst.helpers.get_full_name_for_node(node.module) if node.module else ""
        prefix = "." * len(node.relative)
        full_module = f"{prefix}{module_name}" if module_name else prefix

        if isinstance(node.names, cst.ImportStar):
            info = ImportAliasInfo(
                bound_name="*",
                imported_name=full_module or "*",
                is_wildcard=True,
                is_reexport=self.is_init_file and self.scope_depth == 0,
                in_type_checking=self._in_type_checking(),
                in_conditional=self._in_conditional(),
                line=pos.line,
                col=pos.column,
            )
            self.collected_imports.append((node, info, self.scope_depth))
            return False

        for alias in node.names:
            raw_name = alias.name.value
            if alias.asname and isinstance(alias.asname.name, cst.Name):
                bound = alias.asname.name.value
                explicit_reexport = self.scope_depth == 0 and bound == raw_name
            else:
                bound = raw_name
                explicit_reexport = False

            imported_target = f"{full_module}.{raw_name}".lstrip(".")
            info = ImportAliasInfo(
                bound_name=bound,
                imported_name=imported_target,
                is_reexport=explicit_reexport or (self.is_init_file and self.scope_depth == 0),
                in_type_checking=self._in_type_checking(),
                in_conditional=self._in_conditional(),
                line=pos.line,
                col=pos.column,
            )
            self.collected_imports.append((node, info, self.scope_depth))
        return False

    # --- Assignments & __all__ tracking ---

    def visit_Assign(self, node: cst.Assign) -> None:
        for assign_target in node.targets:
            target = assign_target.target
            if isinstance(target, cst.Name) and target.value == "__all__" and self.scope_depth == 0:
                self._extract_dunder_all(node.value)
            self._record_target_bindings(target)

    def visit_AnnAssign(self, node: cst.AnnAssign) -> None:
        if (
            isinstance(node.target, cst.Name)
            and node.target.value == "__all__"
            and self.scope_depth == 0
            and node.value
        ):
            self._extract_dunder_all(node.value)
        self._record_target_bindings(node.target)

    def visit_AugAssign(self, node: cst.AugAssign) -> None:
        if isinstance(node.target, cst.Name) and node.target.value == "__all__" and self.scope_depth == 0:
            self.has_dynamic_all = True
        self._record_target_bindings(node.target)

    def _record_target_bindings(self, target: cst.BaseAssignTargetExpression) -> None:
        if isinstance(target, cst.Name):
            self.rebindings.add((self.scope_depth, target.value))
        elif isinstance(target, (cst.Tuple, cst.List)):
            for el in target.elements:
                if isinstance(el.value, cst.BaseAssignTargetExpression):
                    self._record_target_bindings(el.value)

    def _extract_dunder_all(self, value: cst.BaseExpression) -> None:
        if isinstance(value, (cst.List, cst.Tuple, cst.Set)):
            for el in value.elements:
                if isinstance(el.value, cst.SimpleString):
                    self.dunder_all_names.add(el.value.evaluated_value or el.value.value.strip("'\""))
                else:
                    self.has_dynamic_all = True
        else:
            self.has_dynamic_all = True

    # --- References ---

    def visit_Name(self, node: cst.Name) -> None:
        self.references.append((self.scope_depth, node.value, self._in_annotation()))

    def visit_SimpleString(self, node: cst.SimpleString) -> None:
        # Handle stringified forward-ref type annotations like "MyClass" or "pkg.MyClass"
        if self._in_annotation():
            evaluated = node.evaluated_value
            if isinstance(evaluated, str):
                root_ident = evaluated.split("[", 1)[0].split(".", 1)[0].strip()
                if root_ident.isidentifier():
                    self.references.append((self.scope_depth, root_ident, True))


class ImportRemover(cst.CSTTransformer):
    """Removes unused import aliases or entire unused import statements."""

    def __init__(self, unused: list[UnusedImportEntry]) -> None:
        self.unused = unused
        self.removed_count = 0
        self._full_stmt_nodes: set[cst.CSTNode] = {e.statement_node for e in unused if e.is_full_statement}
        self._unused_names_by_node: dict[cst.CSTNode, set[str]] = {}
        for entry in unused:
            if not entry.is_full_statement:
                self._unused_names_by_node.setdefault(entry.statement_node, set()).add(entry.bound_name)

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import) -> cst.CSTNode:
        if original_node in self._full_stmt_nodes:
            self.removed_count += 1
            return cst.RemoveFromParent()

        to_drop = self._unused_names_by_node.get(original_node)
        if not to_drop:
            return updated_node

        kept: list[cst.ImportAlias] = []
        for alias in updated_node.names:
            imported_full = cst.helpers.get_full_name_for_node(alias.name) or alias.name.value
            bound = (
                alias.asname.name.value
                if alias.asname and isinstance(alias.asname.name, cst.Name)
                else imported_full.split(".")[0]
            )
            if bound in to_drop:
                self.removed_count += 1
            else:
                kept.append(alias)

        if not kept:
            return cst.RemoveFromParent()

        new_aliases = []
        for idx, alias in enumerate(kept):
            is_last = idx == len(kept) - 1
            new_aliases.append(alias.with_changes(comma=cst.MaybeSentinel.DEFAULT if not is_last else None))
        return updated_node.with_changes(names=tuple(new_aliases))

    def leave_ImportFrom(self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom) -> cst.CSTNode:
        if original_node in self._full_stmt_nodes:
            self.removed_count += 1
            return cst.RemoveFromParent()

        to_drop = self._unused_names_by_node.get(original_node)
        if not to_drop or isinstance(updated_node.names, cst.ImportStar):
            return updated_node

        kept: list[cst.ImportAlias] = []
        for alias in updated_node.names:
            raw_name = alias.name.value
            bound = alias.asname.name.value if alias.asname and isinstance(alias.asname.name, cst.Name) else raw_name
            if bound in to_drop:
                self.removed_count += 1
            else:
                kept.append(alias)

        if not kept:
            return cst.RemoveFromParent()

        new_aliases = []
        for idx, alias in enumerate(kept):
            is_last = idx == len(kept) - 1
            new_aliases.append(alias.with_changes(comma=cst.MaybeSentinel.DEFAULT if not is_last else None))
        return updated_node.with_changes(names=tuple(new_aliases))


def _is_bound_name_used(
    info: ImportAliasInfo,
    imp_scope_depth: int,
    analyzer: ImportAnalyzer,
) -> bool:
    """Determine whether an imported binding is used within its valid scope and context."""
    if info.is_wildcard:
        return True
    if analyzer.has_dynamic_all or info.bound_name in analyzer.dunder_all_names:
        return True
    if info.is_reexport and not info.in_type_checking:
        return True
    if info.in_conditional and not info.in_type_checking:
        # Conservative: runtime conditional / ImportError imports may execute on other platforms/envs
        return True

    # Check references visible at or deeper than the import's scope depth.
    # For top-level imports (depth 0), any reference at depth >= 0 matches.
    # For nested imports (depth > 0), match references within that nested scope (`ref_depth >= imp_scope_depth`).
    for ref_depth, ref_name, in_annotation in analyzer.references:
        if ref_name != info.bound_name:
            continue
        if imp_scope_depth == 0 and ref_depth < 0:
            continue
        if imp_scope_depth > 0 and ref_depth < imp_scope_depth:
            continue
        if info.in_type_checking and not in_annotation:
            # TYPE_CHECKING imports are primarily for annotations; don't let accidental runtime shadowing keep them
            continue
        return True

    return False


def analyze_file(file_path: Path) -> FileResult:
    """Analyze a single Python file for unused imports."""
    from loguru import logger

    result = FileResult(path=file_path)
    try:
        source = file_path.read_text(encoding="utf-8")
        tree = cst.parse_module(source)
        wrapper = cst.MetadataWrapper(tree)

        analyzer = ImportAnalyzer(is_init_file=file_path.name == "__init__.py")
        wrapper.visit(analyzer)

        if not analyzer.collected_imports:
            return result

        # Group aliases per statement node to decide if the entire statement or only specific aliases are unused
        aliases_by_stmt: dict[cst.CSTNode, list[tuple[ImportAliasInfo, int, bool]]] = {}
        for stmt_node, info, scope_depth in analyzer.collected_imports:
            used = _is_bound_name_used(info, scope_depth, analyzer)
            aliases_by_stmt.setdefault(stmt_node, []).append((info, scope_depth, used))

        for stmt_node, entries in aliases_by_stmt.items():
            all_unused = all(not used for _, _, used in entries)
            for info, _, used in entries:
                if not used:
                    result.unused_imports.append(
                        UnusedImportEntry(
                            statement_node=stmt_node,
                            bound_name=info.bound_name,
                            display_name=(
                                info.bound_name
                                if info.bound_name == info.imported_name
                                else f"{info.imported_name} (as {info.bound_name})"
                            ),
                            is_full_statement=all_unused,
                            line=info.line,
                            col=info.col,
                        )
                    )

        return result
    except Exception as e:
        result.error = str(e)
        logger.error(f"Error analyzing {file_path}: {e}")
        return result


def build_modified_source(source: str, unused: list[UnusedImportEntry]) -> tuple[str | None, str | None]:
    """Return (new_source, error) after applying unused import removals."""
    try:
        module = cst.parse_module(source)
        remover = ImportRemover(unused)
        new_module = module.visit(remover)
        if remover.removed_count == 0:
            return None, None
        new_source = new_module.code
        if new_source == source:
            return None, None
        compile(new_source, "<memory>", "exec")
        return new_source, None
    except SyntaxError as e:
        return None, f"Syntax error in transformed code: {e}"
    except Exception as e:
        return None, str(e)


def apply_removal(file_path: Path, unused: list[UnusedImportEntry]) -> tuple[Path, bool, str | None]:
    """Apply import removal safely using atomic temp-file replacement."""
    import tempfile

    try:
        source = file_path.read_text(encoding="utf-8")
        new_source, err = build_modified_source(source, unused)
        if err:
            return file_path, False, err
        if new_source is None:
            return file_path, False, None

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
    if root.is_file() and root.suffix == ".py":
        return [root]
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


def backup_file(file_path: Path, root: Path, backup_dir: Path) -> Path | None:
    """Create a relative backup of a file preserving directory structure."""
    import shutil
    from loguru import logger

    try:
        rel_path = file_path.relative_to(root) if file_path.is_relative_to(root) else Path(file_path.name)
        backup_path = backup_dir / rel_path
        backup_path.parent.mkdir(parents=True, exist_ok=True)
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

    for backup_file_path in backup_dir.rglob("*.py"):
        rel_path = backup_file_path.relative_to(backup_dir)
        target = target_dir / rel_path
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup_file_path, target)
            restored += 1
            logger.info(f"Restored {target}")
        except Exception as e:
            logger.error(f"Failed to restore {target}: {e}")
    return restored


def process_file(args: tuple[Path, Path, Path | None, bool]) -> tuple[FileResult, str | None]:
    """Process a single file (for parallel execution)."""
    file_path, root, backup_dir, apply = args
    result = analyze_file(file_path)

    if apply and result.unused_imports and not result.error:
        if backup_dir is not None:
            backup_file(file_path, root, backup_dir)
        _, modified, error = apply_removal(file_path, result.unused_imports)
        result.modified = modified
        if error:
            result.error = error

    return result, None


def main() -> None:
    import argparse
    import os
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
        help="Directory or file to scan (default: current directory)",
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

    args = parser.parse_args()
    root = Path(args.path).resolve()

    if args.undo:
        backup_dir = Path(tempfile.gettempdir()) / "unused_import_backup"
        restored = undo_changes(backup_dir, root)
        logger.info(f"Restored {restored} files")
        return

    color: ColorProtocol | None = None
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

    backup_dir: Path | None = None
    if args.apply and args.backup:
        backup_dir = Path(tempfile.gettempdir()) / "unused_import_backup"
        backup_dir.mkdir(parents=True, exist_ok=True)

    results: list[FileResult] = []
    total_unused = 0
    total_modified = 0

    workers = args.workers or (os.cpu_count() or 1)
    logger.info(f"Using {workers} workers")

    with ProcessPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(process_file, (f, root, backup_dir, args.apply)): f for f in py_files}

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

                    if args.diff:
                        # Note: if --apply already ran, read current file; otherwise compute preview
                        current_source = file_path.read_text(encoding="utf-8")
                        if args.apply and result.modified:
                            logger.info(f"Applied changes to {file_path} (run without -a with --diff to preview)")
                        else:
                            new_src, _ = build_modified_source(current_source, result.unused_imports)
                            if new_src is not None:
                                diff = generate_diff(current_source, new_src, file_path)
                                print(colorize_diff(diff, color))

                    if args.apply and result.modified:
                        total_modified += 1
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
                    loc = f" (L{info.line})" if info.line else ""
                    label = f"{info.display_name}{loc}"
                    print(f"  {color.yellow(label) if color else label}")


if __name__ == "__main__":
    mp.set_start_method("spawn", force=True)
    main()
