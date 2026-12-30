#!/data/data/com.termux/files/usr/bin/env python
"""
Report Python files that only use the standard library (no 3rd-party
deps).

Usage:
    python only_stdlib.py [PATH ...] [-s]

Arguments:
    PATH ...
    One or more files or directories to scan (default: current dir).

Options:
    -s Save the list of stdlib-only files to onlystdlib.txt

"""

from __future__ import annotations
import argparse
import ast
from fnmatch import translate
import os
from pathlib import Path
import re
import sys
import sysconfig
from typing import Iterator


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


# Modules that are always available (built into the interpreter, not on disk).
BUILTIN_MODULES = set(sys.builtin_module_names)

# Full stdlib set: stdlib paths + builtins + site-packages exclusion.
STDLIB_PATH = sysconfig.get_paths()["stdlib"]
STDLIB_MODULES = set(BUILTIN_MODULES)

# Standard library top-level module names.
for name in getattr(sys, "stdlib_module_names", ()):
    STDLIB_MODULES.add(name)

if not hasattr(sys, "stdlib_module_names"):
    # Fallback for older Pythons: scan stdlib directory.
    import pkgutil

    for mod in pkgutil.iter_modules([STDLIB_PATH]):
        STDLIB_MODULES.add(mod.name)
    for mod in pkgutil.iter_modules([sysconfig.get_paths()["platstdlib"]]):
        STDLIB_MODULES.add(mod.name)


def extract_imports(tree: ast.AST) -> set[str]:
    """Return the set of top-level module names imported by an AST."""
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            # Skip relative imports (level > 0) — they're local, not 3rd party.
            if node.level == 0 and node.module:
                imports.add(node.module.split(".")[0])
    return imports


def is_stdlib_only(file_path: Path) -> tuple[bool, list[str]]:
    """Return (is_stdlib_only, sorted list of offending modules)."""
    try:
        source = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"warning: cannot read {file_path}: {exc}", file=sys.stderr)
        return False, ["<unreadable>"]

    try:
        tree = ast.parse(source, filename=str(file_path))
    except SyntaxError as exc:
        print(f"warning: cannot parse {file_path}: {exc}", file=sys.stderr)
        return False, ["<syntax-error>"]

    imports = extract_imports(tree)
    offending = sorted(m for m in imports if m not in STDLIB_MODULES)
    return (not offending), offending


def iter_python_files(paths: list[Path]) -> Iterator[Path]:
    """Yield .py files from the given paths (files or directories)."""
    for path in paths:
        if path.is_file():
            if path.suffix == ".py":
                yield path
        elif path.is_dir():
            yield from sorted(_scandir_glob(path, "*.py", recursive=True))
        else:
            print(f"warning: path not found: {path}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description="Report Python files that only use the standard library.")
    parser.add_argument(
        "paths", nargs="*", default=["."], help="Files or directories to scan (default: current directory)"
    )
    parser.add_argument(
        "-s", "--save", action="store_true", help="Save the list of stdlib-only files to onlystdlib.txt"
    )
    args = parser.parse_args()

    roots = [Path(p) for p in args.paths]
    stdlib_only_files: list[Path] = []

    for py_file in iter_python_files(roots):
        ok, offending = is_stdlib_only(py_file)
        rel = (
            py_file.resolve().relative_to(Path.cwd().resolve())
            if py_file.resolve().is_relative_to(Path.cwd().resolve())
            else py_file
        )
        if ok:
            stdlib_only_files.append(rel)
            print(rel)
        else:
            modules = ", ".join(offending)
            print(f"{rel}  [3rd-party: {modules}]", file=sys.stderr)

    if args.save:
        out = Path("onlystdlib.txt")
        out.write_text(
            "\n".join(str(p) for p in stdlib_only_files) + ("\n" if stdlib_only_files else ""), encoding="utf-8"
        )
        print(f"\nSaved {len(stdlib_only_files)} file(s) to {out}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
