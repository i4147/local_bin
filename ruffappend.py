#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: ruffappend.py, a CLI that runs ruff on
Python files and appends (or refreshes) the 'ruff check --diff' output as a
trailing comment block inside each file.

PURPOSE & SCOPE
- Termux/Linux script with shebang '#!/data/data/com.termux/files/usr/bin/env
  python'. For every discovered .py file it records the current ruff
  findings as a footer comment block, replacing any block from a previous
  run so re-runs never accumulate.
- Stdlib only (argparse, subprocess, shutil, pathlib, fnmatch, re, os, sys).

FUNCTIONAL REQUIREMENTS
- CLI (argparse, description 'Append ruff check --diff output to .py files
  as comments.', formatter_class=argparse.RawDescriptionHelpFormatter,
  epilog 'examples:' followed by these three lines, each with two leading
  spaces):
    %(prog)s                       # recurse through the current directory
    %(prog)s src                   # recurse through ./src
    %(prog)s main.py utils/ tests  # mix of files and directories
  Positional 'paths' (nargs='*', default=['.'], help 'files or directories
  to check (default: .)').
- The ruff binary is located with shutil.which('ruff'); when missing, exit
  via sys.exit('error: ruff not found in PATH (install with: pip install
  ruff)') (exit code 1).
- File discovery: each input is resolved; nonexistent -> stderr 'skip <item>:
  no such file or directory'; equal to this script's own resolved path ->
  stderr 'skip <item>: this script is excluded from processing'; a file is
  kept only when its suffix is '.py' (else 'skip <item>: not a .py file' on
  stderr); a directory expands recursively to '*.py' files that are regular,
  not the script itself, and not inside a skipped subdirectory. Result is a
  sorted set of resolved paths.
- Per file: read utf-8; run ruff; drop any previous report block and
  trailing blank lines; when ruff produced output, append a blank line, the
  MARKER line, then every output line prefixed with '# ' and rstrip-ed;
  when ruff produced nothing but a stale block existed, rewrite without the
  block; when there is nothing to change, leave the file untouched. Write
  only when the new text differs from the original.
- Per-file status on stdout: 'updated <path>' or 'unchanged <path>'; OSError
  or UnicodeDecodeError during processing counts as a failure with 'skip
  <path>: <exc>' on stderr.
- Zero files found: print 'No .py files found.' and exit 0. Exit code 1 when
  any file failed, else 0. __main__ guard: sys.exit(main()).

PUBLIC INTERFACE
- MARKER: str, the exact line '# ===== ruff report (auto-generated) ====='.
- RUFF_ARGS: list[str] = ['check', '--diff', '--fix', '--unsafe-fixes'].
- SKIP_DIRS: set[str] = {'__pycache__', 'venv', 'env', 'site-packages',
  'node_modules'}.
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: shared glob helper, specified under ARCHITECTURE.
- strip_previous_report(lines: list[str]) -> list[str]: the lines preceding
  the first line equal to MARKER (all lines when MARKER is absent).
- is_skipped(path: Path, root: Path) -> bool: true when any directory
  component of path.relative_to(root) except the last starts with '.' or is
  in SKIP_DIRS.
- collect_files(inputs: list[str], self_path: Path) -> list[Path]:
  discovery per above; self_path is the resolved path of this script.
- run_ruff(ruff: str, path: Path) -> str: subprocess.run([ruff, *RUFF_ARGS,
  str(path)], capture_output=True, text=True, encoding='utf-8',
  errors='replace', check=False) and return (stdout + stderr).rstrip('\n')
  (ruff exits non-zero when issues remain; that is expected).
- process_file(ruff: str, path: Path) -> bool: rewrite logic per above;
  returns True only when the file was written.
- main() -> int.

ARCHITECTURE & ALGORITHMS
- One ruff invocation per file (subprocess); no concurrency.
- Footer format: <body> + blank line + MARKER + '# '-prefixed report lines,
  joined with '\n' and terminated by a trailing '\n'; removal path rewrites
  as '\n'.join(body) + '\n' (empty string when body is empty).
- _scandir_glob reproduces Path.glob()/Path.rglob() semantics exactly ('*',
  '?', '[...]', whole-component '**'; dotfiles matched; '**' never descends
  into symlinked directories) but walks with os.scandir so entries are
  classified without extra stat() calls; OSError per entry or directory is
  swallowed; a non-directory root yields nothing. Validation: leading '/' ->
  NotImplementedError('Non-relative patterns are unsupported'); empty
  pattern in non-recursive mode -> ValueError(f'Unacceptable pattern:
  {pattern!r}'); '**' inside a larger component -> ValueError("Invalid
  pattern: '**' can only be an entire path component"). Split on '/' dropping
  empty and '.' parts; trailing '/' appends an empty part; recursive=True
  prepends '**'; matchers are re.compile(translate(part)).match cached per
  distinct component (excluding '', '**', '..'; '..' recurses into
  directory/'..'); iter_dirs() yields a directory then its subdirectories
  depth-first (children from os.scandir with is_dir(follow_symlinks=False));
  select() descends one component at a time, matching directories only when
  components remain, deduping double-'**' results via a seen set.

EDGE CASES & ERROR HANDLING
- Rerunning on a file whose issues were fixed removes the stale block; a
  clean file with no prior block is not rewritten at all.
- Files the script cannot read or decode are skipped with a stderr note and
  counted as failures; the run continues.
- The script never processes itself.

NON-FUNCTIONAL
- Non-atomic plain write_text (utf-8) per changed file; deterministic sorted
  processing order; stdout for status, stderr for skips and the missing-ruff
  error."""

from __future__ import annotations
import argparse
from fnmatch import translate
import os
from pathlib import Path
import re
import shutil
import sys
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


MARKER = "# ===== ruff report (auto-generated) ====="
RUFF_ARGS = ["check", "--diff", "--fix", "--unsafe-fixes"]
SKIP_DIRS = {"__pycache__", "venv", "env", "site-packages", "node_modules"}


def strip_previous_report(lines: list[str]) -> list[str]:
    """Drop an earlier report block so re-runs do not accumulate."""
    for i, line in enumerate(lines):
        if line == MARKER:
            return lines[:i]
    return lines


def is_skipped(path: Path, root: Path) -> bool:
    """True if any directory between root and path is hidden or excluded."""
    parts = path.relative_to(root).parts[:-1]
    return any(part.startswith(".") or part in SKIP_DIRS for part in parts)


def collect_files(inputs: list[str], self_path: Path) -> list[Path]:
    """Expand the given files and directories into a sorted list of .py files."""
    found: set[Path] = set()
    for item in inputs:
        target = Path(item).resolve()
        if not target.exists():
            print(f"skip {item}: no such file or directory", file=sys.stderr)
        elif target == self_path:
            print(f"skip {item}: this script is excluded from processing", file=sys.stderr)
        elif target.is_file():
            if target.suffix == ".py":
                found.add(target)
            else:
                print(f"skip {item}: not a .py file", file=sys.stderr)
        elif target.is_dir():
            for path in _scandir_glob(target, "*.py", recursive=True):
                if path.is_file() and path.resolve() != self_path and not is_skipped(path, target):
                    found.add(path.resolve())
    return sorted(found)


def run_ruff(ruff: str, path: Path) -> str:
    """Run ruff on a single file and return its combined output."""
    import subprocess

    result = subprocess.run(
        [ruff, *RUFF_ARGS, str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,  # ruff exits non-zero when issues remain; that is expected
    )
    return (result.stdout + result.stderr).rstrip("\n")


def process_file(ruff: str, path: Path) -> bool:
    """Update the file's ruff report. Return True only if the file was written."""
    original = path.read_text(encoding="utf-8")
    lines = original.splitlines()
    report = run_ruff(ruff, path)

    has_old_report = MARKER in lines
    body = strip_previous_report(lines)
    while body and not body[-1].strip():
        body.pop()

    if report:
        commented = [f"# {line}".rstrip() for line in report.splitlines()]
        new_text = "\n".join([*body, "", MARKER, *commented]) + "\n"
    elif has_old_report:
        # No issues now, but a stale report exists from a previous run: remove it.
        new_text = "\n".join(body) + "\n" if body else ""
    else:
        # No issues and no previous report: append nothing and leave the file untouched.
        return False

    if new_text == original:
        return False

    path.write_text(new_text, encoding="utf-8")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Append ruff check --diff output to .py files as comments.",
        epilog=(
            "examples:\n"
            "  %(prog)s                       # recurse through the current directory\n"
            "  %(prog)s src                   # recurse through ./src\n"
            "  %(prog)s main.py utils/ tests  # mix of files and directories\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("paths", nargs="*", default=["."], help="files or directories to check (default: .)")
    args = parser.parse_args()

    ruff = shutil.which("ruff")
    if ruff is None:
        sys.exit("error: ruff not found in PATH (install with: pip install ruff)")

    files = collect_files(args.paths, Path(__file__).resolve())
    if not files:
        print("No .py files found.")
        return 0

    failures = 0
    for path in files:
        try:
            changed = process_file(ruff, path)
        except (OSError, UnicodeDecodeError) as exc:
            failures += 1
            print(f"skip {path}: {exc}", file=sys.stderr)
            continue
        print(f"updated {path}" if changed else f"unchanged {path}")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
