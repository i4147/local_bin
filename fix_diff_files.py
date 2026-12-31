#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: fix_diff_files.py -- an interactive CLI that finds
Python files whose Termux shebang lines were contaminated by pasted diff output
(shebang lines prefixed with "-"), shows the affected file with the contaminated
lines color-highlighted, and rewrites the file after an explicit "y" confirmation;
single-file tool for Linux/Termux (shebang
'#!/data/data/com.termux/files/usr/bin/env python'), Python 3.11+.

PURPOSE & SCOPE
- Dependency: from dh import cprint -- a shared helper that prints text to stdout in
  an ANSI color given as an (r, g, b) integer tuple, e.g. cprint(line,
  color=(r, g, b)).
- The shebang marker is the module constant SHEBANG =
  "#!/data/data/com.termux/files/usr/bin/env python".

FUNCTIONAL REQUIREMENTS
- Exact argparse surface (main, description "Fix diff-contaminated shebang lines in
  Python files."): paths (nargs="*", help "files or directories to process
  (default: current directory, recursive)"); an empty list defaults to ["."].
- File collection (collect_files): each path argument that is a directory expands to
  its .py files via _scandir_glob(path, "*.py", recursive=True); a plain file is
  used as-is; a missing path prints "warning: path not found: {raw}" to stderr and
  is skipped; duplicates are removed by resolved path (first occurrence wins).
- Per-file processing (process_file), fully interactive:
  - Read the file as utf-8; on UnicodeDecodeError or OSError return the tuple
    (path, 0, "{ExceptionTypeName}: {exc}") and do nothing else.
  - Split into lines keeping line endings. Lines containing SHEBANG are classified:
    those starting with "-" are "contaminated" (collected in a minus list); other
    shebang-containing lines are "kept" (collected in an out list). Lines without
    the shebang are ignored by this classification.
  - When no kept shebang line exists, return None without printing anything.
  - Otherwise print the entire original file: each line whose value is in the minus
    list is printed via cprint with a single random color (r, g, b each drawn with
    secrets.randbelow(255) -- lazy import of secrets.randbelow); every other line is
    printed with plain print().
  - Then print the concatenation of all kept shebang lines via cprint with a second,
    freshly drawn random color.
  - Read one line of user input via input(); only an answer of exactly "y" proceeds;
  anything else returns None without modifying the file.
  - On "y", overwrite the file with exactly "".join(out) -- i.e. the kept shebang
  lines only, written with path.write_text(..., encoding="utf-8"); an OSError during
  the write is swallowed; the function then returns None in every outcome (the
  annotated return type tuple[Path, int, Optional[str]] is only honoured on read
  errors).
- main ignores process_file results, and having no return statement it returns None,
  so the CLI always exits with status 0.

PUBLIC INTERFACE
- SHEBANG = "#!/data/data/com.termux/files/usr/bin/env python".
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: os.scandir-based drop-in for Path.glob/Path.rglob with identical
  pattern semantics -- *, ?, [...] and whole-component ** wildcards; dotfiles
  matched; ** does not descend into symlinked directories; component names matched
  with re.compile(fnmatch.translate(part)).match; non-relative patterns raise
  NotImplementedError("Non-relative patterns are unsupported"); empty pattern with
  recursive=False raises ValueError f"Unacceptable pattern: {pattern!r}"; "**" is
  only valid as a whole component; recursive=True prepends "**" (rglob semantics);
  a trailing "/" matches directories only; OSError while listing is skipped.
- process_file(path: Path) -> tuple[Path, int, Optional[str]]: interactive flow
  described above (returns None in all paths except read errors).
- collect_files(paths: list[str]) -> list[Path]: expansion described above.
- main(argv: Optional[list[str]] = None) -> int: parse, collect, and run
  process_file over every collected file; returns None (exit status 0).
- Guard "if __name__ == '__main__': raise SystemExit(main())".

ARCHITECTURE & ALGORITHMS
- Pure stdlib besides dh.cprint: argparse, fnmatch.translate, os, pathlib, re, sys,
  typing (Iterable, Iterator, Optional); secrets.randbelow imported lazily inside
  process_file.
- Highlight colors are intentionally random per run (two independent draws) so the
  flagged lines are easy to spot; randomness is not used for any control flow.

EDGE CASES & ERROR HANDLING
- Unreadable or non-utf-8 files are reported through the return tuple and skipped
  visually (nothing printed); the loop continues with the next file.
- Files with only contaminated shebang lines (nothing kept) are silently skipped.
- A declined confirmation leaves the file untouched.
- Write failures are silently ignored (file may remain unchanged); processing
  continues.

NON-FUNCTIONAL
- Interactive only: stdout is the review display, stdin carries the y/n decision.
- No dry-run flag; confirmation is the safety mechanism. Exit status is always 0."""

from __future__ import annotations
import argparse
from fnmatch import translate
import os
from pathlib import Path
import re
import sys
from typing import Iterable, Iterator, Optional

from dh import cprint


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


SHEBANG = "#!/data/data/com.termux/files/usr/bin/env python"


def process_file(path: Path) -> tuple[Path, int, Optional[str]]:
    from secrets import randbelow

    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError) as exc:
        return path, 0, f"{type(exc).__name__}: {exc}"

    changed = 0
    out = []
    minus = []
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if SHEBANG not in line:
            continue
        if not line.startswith("-"):
            out.append(line)
        else:
            minus.append(line)

    if not out:
        return None
    r = randbelow(255)
    g = randbelow(255)
    b = randbelow(255)
    for line in lines:
        if line not in minus:
            print(line)
        else:
            cprint(line, color=(r, g, b))
    r = randbelow(255)
    g = randbelow(255)
    b = randbelow(255)
    cprint("".join(out), color=(r, g, b))
    ans = input()
    if ans != "y":
        return None
    try:
        path.write_text("".join(out), encoding="utf-8")
    except OSError as exc:
        return None

    return None


def collect_files(paths: list[str]) -> list[Path]:
    """Expand directory arguments to the .py files they contain, recursively."""
    out: list[Path] = []
    seen: set[str] = set()
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            candidates: Iterable[Path] = _scandir_glob(path, "*.py", recursive=True)
        elif path.is_file():
            candidates = [path]
        else:
            print(f"warning: path not found: {raw}", file=sys.stderr)
            continue
        for candidate in candidates:
            key = str(candidate.resolve())
            if key not in seen:
                seen.add(key)
                out.append(candidate)
    return out


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Fix diff-contaminated shebang lines in Python files.")
    parser.add_argument(
        "paths", nargs="*", help="files or directories to process (default: current directory, recursive)"
    )
    args = parser.parse_args(argv)
    for f in collect_files(args.paths or ["."]):
        process_file(f)


if __name__ == "__main__":
    raise SystemExit(main())
