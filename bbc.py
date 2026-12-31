#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: bbc.py, a CLI that recursively deletes
Python build artifacts under the given paths: build/dist/target
directories, *egg-info directories, PKG-INFO files, and setup.cfg files
whose content is the generated three-line [egg_info] block.

PURPOSE & SCOPE
- Single-file argparse cleanup script (Linux/Termux, Python 3.11+),
  stdlib only; no main() function, the driver lives directly under the
  if __name__ == '__main__': guard.

FUNCTIONAL REQUIREMENTS
- CLI: description "Remove Python build artifacts: build/dist/target dirs,
  *.egg-info dirs, PKG-INFO files and generated setup.cfg files.";
  positional 'paths' nargs='*' default ["."] help "files or directories to
  clean, searched recursively (default: current directory)"; hidden no-op
  '-r/--recursive' (store_true, help=argparse.SUPPRESS, kept for
  compatibility; directories are always searched recursively).
- Candidate collection: a directory argument expands to every entry
  strictly below it via _scandir_glob(base, "*", recursive=True); a file
  argument is a candidate itself; a missing path prints "warning: path not
  found: {base}" to stderr and is skipped; candidates dedupe by resolved
  path.
- Removal pass over candidates in collection order, four independent
  checks: directory named "build", "dist" or "target" -> shutil.rmtree,
  print "{name} removed."; directory whose name ends with "egg-info" ->
  shutil.rmtree, print "{name} removed."; file named "PKG-INFO" -> unlink,
  print "{name} removed."; file named "setup.cfg" passing is_setupcfg ->
  unlink, print "{name} removed.". Printed names are basenames.
- A directory argument itself is never a removal candidate (only entries
  below it); a file argument is. Exit 0 after the pass; removal errors
  propagate uncaught.

PUBLIC INTERFACE
- L1 = "[egg_info]"; L2 = "tag_build = " (with one trailing space); L3 =
  "tag_date = 0"; SETUPCFG = "[egg_info]\ntag_build =\ntag_date = 0\n".
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: os.scandir-based drop-in for Path.glob/Path.rglob
  (Iterator imported from collections.abc under TYPE_CHECKING).
- parse_args() -> argparse.Namespace: the parser above.
- is_setupcfg(fn: Path) -> bool: read fn (encoding "utf8"); True when
  content equals SETUPCFG, or when its first three lines (splitlines,
  keepends=False) equal L1, L2, L3 exactly; a setup.cfg shorter than three
  lines that does not equal SETUPCFG raises IndexError.

ARCHITECTURE & ALGORITHMS
- _scandir_glob must reproduce Path.glob/rglob semantics: '*', '?',
  '[...]' classes, whole-component '**'; dotfiles matched; '**' never
  descends into symlinked directories; recursive=True mirrors
  root.rglob(pattern), else root.glob(pattern). Reject '/'-absolute
  patterns (NotImplementedError "Non-relative patterns are unsupported"),
  '**' inside a larger component (ValueError), empty non-recursive
  patterns (ValueError). Split on '/', dropping empty and '.' parts; a
  trailing '/' appends an empty part; recursive prepends '**'; match each
  unique literal part via re.compile(fnmatch.translate(part)).match ('',
  '**', '..' special; '..' literal). '**' yields the start directory then
  all descendants, depth-first (pending stack, children pushed reversed,
  is_dir(follow_symlinks=False)), deduped by set when another '**'
  follows; only directory entries descend when components remain; snapshot
  each scandir listing before recursing; swallow OSError per directory
  and entry; a non-directory root yields nothing.
- Stdlib: argparse, os, re, shutil, sys, fnmatch.translate, pathlib,
  typing.

EDGE CASES & ERROR HANDLING
- Missing path arguments: stderr warning, remaining paths still cleaned.
- setup.cfg files with any other content are left in place; the egg-info
  test is suffix-based (any directory ending in "egg-info" is removed).

NON-FUNCTIONAL
- Removals are immediate: no dry-run, no confirmation; progress prints to
  stdout, warnings to stderr.
- Shebang '#!/data/data/com.termux/files/usr/bin/env python'."""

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


L1 = "[egg_info]"
L2 = "tag_build = "
L3 = "tag_date = 0"
SETUPCFG = """[egg_info]
tag_build =
tag_date = 0
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Remove Python build artifacts: build/dist/target dirs, *.egg-info dirs, "
        "PKG-INFO files and generated setup.cfg files."
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        help="files or directories to clean, searched recursively (default: current directory)",
    )
    # kept for compatibility; directories are always searched recursively now
    parser.add_argument("-r", "--recursive", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args()


def is_setupcfg(fn: Path) -> bool:
    content = fn.read_text(encoding="utf8")
    if content == SETUPCFG:
        return True
    lines = content.splitlines(keepends=False)
    return bool(lines[0] == L1 and lines[1] == L2 and lines[2] == L3)


if __name__ == "__main__":
    args = parse_args()
    targets = []
    seen = set()
    for base in map(Path, args.paths):
        if base.is_dir():
            cands = _scandir_glob(base, "*", recursive=True)
        elif base.is_file():
            cands = [base]
        else:
            print(f"warning: path not found: {base}", file=sys.stderr)
            continue
        for item in cands:
            key = item.resolve()
            if key not in seen:
                seen.add(key)
                targets.append(item)
    for item in targets:
        if item.is_dir() and item.name in ("build", "dist", "target"):
            shutil.rmtree(str(item))
            print(f"{item.name} removed.")
        if item.is_dir() and item.name.endswith("egg-info"):
            shutil.rmtree(str(item))
            print(f"{item.name} removed.")
        if item.is_file() and item.name == "PKG-INFO":
            item.unlink()
            print(f"{item.name} removed.")
        if item.is_file() and item.name == "setup.cfg" and is_setupcfg(item):
            item.unlink()
            print(f"{item.name} removed.")
