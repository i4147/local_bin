#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: strip_version.py, a LibCST-based CLI that removes
version-related code (version/__version__ assignments, defs, argparse --version options and
version prints) from Python files, with check, dry-run, diff, and undo-from-backup modes.

PURPOSE & SCOPE
- Rewrite Python sources by deleting: assignments (Assign/AnnAssign/AugAssign) whose
  targets are version names; function and class definitions named version/__version__;
  argparse add_argument calls that register --version or use action="version"; and print()
  calls whose arguments reference version names. All name matching is case-insensitive
  against the set {"version", "__version__"}. Blocks emptied by removal get a pass.
- Five mutually exclusive modes: apply (default, rewrites files with backups), --check
  (report only, exit 1 when changes needed), --dry-run (print resulting source), --diff
  (colored unified diff), --undo (restore from backups).
- Dependencies: libcst (hard). Stdlib: argparse, difflib, fnmatch.translate, hashlib, os,
  re, shutil, sys, pathlib.Path, typing.TYPE_CHECKING.
- Start with `from __future__ import annotations`; collections.abc Iterator import under
  `if TYPE_CHECKING:`. Shebang (first line above the docstring): the Termux env path
  /data/data/com.termux/files/usr/bin/env followed by "python".

PUBLIC INTERFACE (exact)
- VERSION_NAMES = {"version", "__version__"}; BACKUP_DIR = ".version_removal_backups".
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  fast os.scandir-based drop-in for Path.glob()/rglob() with identical pattern semantics
  (*, ?, [...]; dotfiles matched; whole-component **; ** never enters symlinked
  directories). Absolute patterns raise NotImplementedError("Non-relative patterns are
  unsupported"); split on "/" dropping empty/"." parts; trailing "/" appends an empty
  part; recursive prepends "**"; non-recursive empty pattern raises
  ValueError(f"Unacceptable pattern: {pattern!r}"); "**" only as a whole component (else
  ValueError "Invalid pattern: '**' can only be an entire path component"); other parts
  matched with re.compile(fnmatch.translate(part)).match; depth-first walk; nothing
  yields when root is not a directory.
- def is_version_name(name: str) -> bool: name.lower() in VERSION_NAMES.
- def target_is_version(target) -> bool: True for a cst.Name whose value is a version
  name; for an cst.Attribute whose attr.value is a version name (self.version = ...);
  for a cst.Tuple when every non-None element is itself a version target; False
  otherwise.
- def is_argparse_version_call(call: cst.Call) -> bool: the callee must be an Attribute
  named "add_argument"; True when any keyword argument is action=<SimpleString
  evaluating to "version">, or any positional SimpleString argument evaluates to exactly
  "--version" (case-insensitive comparison on the evaluated value; evaluation errors are
  ignored and that argument skipped).
- class VersionRemover(cst.CSTTransformer) with attribute changed (False initially):
  - _small_stmt_is_version(stmt): Assign -> every target is a version target (targets
    non-empty); AnnAssign or AugAssign -> target is a version target; Expr -> the
    expression is a version expression; else False.
  - _expr_is_version(expr): only cst.Call qualifies: either an argparse version call, or
    a call to the Name "print" with any argument whose value is a version Name or
    version Attribute.
  - _value_is_version(value): Name -> version name check; Attribute -> attr.value
    version name check; else False.
  - leave_SimpleStatementLine: drop version small-statements from the body; empty result
    -> cst.RemoveFromParent(); shrunken -> with_changes; both set changed.
  - leave_SimpleStatementSuite: same filtering, but an emptied suite becomes (Pass(),).
  - leave_FunctionDef / leave_ClassDef: definitions whose name is a version name are
    removed from the parent and flag changed.
  - leave_IndentedBlock: an emptied block becomes a single SimpleStatementLine holding
    Pass (flag changed) so output stays parseable.
- def colorize_diff(diff_lines): generator wrapping unified-diff lines with ANSI codes:
  "+" (not "+++") -> "\033[32m...\033[0m"; "-" (not "---") -> "\033[31m...\033[0m";
  "@@" -> "\033[36m...\033[0m"; "+++"/"---" -> "\033[1m...\033[0m"; others unchanged.
- def backup_path_for(file_path: Path) -> Path: the backup target under BACKUP_DIR
  mirroring the file's path relative to the current working directory; when the file is
  outside the CWD (ValueError from relative_to), use sha1(hexdigest of the resolved
  absolute path, first 16 chars) / file name instead.
- def process_file(path: Path, mode: str) -> bool: returns True when the file was (or
  would be) modified/restored. mode "undo": when a backup exists, shutil.copy2 it back
  over the file and print f"Restored: {path}" to stderr (True); no backup -> False.
  Otherwise: read UTF-8 (any exception -> stderr f"Error reading {path}: {exc}", False);
  cst.parse_module (cst.ParserSyntaxError -> stderr f"Syntax error in {path}: {exc}",
  False); visit with VersionRemover (any exception -> stderr f"Transform error in
  {path}: {exc}", False); when not changed return False. mode "check" -> stderr
  f"{path}: would be modified" (True). mode "dry-run" -> print f"=== {path} ===" then
  the new source to stdout (True). mode "diff" -> difflib.unified_diff over
  splitlines(keepends=True) with fromfile and tofile both str(path), written to stdout
  through colorize_diff (True). mode "apply" -> copy2 the original to
  backup_path_for(path) (creating parent directories), write the new source UTF-8, print
  f"Modified: {path}" to stderr (True).
- def main() -> int: CLI driver; __main__ guard runs sys.exit(main()).

CLI SURFACE
- argparse description "Remove version-related code from Python files using libcst."
- Flags (store_true): --check ("Only check; exit 1 if changes are needed"); --dry-run
  ("Print the resulting source, don't modify"); --diff ("Show a colored unified diff");
  --undo ("Restore files from backups"). Positional paths (nargs="*",
  default=["."], metavar "PATH", help "File(s) or director(y/ies) to process
  (default: .)").
- More than one of the four flags triggers parser.error("--check, --dry-run, --diff,
  --undo are mutually exclusive"). Mode is check/dry-run/diff/undo per the flag, else
  "apply".
- File collection: resolve each positional; a missing path prints f"Path does not exist:
  {root}" to stderr and exits with code 2 immediately. A file is used directly; a
  directory contributes sorted(_scandir_glob(root, "*.py", recursive=True)) filtered to
  exclude any file having a dot-prefixed path part relative to the root and any file
  with BACKUP_DIR among its parts (the hidden-file filter applies only to directory
  scans, not to explicitly listed files). Dedupe with a seen set.
- After processing all files: check mode prints f"--- check: {changed} file(s) need
  changes ---" to stderr and returns 1 when changed else 0; undo prints f"--- undo:
  {changed} file(s) restored ---"; all other modes print f"--- {mode}: {changed}
  file(s) processed ---" and return 0.
- Read/parse/transform failures never abort the batch; the affected file just does not
  count as changed.

EDGE CASES & NON-FUNCTIONAL
- Version prints are only removed when an argument is a bare version name/attribute
  (print(__version__), print(self.version)); f-strings or other expressions are kept.
- Multi-statement lines keep their non-version statements; emptied indented blocks and
  one-line suites get pass so the result always re-parses.
- apply mode always writes a backup first (copy2 preserves metadata) under
  .version_removal_backups mirroring the CWD-relative layout; --undo restores from that
  location; the backup directory itself is excluded from scans.
- All progress/result messages except dry-run/diff output go to stderr; stdout carries
  only the dry-run source and the diff.
- Exit codes: 0 success/nothing to do; 1 check found changes; 2 a given path does not
  exist."""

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
