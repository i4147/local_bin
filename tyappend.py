#!/data/data/com.termux/files/usr/bin/env python
"""Run `ty check` on .py files and append the diagnostics to each file
as comments. Accepts files and/or directories (searched recursively)."""

from __future__ import annotations
import argparse
from collections import defaultdict
from collections.abc import Iterator
from fnmatch import translate
import os
from pathlib import Path
import re
import shutil
import sys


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


MARKER = "# ===== ty check report (auto-generated) ====="
TY_ARGS = ["check", "--output-format", "concise"]
# Matches the leading "path:line:col:" of a concise diagnostic line.
DIAG_RE = re.compile(r"^(.+?):(\d+):(\d+):\s")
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


def run_ty(ty: str, files: list[Path]) -> dict[Path, list[str]]:
    """Run ty once over all files and group diagnostic lines by file."""
    import subprocess

    cwd = Path.cwd()
    result = subprocess.run(
        [ty, *TY_ARGS, *(str(f) for f in files)],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,  # ty exits non-zero when diagnostics exist; that is expected
    )
    grouped: dict[Path, list[str]] = defaultdict(list)
    for line in result.stdout.splitlines():
        match = DIAG_RE.match(line)
        if not match:
            continue  # skip summary lines such as "Found 3 diagnostics"
        reported = Path(match.group(1))
        if not reported.is_absolute():
            reported = cwd / reported
        grouped[reported.resolve()].append(line)
    return grouped


def process_file(path: Path, diagnostics: list[str]) -> bool:
    """Write the ty report to path. Return True only if the file was rewritten."""
    original = path.read_text(encoding="utf-8")
    lines = original.splitlines()
    body = strip_previous_report(lines)
    has_old_report = len(body) != len(lines)

    if not diagnostics and not has_old_report:
        return False  # clean file with no prior report: leave it untouched

    while body and not body[-1].strip():
        body.pop()

    if diagnostics:
        new_lines = [*body, "", MARKER, *(f"# {line}".rstrip() for line in diagnostics)]
    else:
        new_lines = body  # clean file: only remove the stale report

    new_text = "\n".join(new_lines) + "\n"
    if new_text == original:
        return False  # avoid touching the file when the content is identical
    path.write_text(new_text, encoding="utf-8")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Append ty check diagnostics to .py files as comments.",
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

    ty = shutil.which("ty")
    if ty is None:
        sys.exit("error: ty not found in PATH (install with: pip install ty)")

    files = collect_files(args.paths, Path(__file__).resolve())
    if not files:
        print("No .py files found.")
        return 0

    grouped = run_ty(ty, files)

    failures = 0
    for path in files:
        try:
            changed = process_file(path, grouped.get(path, []))
        except (OSError, UnicodeDecodeError) as exc:
            failures += 1
            print(f"skip {path}: {exc}", file=sys.stderr)
            continue
        if changed:
            print(f"updated {path}")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
