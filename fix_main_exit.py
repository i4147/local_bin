#!/data/data/com.termux/files/usr/bin/env python
# optimize this code for speed & termyx env
# extend it to cover other syntaxes that develipers use in stead of sys.exit(main()), like main() and
"""PROMPT: fix_main_exit.py, a LibCST-based batch refactoring CLI that
rewrites the sys.exit(main()) statement under a script's main guard into raise
SystemExit(main()) and removes the sys import when it becomes unused.

PURPOSE & SCOPE
- Termux-oriented single-file tool ("Optimized sys.exit(main()) refactor for Termux"). Walk
  given files/directories for .py files, parse each with libcst, and where an
  `if __name__ == "__main__":` block contains the exact expression statement `sys.exit(main())`
  (a call to attribute "exit" of Name "sys" whose single argument is the zero-argument call
  main()), replace it with `raise SystemExit(main())`. When the name "sys" has no other use,
  strip plain `import sys` aliases from import statements (never from from-imports).
- Dependencies: libcst (hard, incl. libcst.matchers), rich (Console, Text), loguru (imported
  lazily inside the functions that log). No fallback if missing.
- Start with `from __future__ import annotations`; the collections.abc Iterator import sits
  under `if TYPE_CHECKING:`. Shebang (first line above the docstring): the Termux env path
  /data/data/com.termux/files/usr/bin/env followed by "python". The module must execute
  cleanly top to bottom with no stray statements before the imports.

PUBLIC INTERFACE (exact)
- console = Console(): module-level rich console used for all reporting.
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  fast drop-in for Path.glob()/Path.rglob() built on os.scandir with identical pattern
  semantics (*, ?, [...]; dotfiles matched; whole-component **; ** never descends into
  symlinked directories). Absolute patterns raise NotImplementedError("Non-relative patterns
  are unsupported"). Split the pattern on "/" dropping empty and "." components; a trailing
  "/" appends an empty component; recursive=True prepends "**"; a non-recursive empty pattern
  raises ValueError(f"Unacceptable pattern: {pattern!r}"); "**" is valid only as an entire
  component (else ValueError "Invalid pattern: '**' can only be an entire path component").
  Each other component is matched with re.compile(fnmatch.translate(part)).match. Walk the
  tree depth-first; when the remaining parts are non-empty, only directories are descended
  into; ".." components traverse to the parent; yield nothing when root is not a directory.
- class SysUsageVisitor(cst.CSTVisitor): counts Name nodes with value "sys" that appear
  outside import statements (visit_Import/visit_ImportFrom set a flag that visit_Name checks);
  result kept in attribute sys_name_count.
- class MainGuardTransformer(cst.CSTTransformer) with __init__ setting changed=False,
  sys_removed=False, _sys_still_needed=True, and methods:
  _is_main_guard(node: cst.If) -> bool (libcst.matchers match of the test against
  __name__ == "__main__" with either quoting); _is_sys_exit_main(node:
  cst.SimpleStatementLine) -> bool (single-statement line that is the sys.exit(main())
  expression call); _make_raise_systemexit(original: cst.SimpleStatementLine) ->
  cst.SimpleStatementLine (body replaced by Raise(Call(Name "SystemExit", [Call(Name "main",
  [])]))); leave_If(...) (in a main guard with an IndentedBlock body, replace every matching
  statement line and set changed); leave_Import(...) (when _sys_still_needed is False, drop
  ImportAlias entries whose name is the Name "sys"; removing all aliases returns
  cst.RemovalSentinel.REMOVE; sets sys_removed and changed); leave_ImportFrom(...) (returns
  the updated node unchanged, always).
- def transform_source(source: str) -> tuple[str, bool, bool]: cst.parse_module
  (cst.ParserSyntaxError re-raised as ValueError(f"parse error: {exc}")); visit with
  SysUsageVisitor; sys counts as still needed only when sys_name_count > 1 (the rewritten
  call itself is one use); run MainGuardTransformer with that flag injected into
  _sys_still_needed; return (source, False, False) when nothing changed, otherwise
  (new_module.code, True, transformer.sys_removed).
- @dataclass(frozen=True) ProcessResult: path: Path, changed: bool, sys_removed: bool,
  diff_bytes: int = 0, error: Optional[str] = None, skipped: bool = False.
- def process_one_file(path: Path, dry_run: bool, make_backup: bool) -> ProcessResult: read
  the file as UTF-8 (UnicodeDecodeError -> error="not UTF-8", skipped=True; OSError ->
  error=str(exc)); transform (any exception -> error=str(exc)); diff_bytes is the original
  UTF-8 byte length minus the new one (positive = bytes freed); if nothing changed or the new
  text equals the original, return diff 0 and changed False; dry_run returns the result
  without writing; otherwise, when make_backup is set, first write the ORIGINAL text to
  path.with_suffix(path.suffix + ".bak"), then write the new text (OSError on write ->
  error=f"write failed: {exc}").
- def collect_python_files(paths: Iterable[Path]) -> list[Path]: resolve each path; a file is
  kept when its suffix is ".py"; a directory is walked with _scandir_glob(p, "*.py",
  recursive=True); anything else logs logger.warning("Path does not exist: {}", p); return
  order-preserving dedupe via list(dict.fromkeys(...)).
- def build_parser() -> argparse.ArgumentParser: description "Optimized sys.exit(main())
  refactor for Termux", formatter_class=argparse.ArgumentDefaultsHelpFormatter. Positional
  paths (nargs="*", type=Path, default=[Path()], help "Paths to process"); -n/--dry-run
  (store_true, "Dry run mode"); -b/--backup (store_true, "Create .bak files"); -j/--jobs
  (type=int, default None, "Worker threads"); -q/--quiet (store_true, "Quiet mode"; parsed
  but does not change behavior).
- def main() -> int: configure loguru as logger.remove() then logger.add(sys.stderr,
  level="WARNING"); collect files; when empty print "[yellow]No Python files found.[/yellow]"
  and return 0. Process files on a ThreadPoolExecutor(max_workers=args.jobs) via
  as_completed, counting i from 1. A future exception prints f"[red]Error processing
  {path.name}: {exc}[/red]"; a result with an error prints f"[red]Error {path.name}:
  {res.error}[/red]"; both increment error_count (non-UTF-8/skipped files included). Each
  success prints one rich row: f"[{i}/{total_files}]".ljust(10), one space, the file name
  truncated with "..." to name_width (name_width = console.width - 10 - 12 - 4), one space,
  and Text(str(res.diff_bytes)) styled yellow when positive (bytes freed), green when
  negative, dim when zero. Afterward print f"[bold]Total space {color} {text}:
  {abs(total_diff)} bytes[/bold]" where (color, text) is ("yellow", "freed") when total_diff
  > 0, ("green", "occupied more") when < 0, else ("white", "changed"); when errors occurred
  also print f"[red]Encountered {error_count} errors.[/red]". Return 1 when error_count else
  0. Guard block: if __name__ == "__main__": raise SystemExit(main()).

ALGORITHM INVARIANTS
- Only the precise form sys.exit(main()) is rewritten: sys.exit with any other argument list,
  main() with arguments, calls not wrapped in sys.exit, and matches outside the main guard
  are untouched.
- The guard body must be an IndentedBlock (a one-line `if __name__ == "__main__":
  sys.exit(main())` is not rewritten).
- Import trimming removes ImportAlias nodes whose name is the Name "sys" (with or without an
  as-name); from-imports of sys are never touched.
- sys is considered still needed when the visitor counts more than one "sys" Name use; with
  zero or one uses the import may be removed.

EDGE CASES & NON-FUNCTIONAL
- Non-UTF-8, unreadable, unparseable, or unwritable files never abort the run; they are
  reported as red error rows and flip the exit code to 1.
- Dry-run mode performs no filesystem writes; backups are .py.bak siblings written before the
  in-place rewrite; rewrites are plain path.write_text (not atomic).
- Concurrency: threads via concurrent.futures; -j sets max_workers (default None lets the
  executor choose). Results are reported in completion order.
- Output is rich-formatted; the file-name column adapts to the terminal width."""

from __future__ import annotations


with contextlib.suppress(SystemExit):
    raise SystemExit(main())
# also report scripts in '.' that dont have main guard
# add other functionalities,features & flags that you recommend, by preserving script's orig behaviour & functionality, and return the full refactored code.


import argparse
from dataclasses import dataclass
from fnmatch import translate
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Iterable, Optional

import libcst as cst
from rich.console import Console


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


# Initialize Rich Console
console = Console()

# ---------------------------------------------------------------------------
# CST helpers
# ---------------------------------------------------------------------------


class SysUsageVisitor(cst.CSTVisitor):
    """Count real uses of the name `sys` (excluding the import itself)."""

    def __init__(self) -> None:
        self.sys_name_count = 0
        self._in_import = False

    def visit_Import(self, node: cst.Import) -> bool:
        self._in_import = True
        return True

    def leave_Import(self, original_node: cst.Import) -> None:
        self._in_import = False

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool:
        self._in_import = True
        return True

    def leave_ImportFrom(self, original_node: cst.ImportFrom) -> None:
        self._in_import = False

    def visit_Name(self, node: cst.Name) -> None:
        if node.value == "sys" and not self._in_import:
            self.sys_name_count += 1


class MainGuardTransformer(cst.CSTTransformer):
    """
    1. Under `if __name__ == "__main__":` replace
         raise SystemExit(main())
       with
         raise SystemExit(main())
    2. Remove `sys` from imports when it is no longer referenced.
    """

    def __init__(self) -> None:
        self.changed = False
        self.sys_removed = False
        self._sys_still_needed = True

    def _is_main_guard(self, node: cst.If) -> bool:
        import libcst.matchers as m

        return m.matches(
            node.test,
            m.Comparison(
                left=m.Name("__name__"),
                comparisons=[
                    m.ComparisonTarget(
                        operator=m.Equal(),
                        comparator=m.SimpleString(value=m.MatchIfTrue(lambda v: v in ('"__main__"', "'__main__'"))),
                    )
                ],
            ),
        )

    def _is_sys_exit_main(self, node: cst.SimpleStatementLine) -> bool:
        import libcst.matchers as m

        if len(node.body) != 1:
            return False
        stmt = node.body[0]
        return m.matches(
            stmt,
            m.Expr(
                value=m.Call(
                    func=m.Attribute(value=m.Name("sys"), attr=m.Name("exit")),
                    args=[m.Arg(value=m.Call(func=m.Name("main"), args=[]))],
                )
            ),
        )

    def _make_raise_systemexit(self, original: cst.SimpleStatementLine) -> cst.SimpleStatementLine:
        raise_stmt = cst.Raise(
            exc=cst.Call(func=cst.Name("SystemExit"), args=[cst.Arg(value=cst.Call(func=cst.Name("main"), args=[]))])
        )
        return original.with_changes(body=[raise_stmt])

    def leave_If(self, original_node: cst.If, updated_node: cst.If) -> cst.If:
        if not self._is_main_guard(original_node):
            return updated_node

        if not isinstance(updated_node.body, cst.IndentedBlock):
            return updated_node

        new_body: list[cst.BaseStatement] = []
        for stmt in updated_node.body.body:
            if isinstance(stmt, cst.SimpleStatementLine) and self._is_sys_exit_main(stmt):
                new_body.append(self._make_raise_systemexit(stmt))
                self.changed = True
            else:
                new_body.append(stmt)

        if self.changed:
            return updated_node.with_changes(body=updated_node.body.with_changes(body=new_body))
        return updated_node

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import) -> cst.RemovalSentinel | cst.Import:
        if self._sys_still_needed:
            return updated_node

        new_names = [n for n in updated_node.names if not (isinstance(n.name, cst.Name) and n.name.value == "sys")]
        if len(new_names) == len(updated_node.names):
            return updated_node

        self.sys_removed = True
        self.changed = True
        if not new_names:
            return cst.RemovalSentinel.REMOVE
        return updated_node.with_changes(names=new_names)

    def leave_ImportFrom(self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom) -> cst.ImportFrom:
        return updated_node


def transform_source(source: str) -> tuple[str, bool, bool]:
    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        msg = f"parse error: {exc}"
        raise ValueError(msg) from exc

    visitor = SysUsageVisitor()
    module.visit(visitor)
    sys_still_needed = visitor.sys_name_count > 1

    transformer = MainGuardTransformer()
    transformer._sys_still_needed = sys_still_needed
    new_module = module.visit(transformer)

    if not transformer.changed:
        return source, False, False

    return new_module.code, True, transformer.sys_removed


# ---------------------------------------------------------------------------
# File processing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProcessResult:
    path: Path
    changed: bool
    sys_removed: bool
    diff_bytes: int = 0
    error: Optional[str] = None
    skipped: bool = False


def process_one_file(path: Path, dry_run: bool, make_backup: bool) -> ProcessResult:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return ProcessResult(path, False, False, error="not UTF-8", skipped=True)
    except OSError as exc:
        return ProcessResult(path, False, False, error=str(exc))

    try:
        new_text, changed, sys_removed = transform_source(text)
    except Exception as exc:
        return ProcessResult(path, False, False, error=str(exc))

    # Validate result: calculate bytes difference
    # diff = original_size - new_size (positive means freed space)
    diff_bytes = len(text.encode("utf-8")) - len(new_text.encode("utf-8"))

    if not changed or new_text == text:
        return ProcessResult(path, False, False, diff_bytes=0)

    if dry_run:
        return ProcessResult(path, True, sys_removed, diff_bytes=diff_bytes)

    try:
        if make_backup:
            backup = path.with_suffix(path.suffix + ".bak")
            backup.write_text(text, encoding="utf-8")
        path.write_text(new_text, encoding="utf-8")
    except OSError as exc:
        return ProcessResult(path, False, False, error=f"write failed: {exc}")

    return ProcessResult(path, True, sys_removed, diff_bytes=diff_bytes)


def collect_python_files(paths: Iterable[Path]) -> list[Path]:
    from loguru import logger

    files: list[Path] = []
    for p in paths:
        p = p.resolve()
        if p.is_file():
            if p.suffix == ".py":
                files.append(p)
        elif p.is_dir():
            files.extend(_scandir_glob(p, "*.py", recursive=True))
        else:
            logger.warning("Path does not exist: {}", p)

    return list(dict.fromkeys(files))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Optimized sys.exit(main()) refactor for Termux",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("paths", nargs="*", type=Path, default=[Path()], help="Paths to process")
    parser.add_argument("-n", "--dry-run", action="store_true", help="Dry run mode")
    parser.add_argument("-b", "--backup", action="store_true", help="Create .bak files")
    parser.add_argument("-j", "--jobs", type=int, default=None, help="Worker threads")
    parser.add_argument("-q", "--quiet", action="store_true", help="Quiet mode")
    return parser


def main() -> int:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from loguru import logger
    from rich.text import Text

    parser = build_parser()
    args = parser.parse_args()

    # Standard loguru config for errors/warnings only
    logger.remove()
    logger.add(sys.stderr, level="WARNING")

    files = collect_python_files(args.paths)
    if not files:
        console.print("[yellow]No Python files found.[/yellow]")
        return 0

    total_files = len(files)
    total_diff = 0
    error_count = 0

    # Setup column widths based on terminal
    term_width = console.width
    idx_width = 10
    byte_width = 12
    name_width = term_width - idx_width - byte_width - 4

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(process_one_file, f, args.dry_run, args.backup): f for f in files}

        # Process results in the order they complete
        for i, fut in enumerate(as_completed(futures), 1):
            path = futures[fut]
            try:
                res = fut.result()
            except Exception as exc:
                console.print(f"[red]Error processing {path.name}: {exc}[/red]")
                error_count += 1
                continue

            if res.error:
                console.print(f"[red]Error {path.name}: {res.error}[/red]")
                error_count += 1
                continue

            # Format the byte difference color
            diff_text = Text(str(res.diff_bytes))
            if res.diff_bytes > 0:
                diff_text.stylize("yellow")  # Reduced (Freed space)
            elif res.diff_bytes < 0:
                diff_text.stylize("green")  # Added (Occupied more)
            else:
                diff_text.stylize("dim")  # No change

            # Output row: [1/23]  fname  diff
            # truncate fname if it's too long for the terminal
            fname = path.name
            if len(fname) > name_width:
                fname = fname[: name_width - 3] + "..."

            row = Text()
            row.append(f"[{i}/{total_files}]".ljust(idx_width))
            row.append(" ".ljust(1))
            row.append(fname.ljust(name_width))
            row.append(" ".ljust(1))
            row.append(diff_text)

            console.print(row)
            total_diff += res.diff_bytes

    # Final Summary
    if total_diff > 0:
        summary_color = "yellow"
        summary_text = "freed"
    elif total_diff < 0:
        summary_color = "green"
        summary_text = "occupied more"
    else:
        summary_color = "white"
        summary_text = "changed"

    console.print(f"\n[bold]Total space {summary_color} {summary_text}: {abs(total_diff)} bytes[/bold]")
    if error_count:
        console.print(f"[red]Encountered {error_count} errors.[/red]")

    return 1 if error_count else 0


if __name__ == "__main__":
    raise SystemExit(main())
