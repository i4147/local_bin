#!/data/data/com.termux/files/usr/bin/env python
"""Hoist lazy (function/class level) stdlib imports back to module top level.

Third-party, local and relative imports stay where they are.
Without --apply nothing is written.
"""

from __future__ import annotations

import argparse
import ast
import builtins
import difflib
import multiprocessing as mp
import os
import shutil
import sys
import tempfile
import traceback
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import libcst as cst
from loguru import logger
from typing import Any

SKIP_DIRS: set[str] = {".git", ".hg", ".venv", "venv", "env", "__pycache__", "node_modules", "site-packages", "build", "dist"}

# Platform-specific, optional or side-effecting: these are often lazy on purpose.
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

SCOPES: tuple[Any, ...] = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)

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
        return [(a.name, None, a.asname) for a in node.names]
    if isinstance(node, ast.ImportFrom):
        module = "." * node.level + (node.module or "")
        return [(module, a.name, a.asname) for a in node.names]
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
            # a def/class name belongs to the parent scope, args to their function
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
        elif any(name in binds.get(id(s), ()) for c in chains for s in c[1:]):
            blocked[name] = "rebound in an enclosing scope"
        elif name in class_imports and name in attributes:
            blocked[name] = "class-level import may be used as an attribute"
    approved = {k for k in candidates if bound_name(k) not in blocked}
    names = {bound_name(k) for k in candidates}
    return approved, {n: r for n, r in blocked.items() if n in names}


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
    return [a.with_changes(comma=cst.MaybeSentinel.DEFAULT) for a in aliases]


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
            return block  # one-line suites are left untouched
        body, pending = [], []
        for line in block.body:
            if isinstance(line, cst.SimpleStatementLine):
                small = [s for s in map(self.split, line.body) if s is not None]
                if not small:
                    pending += [x for x in line.leading_lines if x.comment]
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

    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.CSTNode:
        return updated_node.with_changes(body=self.strip_block(updated_node.body))

    def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef) -> cst.CSTNode:
        return updated_node.with_changes(body=self.strip_block(updated_node.body))


def is_docstring(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, cst.SimpleStatementLine)
        and len(stmt.body) == 1
        and isinstance(stmt.body[0], cst.Expr)
        and isinstance(stmt.body[0].value, (cst.SimpleString, cst.ConcatenatedString))
    )


def is_import_line(stmt: ast.stmt) -> bool:
    return isinstance(stmt, cst.SimpleStatementLine) and all(
        isinstance(s, (cst.Import, cst.ImportFrom)) for s in stmt.body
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
                present.update(alias_key(stmt, a) for a in stmt.names)
    missing = sorted(
        (k for k in keys if k not in present), key=lambda k: (k[1] is not None, k[0], k[1] or "", k[2] or "")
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
    lines += [f"from {m} import {', '.join(n)}" for m, n in grouped.items()]
    new = [cst.parse_statement(x) for x in lines]
    # place after the last __future__ import, otherwise before the other imports
    at = start
    for i in range(start, end):
        if any(isinstance(s, cst.ImportFrom) and dotted(s.module) == "__future__" for s in body[i].body):
            at = i + 1
    if at == 0 and body:
        # keep shebang/header comments above the inserted imports
        new[0] = new[0].with_changes(leading_lines=body[0].leading_lines)
        body[0] = body[0].with_changes(leading_lines=[])
    elif at:
        new[0] = new[0].with_changes(leading_lines=[cst.EmptyLine()])
    if at == end and at < len(body) and not any(not x.comment for x in body[at].leading_lines):
        body[at] = body[at].with_changes(leading_lines=[cst.EmptyLine(), cst.EmptyLine(), *body[at].leading_lines])
    body[at:at] = new
    return module.with_changes(body=body)


def is_type_checking_test(test: cst.BaseExpression) -> bool:
    """Match `TYPE_CHECKING`, `typing.TYPE_CHECKING`, `t.TYPE_CHECKING`, any case."""
    node = test.attr if isinstance(test, cst.Attribute) else test
    return isinstance(node, cst.Name) and node.value.upper() == "TYPE_CHECKING"


def prune_type_checking(module: cst.Module, hoisted: set) -> cst.Module:
    """Remove hoisted imports that are repeated under a module-level `if TYPE_CHECKING:`.

    Only exact duplicates go. An `if` left empty is dropped, or gets `pass`
    when it has an `else`/`elif` branch, which is left as it is.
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
                and all(pruner.split(s) is None for s in line.body)
                for line in lines
            )
            if emptied and stmt.orelse is None:
                # the whole `if` goes; keep its comments
                pending += [x for x in stmt.leading_lines if x.comment]
                nodes = [suite, *lines] if block else [suite]
                for node in nodes:
                    pending += [x for x in getattr(node, "leading_lines", ()) if x.comment]
                    trailing = getattr(node, "trailing_whitespace", getattr(node, "header", None))
                    if trailing is not None and trailing.comment:
                        pending.append(cst.EmptyLine(comment=trailing.comment))
                if block:
                    pending += [x for x in suite.footer if getattr(x, "comment", None)]
                continue
            if block:
                stmt = stmt.with_changes(body=pruner.strip_block(suite))
            else:
                small = [s for s in map(pruner.split, suite.body) if s is not None]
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
    """Drop imports and `pass` so only the real code is compared."""

    def generic_visit(self, node: cst.CSTNode) -> ast.AST | None:
        super().generic_visit(node)
        for field in ("body", "orelse", "finalbody"):
            stmts = getattr(node, field, None)
            if isinstance(stmts, list):
                stmts[:] = [s for s in stmts if not isinstance(s, (ast.Import, ast.ImportFrom, ast.Pass))]
        if isinstance(node, ast.If) and not node.body and not node.orelse:
            test = node.test
            name = getattr(test, "attr", getattr(test, "id", ""))
            if name.upper() == "TYPE_CHECKING":
                return None  # an emptied type-checking block may be removed
        return node


def verify(old: bytes, new: bytes, filename: str) -> None:
    """Raise if the result is not provably an import-only change."""
    compile(new, filename, "exec", dont_inherit=True)
    a, b = ast.parse(old), ast.parse(new)

    def keys(tree: ast.AST):
        return Counter(k for n in ast.walk(tree) for k in ast_keys(n))

    before, after = keys(a), keys(b)
    if set(before) != set(after):
        raise ValueError(f"imports lost or invented: {set(before) ^ set(after)}")
    if ast.dump(_Skeleton().visit(a)) != ast.dump(_Skeleton().visit(b)):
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
    return new, [bound_name(k) for k in hoister.found], blocked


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
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        shutil.copymode(path, tmp)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def make_backup(path: Path) -> Path:
    dest, n = path.with_name(path.name + ".bak"), 1
    while dest.exists():
        dest, n = path.with_name(f"{path.name}.bak{n}"), n + 1
    shutil.copy2(path, dest)
    return dest


def process(job: tuple) -> Result:
    path, want_diff, apply, backup = job
    try:
        data = path.read_bytes()
        local = frozenset(p.stem for p in path.parent.iterdir() if p.suffix == ".py" or (p / "__init__.py").is_file())
        new, names, blocked = transform(data, str(path), local)
        res = Result(path, new != data, tuple(names), tuple(blocked.items()))
        if res.changed and want_diff:
            res.diff = "".join(
                line if line.endswith("\n") else line + "\n"
                for line in difflib.unified_diff(
                    data.decode("utf-8", "replace").splitlines(keepends=True),
                    new.decode("utf-8", "replace").splitlines(keepends=True),
                    f"a/{path}",
                    f"b/{path}",
                )
            )
        if res.changed and apply:
            if backup:
                make_backup(path)
            write_atomic(path, new)
        return res
    except Exception:
        return Result(path, error=traceback.format_exc())


def collect(paths: list) -> list:
    me = Path(__file__).resolve()
    found = {}
    for root in paths:
        if root.is_file():
            files = [root]
        elif root.is_dir():
            files = (p for p in root.rglob("*.py") if not SKIP_DIRS.intersection(p.relative_to(root).parts[:-1]))
        else:
            logger.error("no such path: {}", root)
            continue
        for f in files:
            if f.is_file() and not f.is_symlink() and f.resolve() != me:
                found[f.resolve()] = f
    return sorted(found.values())


def colorize(diff: str) -> str:
    if not sys.stdout.isatty() or "NO_COLOR" in os.environ:
        return diff
    out = []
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
        out.append(f"\033[{code}m{line}\033[0m")
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="Move lazy stdlib imports back to top level.")
    ap.add_argument("paths", nargs="*", type=Path, default=[Path(".")])
    ap.add_argument("--check", action="store_true", help="exit 1 if any file would change")
    ap.add_argument("--diff", action="store_true", help="show colored diff")
    ap.add_argument("--apply", action="store_true", help="write verified changes")
    ap.add_argument("--backup", action="store_true", help="keep .bak copies (with --apply)")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1)
    ap.add_argument("--log", type=Path, default=Path("restore_imports.log"))
    args = ap.parse_args()
    if args.check and args.apply:
        ap.error("--check and --apply are mutually exclusive")
    if args.backup and not args.apply:
        ap.error("--backup requires --apply")

    logger.remove()
    logger.add(sys.stderr, level="INFO", format="<level>{level: <8}</level> {message}")
    logger.add(args.log, level="ERROR", delay=True, rotation="1 MB")

    files = collect(args.paths)
    jobs = [(f, args.diff, args.apply, args.backup) for f in files]
    workers = max(1, min(args.jobs, len(jobs)))
    if workers == 1:
        results = list(map(process, jobs))
    else:
        with mp.Pool(workers) as pool:
            results = list(pool.imap_unordered(process, jobs, chunksize=4))

    changed = errors = 0
    for r in sorted(results, key=lambda r: r.path):
        if r.error:
            errors += 1
            logger.error("{} (left untouched)\n{}", r.path, r.error)
            continue
        for name, reason in r.blocked:
            logger.warning("{}: kept '{}' lazy: {}", r.path, name, reason)
        if r.changed:
            changed += 1
            verb = "fixed" if args.apply else "would fix"
            logger.info("{} {}: {}", verb, r.path, ", ".join(sorted(set(r.names))))
            if r.diff:
                sys.stdout.write(colorize(r.diff))
                sys.stdout.flush()
    logger.info("{} files, {} {}, {} errors", len(files), changed, "changed" if args.apply else "to change", errors)
    if errors:
        return 2
    return 1 if args.check and changed else 0


if __name__ == "__main__":
    sys.exit(main())
