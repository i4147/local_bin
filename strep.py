#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: strep.py - parallel .so strip tool with rich output.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ CLI named strep (shebang
  '#!/data/data/com.termux/files/usr/bin/env python', 'from __future__ import annotations')
  that recursively strips shared libraries (.so, .so.N, .so.N.N.N, ...) under the given
  paths in parallel with binutils strip, printing aligned per-file results via rich.
- External requirements: the 'strip' binary on PATH (binutils); third-party Python
  packages rich (lazy import in main) and loguru (top-level 'from loguru import logger',
  configured at import time but never used for messages - all output goes through the rich
  console or stderr prints).
- Stdlib: argparse, fnmatch.translate, os, pathlib.Path, re, sys, typing.TYPE_CHECKING
  (collections.abc.Iterator under TYPE_CHECKING); lazily imported subprocess (strip_one)
  and multiprocessing (main).
- At import time configure loguru: logger.remove() then logger.add(sys.stderr,
  level=os.environ.get('LOGURU_LEVEL', 'INFO'), format '<green>{time:HH:mm:ss}</green> |
  <level>{level: <8}</level> | <level>{message}</level>').

CONSTANTS & HELPERS
- SO_PATTERN: regex matching file names that end in '.so' optionally followed by one or
  more '.<digits>' groups. NUM_WORKERS: int = 4.
- _scandir_glob(root, pattern, *, recursive=False) -> Iterator[Path]: os.scandir-backed
  drop-in for Path.glob/rglob: fnmatch.translate per '/'-separated component (dotfiles
  matched), '**' valid only as a whole component, symlinked directories never descended,
  absolute patterns raise NotImplementedError, empty non-recursive patterns raise
  ValueError; recursive=True prepends '**' (rglob semantics).
- walk_so_files(root) -> Iterator[Path]: every recursive match of '*' that is a regular,
  non-symlink file whose name matches SO_PATTERN.
- strip_one(path_str) -> (path_str, orig, new, ok, err): capture the original size; run
  ['strip', '--strip-unneeded', path] with capture_output=True, text=True; a nonzero exit
  returns (path, orig, orig, False, message) where message is the stripped stderr or
  stdout or 'strip failed'; success returns (path, orig, new_size, True, None);
  FileNotFoundError (no strip binary) returns (path, 0, 0, False, "'strip' not found in
  PATH"); any other exception returns (path, 0, 0, False, '{type name}: {e}').
- fmt_bytes(n) -> str: '0 B' for 0; values under 1024 as '{-}{n} B'; otherwise divide by
  1024 across the units KiB, MiB, GiB, TiB, PiB, returning '{-}{value:.2f} {unit}' at the
  first unit where the value drops below 1024, falling back to '{-}{value:.2f} EiB';
  negative values carry a '-' sign.
- collect_files(paths) -> list[Path]: directories are walked with walk_so_files; explicit
  files are kept only when their name matches SO_PATTERN (otherwise 'warning: not a
  shared object: {p}' to stderr); nonexistent paths print 'warning: path not found: {p}'
  to stderr; results deduplicated by resolved path in first-seen order.

CLI & OUTPUT (main() -> None)
- ArgumentParser with description 'Recursively strip all shared libraries (.so*) in the
  given paths.' (a literal, not the docstring); positional 'paths' nargs='*' default
  ['.'] with help 'files or directories to strip (default: current directory,
  recursive)'. main takes no argv parameter.
- Build a rich Console; term_width = console.size.width. Collect files; zero files prints
  '[yellow]No .so files found.[/yellow]' and returns.
- Column layout: bytes_w = max(len(str(max file size)), 4) where the max size falls back
  to 1 TiB (1 << 40) on OSError; ndigits = len(str(total)); counter width = 2 * ndigits
  + 3 for '[NN/NN]'; two 2-space separators; fname_w = max(term_width - (counter width +
  2 * 2 + bytes_w), 10); pad_fname = min(fname_w, longest file name).
- Strip via multiprocessing.Pool(NUM_WORKERS) with pool.imap_unordered(strip_one, string
  paths), enumerating results from 1. Per result build a rich Text line: the counter
  '[{i:>{ndigits}}/{total}]' in bold; two spaces; the file name truncated to pad_fname
  with a trailing chr(0x2026) ellipsis when too long (keeping at least 1 character) else
  left-justified to pad_fname; two spaces; the bytes saved right-justified to bytes_w -
  red plus '  ({err})' in red dim on failure (saved shown as 0), green when saved > 0
  (accumulated into total_saved), dim when exactly 0, yellow when negative (file grew).
  Print each line with console.print(line, soft_wrap=True).
- After the pool closes, print a blank line then '[bold]Total space freed:[/bold]
  [green]{total_saved}[/green] B ([bold green]{fmt_bytes(total_saved)}[/bold green])'.
- __main__ guard: raise SystemExit(main()) (main returns None, so the process exits 0
  even when files failed).

EDGE CASES & ERROR HANDLING
- Per-file strip failures never abort the run; they render as red rows with the error
  text and count zero saved bytes.
- Symlinked .so files are never touched (both during the walk and for explicit
  arguments they are skipped; explicit non-.so files and missing paths warn on stderr).
- Files that grow after stripping are reported in yellow with the negative delta.

NON-FUNCTIONAL
- Four fixed worker processes; unordered iteration for lowest latency.
- Output width adapts to the terminal via the rich console size; names truncated with an
  ellipsis only when necessary."""

from __future__ import annotations
import argparse
from fnmatch import translate
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING

from loguru import logger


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


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

SO_PATTERN = re.compile(r"\.so(\.\d+)*$")
NUM_WORKERS: int = 4


def walk_so_files(root: Path) -> Iterator[Path]:
    """Generator: yield every .so* regular file, skipping symlinks."""
    for p in _scandir_glob(root, "*", recursive=True):
        if p.is_symlink():
            continue
        if p.is_file() and SO_PATTERN.search(p.name):
            yield p


def strip_one(path_str: str):
    """Strip a single file.  Returns (path, orig, new, ok, err)."""

    import subprocess

    p = Path(path_str)
    try:
        orig = p.stat().st_size
        proc = subprocess.run(["strip", "--strip-unneeded", str(p)], capture_output=True, text=True)
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout or "").strip() or "strip failed"
            return (path_str, orig, orig, False, msg)
        new = p.stat().st_size
        return (path_str, orig, new, True, None)
    except FileNotFoundError:
        return (path_str, 0, 0, False, "'strip' not found in PATH")
    except Exception as e:
        return (path_str, 0, 0, False, f"{type(e).__name__}: {e}")


def fmt_bytes(n: int) -> str:
    if n == 0:
        return "0 B"
    sign = "-" if n < 0 else ""
    size = abs(n)
    if size < 1024:
        return f"{sign}{size} B"
    value = float(size)
    for unit in ("KiB", "MiB", "GiB", "TiB", "PiB"):
        value /= 1024
        if value < 1024:
            return f"{sign}{value:.2f} {unit}"
    return f"{sign}{value:.2f} EiB"


def collect_files(paths: list[str]) -> list[Path]:
    """Expand paths: explicit files kept (shared objects only), directories walked recursively."""
    files: list[Path] = []
    seen: set[Path] = set()
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            for f in walk_so_files(p):
                if f.resolve() not in seen:
                    seen.add(f.resolve())
                    files.append(f)
        elif p.is_file():
            if SO_PATTERN.search(p.name):
                if p.resolve() not in seen:
                    seen.add(p.resolve())
                    files.append(p)
            else:
                print(f"warning: not a shared object: {p}", file=sys.stderr)
        else:
            print(f"warning: path not found: {p}", file=sys.stderr)
    return files


def main() -> None:
    """Run the command-line interface."""
    import multiprocessing as mp

    from rich.console import Console
    from rich.text import Text

    parser = argparse.ArgumentParser(description="Recursively strip all shared libraries (.so*) in the given paths.")
    parser.add_argument(
        "paths", nargs="*", default=["."], help="files or directories to strip (default: current directory, recursive)"
    )
    args = parser.parse_args()

    console = Console()
    term_width = console.size.width

    files = collect_files(args.paths)
    total = len(files)
    if total == 0:
        console.print("[yellow]No .so files found.[/yellow]")
        return

    # Bound the 3rd column width by the largest original size.
    try:
        max_size = max(p.stat().st_size for p in files)
    except OSError:
        max_size = 1 << 40  # fallback: 1 TiB
    bytes_w = max(len(str(max_size)), 4)

    ndigits = len(str(total))
    counter_w = 2 * ndigits + 3  # "[NN/NN]"
    sep = 2  # spaces between columns
    fixed = counter_w + 2 * sep + bytes_w
    fname_w = max(term_width - fixed, 10)

    max_fname = max(len(p.name) for p in files)
    pad_fname = min(fname_w, max_fname)  # truncate only if necessary

    total_saved = 0
    with mp.Pool(NUM_WORKERS) as pool:
        iterator = pool.imap_unordered(strip_one, (str(p) for p in files))
        for i, (path_str, orig, new, ok, err) in enumerate(iterator, 1):
            name = Path(path_str).name
            if len(name) > pad_fname:
                name_disp = name[: max(pad_fname - 1, 1)] + "…"
            else:
                name_disp = name.ljust(pad_fname)

            saved = (orig - new) if ok else 0
            counter = f"[{i:>{ndigits}}/{total}]"

            line = Text()
            line.append(counter, style="bold")
            line.append(" " * sep)
            line.append(name_disp)
            line.append(" " * sep)

            if not ok:
                line.append(str(saved).rjust(bytes_w), style="red")
                line.append(f"  ({err})", style="red dim")
            elif saved > 0:
                line.append(str(saved).rjust(bytes_w), style="green")
                total_saved += saved
            elif saved == 0:
                line.append(str(saved).rjust(bytes_w), style="dim")
            else:  # grew (very unusual)
                line.append(str(saved).rjust(bytes_w), style="yellow")

            console.print(line, soft_wrap=True)

    console.print()
    console.print(
        f"[bold]Total space freed:[/bold] "
        f"[green]{total_saved}[/green] B "
        f"([bold green]{fmt_bytes(total_saved)}[/bold green])"
    )


if __name__ == "__main__":
    raise SystemExit(main())
