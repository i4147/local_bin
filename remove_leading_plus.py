#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: remove_leading_plus.py, an in-place leading-'+' line stripper.

PURPOSE & SCOPE
- Implement a standalone CLI that, for each given file, removes a single leading '+' from every
  line starting with '+', deletes every line starting with '-', leaves all other lines untouched,
  and writes the result back to the same path.
- Operates on files and directories; directories are always searched recursively; with no
  arguments the current directory '.' is walked.
- Binary / non-UTF-8 files are skipped with a warning; per-file failures never abort the run.

FUNCTIONAL REQUIREMENTS
- argparse surface (exact):
  - Parser description: "Remove leading '+' characters from lines of files (in place)."
  - Positional 'paths', nargs='*', help "files or directories to process (default: '.')"; an
    empty list is treated as ["."].
  - '-j'/'--jobs', type=int, default None, help "number of worker processes (default: CPU count)".
- Discovery (iter_files): a directory argument yields every regular file beneath it (recursive
  walk, files only); a regular file yields itself; anything else prints
  "warning: {path} does not exist" to stderr and is skipped. De-duplicate by resolved path,
  yielding each file once in its first-seen (unresolved) spelling.
- Per-file transform (process_file):
  - Read the file as UTF-8; on UnicodeDecodeError or OSError return (path, 0, "{TypeName}: {exc}").
  - Iterate text.splitlines(keepends=True): a line starting with '+' is emitted as line[1:] and
    counted; a line starting with '-' is dropped entirely and counted; any other line is emitted
    unchanged.
  - If the changed counter is non-zero, rewrite the file with ''.join(output) as UTF-8 (plain
    write_text, not atomic); an OSError there also returns (path, 0, "{TypeName}: {exc}").
  - Success returns (path, changed_count, None).
- Execution model: main() imports ProcessPoolExecutor and as_completed from
  concurrent.futures inside the function, builds a pool with max_workers=args.jobs, submits
  process_file once per discovered file, and drains futures with as_completed.
- Reporting: per changed file, "updated {path} ({n} line(s))" on stdout; per failure,
  "skip {path}: {err}" on stderr. One final summary line on stderr:
  "processed {N} file(s); stripped '+' from {total} line(s); {failures} failure(s)".
- Exit codes: 0 = no failures; 1 = no files found (after printing "no files found" to stderr);
  2 = at least one file failed.

PUBLIC INTERFACE
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]
  Drop-in replacement for Path.glob()/Path.rglob(): same pattern semantics (*, ?, [...],
  whole-component '**'; dotfiles are matched; '**' never descends into symlinked directories),
  but the tree is walked with os.scandir() so entries are classified from directory data without
  extra stat() calls. recursive=True prepends '**' (rglob behavior).
- process_file(path: Path) -> tuple[Path, int, Optional[str]]
  Strip one leading '+' from each line of path in place; returns (path, lines_changed, error).
- iter_files(paths: Iterable[str]) -> Iterator[Path]
  Yield unique regular files from paths, recursing into directories.
- main(argv: Optional[list[str]] = None) -> int
  CLI entry point; returns the process exit code.
- Module wiring: 'if __name__ == "__main__": raise SystemExit(main())'.

ARCHITECTURE & ALGORITHMS
- Stdlib only: argparse, os, re, sys, fnmatch.translate, pathlib.Path, typing (Iterable,
  Iterator, Optional), plus lazy concurrent.futures inside main. Python 3.11+ with
  'from __future__ import annotations'.
- _scandir_glob invariants: a pattern starting with '/' raises NotImplementedError; an empty
  pattern with recursive=False raises ValueError; '**' is only valid as an entire path component
  (else ValueError). Each literal component is matched with
  re.compile(translate(part)).match against entry names. The '**' walk yields the start
  directory itself, then subdirectories depth-first (children collected per directory via
  os.scandir with follow_symlinks=False, pushed onto a pending stack in reverse). '..'
  components are followed. A non-directory root yields nothing. scandir handles are closed
  (snapshotted) before recursing.
- iter_files walks directories with _scandir_glob(p, '*', recursive=True) filtered by is_file().
- Whole-file, in-memory processing; parallelism is across files only. No locking needed: each
  file is touched by exactly one task and duplicates were removed at discovery time.

EDGE CASES & ERROR HANDLING
- A line of exactly '+' becomes an empty line; a line of exactly '-' is deleted; both count as
  changed. The changed counter sums '+'-stripped and '-'-deleted lines, and the summary labels
  all of them "stripped '+'" (preserve this wording).
- splitlines(keepends=True) preserves terminators: CRLF stays CRLF, a missing final newline
  stays missing.
- Files that decode but need no changes are never rewritten.
- Undecodable/unreadable files and failed writes are reported as 'skip {path}: {err}' on stderr
  and force exit code 2; an empty discovery list prints 'no files found' on stderr and exits 1.
- Worker results surface in as_completed order, so per-file lines may interleave
  nondeterministically; the aggregate totals are deterministic.

NON-FUNCTIONAL
- Preserve the Termux shebang '#!/data/data/com.termux/files/usr/bin/env python' as line 1.
- No third-party dependencies. Worker processes must be spawn-safe (process_file is a pure
  module-level function taking one Path)."""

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
    """Strip one leading '+' from each line of *path*, in place.

    Returns (path, number_of_lines_changed, error_message_or_None).
    """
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
            continue
        if line.startswith("-"):
            changed += 1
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
