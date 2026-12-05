#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import argparse
import ast
import builtins
from collections import Counter
from dataclasses import dataclass
import difflib
import multiprocessing as mp
import os
from pathlib import Path
import shutil
import sys
import tempfile
import traceback
from typing import Any, Iterator

import libcst as cst
from loguru import logger


SKIP_DIRS: set[str] = {
    ".git",
    ".hg",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    "node_modules",
    "site-packages",
    "build",
    "dist",
}

# Platform-specific, optional, or side-effecting: these are often lazy on purpose.
KEEP_LAZY: set[str] = {
    "__future__",
    "this",
    "antigravity",
    "msvcrt",
    "winreg",
    "winsound",
    "nt",
    "_winapi",
    "fcntl",
    "termios",
    "tty",
    "pty",
    "pwd",
    "grp",
    "posix",
    "resource",
    "syslog",
    "curses",
    "_curses",
    "readline",
    "tkinter",
    "turtle",
    "idlelib",
    "ctypes.wintypes",
}

SCOPES: tuple[Any, ...] = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Lambda,
)

# A key is (module, name_or_None, asname_or_None).
Key = tuple


def bound_name(key: Key) -> str:
    module, name, asname = key
    return asname or name or module.split(".")[0]


def target_of(key: Key) -> tuple:
    """What the bound name refers to; equal targets can safely share one name."""
    module, name, asname = key
    if name:
        return ("from", module, name)
    return ("import", module if asname else module.split(".")[0])


def ast_keys(node: ast.AST) -> list[Key]:
    if isinstance(node, ast.Import):
        return [(alias.name, None, alias.asname) for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        module = "." * node.level + (node.module or "")
        return [(module, alias.name, alias.asname) for alias in node.names]
    return []


def is_hoistable_module(key: Key, local: frozenset) -> bool:
    module, name, _ = key
    if module.startswith(".") or name == "*":
        return False

    root = module.split(".")[0]
    full = f"{module}.{name}" if name else module

    if root in KEEP_LAZY or module in KEEP_LAZY or full in KEEP_LAZY:
        return False

    return root in sys.stdlib_module_names and root not in local


def other_bindings(node: ast.AST) -> list[str]:
    """Names bound by this node through anything except an import."""
    if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
        return [node.id]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.arg):
        return [node.arg]
    if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
        return [node.name]
    if isinstance(node, ast.MatchMapping) and node.rest:
        return [node.rest]
    return []


def analyze(tree: ast.Module, local: frozenset) -> tuple[set, dict]:
    """Return (approved keys, {blocked name: reason})."""
    candidates: dict[Key, list] = {}
    targets: dict[str, set] = {}
    binds: dict[int, set] = {}
    blocked: dict[str, str] = {}
    class_imports: set = set()
    attributes: set = set()

    def walk(node: ast.AST, chain: tuple) -> None:
        scope = chain[-1]

        for name in other_bindings(node):
            # A def/class name belongs to the parent scope, args to their function.
            binds.setdefault(id(scope), set()).add(name)

        if isinstance(node, ast.Global):
            for name in node.names:
                blocked[name] = "declared global"

        if isinstance(node, ast.Attribute):
            attributes.add(node.attr)

        for key in ast_keys(node):
            if key[1] == "*":
                continue
            targets.setdefault(bound_name(key), set()).add(target_of(key))

        if isinstance(node, SCOPES):
            chain = (*chain, node)
            if not isinstance(node, ast.Lambda):
                for stmt in node.body:
                    for key in ast_keys(stmt):
                        if is_hoistable_module(key, local):
                            candidates.setdefault(key, []).append(chain)
                            if isinstance(node, ast.ClassDef):
                                class_imports.add(bound_name(key))

        for child in ast.iter_child_nodes(node):
            walk(child, chain)

    walk(tree, (tree,))

    for key, chains in candidates.items():
        name = bound_name(key)

        if len(targets[name]) > 1:
            blocked[name] = "same name imported from different sources"
        elif hasattr(builtins, name):
            blocked[name] = "would shadow a builtin module-wide"
        elif name in binds.get(id(tree), ()):
            blocked[name] = "also defined at module level"
        elif any(name in binds.get(id(scope), ()) for chain in chains for scope in chain[1:]):
            blocked[name] = "rebound in an enclosing scope"
        elif name in class_imports and name in attributes:
            blocked[name] = "class-level import may be used as an attribute"

    approved = {key for key in candidates if bound_name(key) not in blocked}
    names = {bound_name(key) for key in candidates}
    return approved, {name: reason for name, reason in blocked.items() if name in names}


def dotted(node: cst.BaseExpression | None) -> str:
    if node is None:
        return ""
    if isinstance(node, cst.Name):
        return node.value
    return f"{dotted(node.value)}.{node.attr.value}"


def alias_key(stmt: cst.Import | cst.ImportFrom, alias: cst.ImportAlias) -> Key:
    asname = alias.asname.name.value if alias.asname else None

    if isinstance(stmt, cst.Import):
        return (dotted(alias.name), None, asname)

    module = "." * len(stmt.relative) + dotted(stmt.module)
    return (module, dotted(alias.name), asname)


def clean(aliases: list) -> list:
    return [alias.with_changes(comma=cst.MaybeSentinel.DEFAULT) for alias in aliases]


class Hoister(cst.CSTTransformer):
    def __init__(self, approved: set) -> None:
        super().__init__()
        self.approved = approved
        self.found: dict[Key, None] = {}

    def split(self, stmt: ast.stmt):
        """Return the statement to keep, or None if everything was hoisted."""
        if not isinstance(stmt, (cst.Import, cst.ImportFrom)):
            return stmt
        if isinstance(stmt.names, cst.ImportStar):
            return stmt

        keep = []
        for alias in stmt.names:
            key = alias_key(stmt, alias)
            if key in self.approved:
                self.found[key] = None
            else:
                keep.append(alias)

        if len(keep) == len(stmt.names):
            return stmt
        if not keep:
            return None

        changes = {"names": clean(keep)}
        if isinstance(stmt, cst.ImportFrom):
            changes.update(lpar=None, rpar=None)

        return stmt.with_changes(**changes)

    def strip_block(self, block: Any):
        if not isinstance(block, cst.IndentedBlock):
            return block  # One-line suites are left untouched.

        body, pending = [], []
        for line in block.body:
            if isinstance(line, cst.SimpleStatementLine):
                small = [stmt for stmt in map(self.split, line.body) if stmt is not None]

                if not small:
                    pending += [item for item in line.leading_lines if item.comment]
                    if line.trailing_whitespace.comment:
                        pending.append(cst.EmptyLine(comment=line.trailing_whitespace.comment))
                    continue

                if len(small) != len(line.body):
                    small[-1] = small[-1].with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
                line = line.with_changes(body=small)

            if pending:
                line = line.with_changes(leading_lines=[*pending, *line.leading_lines])
                pending = []

            body.append(line)

        if not body:
            body = [cst.SimpleStatementLine([cst.Pass()], leading_lines=pending)]
            pending = []

        changes = {"body": body}
        if pending:
            changes["footer"] = [*pending, *block.footer]

        return block.with_changes(**changes)

    def leave_FunctionDef(
        self,
        original_node: cst.FunctionDef,
        updated_node: cst.FunctionDef,
    ) -> cst.CSTNode:
        return updated_node.with_changes(body=self.strip_block(updated_node.body))

    def leave_ClassDef(
        self,
        original_node: cst.ClassDef,
        updated_node: cst.ClassDef,
    ) -> cst.CSTNode:
        return updated_node.with_changes(body=self.strip_block(updated_node.body))


def is_docstring(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, cst.SimpleStatementLine)
        and len(stmt.body) == 1
        and isinstance(stmt.body[0], cst.Expr)
        and isinstance(
            stmt.body[0].value,
            (cst.SimpleString, cst.ConcatenatedString),
        )
    )


def is_import_line(stmt: ast.stmt) -> bool:
    return isinstance(stmt, cst.SimpleStatementLine) and all(
        isinstance(small_stmt, (cst.Import, cst.ImportFrom)) for small_stmt in stmt.body
    )


def add_top(module: cst.Module, keys: list) -> cst.Module:
    body = list(module.body)
    start = 1 if body and is_docstring(body[0]) else 0
    end = start

    while end < len(body) and is_import_line(body[end]):
        end += 1

    present = set()
    for line in body[start:end]:
        for stmt in line.body:
            if not isinstance(stmt.names, cst.ImportStar):
                present.update(alias_key(stmt, alias) for alias in stmt.names)

    missing = sorted(
        (key for key in keys if key not in present),
        key=lambda key: (
            key[1] is not None,
            key[0],
            key[1] or "",
            key[2] or "",
        ),
    )
    if not missing:
        return module

    lines, grouped = [], {}
    for mod, name, asname in missing:
        text = (name or mod) + (f" as {asname}" if asname else "")
        if name:
            grouped.setdefault(mod, []).append(text)
        else:
            lines.append(f"import {text}")

    lines += [f"from {mod} import {', '.join(names)}" for mod, names in grouped.items()]
    new = [cst.parse_statement(line) for line in lines]

    # Place after the last __future__ import, otherwise before other imports.
    at = start
    for index in range(start, end):
        if any(isinstance(stmt, cst.ImportFrom) and dotted(stmt.module) == "__future__" for stmt in body[index].body):
            at = index + 1

    if at == 0 and body:
        # Keep shebang/header comments above the inserted imports.
        new[0] = new[0].with_changes(leading_lines=body[0].leading_lines)
        body[0] = body[0].with_changes(leading_lines=[])
    elif at:
        new[0] = new[0].with_changes(leading_lines=[cst.EmptyLine()])

    if at == end and at < len(body) and not any(not item.comment for item in body[at].leading_lines):
        body[at] = body[at].with_changes(
            leading_lines=[
                cst.EmptyLine(),
                cst.EmptyLine(),
                *body[at].leading_lines,
            ]
        )

    body[at:at] = new
    return module.with_changes(body=body)


def is_type_checking_test(test: cst.BaseExpression) -> bool:
    """Match TYPE_CHECKING, typing.TYPE_CHECKING, t.TYPE_CHECKING, in any case."""
    node = test.attr if isinstance(test, cst.Attribute) else test
    return isinstance(node, cst.Name) and node.value.upper() == "TYPE_CHECKING"


def prune_type_checking(module: cst.Module, hoisted: set) -> cst.Module:
    """Remove hoisted imports repeated under a module-level TYPE_CHECKING block.

    Only exact duplicates go. An if left empty is dropped, or gets pass when it
    has an else/elif branch, which is left unchanged.
    """
    pruner = Hoister(hoisted)
    body, pending = [], []

    for stmt in module.body:
        if isinstance(stmt, cst.If) and is_type_checking_test(stmt.test):
            suite = stmt.body
            block = isinstance(suite, cst.IndentedBlock)
            lines = suite.body if block else [suite]

            emptied = all(
                isinstance(line, (cst.SimpleStatementLine, cst.SimpleStatementSuite))
                and all(pruner.split(small_stmt) is None for small_stmt in line.body)
                for line in lines
            )

            if emptied and stmt.orelse is None:
                # The whole if goes; keep its comments.
                pending += [item for item in stmt.leading_lines if item.comment]
                nodes = [suite, *lines] if block else [suite]

                for node in nodes:
                    pending += [item for item in getattr(node, "leading_lines", ()) if item.comment]
                    trailing = getattr(
                        node,
                        "trailing_whitespace",
                        getattr(node, "header", None),
                    )
                    if trailing is not None and trailing.comment:
                        pending.append(cst.EmptyLine(comment=trailing.comment))

                if block:
                    pending += [item for item in suite.footer if getattr(item, "comment", None)]
                continue

            if block:
                stmt = stmt.with_changes(body=pruner.strip_block(suite))
            else:
                small = [item for item in map(pruner.split, suite.body) if item is not None]
                if small:
                    small[-1] = small[-1].with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
                stmt = stmt.with_changes(body=suite.with_changes(body=small or [cst.Pass()]))

        if pending:
            stmt = stmt.with_changes(leading_lines=[*pending, *stmt.leading_lines])
            pending = []

        body.append(stmt)

    changes = {"body": body}
    if pending:
        changes["footer"] = [*pending, *module.footer]

    return module.with_changes(**changes)


class _Skeleton(ast.NodeTransformer):
    """Drop imports and pass statements so only the real code is compared."""

    def generic_visit(self, node: ast.AST) -> ast.AST | None:
        super().generic_visit(node)

        for field in ("body", "orelse", "finalbody"):
            stmts = getattr(node, field, None)
            if isinstance(stmts, list):
                stmts[:] = [stmt for stmt in stmts if not isinstance(stmt, (ast.Import, ast.ImportFrom, ast.Pass))]

        if isinstance(node, ast.If) and not node.body and not node.orelse:
            test = node.test
            name = getattr(test, "attr", getattr(test, "id", ""))
            if name.upper() == "TYPE_CHECKING":
                return None  # An emptied type-checking block may be removed.

        return node


def verify(old: bytes, new: bytes, filename: str) -> None:
    """Raise if the result is not provably an import-only change."""
    compile(new, filename, "exec", dont_inherit=True)
    before_tree = ast.parse(old)
    after_tree = ast.parse(new)

    def keys(tree: ast.AST):
        return Counter(key for node in ast.walk(tree) for key in ast_keys(node))

    before, after = keys(before_tree), keys(after_tree)
    if set(before) != set(after):
        raise ValueError(f"imports lost or invented: {set(before) ^ set(after)}")

    if ast.dump(_Skeleton().visit(before_tree)) != ast.dump(_Skeleton().visit(after_tree)):
        raise ValueError("non-import code changed")


def transform(data: bytes, filename: str, local: frozenset) -> tuple[bytes, list, dict]:
    approved, blocked = analyze(ast.parse(data, filename), local)
    if not approved:
        return data, [], blocked

    module = cst.parse_module(data)
    hoister = Hoister(approved)
    stripped = module.visit(hoister)

    if not hoister.found:
        return data, [], blocked

    stripped = prune_type_checking(stripped, set(hoister.found))
    new = add_top(stripped, list(hoister.found)).bytes
    verify(data, new, filename)
    cst.parse_module(new)

    return new, [bound_name(key) for key in hoister.found], blocked


@dataclass
class Result:
    path: Path
    changed: bool = False
    names: tuple = ()
    blocked: tuple = ()
    diff: str = ""
    error: str = ""


def write_atomic(path: Path, data: bytes) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    tmp = Path(tmp_name)

    try:
        with os.fdopen(fd, "wb") as file_handle:
            file_handle.write(data)
        shutil.copymode(path, tmp)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def make_backup(path: Path) -> Path:
    dest, number = path.with_name(path.name + ".bak"), 1
    while dest.exists():
        dest = path.with_name(f"{path.name}.bak{number}")
        number += 1

    shutil.copy2(path, dest)
    return dest


def process(job: tuple) -> Result:
    path, want_diff, apply, backup = job

    try:
        data = path.read_bytes()
        local = frozenset(
            item.stem for item in path.parent.iterdir() if item.suffix == ".py" or (item / "__init__.py").is_file()
        )

        new, names, blocked = transform(data, str(path), local)
        result = Result(
            path,
            new != data,
            tuple(names),
            tuple(blocked.items()),
        )

        if result.changed and want_diff:
            result.diff = "".join(
                line if line.endswith("\n") else line + "\n"
                for line in difflib.unified_diff(
                    data.decode("utf-8", "replace").splitlines(keepends=True),
                    new.decode("utf-8", "replace").splitlines(keepends=True),
                    f"a/{path}",
                    f"b/{path}",
                )
            )

        if result.changed and apply:
            if backup:
                make_backup(path)
            write_atomic(path, new)

        return result

    except Exception:
        return Result(path, error=traceback.format_exc())


def collect(paths: list[Path], console: Any = None) -> list[Path]:
    me = Path(__file__).resolve()
    found = {}

    for root in paths:
        if root.is_file():
            files = [root]
        elif root.is_dir():
            files = (
                path for path in root.rglob("*.py") if not SKIP_DIRS.intersection(path.relative_to(root).parts[:-1])
            )
        else:
            message = f"no such path: {root}"
            logger.error(message)
            if console is not None:
                console.print(message, style="red")
            continue

        for file_path in files:
            if file_path.is_file() and not file_path.is_symlink() and file_path.resolve() != me:
                found[file_path.resolve()] = file_path

    return sorted(found.values())


def colorize(diff: str) -> str:
    if not sys.stdout.isatty() or "NO_COLOR" in os.environ:
        return diff

    output = []
    for line in diff.splitlines():
        if line.startswith(("+++", "---")):
            code = "1"
        elif line.startswith("@@"):
            code = "36"
        elif line.startswith("+"):
            code = "32"
        elif line.startswith("-"):
            code = "31"
        else:
            code = "0"
        output.append(f"\033[{code}m{line}\033[0m")

    return "\n".join(output) + "\n"


def report_result(
    result: Result,
    *,
    apply: bool,
    quiet: bool,
    console: Any = None,
) -> None:
    """Report one completed file immediately, including its diff if requested."""
    if result.error:
        logger.error("{} (left untouched)\n{}", result.path, result.error)
        if console is not None:
            console.print(
                f"{result.path} (left untouched)\n{result.error}",
                style="red",
            )
        return

    if not quiet:
        for name, reason in result.blocked:
            message = f"{result.path}: kept '{name}' lazy: {reason}"
            if console is not None:
                console.print(message, style="yellow")
            else:
                logger.warning(message)

    if not result.changed:
        return

    if not quiet:
        verb = "fixed" if apply else "would fix"
        message = f"{verb}: {result.path}: {', '.join(sorted(set(result.names)))}"
        if console is not None:
            console.print(message, style="green")
        else:
            logger.info(message)

    if result.diff and not quiet:
        sys.stdout.write(colorize(result.diff))
        sys.stdout.flush()


def iter_results(jobs: list[tuple], workers: int) -> Iterator[Result]:
    """Yield results as workers finish instead of buffering the whole run."""
    if workers == 1:
        yield from map(process, jobs)
        return

    with mp.Pool(workers) as pool:
        yield from pool.imap_unordered(process, jobs, chunksize=4)


def main() -> int:
    parser = argparse.ArgumentParser(description="Move lazy stdlib imports back to top level.")
    parser.add_argument("paths", nargs="*", type=Path, default=[Path(".")])
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if any file would change",
    )
    parser.add_argument("--diff", action="store_true", help="show colored diff")
    parser.add_argument("--apply", action="store_true", help="write verified changes")
    parser.add_argument(
        "--backup",
        action="store_true",
        help="keep .bak copies (with --apply)",
    )
    parser.add_argument(
        "--progress",
        action="store_true",
        help="show a Rich progress bar and report results as files finish",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="suppress per-file success and warning messages",
    )
    parser.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=os.cpu_count() or 1,
        help="number of worker processes (default: CPU count)",
    )
    parser.add_argument(
        "--log",
        type=Path,
        default=Path("restore_imports.log"),
        help="write errors to this log file",
    )

    args = parser.parse_args()

    if args.check and args.apply:
        parser.error("--check and --apply are mutually exclusive")
    if args.backup and not args.apply:
        parser.error("--backup requires --apply")

    console = None
    progress_class = None

    if args.progress:
        try:
            from rich.console import Console
            from rich.progress import (
                BarColumn,
                MofNCompleteColumn,
                Progress,
                SpinnerColumn,
                TextColumn,
                TimeElapsedColumn,
            )
        except ImportError:
            parser.error("--progress requires Rich; install it with: pip install rich")

        console = Console(stderr=True, markup=False)
        progress_class = Progress

    logger.remove()
    if console is None:
        logger.add(
            sys.stderr,
            level="INFO",
            format="<level>{level: <8}</level> {message}",
        )
    logger.add(args.log, level="ERROR", delay=True, rotation="1 MB")

    files = collect(args.paths, console=console)
    jobs = [(file_path, args.diff, args.apply, args.backup) for file_path in files]
    workers = max(1, min(args.jobs, len(jobs))) if jobs else 1

    changed = errors = processed = 0

    def consume_results(progress: Any = None, task_id: Any = None) -> None:
        nonlocal changed, errors, processed

        for result in iter_results(jobs, workers):
            processed += 1
            if result.error:
                errors += 1
            elif result.changed:
                changed += 1

            report_result(
                result,
                apply=args.apply,
                quiet=args.quiet,
                console=console,
            )

            if progress is not None:
                progress.advance(task_id)

    if args.progress:
        with progress_class(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            console=console,
            transient=False,
        ) as progress:
            task_id = progress.add_task("Processing Python files", total=len(jobs))
            consume_results(progress, task_id)
    else:
        consume_results()

    verb = "changed" if args.apply else "to change"
    summary = f"{len(files)} files, {changed} {verb}, {errors} errors"

    if console is not None:
        console.print(summary)
    else:
        logger.info(summary)

    if errors:
        return 2
    return 1 if args.check and changed else 0


if __name__ == "__main__":
    sys.exit(main())
