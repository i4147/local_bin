#!/data/data/com.termux/files/usr/bin/env python
"""
Report Python files that only use the standard library (no 3rd-party deps).

Usage:
    python only_stdlib.py [PATH ...] [-s]

Arguments:
    PATH ...   One or more files or directories to scan (default: current dir).

Options:
    -s         Save the list of stdlib-only files to onlystdlib.txt
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
import sys
import sysconfig
from typing import Iterator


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
            yield from sorted(path.rglob("*.py"))
        else:
            print(f"warning: path not found: {path}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description="Report Python files that only use the standard library.")
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        help="Files or directories to scan (default: current directory)",
    )
    parser.add_argument(
        "-s",
        "--save",
        action="store_true",
        help="Save the list of stdlib-only files to onlystdlib.txt",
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
