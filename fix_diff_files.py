#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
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
        raise NotImplementedError("Non-relative patterns are unsupported")
    parts = [part for part in pattern.split("/") if part and part != "."]
    if pattern and pattern.endswith("/"):
        parts.append("")
    if recursive:
        parts.insert(0, "**")
    elif not pattern:
        raise ValueError(f"Unacceptable pattern: {pattern!r}")
    for part in parts:
        if part not in ("", "**") and "**" in part:
            raise ValueError("Invalid pattern: '**' can only be an entire path component")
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
