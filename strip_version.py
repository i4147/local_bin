#!/data/data/com.termux/files/usr/bin/env python
"""
Remove version-related code from Python files using libcst.

Removes: * Assignments to `version` / `__version__` (case-insensitive)
* Function / class definitions named `version` / `__version__` *
argparse `--version` / `action='version'` calls * print() calls whose
arguments reference version names

Usage:
    python remove_version.py [--check] [--dry-run] [--diff] [--undo]
    [PATH] Flags: --check Only report; exit code 1 if changes are
    needed --dry-run Print the resulting source instead of modifying
    files --diff Show a colored unified diff --undo Restore files from
    backups created on previous run

"""

from __future__ import annotations
import argparse
import difflib
from fnmatch import translate
import hashlib
import os
from pathlib import Path
import re
import shutil
import sys
from typing import TYPE_CHECKING

import libcst as cst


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


VERSION_NAMES = {"version", "__version__"}
BACKUP_DIR = ".version_removal_backups"


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def is_version_name(name: str) -> bool:
    return name.lower() in VERSION_NAMES


def target_is_version(target) -> bool:
    if isinstance(target, cst.Name):
        return is_version_name(target.value)
    if isinstance(target, cst.Attribute):
        return is_version_name(target.attr.value)
    if isinstance(target, cst.Tuple):
        return all(target_is_version(e) for e in target.elements if e is not None)
    return False


def is_argparse_version_call(call: cst.Call) -> bool:
    """Detect parser.add_argument('--version', ...) or action='version'."""
    if not (isinstance(call.func, cst.Attribute) and call.func.attr.value == "add_argument"):
        return False
    for arg in call.args:
        # action='version'
        if arg.keyword and arg.keyword.value == "action" and isinstance(arg.value, cst.SimpleString):
            try:
                if arg.value.evaluated_value == "version":
                    return True
            except Exception:
                pass
        # '--version' positional
        if not arg.keyword and isinstance(arg.value, cst.SimpleString):
            try:
                val = arg.value.evaluated_value
            except Exception:
                continue
            if val and val.lower() == "--version":
                return True
    return False


# --------------------------------------------------------------------------
# libcst transformer
# --------------------------------------------------------------------------


class VersionRemover(cst.CSTTransformer):
    def __init__(self) -> None:
        super().__init__()
        self.changed = False

    # -- helpers ----------------------------------------------------------

    def _small_stmt_is_version(self, stmt) -> bool:
        if isinstance(stmt, cst.Assign):
            return bool(stmt.targets) and all(target_is_version(t.target) for t in stmt.targets)
        if isinstance(stmt, cst.AnnAssign):
            return target_is_version(stmt.target)
        if isinstance(stmt, cst.AugAssign):
            return target_is_version(stmt.target)
        if isinstance(stmt, cst.Expr):
            return self._expr_is_version(stmt.value)
        return False

    def _expr_is_version(self, expr) -> bool:
        if not isinstance(expr, cst.Call):
            return False
        if is_argparse_version_call(expr):
            return True
        # print(<version>) / print("Version:", __version__)
        if isinstance(expr.func, cst.Name) and expr.func.value == "print":
            if any(self._value_is_version(a.value) for a in expr.args):
                return True
        return False

    def _value_is_version(self, value) -> bool:
        if isinstance(value, cst.Name):
            return is_version_name(value.value)
        if isinstance(value, cst.Attribute):
            return is_version_name(value.attr.value)
        return False

    # -- statements -------------------------------------------------------

    def leave_SimpleStatementLine(self, original_node, updated_node):
        new_body = tuple(s for s in updated_node.body if not self._small_stmt_is_version(s))
        if not new_body:
            self.changed = True
            return cst.RemoveFromParent()
        if len(new_body) < len(updated_node.body):
            self.changed = True
            return updated_node.with_changes(body=new_body)
        return updated_node

    def leave_SimpleStatementSuite(self, original_node, updated_node):
        """Single-line compound-statement body, e.g. `def f(): version = 1`."""
        new_body = tuple(s for s in updated_node.body if not self._small_stmt_is_version(s))
        if not new_body:
            self.changed = True
            return updated_node.with_changes(body=(cst.Pass(),))
        if len(new_body) < len(updated_node.body):
            self.changed = True
            return updated_node.with_changes(body=new_body)
        return updated_node

    def leave_FunctionDef(self, original_node, updated_node):
        if is_version_name(updated_node.name.value):
            self.changed = True
            return cst.RemoveFromParent()
        return updated_node

    def leave_ClassDef(self, original_node, updated_node):
        if is_version_name(updated_node.name.value):
            self.changed = True
            return cst.RemoveFromParent()
        return updated_node

    def leave_IndentedBlock(self, original_node, updated_node):
        # Never produce an empty block — replace with `pass`.
        if not updated_node.body:
            self.changed = True
            return updated_node.with_changes(body=(cst.SimpleStatementLine((cst.Pass(),)),))
        return updated_node


# --------------------------------------------------------------------------
# diff coloring
# --------------------------------------------------------------------------


def colorize_diff(diff_lines):
    for line in diff_lines:
        if line.startswith("+") and not line.startswith("+++"):
            yield f"\033[32m{line}\033[0m"
        elif line.startswith("-") and not line.startswith("---"):
            yield f"\033[31m{line}\033[0m"
        elif line.startswith("@@"):
            yield f"\033[36m{line}\033[0m"
        elif line.startswith(("+++", "---")):
            yield f"\033[1m{line}\033[0m"
        else:
            yield line


# --------------------------------------------------------------------------
# file processing
# --------------------------------------------------------------------------


def backup_path_for(file_path: Path) -> Path:
    try:
        rel = file_path.resolve().relative_to(Path.cwd().resolve())
    except ValueError:
        # outside CWD — use a hash of the absolute path
        h = hashlib.sha1(str(file_path.resolve()).encode()).hexdigest()[:16]
        rel = Path(h) / file_path.name
    return Path(BACKUP_DIR) / rel


def process_file(path: Path, mode: str) -> bool:
    """Return True if the file was (or would be) modified / restored."""
    if mode == "undo":
        backup = backup_path_for(path)
        if backup.exists():
            shutil.copy2(backup, path)
            print(f"Restored: {path}", file=sys.stderr)
            return True
        return False

    try:
        source = path.read_text(encoding="utf-8")
    except Exception as exc:
        print(f"Error reading {path}: {exc}", file=sys.stderr)
        return False

    try:
        tree = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        print(f"Syntax error in {path}: {exc}", file=sys.stderr)
        return False

    transformer = VersionRemover()
    try:
        new_tree = tree.visit(transformer)
    except Exception as exc:
        print(f"Transform error in {path}: {exc}", file=sys.stderr)
        return False

    if not transformer.changed:
        return False

    new_source = new_tree.code

    if mode == "check":
        print(f"{path}: would be modified", file=sys.stderr)
        return True

    if mode == "dry-run":
        print(f"=== {path} ===")
        print(new_source)
        return True

    if mode == "diff":
        diff = difflib.unified_diff(
            source.splitlines(keepends=True), new_source.splitlines(keepends=True), fromfile=str(path), tofile=str(path)
        )
        sys.stdout.writelines(colorize_diff(diff))
        return True

    # apply
    backup = backup_path_for(path)
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup)
    path.write_text(new_source, encoding="utf-8")
    print(f"Modified: {path}", file=sys.stderr)
    return True


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description="Remove version-related code from Python files using libcst.")
    parser.add_argument("--check", action="store_true", help="Only check; exit 1 if changes are needed")
    parser.add_argument("--dry-run", action="store_true", help="Print the resulting source, don't modify")
    parser.add_argument("--diff", action="store_true", help="Show a colored unified diff")
    parser.add_argument("--undo", action="store_true", help="Restore files from backups")
    parser.add_argument(
        "paths", nargs="*", default=["."], metavar="PATH", help="File(s) or director(y/ies) to process (default: .)"
    )
    args = parser.parse_args()

    flags = [args.check, args.dry_run, args.diff, args.undo]
    if sum(flags) > 1:
        parser.error("--check, --dry-run, --diff, --undo are mutually exclusive")

    if args.check:
        mode = "check"
    elif args.dry_run:
        mode = "dry-run"
    elif args.diff:
        mode = "diff"
    elif args.undo:
        mode = "undo"
    else:
        mode = "apply"

    files: list[Path] = []
    seen: set[Path] = set()
    for raw in args.paths:
        root = Path(raw).resolve()
        if not root.exists():
            print(f"Path does not exist: {root}", file=sys.stderr)
            return 2

        if root.is_file():
            found = [root]
        else:
            found = sorted(_scandir_glob(root, "*.py", recursive=True))
            found = [
                f
                for f in found
                if not any(part.startswith(".") for part in f.relative_to(root).parts) and BACKUP_DIR not in f.parts
            ]
        for f in found:
            if f not in seen:
                seen.add(f)
                files.append(f)

    changed = sum(1 for f in files if process_file(f, mode))

    if mode == "check":
        print(f"--- check: {changed} file(s) need changes ---", file=sys.stderr)
        return 1 if changed else 0
    if mode == "undo":
        print(f"--- undo: {changed} file(s) restored ---", file=sys.stderr)
    else:
        print(f"--- {mode}: {changed} file(s) processed ---", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
