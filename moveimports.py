#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import argparse
import os
from dataclasses import dataclass, field
from multiprocessing import Pool
from pathlib import Path
from typing import (
    IO,
    Callable,
    DefaultDict,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    NoReturn,
    Optional,
    Sequence,
    Set,
    TextIO,
    Tuple,
    TypeGuard,
    Union,
)

import libcst as cst
from libcst.metadata import MetadataWrapper
from libcst.metadata.scope_provider import (
    Access,
    Assignment,
    ClassScope,
    FunctionScope,
    GlobalScope,
    ImportAssignment,
    Scope,
)

__all__ = [
    "FileResult",
    "InvalidPythonError",
    "analyze",
    "build_parser",
    "color_diff",
    "discover_files",
    "main",
    "move_imports",
    "process_file",
    "validate_python_code",
]

Owner = Union[cst.FunctionDef, cst.ClassDef]
SmallImport = Union[cst.Import, cst.ImportFrom]
OwnerScope = Union[FunctionScope, ClassScope]
StatIdentity = Tuple[int, int, int, int, int, int, int]
Plan = Dict[Tuple[int, int], Optional[SmallImport]]
Inserts = DefaultDict[int, List[cst.SimpleStatementLine]]
ColorMode = str

WORKERS: int = 4
READ_CHUNK: int = 1 << 20
MAX_CHUNKSIZE: int = 16
DISCOVER_SUFFIXES: Tuple[str, ...] = (".py", ".pyw")
SKIP_DIRS: frozenset[str] = frozenset({
    ".cache",
    ".git",
    ".hg",
    ".mypy_cache",
    ".nox",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "env",
    "node_modules",
    "venv",
})


@dataclass(frozen=True, slots=True)
class FileResult:
    path: Path
    changed: bool
    diff: str = ""
    error: Optional[str] = None


@dataclass(slots=True)
class DiscoveryState:
    seen: Set[Path] = field(default_factory=set)
    discovered: int = 0
    errors: int = 0


class InvalidPythonError(ValueError):
    pass


def binding_name(alias: cst.ImportAlias) -> str:
    from typing import cast

    if alias.asname is not None:
        return cast(cst.Name, alias.asname.name).value
    name: cst.BaseExpression = alias.name
    while isinstance(name, cst.Attribute):
        name = name.value
    return cast(cst.Name, name).value


def is_import(node: cst.CSTNode) -> TypeGuard[SmallImport]:
    return isinstance(node, (cst.Import, cst.ImportFrom))


def is_future_import(node: cst.CSTNode) -> bool:
    return (
        isinstance(node, cst.ImportFrom)
        and isinstance(node.module, cst.Name)
        and node.module.value == "__future__"
        and not node.relative
    )


def owner_for_access(scope: Scope) -> Optional[Tuple[Owner, OwnerScope]]:
    from libcst.metadata.scope_provider import AnnotationScope

    access_scope: Scope = scope
    while not isinstance(scope, GlobalScope):
        node: Optional[cst.CSTNode] = getattr(scope, "node", None)
        if isinstance(scope, FunctionScope) and isinstance(node, cst.FunctionDef):
            return node, scope
        if isinstance(scope, ClassScope) and isinstance(node, cst.ClassDef):
            if scope is access_scope or (isinstance(access_scope, AnnotationScope) and access_scope.parent is scope):
                return node, scope
        scope = scope.parent
    return None


def root_name(node: cst.BaseExpression) -> Optional[str]:
    while isinstance(node, cst.Attribute):
        node = node.value
    return node.value if isinstance(node, cst.Name) else None


def references_import(
    ref: Access,
    name: str,
    assignments: Sequence[ImportAssignment],
) -> bool:
    from libcst.metadata.scope_provider import ComprehensionScope

    if not isinstance(ref.scope, (FunctionScope, ComprehensionScope)):
        return True
    if root_name(ref.node) != name:
        return True
    root_assignments: Set[object] = set(ref.scope[name])
    return any(assignment.name == name and assignment in root_assignments for assignment in assignments)


class _CommentFinder(cst.CSTVisitor):
    def __init__(self) -> None:
        super().__init__()
        self.found: bool = False

    def visit_Comment(self, node: cst.Comment) -> None:
        self.found = True


def contains_comment(node: cst.CSTNode) -> bool:
    finder = _CommentFinder()
    node.visit(finder)
    return finder.found


def subset_import(
    original: SmallImport,
    aliases: Sequence[cst.ImportAlias],
    *,
    inserted: bool,
) -> SmallImport:
    names: List[cst.ImportAlias] = list(aliases)
    assert not isinstance(original.names, cst.ImportStar)
    if isinstance(original, cst.ImportFrom) and original.lpar is not None:
        original_last: cst.ImportAlias = original.names[-1]
        names[-1] = names[-1].with_changes(comma=original_last.comma)
    else:
        names[-1] = names[-1].with_changes(comma=cst.MaybeSentinel.DEFAULT)
    return original.with_changes(
        names=names,
        semicolon=cst.MaybeSentinel.DEFAULT if inserted else original.semicolon,
    )


def is_docstring(stmt: cst.SimpleStatementLine) -> bool:
    if not stmt.body:
        return False
    first: cst.BaseSmallStatement = stmt.body[0]
    return isinstance(first, cst.Expr) and isinstance(first.value, (cst.SimpleString, cst.ConcatenatedString))


def block_for_insertion(
    body: cst.BaseSuite,
    imports: Sequence[cst.SimpleStatementLine],
) -> cst.IndentedBlock:
    if isinstance(body, cst.SimpleStatementSuite):
        body = cst.IndentedBlock(
            body=[
                cst.SimpleStatementLine(
                    body=list(body.body),
                    trailing_whitespace=body.trailing_whitespace,
                )
            ]
        )
    assert isinstance(body, cst.IndentedBlock)
    statements: List[cst.BaseStatement] = list(body.body)
    if statements and isinstance(statements[0], cst.SimpleStatementLine):
        first: cst.SimpleStatementLine = statements[0]
        if is_docstring(first) and len(first.body) > 1:
            doc: cst.BaseSmallStatement = first.body[0].with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
            statements[:1] = [
                cst.SimpleStatementLine(body=[doc], leading_lines=first.leading_lines),
                first.with_changes(body=first.body[1:], leading_lines=()),
            ]
    index: int = (
        1 if statements and isinstance(statements[0], cst.SimpleStatementLine) and is_docstring(statements[0]) else 0
    )
    statements[index:index] = list(imports)
    return body.with_changes(body=statements)


class GlobalDeclarations(cst.CSTVisitor):
    def __init__(self, scopes: Mapping[cst.CSTNode, Scope]) -> None:
        from collections import defaultdict

        super().__init__()
        self.scopes: Mapping[cst.CSTNode, Scope] = scopes
        self.names: DefaultDict[Scope, Set[str]] = defaultdict(set)

    def visit_Global(self, node: cst.Global) -> None:
        scope: Optional[Scope] = self.scopes.get(node)
        if scope is not None:
            self.names[scope].update(item.name.value for item in node.names)


def analyze(
    module: cst.Module,
    wrapper: MetadataWrapper,
) -> Tuple[Plan, Inserts]:
    from collections import defaultdict
    from typing import cast
    from libcst.metadata import ScopeProvider

    scopes: Mapping[cst.CSTNode, Scope] = cast(Mapping[cst.CSTNode, Scope], wrapper.resolve(ScopeProvider))
    global_scope: GlobalScope = cast(GlobalScope, scopes[module])
    declarations = GlobalDeclarations(scopes)
    module.visit(declarations)

    assignments_by_alias: DefaultDict[Tuple[int, int], List[ImportAssignment]] = defaultdict(list)
    raw_assignment: object
    for raw_assignment in global_scope.assignments:
        if isinstance(raw_assignment, ImportAssignment):
            assignment: ImportAssignment = raw_assignment
            assignments_by_alias[(id(assignment.node), id(assignment.as_name))].append(assignment)

    plan: Plan = {}
    inserts: Inserts = defaultdict(list)
    future_annotations: bool = any(
        isinstance(stmt, cst.SimpleStatementLine)
        and any(
            isinstance(small, cst.ImportFrom)
            and is_future_import(small)
            and not isinstance(small.names, cst.ImportStar)
            and any(isinstance(alias.name, cst.Name) and alias.name.value == "annotations" for alias in small.names)
            for small in stmt.body
        )
        for stmt in module.body
    )

    i: int
    statement: cst.BaseStatement
    all_names: Set[str] = set()
    all_stmt: cst.BaseStatement
    for all_stmt in module.body:
        if not isinstance(all_stmt, cst.SimpleStatementLine) or len(all_stmt.body) != 1:
            continue
        expr: cst.BaseSmallStatement = all_stmt.body[0]
        if not isinstance(expr, cst.Assign) or len(expr.targets) != 1:
            continue
        target: cst.AssignTarget = expr.targets[0]
        if not isinstance(target.target, cst.Name) or target.target.value != "__all__":
            continue
        if not isinstance(expr.value, cst.List):
            continue
        element: cst.BaseElement
        for element in cst.ensure_type(expr.value, cst.List).elements:
            evaluated: object = getattr(element.value, "evaluated_value", None)
            if isinstance(evaluated, bytes):
                evaluated = evaluated.decode("utf-8", "replace")
            if isinstance(evaluated, str):
                all_names.add(evaluated)
    for i, statement in enumerate(module.body):
        if not isinstance(statement, cst.SimpleStatementLine):
            continue
        j: int
        small: cst.BaseSmallStatement
        for j, small in enumerate(statement.body):
            if not is_import(small):
                continue
            if is_future_import(small) or isinstance(small.names, cst.ImportStar):
                continue
            groups: DefaultDict[int, List[cst.ImportAlias]] = defaultdict(list)
            kept: List[cst.ImportAlias] = []
            alias: cst.ImportAlias
            for alias in small.names:
                name: str = binding_name(alias)
                bound_node: cst.BaseExpression = alias.asname.name if alias.asname else alias.name
                assignments: List[ImportAssignment] = assignments_by_alias.get((id(small), id(bound_node)), [])
                if not assignments or len(global_scope.assignments[name]) != 1 or name in all_names:
                    kept.append(alias)
                    continue
                references: Set[Access] = {
                    ref
                    for assignment in assignments
                    for ref in assignment.references
                    if references_import(ref, name, assignments)
                }
                destinations: Dict[int, Tuple[Owner, OwnerScope]] = {}
                unsafe: bool = not references
                ref: Access
                for ref in references:
                    if ref.is_annotation and (
                        future_annotations or isinstance(ref.node, (cst.SimpleString, cst.ConcatenatedString))
                    ):
                        unsafe = True
                        break
                    result: Optional[Tuple[Owner, OwnerScope]] = owner_for_access(ref.scope)
                    if result is None:
                        unsafe = True
                        break
                    owner, owner_scope = result
                    if name in declarations.names.get(owner_scope, set()) or owner_scope.assignments[name]:
                        unsafe = True
                        break
                    destinations[id(owner)] = result
                if unsafe:
                    kept.append(alias)
                    continue
                for key in destinations:
                    groups[key].append(alias)
            if not groups:
                continue
            split: bool = bool(kept) or len(groups) > 1
            comment_on_line: bool = contains_comment(statement)
            comment_in_import: bool = contains_comment(small)
            if (split and comment_in_import) or (comment_on_line and (split or len(statement.body) > 1)):
                continue
            all_to_one: bool = not kept and len(groups) == 1
            if all_to_one and len(statement.body) == 1:
                owner_id: int = next(iter(groups))
                leading: Sequence[cst.EmptyLine] = (
                    statement.leading_lines if any(line.comment is not None for line in statement.leading_lines) else ()
                )
                moved_line: cst.SimpleStatementLine = statement.with_changes(
                    body=[small.with_changes(semicolon=cst.MaybeSentinel.DEFAULT)],
                    leading_lines=leading,
                )
                if (
                    isinstance(small.semicolon, cst.Semicolon)
                    and isinstance(small.semicolon.whitespace_after, cst.SimpleWhitespace)
                    and statement.trailing_whitespace.comment is not None
                ):
                    spacing: str = (
                        small.semicolon.whitespace_after.value + statement.trailing_whitespace.whitespace.value
                    )
                    moved_line = moved_line.with_changes(
                        trailing_whitespace=statement.trailing_whitespace.with_changes(
                            whitespace=cst.SimpleWhitespace(value=spacing)
                        )
                    )
                inserts[owner_id].append(moved_line)
            else:
                for owner_id, aliases in groups.items():
                    if all_to_one:
                        imported: SmallImport = small.with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
                    else:
                        imported = subset_import(small, aliases, inserted=True)
                    inserts[owner_id].append(cst.SimpleStatementLine(body=[imported]))
            plan[(i, j)] = subset_import(small, kept, inserted=False) if kept else None
    return plan, inserts


class ImportMover(cst.CSTTransformer):
    def __init__(self, plan: Plan, inserts: Inserts) -> None:
        self.plan: Plan = plan
        self.inserts: Inserts = inserts

    def leave_FunctionDef(
        self,
        original_node: cst.FunctionDef,
        updated_node: cst.FunctionDef,
    ) -> cst.FunctionDef:
        lines: List[cst.SimpleStatementLine] = self.inserts.get(id(original_node), [])
        if not lines:
            return updated_node
        return updated_node.with_changes(body=block_for_insertion(updated_node.body, lines))

    def leave_ClassDef(
        self,
        original_node: cst.ClassDef,
        updated_node: cst.ClassDef,
    ) -> cst.ClassDef:
        lines: List[cst.SimpleStatementLine] = self.inserts.get(id(original_node), [])
        if not lines:
            return updated_node
        return updated_node.with_changes(body=block_for_insertion(updated_node.body, lines))

    def leave_Module(
        self,
        original_node: cst.Module,
        updated_node: cst.Module,
    ) -> cst.Module:
        new_body: List[cst.BaseStatement] = []
        first_original_index: Optional[int] = None
        i: int
        original: cst.BaseStatement
        updated: cst.BaseStatement
        for i, (original, updated) in enumerate(zip(original_node.body, updated_node.body)):
            if not isinstance(original, cst.SimpleStatementLine):
                if first_original_index is None:
                    first_original_index = i
                new_body.append(updated)
                continue
            assert isinstance(updated, cst.SimpleStatementLine)
            items: List[cst.BaseSmallStatement] = []
            last_kept: int = -1
            j: int
            updated_small: cst.BaseSmallStatement
            for j, updated_small in enumerate(updated.body):
                replacement: Optional[cst.BaseSmallStatement] = self.plan.get((i, j))
                if replacement is None and (i, j) not in self.plan:
                    replacement = updated_small
                if replacement is not None:
                    items.append(replacement)
                    last_kept = j
            if items:
                if last_kept < len(original.body) - 1:
                    items[-1] = items[-1].with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
                if first_original_index is None:
                    first_original_index = i
                new_body.append(updated.with_changes(body=items))
        if new_body and first_original_index and isinstance(new_body[0], cst.SimpleStatementLine):
            first_stmt: cst.SimpleStatementLine = new_body[0]
            leading_lines: List[cst.EmptyLine] = list(first_stmt.leading_lines)
            while leading_lines and leading_lines[0].comment is None:
                leading_lines.pop(0)
            new_body[0] = first_stmt.with_changes(leading_lines=leading_lines)
        return updated_node.with_changes(body=new_body)


def validate_python_code(
    source: str,
    *,
    filename: str = "<string>",
    encoding: str = "utf-8",
) -> None:
    if source.startswith("\ufeff") and encoding.lower().replace("_", "-") in (
        "utf-8-sig",
        "utf-8",
    ):
        source = source[1:]
    try:
        compile(source.encode(encoding), filename, "exec", dont_inherit=True)
    except (SyntaxError, UnicodeError, ValueError) as exc:
        raise InvalidPythonError(f"Invalid Python generated for {filename}: {exc}") from exc


def move_imports(
    source: str,
    *,
    filename: str = "<string>",
    encoding: str = "utf-8",
) -> str:
    bom: str = "\ufeff" if source.startswith("\ufeff") else ""
    wrapper: MetadataWrapper = MetadataWrapper(cst.parse_module(source[len(bom) :]))
    plan: Plan
    inserts: Inserts
    plan, inserts = analyze(wrapper.module, wrapper)
    result: str = bom + wrapper.module.visit(ImportMover(plan, inserts)).code
    validate_python_code(result, filename=filename, encoding=encoding)
    return result


def _make_diff(path: Path, before: str, after: str) -> str:
    import difflib

    return "".join(
        line + "\n"
        for line in difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile=str(path),
            tofile=str(path),
            lineterm="",
        )
    )


def _color_enabled(mode: ColorMode, stream: IO[str]) -> bool:
    return mode == "always" or (mode == "auto" and stream.isatty())


def _style(text: str, ansi_code: str, enabled: bool) -> str:
    return f"\x1b[{ansi_code}m{text}\x1b[0m" if enabled else text


def color_diff(diff: str, *, enabled: bool) -> str:
    if not enabled:
        return diff
    output: List[str] = []
    line: str
    for line in diff.splitlines(keepends=True):
        content: str = line.rstrip("\r\n")
        newline: str = line[len(content) :]
        if content.startswith(("--- ", "+++ ")):
            code = "1;36"
        elif content.startswith("@@"):
            code = "36"
        elif content.startswith("-"):
            code = "31"
        elif content.startswith("+"):
            code = "32"
        else:
            output.append(line)
            continue
        output.append(_style(content, code, True) + newline)
    return "".join(output)


def _stat_identity(info: os.stat_result) -> StatIdentity:
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_mode,
        info.st_nlink,
    )


def _write_atomic(path: Path, data: bytes, original: os.stat_result) -> None:
    import stat
    import tempfile

    target: Path = path.resolve(strict=True)
    if original.st_nlink > 1:
        raise RuntimeError(f"Cannot atomically replace hard-linked file: {path}")
    temporary: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=target.parent,
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        os.chmod(temporary, stat.S_IMODE(original.st_mode))
        if _stat_identity(target.stat()) != _stat_identity(original):
            raise RuntimeError(f"File changed during processing; refusing overwrite: {path}")
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _read_source(path: Path) -> Tuple[os.stat_result, str, str]:
    import io
    import stat
    import tokenize

    fd: int = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_BINARY", 0))
    try:
        try:
            before: os.stat_result = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                raise RuntimeError(f"Not a regular file: {path}")
            if hasattr(os, "get_blocking") and not os.get_blocking(fd):
                os.set_blocking(fd, True)
        except OSError:
            raise RuntimeError(f"Cannot read {path} (special file or permission denied)")
        chunks: List[bytes] = []
        while True:
            chunk: bytes = os.read(fd, READ_CHUNK)
            if not chunk:
                break
            chunks.append(chunk)
        if _stat_identity(os.fstat(fd)) != _stat_identity(before):
            raise RuntimeError(f"File changed while being read: {path}")
    finally:
        os.close(fd)
    raw: bytes = b"".join(chunks)
    encoding: str = tokenize.detect_encoding(io.BytesIO(raw).readline)[0]
    return before, raw.decode(encoding), encoding


def _process_one(
    path: Path,
    *,
    dry_run: bool,
    include_diff: bool,
) -> FileResult:
    try:
        original: os.stat_result
        source: str
        encoding: str
        original, source, encoding = _read_source(path)
        try:
            compile(source, str(path), "exec", dont_inherit=True)
        except (SyntaxError, UnicodeError, ValueError) as exc:
            raise InvalidPythonError(f"Invalid Python in {path}: {exc}") from exc
        if "import" not in source:
            return FileResult(path=path, changed=False)
        updated: str = move_imports(source, filename=str(path), encoding=encoding)
        if updated == source:
            return FileResult(path=path, changed=False)
        if original.st_nlink > 1:
            raise RuntimeError(f"Cannot atomically replace hard-linked file: {path}")
        diff: str = _make_diff(path, source, updated) if include_diff else ""
        if not dry_run:
            _write_atomic(path, updated.encode(encoding), original)
        return FileResult(path=path, changed=True, diff=diff)
    except Exception as exc:
        return FileResult(
            path=path,
            changed=False,
            error=f"{type(exc).__name__}: {exc}",
        )


def process_file(path: Path) -> FileResult:
    from loguru import logger

    result: FileResult = _process_one(path, dry_run=False, include_diff=False)
    if result.error is not None:
        logger.error("Failed {}: {}", path, result.error)
        raise RuntimeError(f"Failed {path}: {result.error}")
    if result.changed:
        print(f"Updated {path}")
    else:
        print(f"No changes for {path}")
    return result


def discover_files(
    paths: Iterable[Path],
    state: DiscoveryState,
) -> Iterator[Path]:
    from loguru import logger

    seen: Set[Path] = state.seen

    def unique(path: Path) -> Iterator[Path]:
        try:
            resolved: Path = path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            logger.error("Cannot resolve {}: {}", path, exc)
            state.errors += 1
            return
        if resolved not in seen:
            seen.add(resolved)
            state.discovered += 1
            yield path

    def on_walk_error(exc: OSError) -> None:
        logger.error("Cannot scan directory: {}", exc)
        state.errors += 1

    def iter_dir(root: Path) -> Iterator[Path]:
        for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False, onerror=on_walk_error):
            dirnames[:] = sorted(name for name in dirnames if name not in SKIP_DIRS)
            base: Path = Path(dirpath)
            for name in sorted(filenames):
                if os.path.splitext(name)[1] in DISCOVER_SUFFIXES:
                    candidate: Path = base / name
                    if not candidate.is_symlink():
                        yield candidate

    path: Path
    for path in paths:
        try:
            if path.is_file():
                yield from unique(path)
            elif path.is_dir():
                for candidate in iter_dir(path):
                    yield from unique(candidate)
            else:
                logger.error("Not a file or directory: {}", path)
                state.errors += 1
        except (OSError, RuntimeError) as exc:
            logger.error("Cannot inspect {}: {}", path, exc)
            state.errors += 1


def _configure_logging(mode: ColorMode) -> None:
    import sys
    from loguru import logger

    logger.remove()
    logger.add(
        sys.stderr,
        format="<level>{level}</level>: {message}",
        colorize=_color_enabled(mode, sys.stderr),
        backtrace=False,
        diagnose=False,
    )


class LoggingArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        import sys
        from loguru import logger

        logger.error("Argument error: {}", message)
        self.print_usage(sys.stderr)
        raise SystemExit(2)


def build_parser() -> LoggingArgumentParser:
    parser = LoggingArgumentParser(
        description=(
            "Move module imports into every function/class that uses them. "
            "Validate generated Python before atomic writes; use 4 workers."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python move_imports.py                         # recurse through .\n"
            "  python move_imports.py src/a.py src/b.py pkg/  # write multiple inputs\n"
            "  python move_imports.py --dry-run pkg/          # preview only\n"
            "  python move_imports.py --diff --color always . # colored patch only\n"
            "\n--diff and --dry-run never write files.\n"
            "Falls back to sequential processing when the platform cannot spawn\n"
            "worker processes (restricted Termux environments, no /dev/shm).\n"
            "LibCST parses each source file in memory; paths/results stream, file\n"
            "text does not."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        default=[Path(".")],
        metavar="PATH",
        help="Python file(s) and/or recursive directories (default: .)",
    )
    parser.add_argument(
        "--diff",
        action="store_true",
        help="show a colored unified diff without changing any files",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report files that would change without changing them",
    )
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="when to color diffs and status output (default: auto)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=WORKERS,
        metavar="N",
        help=f"worker processes for parallel processing (default: {WORKERS})",
    )
    return parser


def _supports_processes(workers: int) -> bool:
    from multiprocessing import get_context

    if workers <= 1:
        return False
    try:
        probe = get_context("fork").Pool(processes=1)
    except (OSError, ValueError, ImportError, NotImplementedError):
        return False
    probe.close()
    probe.join()
    return True


def _run_parallel(
    worker: Callable[[Path], FileResult],
    files: Iterator[Path],
    chunksize: int,
) -> Iterator[FileResult]:
    from multiprocessing import get_context

    with get_context("fork").Pool(processes=WORKERS) as pool:
        yield from pool.imap_unordered(worker, files, chunksize=chunksize)


def _run_sequential(
    worker: Callable[[Path], FileResult],
    files: Iterator[Path],
    chunksize: int = 1,
) -> Iterator[FileResult]:
    from loguru import logger

    logger.warning("Process pool unavailable; falling back to sequential mode")
    for path in files:
        yield worker(path)


def main(argv: Optional[Sequence[str]] = None) -> int:
    import sys
    from functools import partial
    from itertools import chain
    from typing import cast
    from loguru import logger

    _configure_logging("auto")
    args: argparse.Namespace = build_parser().parse_intermixed_args(argv)
    paths: List[Path] = cast(List[Path], args.paths)
    mode: ColorMode = cast(ColorMode, args.color)
    workers: int = cast(int, args.workers)
    diff_requested: bool = cast(bool, args.diff)
    dry_run: bool = cast(bool, args.dry_run) or diff_requested

    _configure_logging(mode)
    state: DiscoveryState = DiscoveryState()
    files: Iterator[Path] = discover_files(paths, state)
    try:
        first: Optional[Path] = next(files, None)
    except Exception:
        logger.exception("Discovery failed before workers could start")
        return 1
    if first is None:
        if not state.errors:
            logger.warning("No Python source files found")
        return 1 if state.errors else 0

    effective_workers: int = max(1, workers)
    mode_name: str = "diff" if diff_requested else "dry-run" if dry_run else "write"
    logger.info("Starting {} worker processes in {} mode", effective_workers, mode_name)
    color: bool = _color_enabled(mode, sys.stdout)
    changed: int = 0
    unchanged: int = 0
    file_errors: int = 0
    worker: Callable[[Path], FileResult] = partial(_process_one, dry_run=dry_run, include_diff=diff_requested)

    Runner = Callable[[Callable[[Path], FileResult], Iterator[Path]], Iterator[FileResult]]
    parallel_runner: Runner = cast(
        Runner,
        partial(_run_parallel, chunksize=1),
    )
    runner: Runner = parallel_runner if _supports_processes(effective_workers) else _run_sequential
    try:
        result: FileResult
        for result in runner(worker, chain((first,), files)):
            if result.error is not None:
                logger.error("Failed {}: {}", result.path, result.error)
                file_errors += 1
            elif result.changed:
                changed += 1
                if diff_requested:
                    sys.stdout.write(color_diff(result.diff, enabled=color))
                else:
                    message: str = f"Would update {result.path}" if dry_run else f"Updated {result.path}"
                    print(_style(message, "33" if dry_run else "32", color))
            else:
                unchanged += 1
                if not diff_requested:
                    print(_style(f"No changes for {result.path}", "36", color))
    except KeyboardInterrupt:
        logger.error(
            "Interrupted after {} changes; completed file writes remain applied",
            changed,
        )
        return 130
    except Exception:
        logger.exception(
            "Parallel processing failed after {} changes; completed writes remain",
            changed,
        )
        return 1

    errors: int = state.errors + file_errors
    summary: str = f"{changed} changed, {unchanged} unchanged, {errors} errors"
    logger.info("Finished {} files: {}", state.discovered, summary)
    if not diff_requested:
        print(_style(summary, "36", color))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
