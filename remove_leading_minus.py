#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: remove_leading_minus.py, a parallel in-place
file rewriter that strips one leading '+' from each line of the given files,
prints lines starting with '-' to stdout while deleting them from the file,
and rewrites a file only when at least one of its lines changed.

PURPOSE & SCOPE
- Single-file argparse CLI (Linux/Termux, Python 3.11+); despite the
  filename, behavior removes leading '+' characters, per its help text.

FUNCTIONAL REQUIREMENTS
- argparse: description "Remove leading '+' characters from lines of files
  (in place)."; positional 'paths' nargs='*' help "files or directories to
  process (default: '.')"; '-j/--jobs' type=int default None help "number
  of worker processes (default: CPU count)".
- No paths means ['.']; only regular files processed; duplicates by
  resolved path skipped; missing paths warn "warning: {p} does not exist"
  on stderr.
- Per file, read UTF-8, iterate lines with keepends: a line starting with
  '+' loses exactly that one character and counts as changed; a line
  starting with '-' is printed verbatim to stdout and omitted from the new
  content; others pass through. Rewrite (UTF-8) only when at least one
  '+' line was seen, so '-' lines are only removed from disk on such a
  rewrite.
- stdout per changed file: "updated {path} ({n} line(s))"; stderr per
  failure: "skip {path}: {ExcTypeName}: {message}"; final stderr summary
  "processed {N} file(s); stripped '+' from {T} line(s); {F} failure(s)".
- Exit codes: 0 all processed; 1 zero files found ("no files found" on
  stderr); 2 any failure.

PUBLIC INTERFACE
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: os.scandir-based drop-in for Path.glob/Path.rglob.
- process_file(path: Path) -> tuple[Path, int, Optional[str]]: (path,
  changed_count, None) or (path, 0, "TypeName: message") when read,
  decode, or write raises UnicodeDecodeError/OSError.
- iter_files(paths: Iterable[str]) -> Iterator[Path]: unique regular
  files, recursing into directories.
- main(argv: Optional[list[str]] = None) -> int: parser, pool, reports.
- End with: if __name__ == '__main__': raise SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Parallelism: ProcessPoolExecutor imported inside main, max_workers from
  --jobs (None = CPU count); one process_file per file via submit,
  consumed with as_completed.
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
- Stdlib only: argparse, os, re, sys, fnmatch.translate, pathlib, typing,
  concurrent.futures.

EDGE CASES & ERROR HANDLING
- Unreadable, non-UTF-8, or unwritable files become skip results counted
  as failures; one bad file never aborts the run.
- Files with no '+'-prefixed lines are never rewritten (their '-' lines
  print but stay on disk).

NON-FUNCTIONAL
- Plain write_text rewrite (no temp file); result lines print in
  as_completed order; totals order-independent.
- Shebang '#!/data/data/com.termux/files/usr/bin/env python'."""

from __future__ import annotations
import argparse
from fnmatch import translate
import os
from pathlib import Path
import re
import sys
from typing import Iterable, Iterator, Optional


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


def process_file(path: Path) -> tuple[Path, int, Optional[str]]:
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError) as exc:
        return path, 0, f"{type(exc).__name__}: {exc}"

    changed = 0
    out: list[str] = []
    for line in text.splitlines(keepends=True):
        if line.startswith("+"):
            out.append(line[1:])
            changed += 1
        elif line.startswith("-"):
            print(line)
            continue
        else:
            out.append(line)

    if changed:
        try:
            path.write_text("".join(out), encoding="utf-8")
        except OSError as exc:
            return path, 0, f"{type(exc).__name__}: {exc}"

    return path, changed, None


def iter_files(paths: Iterable[str]) -> Iterator[Path]:
    """Yield unique regular files from *paths* (recursing into directories)."""
    seen: set[Path] = set()
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            candidates: Iterable[Path] = (f for f in _scandir_glob(p, "*", recursive=True) if f.is_file())
        elif p.is_file():
            candidates = (p,)
        else:
            print(f"warning: {p} does not exist", file=sys.stderr)
            continue

        for f in candidates:
            rp = f.resolve()
            if rp in seen:
                continue
            seen.add(rp)
            yield f


def main(argv: Optional[list[str]] = None) -> int:
    from concurrent.futures import ProcessPoolExecutor, as_completed

    ap = argparse.ArgumentParser(description="Remove leading '+' characters from lines of files (in place).")
    ap.add_argument("paths", nargs="*", help="files or directories to process (default: '.')")
    ap.add_argument("-j", "--jobs", type=int, default=None, help="number of worker processes (default: CPU count)")
    args = ap.parse_args(argv)

    paths = args.paths or ["."]
    files = list(iter_files(paths))
    if not files:
        print("no files found", file=sys.stderr)
        return 1

    total_changed = 0
    failures = 0

    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(process_file, f) for f in files]
        for fut in as_completed(futures):
            path, changed, err = fut.result()
            if err:
                failures += 1
                print(f"skip {path}: {err}", file=sys.stderr)
            elif changed:
                total_changed += changed
                print(f"updated {path} ({changed} line(s))")

    print(
        f"processed {len(files)} file(s); stripped '+' from {total_changed} line(s); {failures} failure(s)",
        file=sys.stderr,
    )
    return 0 if failures == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
