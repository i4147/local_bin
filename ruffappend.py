#!/data/data/com.termux/files/usr/bin/env python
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
