#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: unify_print_repeats.py -- a LibCST-based refactor CLI that
rewrites print("<char>" * N) calls across .py files so N equals one target count (terminal
width by default), with a fast regex pre-filter, parallel processing, colored diffs, backups,
undo, and dry-run/check/list modes.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI (shebang "#!/data/data/com.termux/files/usr/bin/env python").
  Dependencies: libcst (+ libcst.metadata MetadataWrapper/PositionProvider) for lossless
  rewriting, rich for the progress bar; stdlib argparse/ast/difflib/shutil/concurrent.futures.
- Two-stage pipeline: (1) a deliberately loose regex scan of raw source acts as a candidate
  filter so files without candidates skip LibCST parsing entirely (false positives are fine;
  false negatives are not); (2) LibCST performs precise lossless detection and alteration,
  and the transformed source must reparse with BOTH LibCST and stdlib ast before it may be
  written.
- With no path arguments it scans the current directory recursively. It never rewrites
  itself (its own filename is excluded from directory scans).

PUBLIC INTERFACE (exact)
- Must include the shared repo helper _scandir_glob(root: Path, pattern: str, *, recursive:
  bool = False) -> Iterator[Path]: drop-in for Path.glob()/rglob() (same semantics for *, ?,
  [...], whole-component **, dotfiles matched, ** never descends symlinked dirs) implemented
  with os.scandir(); raises NotImplementedError("Non-relative patterns are unsupported"),
  ValueError("Invalid pattern: '**' can only be an entire path component"), and ValueError for
  an empty non-recursive pattern.
- class C: plain ANSI constants RED "\033[91m", GREEN "\033[92m", YELLOW "\033[93m", BLUE
  "\033[94m", MAGENTA "\033[95m", CYAN "\033[96m", RESET "\033[0m", BOLD "\033[1m", DIM
  "\033[2m".
- Constants: FALLBACK_TARGET: Final[int] = 80; BACKUP_SUFFIX: Final[str] = ".bak";
  SCRIPT_NAME: Final[str] = Path(__file__).name; DEFAULT_WORKERS: Final[int] = 4;
  CANDIDATE_RE: Final[re.Pattern[str]] = re.compile(r"print[\s\\]*\(.*?\*(?:\s|#[^\n]*)*
  [\d_]+", re.DOTALL) -- must be a superset of every textual form stage 2 can match (whitespace
  or line-continuations between print and "(", anything up to *, optional comments/whitespace
  after *, then a decimal integer possibly with underscores).
- detect_terminal_width() -> int: max(1, shutil.get_terminal_size((FALLBACK_TARGET,
  24)).columns) -- COLUMNS env var, then stdout TTY, else 80.
- @dataclass Match(line_number: int, original_line: str, new_line: str, n_value: int,
  char: str).
- @dataclass FileReport(path: Path, old_content: str = "", new_content: str = "", matches:
  list[Match] = field(default_factory=list), backup_path: Optional[Path] = None, error:
  Optional[str] = None) with property changed -> bool (any matches).
- class PrintRepeatTransformer(cst.CSTTransformer) with METADATA_DEPENDENCIES =
  (PositionProvider,) and __init__(self, target_n: int) -> None keeping self.matches:
  list[tuple[int, int, str]] of (line, old_n, char). leave_Call(self, original_node:
  cst.Call, updated_node: cst.Call) -> cst.Call: rewrite ONLY calls shaped print(<SimpleString>
  * <Integer>) -- func must be the Name "print", exactly one positional arg (no keyword), a
  Multiply BinaryOperation whose left is a SimpleString and right an Integer parseable by
  int(); skip when n == target_n (no change, no match record); record (PositionProvider start
  line, n, char = left.value with surrounding quotes stripped via [1:-1]); return the call
  with the right Integer's value replaced by str(target_n). f-strings, keywords, extra args,
  and non-decimal integers stay untouched.
- verify_code(code: str) -> Optional[str]: "LibCST parse error: {e}" when cst.parse_module
  fails (broad except), "ast parse error: {e}" on ast SyntaxError, else None.
- process_file(path: Path, target_n: int) -> FileReport (module-level so it pickles to
  workers): read UTF-8 (UnicodeDecodeError/PermissionError -> report.error); stage-1 regex
  gate (no hit -> empty report); cst.parse_module (cst.ParserSyntaxError -> silent skip);
  MetadataWrapper(module).visit(transformer).code; no matches -> report; verify_code on the
  new content (error -> report.error, new content discarded); else fill new_content and one
  Match per transformer match, pulling original/new lines from splitlines() with an ""
  fallback when the line number exceeds the file.
- resolve_py_files(paths: list[Path], recursive: bool) -> tuple[list[Path], list[Path]]:
  directories expand via _scandir_glob(p, "*.py", recursive=True) when recursive else
  _scandir_glob(p, "*.py"), keeping regular files whose name != SCRIPT_NAME; plain files need
  suffix ".py" else they are invalid; nonexistent paths are invalid; returns (sorted
  deduplicated files, invalid list).
- resolve_backup_files(paths: list[Path], recursive: bool) -> list[Path]: directories expand
  via _scandir_glob(p, "*.bak", recursive per flag); plain files map to their sibling
  "{name}.bak" when it exists; sorted.
- process_files(files: list[Path], target_n: int, workers: int, show_progress: bool) ->
  tuple[list[FileReport], list[FileReport]]: single file processes inline; otherwise
  ProcessPoolExecutor(max_workers=workers) over process_file, collecting into (changed,
  errors) -- reports with .error go to errors, reports with matches to changed, worker
  exceptions become FileReport(path, error=str(e)); when show_progress, a rich Progress
  (SpinnerColumn, TextColumn "[bold blue]{task.description}", BarColumn,
  TaskProgressColumn, TimeElapsedColumn) with task description "Processing {n} files ({w}
  workers)" advances per completed future; both lists sorted by str(path).
- colored_diff(old: str, new: str, path: Path) -> str: difflib.unified_diff with
  keepends=True, fromfile "a/{path.name}", tofile "b/{path.name}", lineterm=""; ---/+++ lines
  cyan, @@ hunks magenta, "-" lines red, "+" lines green, context lines plain; joined with
  "\n".
- create_backup(path: Path) -> Path: shutil.copy2 to "{name}.bak" sibling; undo_backup(backup:
  Path) -> bool: False when the backup is missing; else copy2 back to the removesuffix path
  and unlink the backup.
- main(argv: Optional[list[str]] = None) -> int; __main__ guard: raise SystemExit(main()).

CLI SURFACE (argparse; description 'Unify print("char" * N) repetition counts to a target N
in .py files (LibCST-based).'; RawDescriptionHelpFormatter; epilog listing example
invocations for: no args, file+dir, --write src/, --write --backup ., --diff tests/, --check
src/, --undo src/, --target 60 foo.py, --no-recursive logs/, -j 8 src/)
- paths: nargs "*", type Path, help "Files or directories to process. Defaults to the current
  directory, scanned recursively.".
- --write (apply in place; default is dry-run); --dry-run (documentational no-op flag);
  --check ("Exit with code 1 if changes are needed or errors occurred (CI-friendly).");
  --backup (".bak backups before modifying"); --undo ("Restore files from .bak backups and
  remove them."); --diff ("Show a colored diff of proposed changes.").
- --target: int, default = detected terminal width at startup, help f"Target repetition count
  N (default: current terminal width = {width} columns).".
- --no-recursive; --workers / -j: int, default 4; --list / -l: "Only list files that would be
  changed."; --quiet / -q: "Suppress non-essential output, including the progress bar.".

COMMAND SEMANTICS (main)
- inputs default to [Path.cwd()]; recursive = not --no-recursive.
- --undo: resolve backups; none -> yellow "No .bak files found." and 0; per backup restore
  (undo_backup) printing green "Restored: {original}" unless --quiet; final blue "Restored {n}
  file(s) from backup."; return 0.
- Invalid inputs (non-.py files, missing paths): red stderr "Invalid input path (not a .py
  file or directory): {p}" per item, exit 1. No valid files: yellow "No .py files found in
  the given input path(s)." and 0.
- Run process_files; per-error red stderr "Error processing {path}: {error}".
- Zero matches: unless --quiet print yellow "No changes made; {n} file(s) had errors." when
  errors occurred, else green "No patterns found. All files already use N={target} or have no
  repeats."; return 1 when (--check and errors) else 0.
- --check: unless --quiet print yellow "Found {m} pattern(s) in {f} file(s) needing update to
  N={target}."; return 1.
- --list: one "{path}  ({n} match(es))" line per changed file; return 0.
- --diff: print colored_diff per changed file followed by a blank line.
- Default summary (when not --quiet and not --diff): per file a bold cyan path header, then
  per match a dim line "Line {n} (N={old} -> {target}, char={char!r}):" followed by "    -"
  red + stripped original line and "    +" green + stripped new line.
- --write: per changed file optionally create_backup first, then write_text(new_content,
  encoding="utf-8"); green "Updated: {path}" plus dim "  (backup: {name})" when backed up
  (suppressed by --quiet); PermissionError -> red stderr "Error writing {path}: {e}"; final
  blue "\nUpdated {n} file(s); {m} pattern(s) now use N={target}." unless --quiet.
- Without --write (and not --quiet): yellow "\nDry-run: {m} pattern(s) in {f} file(s) would
  be changed to N={target}." plus dim "Re-run with --write to apply changes."; return 0.

EDGE CASES & ERROR HANDLING
- Unparseable Python (e.g. legacy source) is silently left alone; only files whose
  transformed output passes BOTH parsers are ever written.
- Read errors (encoding, permission) and worker crashes become per-file error reports, never
  aborting the batch; failed writes are reported per file.
- The script excludes its own file from directory scans (SCRIPT_NAME).
- Terminal width unavailable (piped) -> 80; width 0 -> clamped to 1.

NON-FUNCTIONAL
- Dry-run by default; --write is the only mutating mode, with optional .bak copies and a
  matching --undo.
- Deterministic output: sorted file lists, line-ordered matches.
- Parallelism via ProcessPoolExecutor (default 4 workers); one file runs inline.
- Lossless formatting: LibCST preserves quotes, spacing, comments everywhere except the
  rewritten integer literal."""

from __future__ import annotations
import argparse
import ast
from dataclasses import dataclass, field
import difflib
from fnmatch import translate
import os
from pathlib import Path
import re
import shutil
import sys
from typing import TYPE_CHECKING, Final, Optional

import libcst as cst
from libcst.metadata import MetadataWrapper, PositionProvider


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


class C:
    """ANSI color codes."""

    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    MAGENTA = "\033[95m"
    CYAN = "\033[96m"
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"


FALLBACK_TARGET: Final[int] = 80
BACKUP_SUFFIX: Final[str] = ".bak"
SCRIPT_NAME: Final[str] = Path(__file__).name
DEFAULT_WORKERS: Final[int] = 4

# Fast candidate filter (stage 1). Must be a superset of every textual form
# LibCST could match in stage 2: any whitespace/line-continuation between
# `print` and `(`, arbitrary content (strings, quotes, parens, comments,
# newlines) up to the `*` operator, optional comments/whitespace after `*`,
# and a decimal integer possibly containing underscores. False positives are
# harmless — LibCST makes the final precise decision — but false negatives
# would skip a file that needs changes, so the pattern is deliberately loose.
CANDIDATE_RE: Final[re.Pattern[str]] = re.compile(r"print[\s\\]*\(.*?\*(?:\s|#[^\n]*)*[\d_]+", re.DOTALL)


def detect_terminal_width() -> int:
    """Return the current terminal width in columns (minimum 1).

    Resolution order: ``COLUMNS`` environment variable, then the stdout TTY,
    then ``FALLBACK_TARGET`` when neither is available (e.g. piped output).
    """
    return max(1, shutil.get_terminal_size((FALLBACK_TARGET, 24)).columns)


@dataclass
class Match:
    line_number: int
    original_line: str
    new_line: str
    n_value: int
    char: str


@dataclass
class FileReport:
    path: Path
    old_content: str = ""
    new_content: str = ""
    matches: list[Match] = field(default_factory=list)
    backup_path: Optional[Path] = None
    error: Optional[str] = None

    @property
    def changed(self) -> bool:
        return len(self.matches) > 0


class PrintRepeatTransformer(cst.CSTTransformer):
    """Rewrite print("<char>" * N) calls so that N becomes the target value.

    Only matches calls of the exact shape::

        print(<simple string> * <integer literal>)

    with a single positional argument. f-strings, keyword arguments,
    extra arguments, and non-decimal integers are left untouched.
    """

    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, target_n: int) -> None:
        self.target_n = target_n
        # (line_number, old_n, char) for each replacement
        self.matches: list[tuple[int, int, str]] = []

    def leave_Call(self, original_node: cst.Call, updated_node: cst.Call) -> cst.Call:
        if not isinstance(updated_node.func, cst.Name) or updated_node.func.value != "print":
            return updated_node
        if len(updated_node.args) != 1:
            return updated_node
        arg = updated_node.args[0]
        if arg.keyword is not None:
            return updated_node

        binop = arg.value
        if not isinstance(binop, cst.BinaryOperation) or not isinstance(binop.operator, cst.Multiply):
            return updated_node
        if not isinstance(binop.left, cst.SimpleString):
            return updated_node
        if not isinstance(binop.right, cst.Integer):
            return updated_node

        try:
            n_value = int(binop.right.value)
        except ValueError:
            return updated_node
        if n_value == self.target_n:
            return updated_node

        char = binop.left.value[1:-1]  # strip surrounding quotes
        position = self.get_metadata(PositionProvider, original_node)
        self.matches.append((position.start.line, n_value, char))

        new_binop = binop.with_changes(right=binop.right.with_changes(value=str(self.target_n)))
        new_arg = arg.with_changes(value=new_binop)
        return updated_node.with_changes(args=(new_arg,))


def verify_code(code: str) -> Optional[str]:
    """Return an error message if ``code`` fails to parse, else None."""
    try:
        cst.parse_module(code)
    except Exception as e:
        return f"LibCST parse error: {e}"
    try:
        ast.parse(code)
    except SyntaxError as e:
        return f"ast parse error: {e}"
    return None


def process_file(path: Path, target_n: int) -> FileReport:
    """Process a single file. Top-level so it can be pickled to worker processes."""
    report = FileReport(path=path)
    try:
        content = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, PermissionError) as e:
        report.error = str(e)
        return report
    report.old_content = content

    # Stage 1: fast regex gate. No candidate text -> skip LibCST entirely.
    if not CANDIDATE_RE.search(content):
        return report

    # Stage 2: precise, lossless detection and alteration with LibCST.
    try:
        module = cst.parse_module(content)
    except cst.ParserSyntaxError:
        return report  # not parseable Python (e.g. py2 source); skip

    wrapper = MetadataWrapper(module)
    transformer = PrintRepeatTransformer(target_n)
    new_content = wrapper.visit(transformer).code
    if not transformer.matches:
        return report

    error = verify_code(new_content)
    if error is not None:
        report.error = error
        return report

    report.new_content = new_content
    old_lines = content.splitlines()
    new_lines = new_content.splitlines()
    for line_number, n_value, char in transformer.matches:
        report.matches.append(
            Match(
                line_number=line_number,
                original_line=old_lines[line_number - 1] if line_number <= len(old_lines) else "",
                new_line=new_lines[line_number - 1] if line_number <= len(new_lines) else "",
                n_value=n_value,
                char=char,
            )
        )
    return report


def resolve_py_files(paths: list[Path], recursive: bool) -> tuple[list[Path], list[Path]]:
    """Resolve file/dir inputs to a deduplicated, sorted list of .py files.

    Returns (files, invalid_paths).
    """
    found: set[Path] = set()
    invalid: list[Path] = []
    for p in paths:
        if p.is_dir():
            iterator = _scandir_glob(p, "*.py", recursive=True) if recursive else _scandir_glob(p, "*.py")
            for f in iterator:
                if f.is_file() and f.name != SCRIPT_NAME:
                    found.add(f)
        elif p.is_file():
            if p.suffix == ".py":
                found.add(p)
            else:
                invalid.append(p)
        else:
            invalid.append(p)
    return sorted(found), invalid


def resolve_backup_files(paths: list[Path], recursive: bool) -> list[Path]:
    """Resolve file/dir inputs to existing .bak backup files."""
    found: set[Path] = set()
    for p in paths:
        if p.is_dir():
            iterator = (
                _scandir_glob(p, f"*{BACKUP_SUFFIX}", recursive=True)
                if recursive
                else _scandir_glob(p, f"*{BACKUP_SUFFIX}")
            )
            found.update(f for f in iterator if f.is_file())
        elif p.is_file():
            backup = p.with_name(p.name + BACKUP_SUFFIX)
            if backup.is_file():
                found.add(backup)
    return sorted(found)


def process_files(
    files: list[Path], target_n: int, workers: int, show_progress: bool
) -> tuple[list[FileReport], list[FileReport]]:
    """Process files in parallel. Returns (reports_with_matches, errors)."""
    from concurrent.futures import ProcessPoolExecutor, as_completed

    from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn, TimeElapsedColumn

    reports: list[FileReport] = []
    errors: list[FileReport] = []

    def collect(report: FileReport) -> None:
        if report.error:
            errors.append(report)
        elif report.matches:
            reports.append(report)

    if len(files) == 1:
        collect(process_file(files[0], target_n))
    else:
        with ProcessPoolExecutor(max_workers=workers) as executor:
            futures = {executor.submit(process_file, f, target_n): f for f in files}
            if show_progress:
                progress = Progress(
                    SpinnerColumn(),
                    TextColumn("[bold blue]{task.description}"),
                    BarColumn(),
                    TaskProgressColumn(),
                    TimeElapsedColumn(),
                )
                with progress:
                    task = progress.add_task(f"Processing {len(files)} files ({workers} workers)", total=len(files))
                    for future in as_completed(futures):
                        try:
                            collect(future.result())
                        except Exception as e:
                            errors.append(FileReport(path=futures[future], error=str(e)))
                        progress.update(task, advance=1)
            else:
                for future in as_completed(futures):
                    try:
                        collect(future.result())
                    except Exception as e:
                        errors.append(FileReport(path=futures[future], error=str(e)))

    reports.sort(key=lambda r: str(r.path))
    errors.sort(key=lambda r: str(r.path))
    return reports, errors


def colored_diff(old: str, new: str, path: Path) -> str:
    """Generate a colored unified diff between old and new content."""
    diff = difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"a/{path.name}",
        tofile=f"b/{path.name}",
        lineterm="",
    )
    out: list[str] = []
    for line in diff:
        if line.startswith(("---", "+++")):
            out.append(f"{C.CYAN}{line}{C.RESET}")
        elif line.startswith("@@"):
            out.append(f"{C.MAGENTA}{line}{C.RESET}")
        elif line.startswith("-"):
            out.append(f"{C.RED}{line}{C.RESET}")
        elif line.startswith("+"):
            out.append(f"{C.GREEN}{line}{C.RESET}")
        else:
            out.append(line)
    return "\n".join(out)


def create_backup(path: Path) -> Path:
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    shutil.copy2(path, backup)
    return backup


def undo_backup(backup: Path) -> bool:
    original = Path(str(backup).removesuffix(BACKUP_SUFFIX))
    if not backup.exists():
        return False
    shutil.copy2(backup, original)
    backup.unlink()
    return True


def main(argv: Optional[list[str]] = None) -> int:
    terminal_width = detect_terminal_width()
    parser = argparse.ArgumentParser(
        description='Unify print("char" * N) repetition counts to a target N in .py files (LibCST-based).',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  %(prog)s                          # Recursively scan current directory (dry-run)\n"
            "  %(prog)s foo.py bar/              # Process a specific file and directory\n"
            "  %(prog)s --write src/             # Apply changes in place\n"
            "  %(prog)s --write --backup .       # Backup, then apply changes\n"
            "  %(prog)s --diff tests/            # Show colored diff of changes\n"
            "  %(prog)s --check src/             # CI mode: exit 1 if changes needed\n"
            "  %(prog)s --undo src/              # Restore .bak files under src/\n"
            "  %(prog)s --target 60 foo.py       # Use a different target N\n"
            "  %(prog)s --no-recursive logs/     # Non-recursive directory scan\n"
            "  %(prog)s -j 8 src/                # Use 8 parallel workers"
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="Files or directories to process. Defaults to the current directory, scanned recursively.",
    )
    parser.add_argument("--write", action="store_true", help="Apply changes in place (default is dry-run).")
    parser.add_argument(
        "--dry-run", action="store_true", help="Show what would change without writing (default behavior)."
    )
    parser.add_argument(
        "--check", action="store_true", help="Exit with code 1 if changes are needed or errors occurred (CI-friendly)."
    )
    parser.add_argument("--backup", action="store_true", help="Create .bak backups before modifying files.")
    parser.add_argument("--undo", action="store_true", help="Restore files from .bak backups and remove them.")
    parser.add_argument("--diff", action="store_true", help="Show a colored diff of proposed changes.")
    parser.add_argument(
        "--target",
        type=int,
        default=terminal_width,
        help=f"Target repetition count N (default: current terminal width = {terminal_width} columns).",
    )
    parser.add_argument(
        "--no-recursive", action="store_true", help="Do not recurse into subdirectories when scanning directories."
    )
    parser.add_argument(
        "--workers",
        "-j",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Number of parallel worker processes (default: {DEFAULT_WORKERS}).",
    )
    parser.add_argument("--list", "-l", action="store_true", help="Only list files that would be changed.")
    parser.add_argument(
        "--quiet", "-q", action="store_true", help="Suppress non-essential output, including the progress bar."
    )

    args = parser.parse_args(argv)
    input_paths = args.paths or [Path.cwd()]
    recursive = not args.no_recursive

    # --- --undo: restore from backups ---
    if args.undo:
        backups = resolve_backup_files(input_paths, recursive)
        if not backups:
            print(f"{C.YELLOW}No {BACKUP_SUFFIX} files found.{C.RESET}")
            return 0
        restored = 0
        for backup in backups:
            if undo_backup(backup):
                restored += 1
                if not args.quiet:
                    original = Path(str(backup).removesuffix(BACKUP_SUFFIX))
                    print(f"{C.GREEN}Restored:{C.RESET} {original}")
        print(f"{C.BLUE}Restored {restored} file(s) from backup.{C.RESET}")
        return 0

    # --- Resolve input files ---
    files, invalid = resolve_py_files(input_paths, recursive)
    if invalid:
        for p in invalid:
            print(f"{C.RED}Invalid input path (not a .py file or directory): {p}{C.RESET}", file=sys.stderr)
        return 1

    if not files:
        print(f"{C.YELLOW}No .py files found in the given input path(s).{C.RESET}")
        return 0

    # --- Process files in parallel with a progress bar ---
    reports, errors = process_files(files, target_n=args.target, workers=args.workers, show_progress=not args.quiet)

    for report in errors:
        print(f"{C.RED}Error processing {report.path}: {report.error}{C.RESET}", file=sys.stderr)

    total_matches = sum(len(r.matches) for r in reports)

    if total_matches == 0:
        if not args.quiet:
            if errors:
                print(f"{C.YELLOW}No changes made; {len(errors)} file(s) had errors.{C.RESET}")
            else:
                print(f"{C.GREEN}No patterns found. All files already use N={args.target} or have no repeats.{C.RESET}")
        return 1 if (args.check and errors) else 0

    # --- --check: CI mode ---
    if args.check:
        if not args.quiet:
            print(
                f"{C.YELLOW}Found {total_matches} pattern(s) in {len(reports)} file(s) needing update to N={args.target}.{C.RESET}"
            )
        return 1

    # --- --list: just list files ---
    if args.list:
        for report in reports:
            print(f"{report.path}  ({len(report.matches)} match(es))")
        return 0

    # --- --diff: colored diff ---
    if args.diff:
        for report in reports:
            print(colored_diff(report.old_content, report.new_content, report.path))
            print()

    # --- Summary of matches ---
    if not args.quiet and not args.diff:
        for report in reports:
            print(f"\n{C.BOLD}{C.CYAN}{report.path}{C.RESET}")
            for m in report.matches:
                print(f"  {C.DIM}Line {m.line_number} (N={m.n_value} -> {args.target}, char={m.char!r}):{C.RESET}")
                print(f"    {C.RED}-{C.RESET} {m.original_line.strip()}")
                print(f"    {C.GREEN}+{C.RESET} {m.new_line.strip()}")

    # --- Apply changes (only verified files reach here) ---
    if args.write:
        written = 0
        for report in reports:
            try:
                if args.backup:
                    report.backup_path = create_backup(report.path)
                report.path.write_text(report.new_content, encoding="utf-8")
                written += 1
                if not args.quiet:
                    msg = f"{C.GREEN}Updated:{C.RESET} {report.path}"
                    if report.backup_path:
                        msg += f"  {C.DIM}(backup: {report.backup_path.name}){C.RESET}"
                    print(msg)
            except PermissionError as e:
                print(f"{C.RED}Error writing {report.path}: {e}{C.RESET}", file=sys.stderr)
        if not args.quiet:
            print(f"\n{C.BLUE}Updated {written} file(s); {total_matches} pattern(s) now use N={args.target}.{C.RESET}")
    elif not args.quiet:
        print(
            f"\n{C.YELLOW}Dry-run: {total_matches} pattern(s) in {len(reports)} file(s) would be changed to N={args.target}.{C.RESET}"
        )
        print(f"{C.DIM}Re-run with --write to apply changes.{C.RESET}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
