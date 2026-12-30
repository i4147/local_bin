#!/data/data/com.termux/files/usr/bin/env python
"""
Hoist misplaced imports to the top of Python files, or lazify them
(--lazy).

Standard library only, so there is nothing to build on Termux.

"""

from __future__ import annotations
import argparse
import ast
import difflib
import io
import os
from pathlib import Path
import re
import shutil
import sys
import tokenize


NEVER_MOVE = {"os", "sys", "pathlib", "__future__"}
SKIP_DIRS = {
    ".git",
    ".hg",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    "site-packages",
    "build",
    "dist",
    ".mypy_cache",
    ".ruff_cache",
}
FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
IMPORTS = (ast.Import, ast.ImportFrom)
COLOR = False


def paint(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if COLOR else text


# --- Analysis ----------------------------------------------------------------
def bound_names(node) -> list[str]:
    return [a.asname or a.name.split(".")[0] for a in node.names]


def roots(node) -> set[str]:
    if isinstance(node, ast.ImportFrom):
        return {"." if node.level else node.module.split(".")[0]}
    return {a.name.split(".")[0] for a in node.names}


def is_docstring(stmt) -> bool:
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)


def first_line(stmt) -> int:
    return min([stmt.lineno] + [d.lineno for d in getattr(stmt, "decorator_list", [])])


def signature_names(tree) -> set[str]:
    """Names used in annotations, defaults and decorators."""
    exprs = []
    for node in ast.walk(tree):
        if isinstance(node, FUNCS):
            a = node.args
            args = a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg]
            exprs += [x.annotation for x in args if x]
            exprs += [node.returns, *a.defaults, *a.kw_defaults, *node.decorator_list]
        elif isinstance(node, ast.AnnAssign):
            exprs.append(node.annotation)
    names = set()
    for expr in filter(None, exprs):
        for n in ast.walk(expr):
            if isinstance(n, ast.Name):
                names.add(n.id)
            elif isinstance(n, ast.Constant) and isinstance(n.value, str):
                names.update(re.findall(r"[A-Za-z_]\w*", n.value))
    return names


def rebound_names(tree) -> set[str]:
    """Names bound by anything other than an import."""
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
            names.add(n.id)
        elif isinstance(n, ast.arg):
            names.add(n.arg)
        elif isinstance(n, (*FUNCS, ast.ClassDef)):
            names.add(n.name)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            names.add(n.name)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            names.update(n.names)
        elif isinstance(n, (ast.MatchAs, ast.MatchStar)) and n.name:
            names.add(n.name)
        elif isinstance(n, ast.MatchMapping) and n.rest:
            names.add(n.rest)
    return names


def outer_functions(body):
    """Top-level functions and methods (nested ones see their closure)."""
    for stmt in body:
        if isinstance(stmt, FUNCS):
            yield stmt
        else:
            yield from outer_functions(ast.iter_child_nodes(stmt))


def loads(node, name: str) -> int:
    return sum(isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load) for n in ast.walk(node))


class Source:
    def __init__(self, text: str):
        self.text = text
        self.tree = ast.parse(text)
        self.lines = [ln for ln in re.split(r"(?<=\n)|(?<=\r)(?!\n)", text) if ln]
        self.nl = "\r\n" if "\r\n" in text else "\n"

    def alone(self, node) -> bool:
        """True if the statement has its line(s) to itself (comments allowed)."""
        head = self.lines[node.lineno - 1].encode()[: node.col_offset].strip()
        tail = self.lines[node.end_lineno - 1].encode()[node.end_col_offset :].strip()
        return not head and (not tail or tail.startswith(b"#"))

    def alone_start(self, node) -> bool:
        return not self.lines[node.lineno - 1].encode()[: node.col_offset].strip()

    def indent(self, lineno: int) -> str:
        line = self.lines[lineno - 1]
        return line[: len(line) - len(line.lstrip())]

    def block(self, node, indent: str) -> list[str]:
        old = self.indent(node.lineno)
        return [
            indent + ln.removeprefix(old).rstrip("\r\n") + self.nl
            for ln in self.lines[node.lineno - 1 : node.end_lineno]
        ]

    def head(self) -> tuple[int, set]:
        """(line index to insert at, ids of imports already at the top)."""
        body, at, ids = self.tree.body, 0, set()
        for i, stmt in enumerate(body):
            if isinstance(stmt, IMPORTS):
                ids.add(id(stmt))
            elif not (i == 0 and is_docstring(stmt)):
                break
            at = stmt.end_lineno
        if not at and body:
            at = first_line(body[0]) - 1
        return at, ids

    def apply(self, removed: list, added: dict[int, list[str]]) -> str:
        lines = list(self.lines)
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += self.nl
        drop = {id(n) for n in removed}
        replace = {n.lineno - 1: (n.end_lineno, []) for n in removed}
        for parent in ast.walk(self.tree):  # never leave a block empty
            for field in ("body", "orelse", "finalbody"):
                block = getattr(parent, field, None)
                if parent is not self.tree and isinstance(block, list) and block and all(id(s) in drop for s in block):
                    n = block[0]
                    replace[n.lineno - 1] = (n.end_lineno, [self.indent(n.lineno) + "pass" + self.nl])
        out, i = [], 0
        while i <= len(lines):
            out += added.get(i, [])
            if i in replace:
                end, new = replace[i]
                out += new
                i = end
            else:
                out += lines[i : i + 1]
                i += 1
        return "".join(out)


# --- Planning ----------------------------------------------------------------
def plan_hoist(src: Source, wanted):
    tree, (at, head_ids) = src.tree, src.head()
    candidates, skipped = [], []

    path_changed = False
    for stmt in tree.body:  # late module-level imports
        if isinstance(stmt, IMPORTS):
            if id(stmt) not in head_ids:
                if path_changed:
                    skipped.append((stmt, "follows a sys.path/os.environ change"))
                else:
                    candidates.append((stmt, None))
        else:
            seg = ast.get_source_segment(src.text, stmt) or ""
            if not isinstance(stmt, (*FUNCS, ast.ClassDef)):
                path_changed |= "sys.path" in seg or "os.environ" in seg

    for func in (n for n in ast.walk(tree) if isinstance(n, FUNCS)):
        candidates += [(s, func) for s in func.body if isinstance(s, IMPORTS)]

    # A name must mean the same thing everywhere before it can become global.
    meanings: dict[str, set] = {}
    for node in (n for n in ast.walk(tree) if isinstance(n, IMPORTS)):
        for alias, name in zip(node.names, bound_names(node)):
            origin = (
                getattr(node, "level", 0),
                getattr(node, "module", None),
                alias.name if alias.asname or isinstance(node, ast.ImportFrom) else name,
            )
            meanings.setdefault(name, set()).add(origin)

    rebound, moves = rebound_names(tree), []
    for node, _ in sorted(candidates, key=lambda c: c[0].lineno):
        names = bound_names(node)
        if not wanted(node):
            continue
        if not src.alone(node):
            skipped.append((node, "shares its line with other code"))
        elif rebound & set(names) or any(len(meanings[n]) > 1 for n in names):
            skipped.append((node, "name is also bound to something else"))
        else:
            moves.append(node)

    block, seen = [], {ast.dump(s) for s in tree.body if id(s) in head_ids}
    for node in moves:
        key = ast.dump(node)
        if key not in seen:
            block += src.block(node, "")
        seen.add(key)
    return moves, {at: block} if block else {}, skipped


def plan_lazy(src: Source, wanted):
    tree = src.tree
    signature, rebound = signature_names(tree), rebound_names(tree)
    funcs = list(outer_functions(tree.body))
    exported = {
        c.value
        for s in tree.body
        if isinstance(s, (ast.Assign, ast.AugAssign, ast.AnnAssign)) and "__all__" in ast.unparse(s)
        for c in ast.walk(s)
        if isinstance(c, ast.Constant)
    }
    every = [n for s in tree.body if isinstance(s, IMPORTS) for n in bound_names(s)]
    moves, added, skipped = [], {}, []

    for node in (s for s in tree.body if isinstance(s, IMPORTS)):
        if not wanted(node):
            continue
        names = bound_names(node)
        users = [f for f in funcs if any(loads(s, n) for s in f.body for n in names)]
        reason = None
        if "*" in names:
            reason = "star import"
        elif not src.alone(node):
            reason = "shares its line with other code"
        elif signature & set(names):
            reason = "used in a signature, decorator or annotation"
        elif rebound & set(names) or any(every.count(n) > 1 for n in names):
            reason = "name is rebound or imported twice"
        elif exported & set(names):
            reason = "listed in __all__"
        elif not users:
            reason = "no use inside a function (re-export or side effect?)"
        elif any(loads(tree, n) != sum(loads(s, n) for f in users for s in f.body) for n in names):
            reason = "used at module or class level"
        else:
            spots = []
            for f in users:
                body = f.body[1:] if is_docstring(f.body[0]) else f.body
                line = first_line(body[0])
                if line > f.lineno and (line != body[0].lineno or src.alone_start(body[0])):
                    spots.append(line - 1)
                else:
                    reason = "a function using it is a one-liner"
        if reason:
            skipped.append((node, reason))
            continue
        moves.append(node)
        for i in spots:
            added.setdefault(i, []).extend(src.block(node, src.indent(i + 1)))
    return moves, added, skipped


# --- Files -------------------------------------------------------------------
def collect_files(paths):
    files = {}
    for raw in paths:
        path = Path(raw).expanduser()
        if path.is_file() and path.suffix == ".py":
            files[path.resolve()] = None
        elif path.is_dir():
            for root, dirs, names in os.walk(path):  # prunes, unlike rglob
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
                for name in sorted(names):
                    if name.endswith(".py"):
                        files[Path(root, name).resolve()] = None
        else:
            print(f"Skipping {raw}: not a .py file or directory", file=sys.stderr)
    return list(files)


def read(path: Path) -> tuple[str, str]:
    data = path.read_bytes()
    encoding = tokenize.detect_encoding(io.BytesIO(data).readline)[0]
    return data.decode(encoding), encoding


def atomic_write(path: Path, data: bytes) -> None:
    import tempfile

    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        try:
            shutil.copymode(path, tmp)
        except OSError:
            pass  # Android shared storage rejects chmod
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def backup_path(path: Path) -> Path:
    return path.with_name(path.name + ".bak")


def make_filter(args, path: Path):
    keep = NEVER_MOVE | set(args.keep)

    def wanted(node) -> bool:
        tops = roots(node)
        if tops & keep:
            return False
        if args.stdlib:
            return tops <= sys.stdlib_module_names
        if args.third_party:
            return all(
                t != "."
                and t not in sys.stdlib_module_names
                and not (path.parent / t).is_dir()
                and not (path.parent / f"{t}.py").is_file()
                for t in tops
            )
        return True

    return wanted


def diff_text(path: Path, old: str, new: str) -> str:
    def split(text):
        return text.replace("\r\n", "\n").splitlines()

    return "\n".join(difflib.unified_diff(split(old), split(new), f"a/{path.name}", f"b/{path.name}", lineterm=""))


def show_diff(diff: str) -> None:
    codes = {"+": "32", "-": "31", "@": "36"}
    for line in diff.splitlines():
        code = "1" if line.startswith(("+++", "---")) else codes.get(line[:1])
        print(paint(line, code) if code else line)


def confirm(path: Path) -> bool:
    try:
        return input(f"Apply changes to {path.name}? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def clipboard(text: str) -> None:
    import subprocess

    try:
        subprocess.run(["termux-clipboard-set"], input=text.encode(), check=True, timeout=10)
        print("Diff copied to clipboard.", file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"Clipboard failed ({error}). Install: pkg install termux-api plus the Termux:API app.", file=sys.stderr)


# --- CLI ---------------------------------------------------------------------
def parse_args():
    p = argparse.ArgumentParser(
        description="Hoist misplaced imports, or lazify top-level ones. Reports only, unless --write or -i is given."
    )
    p.add_argument(
        "files", nargs="*", default=["."], help="files or directories (default: current directory, recursive)"
    )
    p.add_argument("--lazy", action="store_true", help="move top imports into functions")
    group = p.add_mutually_exclusive_group()
    group.add_argument("-3", "--third-party", action="store_true", help="third-party only")
    group.add_argument("--stdlib", action="store_true", help="stdlib only")
    p.add_argument("--keep", action="append", default=[], metavar="MODULE", help="never move this module (repeatable)")
    p.add_argument("-i", "--interactive", action="store_true", help="confirm each file")
    p.add_argument("--diff", action="store_true", help="show a diff")
    p.add_argument("--write", action="store_true", help="apply changes")
    p.add_argument("--backup", action="store_true", help="save FILE.py.bak before writing")
    p.add_argument("--undo", action="store_true", help="restore from FILE.py.bak")
    p.add_argument("--check", action="store_true", help="exit 1 if changes are possible")
    p.add_argument("--clip", action="store_true", help="copy the diff (Termux)")
    p.add_argument("-v", "--verbose", action="store_true", help="explain skipped imports")
    p.add_argument("--no-color", action="store_true")
    return p.parse_args()


def main() -> int:
    global COLOR
    args = parse_args()
    COLOR = sys.stdout.isatty() and not args.no_color and "NO_COLOR" not in os.environ
    files = collect_files(args.files)
    found, errors, diffs = 0, 0, []

    for path in files:
        try:
            if args.undo:
                if backup_path(path).is_file():
                    os.replace(backup_path(path), path)
                    print(f"Restored {path}")
                continue
            text, encoding = read(path)
            src = Source(text)
            plan = plan_lazy if args.lazy else plan_hoist
            moves, added, skipped = plan(src, make_filter(args, path))
            if args.verbose:
                for node, why in skipped:
                    print(f"{path}:{node.lineno}: kept, {why}")
            if not moves:
                continue
            new = src.apply(moves, added)
            compile(new, str(path), "exec", dont_inherit=True)  # safety net
            found += 1
            for node in moves:
                print(paint(f"{path}:{node.lineno}: ", "1") + paint(ast.unparse(node), "33"))
            diff = diff_text(path, text, new)
            diffs.append(diff)
            if args.diff or args.interactive:
                show_diff(diff)
            if confirm(path) if args.interactive else args.write:
                if args.backup:
                    shutil.copyfile(path, backup_path(path))
                atomic_write(path, new.encode(encoding))
                print(f"Updated {path}")
        except (OSError, SyntaxError, ValueError, LookupError) as error:
            errors += 1
            print(f"Error in {path}: {error}", file=sys.stderr)

    if args.clip and diffs:
        clipboard("\n".join(diffs) + "\n")
    if errors:
        return 2
    return 1 if args.check and found else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
