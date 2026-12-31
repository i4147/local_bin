#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: insert_fmt_off.py, a parallel LibCST rewriter that
inserts a "# fmt: off" comment after the leading import section of Python files.

PURPOSE & SCOPE
- Implement insert_fmt_off.py, a single-file CLI that walks Python files, finds the
  leading import section (an optional module docstring, then the run of import
  statements and imports-only try/except fallback blocks), and inserts the comment
  "# fmt: off" as the first leading line of the first non-import statement - so
  formatters leave the import block alone. Dry run by default; -w/--write rewrites
  files in place; every rewrite is re-parsed and compiled first.
- Shebang: "#!/data/data/com.termux/files/usr/bin/env python" (Termux).
- Dependencies: libcst and rich are hard requirements, imported at module level with
  guarded imports that exit via sys.exit("error: libcst is required: pip install
  libcst==1.9.0") and sys.exit("error: rich is required: pip install rich").
- The argparse parser is built with description=__doc__, so the module docstring
  (this specification) is also the parser description shown in --help.
- Entry: "if __name__ == '__main__': sys.exit(main())".

FUNCTIONAL REQUIREMENTS
- CLI: paths (nargs="*", default ["."], help "files or directories to process
  (default: current directory, recursively)"); -w/--write ("update files in place
  (default: dry run, report only)"); --dry-run ("report changes without writing (the
  default)"); --check ("don't write; exit with status 1 if any file would change");
  --diff ("print a colored unified diff of each change"); -j/--jobs (type=int,
  default os.cpu_count() or 1, help "number of parallel worker processes (default:
  CPU count)"). parser.error (exit 2) when both --write and --dry-run are given
  ("--write and --dry-run are mutually exclusive").
- On startup, compare importlib.metadata.version("libcst") with REQUIRED_LIBCST and
  print "warning: libcst {v} installed, expected 1.9.0" to stderr on mismatch (the
  run continues).
- File collection: directories are walked recursively for *.py (sorted, files only,
  skipping any path with a dot-prefixed component or a component in SKIP_DIR_NAMES
  {"__pycache__", "node_modules"}); explicit files must end in ".py" (else "error:
  not a .py file or directory: {p}" on stderr); the list is deduplicated preserving
  order. Empty list -> print "no .py files found" and return 0.
- Insertion rule (add_fmt_off): after an optional module docstring, consume the run
  of import statements and try-import blocks; "no-imports" when the run is empty;
  "no-code" when the file ends with the section (docstring/imports only); "already"
  when any comment in the first following statement's leading_lines contains
  "fmt: off"; otherwise prepend an EmptyLine comment node (value "# fmt: off") to
  that statement's leading_lines and regenerate the module source ("modified").
- Per-file processing (process_file on (path, write, with_diff) tuples): detect the
  encoding with tokenize.detect_encoding on the raw bytes, read the text with that
  encoding and newline="" (read failures -> status "error", "cannot read: {exc}");
  transform errors -> "error", "{type}: {exc}"; non-modified statuses pass through;
  the rewritten source must pass cst.parse_module and compile(code, path, "exec")
  (failure -> "error", "verification failed, not writing: {exc}"); with --diff a
  unified diff (difflib, keepends, fromfile=path, tofile="{path} (fmt: off)") is
  attached; with --write the file is rewritten with the same encoding and
  newline="" (write failure -> "error", "cannot write: {exc}").
- Execution: concurrent.futures.ProcessPoolExecutor(max_workers=args.jobs) over all
  jobs, consumed via as_completed under a rich Progress (SpinnerColumn, TextColumn
  "[progress.description]{task.description}", BarColumn, MofNCompleteColumn,
  TimeElapsedColumn) on a stderr console, task description "Processing files";
  worker-level exceptions become Result("<worker>", "error", str(exc)).
- Report: results sorted by path; for each "modified" file print "updated: {path}"
  (with --write) or "would update: {path}", followed by its diff when --diff was
  given (ANSI-colorized via colorize() when stdout is a tty: bold for +++/---
  headers, cyan for @@, green for +, red for -; printed with a guaranteed trailing
  newline); "error" results print "error: {path}: {detail}" to stderr. Final summary
  line: "{modified} {updated|would update}, {already} already correct, {no-imports}
  with no import section, {no-code} imports only, {error} errors".
- Exit codes: 0 clean (including empty file list); 1 with --check when any file
  would change; 2 when any per-file error occurred; 2 for argparse errors.

PUBLIC INTERFACE
- Constants: REQUIRED_LIBCST = "1.9.0"; FMT_OFF_COMMENT = "# fmt: off";
  SKIP_DIR_NAMES = {"__pycache__", "node_modules"}.
- @dataclass Result: path: str; status: str (one of "modified", "already",
  "no-imports", "no-code", "error"); detail: str = ""; diff: str = "".
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: os.scandir-based drop-in for Path.glob()/Path.rglob() with
  identical semantics (*, ?, [...], whole-component **, dotfiles matched, no descent
  into symlinked directories); NotImplementedError for patterns starting with "/",
  ValueError for an empty non-recursive pattern or a misplaced "**".
- def _is_import_stmt(stmt: cst.BaseStatement) -> bool: a SimpleStatementLine whose
  body statements are all cst.Import / cst.ImportFrom.
- def _block_imports_only(block: cst.IndentedBlock) -> bool: every statement in the
  suite is an import statement.
- def _is_try_import(stmt: cst.BaseStatement) -> bool: a cst.Try whose body and all
  handlers contain only imports, and whose orelse/finalbody (when IndentedBlock)
  are imports-only too.
- def _is_docstring(stmt: cst.BaseStatement) -> bool: a SimpleStatementLine with
  exactly one cst.Expr wrapping a cst.SimpleString.
- def add_fmt_off(code: str) -> tuple[str, str]: returns (new_code, status);
  new_code equals code unless status is "modified".
- def verify_source(code: str, path: str) -> None: cst.parse_module(code) then
  compile(code, path, "exec"); raises on failure.
- def process_file(job: tuple[str, bool, bool]) -> Result: full per-file pipeline.
- def iter_py_files(root: Path): sorted recursive *.py generator with the skip
  rules above.
- def colorize(diff_text: str) -> str: ANSI colorizer (bold \033[1m, red \033[31m,
  green \033[32m, cyan \033[36m, reset \033[0m).
- def main(argv: list[str] | None = None) -> int.

ARCHITECTURE & ALGORITHMS
- Pure LibCST transformation: the module is parsed once, the single target statement
  is rebuilt with a prepended EmptyLine comment, and module.code regenerates the
  source so all other formatting is preserved byte-for-byte.
- The import-section scan is purely syntactic over the module body sequence; comments
  and blank lines attached as leading_lines of the first non-import statement are
  preserved (the new comment is prepended before them).
- "already" detection scans the target statement's leading_lines comments for the
  substring "fmt: off", making the tool idempotent.

EDGE CASES & ERROR HANDLING
- Files that are only a docstring and/or imports ("no-code") and files without an
  import section ("no-imports") are never modified.
- Undecodable/unreadable files, parse failures and verification failures become
  per-file errors; nothing is written when verification fails.
- Encoding and newline style are preserved on rewrite (newline="" on both read and
  write).
- A mismatched libcst version only warns; missing libcst/rich abort at import time
  with a pip install hint.
- Worker crashes are captured as errors attributed to "<worker>".

NON-FUNCTIONAL
- Parallelism: process pool sized by --jobs (default: CPU count) with per-file
  isolation; progress rendered on stderr so stdout stays pipeable.
- Safety: dry run by default; --check maps "would change" to exit code 1; rewritten
  sources are always re-parsed and compiled before being written.
- Determinism: sorted file discovery and sorted result reporting; identical inputs
  produce identical diffs."""

from __future__ import annotations
import argparse
from collections import Counter
from dataclasses import dataclass
import difflib
from fnmatch import translate
import os
from pathlib import Path
import re
import sys
import tokenize
from typing import TYPE_CHECKING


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


try:
    import libcst as cst
except ImportError:
    sys.exit("error: libcst is required: pip install libcst==1.9.0")

try:
    from rich.console import Console
    from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
except ImportError:
    sys.exit("error: rich is required: pip install rich")

REQUIRED_LIBCST = "1.9.0"
FMT_OFF_COMMENT = ""
SKIP_DIR_NAMES = {"__pycache__", "node_modules"}


@dataclass
class Result:
    path: str
    status: str  # modified | already | no-imports | no-code | error
    detail: str = ""
    diff: str = ""


def _is_import_stmt(stmt: cst.BaseStatement) -> bool:
    return isinstance(stmt, cst.SimpleStatementLine) and all(
        isinstance(s, (cst.Import, cst.ImportFrom)) for s in stmt.body
    )


def _block_imports_only(block: cst.IndentedBlock) -> bool:
    return all(_is_import_stmt(s) for s in block.body)


def _is_try_import(stmt: cst.BaseStatement) -> bool:
    if not isinstance(stmt, cst.Try):
        return False
    if not _block_imports_only(stmt.body):
        return False
    if any(not _block_imports_only(h.body) for h in stmt.handlers):
        return False
    for suite in (stmt.orelse, stmt.finalbody):
        if isinstance(suite, cst.IndentedBlock) and not _block_imports_only(suite):
            return False
    return True


def _is_docstring(stmt: cst.BaseStatement) -> bool:
    if not isinstance(stmt, cst.SimpleStatementLine) or len(stmt.body) != 1:
        return False
    expr = stmt.body[0]
    return isinstance(expr, cst.Expr) and isinstance(expr.value, cst.SimpleString)


def add_fmt_off(code: str) -> tuple[str, str]:
    """Return (new_code, status); new_code equals code unless status == modified."""
    module = cst.parse_module(code)
    body = module.body

    i = 1 if body and _is_docstring(body[0]) else 0
    section_start = i
    while i < len(body) and (_is_import_stmt(body[i]) or _is_try_import(body[i])):
        i += 1

    if i == section_start:
        return code, "no-imports"
    if i >= len(body):
        return code, "no-code"  # file contains only docstring/imports

    target = body[i]
    for line in target.leading_lines:
        if line.comment and "fmt: off" in line.comment.value:
            return code, "already"

    comment_line = cst.EmptyLine(comment=cst.Comment(FMT_OFF_COMMENT))
    new_target = target.with_changes(leading_lines=[comment_line, *target.leading_lines])
    new_body = list(body)
    new_body[i] = new_target
    new_code = module.with_changes(body=new_body).code
    return new_code, "modified"


def verify_source(code: str, path: str) -> None:
    cst.parse_module(code)
    compile(code, path, "exec")


def process_file(job: tuple[str, bool, bool]) -> Result:
    path_str, write, with_diff = job
    path = Path(path_str)
    try:
        with open(path, "rb") as fh:
            encoding, _ = tokenize.detect_encoding(fh.readline)
        with open(path, "r", encoding=encoding, newline="") as fh:
            code = fh.read()
    except (OSError, SyntaxError, UnicodeError) as exc:
        return Result(path_str, "error", f"cannot read: {exc}")

    try:
        new_code, status = add_fmt_off(code)
    except Exception as exc:
        return Result(path_str, "error", f"{type(exc).__name__}: {exc}")

    if status != "modified":
        return Result(path_str, status)

    try:
        verify_source(new_code, path_str)
    except Exception as exc:
        return Result(path_str, "error", f"verification failed, not writing: {exc}")

    diff = ""
    if with_diff:
        diff = "".join(
            difflib.unified_diff(
                code.splitlines(keepends=True),
                new_code.splitlines(keepends=True),
                fromfile=path_str,
                tofile=f"{path_str} (fmt: off)",
            )
        )

    if write:
        try:
            with open(path, "w", encoding=encoding, newline="") as fh:
                fh.write(new_code)
        except OSError as exc:
            return Result(path_str, "error", f"cannot write: {exc}")

    return Result(path_str, status, diff=diff)


def iter_py_files(root: Path):
    for path in sorted(_scandir_glob(root, "*.py", recursive=True)):
        if not path.is_file():
            continue
        if any(p.startswith(".") or p in SKIP_DIR_NAMES for p in path.parts):
            continue
        yield path


def colorize(diff_text: str) -> str:
    bold, red, green, cyan, reset = (
        "\033[1m",
        "\033[31m",
        "\033[32m",
        "\033[36m",
        "\033[0m",
    )
    out = []
    for line in diff_text.splitlines(keepends=True):
        if line.startswith(("+++", "---")):
            out.append(f"{bold}{line}{reset}")
        elif line.startswith("@@"):
            out.append(f"{cyan}{line}{reset}")
        elif line.startswith("+"):
            out.append(f"{green}{line}{reset}")
        elif line.startswith("-"):
            out.append(f"{red}{line}{reset}")
        else:
            out.append(line)
    return "".join(out)


def main(argv: list[str] | None = None) -> int:
    from concurrent.futures import ProcessPoolExecutor, as_completed
    from importlib.metadata import version as pkg_version

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        help="files or directories to process (default: current directory, recursively)",
    )
    parser.add_argument(
        "-w",
        "--write",
        action="store_true",
        help="update files in place (default: dry run, report only)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report changes without writing (the default)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="don't write; exit with status 1 if any file would change",
    )
    parser.add_argument(
        "--diff",
        action="store_true",
        help="print a colored unified diff of each change",
    )
    parser.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=os.cpu_count() or 1,
        help="number of parallel worker processes (default: CPU count)",
    )
    args = parser.parse_args(argv)

    if args.write and args.dry_run:
        parser.error("--write and --dry-run are mutually exclusive")

    version = pkg_version("libcst")
    if version != REQUIRED_LIBCST:
        print(
            f"warning: libcst {version} installed, expected {REQUIRED_LIBCST}",
            file=sys.stderr,
        )

    files: list[Path] = []
    for raw in args.paths:
        p = Path(raw)
        if p.is_dir():
            files.extend(iter_py_files(p))
        elif p.is_file() and p.suffix == ".py":
            files.append(p)
        else:
            print(f"error: not a .py file or directory: {p}", file=sys.stderr)
    files = list(dict.fromkeys(files))

    if not files:
        print("no .py files found")
        return 0

    jobs = [(str(f), args.write, args.diff) for f in files]
    results: list[Result] = []
    progress_console = Console(stderr=True)
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        console=progress_console,
    ) as progress:
        task = progress.add_task("Processing files", total=len(jobs))
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            futures = [pool.submit(process_file, job) for job in jobs]
            for future in as_completed(futures):
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append(Result("<worker>", "error", str(exc)))
                progress.advance(task)

    counts: Counter = Counter()
    changes = 0
    for result in sorted(results, key=lambda r: r.path):
        counts[result.status] += 1
        if result.status == "modified":
            changes += 1
            print(f"{'updated' if args.write else 'would update'}: {result.path}")
            if result.diff:
                diff = colorize(result.diff) if sys.stdout.isatty() else result.diff
                print(diff, end="" if diff.endswith("\n") else "\n")
        elif result.status == "error":
            print(f"error: {result.path}: {result.detail}", file=sys.stderr)

    action = "updated" if args.write else "would update"
    print(
        f"\n{counts['modified']} {action}, {counts['already']} already correct, "
        f"{counts['no-imports']} with no import section, "
        f"{counts['no-code']} imports only, {counts['error']} errors"
    )

    if counts["error"]:
        return 2
    if args.check and changes:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
