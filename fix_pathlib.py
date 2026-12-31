#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: fix_pathlib.py, a LibCST-based codemod CLI that relocates
"from pathlib import Path" imports from nested scopes to the top level of Python files.

PURPOSE & SCOPE
- Single-file Termux/Linux CLI (first line is the env-python shebang pointing at
  /data/data/com.termux/files/usr/bin/env) that rewrites Python sources so every
  `from pathlib import Path` statement inside a function body, class body, or
  `if TYPE_CHECKING:` block is removed and replaced by one top-level import.
- Default mode is a dry run printing a colorized unified diff per changed file;
  -w/--write applies the fixes to disk.
- Hard dependency: libcst. loguru and multiprocessing are imported lazily inside
  iter_python_files() and main(), so importing the module works without loguru.

SHARED GLOB HELPER
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  drop-in replacement for Path.glob()/Path.rglob() that walks the tree with os.scandir
  (entries classified from directory data, no extra stat() calls); pathlib pattern
  semantics: *, ?, [...] and whole-component ** wildcards; dotfiles are matched; **
  never descends into symlinked directories; recursive=True prepends a ** component
  (rglob behavior); raises NotImplementedError if the pattern starts with "/", ValueError
  for an empty non-recursive pattern or for ** embedded in a larger component; ".." parts
  are traversed literally, never pattern-matched; yields nothing when root is not a
  directory; de-duplicates (keeping first occurrence) when two ** components occur.

PUBLIC INTERFACE
- Constants: SKIP_DIRS: set[str] = {".git", ".venv", "venv", ".tox", "__pycache__",
  "site-packages"}; WORKERS: int = 4; ANSI escapes GREEN="\033[32m", RED="\033[31m",
  CYAN="\033[36m", BOLD="\033[1m", RESET="\033[0m".
- @dataclass(frozen=True) Result with fields path: Path, new_code: str | None = None,
  diff: str | None = None, error: str | None = None.
- _is_path_import(node: cst.CSTNode) -> bool: True only for the exact non-relative
  statement `from pathlib import Path` (module is Name "pathlib", exactly one alias
  named Path, no asname).
- _is_type_checking(test: cst.BaseExpression) -> bool: True for Name "TYPE_CHECKING"
  or an Attribute whose attr is Name "TYPE_CHECKING".
- _filter_line(line: cst.SimpleStatementLine) -> cst.SimpleStatementLine | None: return
  the line with Path imports dropped from its body; None when nothing remains; the same
  object when unchanged.
- _is_docstring(stmt: cst.BaseStatement) -> bool: SimpleStatementLine whose first
  statement is an Expr of SimpleString or ConcatenatedString.
- _has_top_level_path_import(body: Sequence[cst.BaseStatement]) -> bool: any direct
  statement line of body contains a Path import.
- class PathImportFixer(cst.CSTTransformer): __init__ sets depth=0, removed=0,
  added=False. staticmethod _ensure_body(node) keeps a def/class valid when import
  removal emptied its IndentedBlock body by substituting a single `pass` line.
  visit_FunctionDef/visit_ClassDef increment depth; the matching leave_ methods
  decrement it and return _ensure_body(updated). leave_SimpleStatementLine passes
  depth==0 lines through untouched; at depth>0 it filters via _filter_line, increments
  removed, and returns cst.RemoveFromParent() when the line emptied. leave_If rewrites
  any `if TYPE_CHECKING:` block (test matches _is_type_checking, body is IndentedBlock)
  by filtering Path imports from its direct statement lines, dropping emptied lines;
  increment removed when anything changed; when the block empties return
  RemoveFromParent if orelse is None, else a body holding one `pass` line. leave_Module
  runs last: if removed > 0 and no top-level Path import exists, insert a
  `from pathlib import Path` line after the last top-level import statement line, else
  at index 1 when the first statement is a docstring, else at index 0; set added=True.
- _validate(code: str, path: Path) -> str | None: ast.parse(code, filename=str(path));
  on SyntaxError return f"syntax check failed: {exc}"; collect every ast.ImportFrom with
  module "pathlib", exactly one alias Path, no asname (all scopes, via ast.walk); return
  "top-level 'from pathlib import Path' missing" when none is in tree.body, or
  "'from pathlib import Path' still present in a nested scope" when any is nested;
  else None.
- process(path: Path) -> Result: read_text(encoding="utf-8") -> on OSError or
  UnicodeDecodeError return Result(path, error=f"read failed: {exc}"); cst.parse_module
  -> on cst.ParserSyntaxError return Result(path, error=f"libcst parse failed: {exc}");
  apply PathImportFixer and take .code; when fixer.removed == 0 or the code equals the
  source, return an unchanged Result (diff None); run _validate -> on problem return
  Result(path, error=f"validation rejected: {problem}"); else compute
  difflib.unified_diff over splitlines(keepends=True) with fromfile=f"a/{path}",
  tofile=f"b/{path}" and return Result(path, new_code=new_code, diff=diff).
- colorize(diff: str) -> str: per line apply BOLD to ---/+++ headers, CYAN to @@ hunks,
  GREEN to lines starting with +, RED to lines starting with -, nothing otherwise; join
  with "\n".
- iter_python_files(root: Path) -> Iterator[Path]: yield root itself when it is a file;
  when root does not exist, emit loguru warning "Path does not exist: {}" and yield
  nothing; otherwise yield _scandir_glob(root, "*.py", recursive=True) results whose
  parts do not intersect SKIP_DIRS.
- main() -> int: argparse(description="Move 'from pathlib import Path' to module top
  level.") with positional paths (nargs="*", type=Path, default=[Path()], help="files or
  directories to process (default: current directory, recursive)") and -w/--write
  (store_true, help="write fixes to disk"). Build the file list as
  sorted(dict.fromkeys(...)) over all roots; logger.info("Scanning {} file(s) with {}
  workers (apply={})", len(files), WORKERS, args.write). Run process over a
  multiprocessing.Pool(processes=WORKERS) with imap_unordered; per Result: on error
  count failed and logger.error("{}: {}", res.path, res.error); on a diff print the
  BOLD-wrapped path then the colorized diff, count changed, and when --write also
  write_text(new_code, encoding="utf-8") and logger.success("Updated {}", res.path).
  Then logger.info("{} file(s) need fixes, {} error(s)", changed, failed); when changes
  exist without --write, logger.warning("Dry run only. Re-run with -a/--apply to write
  changes."). Return 1 when any file failed else 0.

ARCHITECTURE & ALGORITHMS
- Pure LibCST transformation: only the offending import lines and the single inserted
  top-level import change; everything else round-trips byte-exact.
- Insertion invariant: the new import lands after the last top-level import line when
  one exists, after the module docstring otherwise, else as the very first statement.
- process() is a module-level function so it is picklable as a pool target; results are
  consumed unordered while files are discovered in sorted, de-duplicated order.

EDGE CASES & ERROR HANDLING
- Read failures, LibCST parse failures, and post-transform validation failures never
  abort the run: they are logged per file, counted, and force exit code 1; nothing is
  written for a file whose validation failed.
- Removing the only statement of a nested def/class body inserts `pass`; emptying an
  `if TYPE_CHECKING:` body that has an else/elif keeps the block with a `pass` body.
- A file that already has a top-level Path import never gets a second one.
- Multi-statement lines (e.g. `import os; from pathlib import Path`) keep their other
  statements; lines that become empty are removed entirely.

NON-FUNCTIONAL
- Deterministic diffs (a/<path> and b/<path> headers); dry run by default; writes only
  under -w/--write; colored output on stdout, loguru logs on stderr; fixed pool size 4."""

from __future__ import annotations
import argparse
import ast
from collections.abc import Sequence
from dataclasses import dataclass
import difflib
from fnmatch import translate
import os
from pathlib import Path
import re
from typing import Any, Iterator

import libcst as cst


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


SKIP_DIRS: set[str] = {".git", ".venv", "venv", ".tox", "__pycache__", "site-packages"}
WORKERS: int = 4
GREEN, RED, CYAN, BOLD, RESET = "\033[32m", "\033[31m", "\033[36m", "\033[1m", "\033[0m"


@dataclass(frozen=True)
class Result:
    path: Path
    new_code: str | None = None
    diff: str | None = None
    error: str | None = None


def _is_path_import(node: cst.CSTNode) -> bool:
    """True only for the exact statement `from pathlib import Path`."""
    if not isinstance(node, cst.ImportFrom) or node.relative:
        return False
    if not (isinstance(node.module, cst.Name) and node.module.value == "pathlib"):
        return False
    if not isinstance(node.names, Sequence) or len(node.names) != 1:
        return False
    alias = node.names[0]
    return alias.asname is None and isinstance(alias.name, cst.Name) and alias.name.value == "Path"


def _is_type_checking(test: cst.BaseExpression) -> bool:
    if isinstance(test, cst.Name):
        return test.value == "TYPE_CHECKING"
    if isinstance(test, cst.Attribute):
        return isinstance(test.attr, cst.Name) and test.attr.value == "TYPE_CHECKING"
    return False


def _filter_line(line: cst.SimpleStatementLine) -> cst.SimpleStatementLine | None:
    """Return the line without Path imports; None if nothing remains; same object if unchanged."""
    kept = [s for s in line.body if not _is_path_import(s)]
    if len(kept) == len(line.body):
        return line
    return line.with_changes(body=kept) if kept else None


def _is_docstring(stmt: cst.BaseStatement) -> bool:
    return (
        isinstance(stmt, cst.SimpleStatementLine)
        and bool(stmt.body)
        and isinstance(stmt.body[0], cst.Expr)
        and isinstance(stmt.body[0].value, (cst.SimpleString, cst.ConcatenatedString))
    )


def _has_top_level_path_import(body: Sequence[cst.BaseStatement]) -> bool:
    return any(isinstance(s, cst.SimpleStatementLine) and any(_is_path_import(x) for x in s.body) for s in body)


class PathImportFixer(cst.CSTTransformer):
    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.removed = 0
        self.added = False

    @staticmethod
    def _ensure_body(node: cst.CSTNode):
        """Keep a def/class valid if removing the import emptied its body."""
        if isinstance(node.body, cst.IndentedBlock) and not node.body.body:
            pass_line = cst.SimpleStatementLine(body=[cst.Pass()])
            return node.with_changes(body=node.body.with_changes(body=[pass_line]))
        return node

    def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
        self.depth += 1

    def leave_FunctionDef(self, original: Any, updated: Any) -> cst.CSTNode:
        self.depth -= 1
        return self._ensure_body(updated)

    def visit_ClassDef(self, node: cst.ClassDef) -> None:
        self.depth += 1

    def leave_ClassDef(self, original: Any, updated: Any) -> cst.CSTNode:
        self.depth -= 1
        return self._ensure_body(updated)

    def leave_SimpleStatementLine(self, original: Any, updated: Any) -> cst.CSTNode:
        # Module-level lines are handled by leave_If / leave_Module.
        if self.depth == 0:
            return updated
        filtered = _filter_line(updated)
        if filtered is updated:
            return updated
        self.removed += 1
        return cst.RemoveFromParent() if filtered is None else filtered

    def leave_If(self, original: Any, updated: Any) -> cst.CSTNode:
        if not _is_type_checking(updated.test) or not isinstance(updated.body, cst.IndentedBlock):
            return updated

        kept: list[cst.BaseStatement] = []
        changed = False
        for stmt in updated.body.body:
            if isinstance(stmt, cst.SimpleStatementLine):
                filtered = _filter_line(stmt)
                if filtered is not stmt:
                    changed = True
                    if filtered is None:
                        continue
                    stmt = filtered

            #   part 2

            kept.append(stmt)

        if not changed:
            return updated
        self.removed += 1
        if kept:
            return updated.with_changes(body=updated.body.with_changes(body=kept))
        if updated.orelse is None:
            return cst.RemoveFromParent()
        pass_line = cst.SimpleStatementLine(body=[cst.Pass()])
        return updated.with_changes(body=updated.body.with_changes(body=[pass_line]))

    def leave_Module(self, original: Any, updated: Any) -> cst.CSTNode:
        if self.removed == 0 or _has_top_level_path_import(updated.body):
            return updated

        last_import = None
        for i, stmt in enumerate(updated.body):
            if isinstance(stmt, cst.SimpleStatementLine) and any(
                isinstance(s, (cst.Import, cst.ImportFrom)) for s in stmt.body
            ):
                last_import = i

        if last_import is not None:
            index = last_import + 1
        elif updated.body and _is_docstring(updated.body[0]):
            index = 1
        else:
            index = 0

        path_import = cst.SimpleStatementLine(
            body=[cst.ImportFrom(module=cst.Name("pathlib"), names=[cst.ImportAlias(name=cst.Name("Path"))])]
        )
        body = list(updated.body)
        body.insert(index, path_import)
        self.added = True
        return updated.with_changes(body=body)


def _validate(code: str, path: Path) -> str | None:
    """Return a problem description, or None if the result is safe to write."""
    try:
        tree = ast.parse(code, filename=str(path))
    except SyntaxError as exc:
        return f"syntax check failed: {exc}"

    path_imports = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom)
        and n.module == "pathlib"
        and len(n.names) == 1
        and n.names[0].name == "Path"
        and n.names[0].asname is None
    ]
    top_level = [n for n in tree.body if n in path_imports]

    if not top_level:
        return "top-level 'from pathlib import Path' missing"
    if len(path_imports) != len(top_level):
        return "'from pathlib import Path' still present in a nested scope"
    return None


def process(path: Path) -> Result:
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return Result(path, error=f"read failed: {exc}")

    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        return Result(path, error=f"libcst parse failed: {exc}")

    fixer = PathImportFixer()
    new_code = module.visit(fixer).code

    if fixer.removed == 0 or new_code == source:
        return Result(path)

    problem = _validate(new_code, path)
    if problem:
        return Result(path, error=f"validation rejected: {problem}")

    diff = "".join(
        difflib.unified_diff(
            source.splitlines(keepends=True),
            new_code.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )
    return Result(path, new_code=new_code, diff=diff)


def colorize(diff: str) -> str:
    out: list[str] = []
    for line in diff.splitlines():
        if line.startswith(("---", "+++")):
            out.append(f"{BOLD}{line}{RESET}")
        elif line.startswith("@@"):
            out.append(f"{CYAN}{line}{RESET}")
        elif line.startswith("+"):
            out.append(f"{GREEN}{line}{RESET}")
        elif line.startswith("-"):
            out.append(f"{RED}{line}{RESET}")
        else:
            out.append(line)
    return "\n".join(out)


def iter_python_files(root: Path) -> Iterator[Path]:
    from loguru import logger

    if root.is_file():
        yield root
        return
    if not root.exists():
        logger.warning("Path does not exist: {}", root)
        return
    for path in _scandir_glob(root, "*.py", recursive=True):
        if not SKIP_DIRS.intersection(path.parts):
            yield path


def main() -> int:
    import multiprocessing as mp

    from loguru import logger

    parser = argparse.ArgumentParser(description="Move 'from pathlib import Path' to module top level.")
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        default=[Path()],
        help="files or directories to process (default: current directory, recursive)",
    )
    parser.add_argument("-w", "--write", action="store_true", help="write fixes to disk")
    args = parser.parse_args()

    files = sorted(dict.fromkeys(f for root in args.paths for f in iter_python_files(root)))
    logger.info("Scanning {} file(s) with {} workers (apply={})", len(files), WORKERS, args.write)

    changed = failed = 0
    with mp.Pool(processes=WORKERS) as pool:
        for res in pool.imap_unordered(process, files):
            if res.error:
                failed += 1
                logger.error("{}: {}", res.path, res.error)
                continue
            if res.diff is None:
                continue

            changed += 1
            print(f"{BOLD}{res.path}{RESET}")
            print(colorize(res.diff))

            if args.write:
                res.path.write_text(res.new_code, encoding="utf-8")
                logger.success("Updated {}", res.path)

    logger.info("{} file(s) need fixes, {} error(s)", changed, failed)
    if changed and not args.write:
        logger.warning("Dry run only. Re-run with -a/--apply to write changes.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
