#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: onlystdlib.py, a CLI that reports which
Python files import nothing beyond the standard library, listing third-party
offenders on stderr and optionally saving the clean list to onlystdlib.txt.

PURPOSE & SCOPE
- Termux/Linux script with shebang '#!/data/data/com.termux/files/usr/bin/env
  python'. Classifies .py files by their imports: a file is 'stdlib only'
  when every top-level imported module name is a stdlib/builtin module.
- Stdlib only (argparse, ast, sysconfig, fnmatch, re, os, sys, pathlib).

FUNCTIONAL REQUIREMENTS
- CLI (argparse, description 'Report Python files that only use the standard
  library.'): positional 'paths' (nargs='*', default=['.'], help 'Files or
  directories to scan (default: current directory)'); '-s/--save'
  (store_true, help 'Save the list of stdlib-only files to onlystdlib.txt').
- Module classification base built at import: BUILTIN_MODULES from
  sys.builtin_module_names; STDLIB_MODULES adds every name in
  sys.stdlib_module_names when available; on Pythons lacking that attribute,
  fall back to pkgutil.iter_modules over sysconfig stdlib and platstdlib
  directories.
- Import extraction: walk the AST; 'import a.b' contributes 'a'; 'from a.b
  import c' (level 0) contributes 'a'; relative imports (level > 0) are
  local and skipped entirely.
- Per file: read utf-8 with errors='replace'; unreadable -> stderr warning
  'warning: cannot read <path>: <exc>' and verdict (False, ['<unreadable>']);
  SyntaxError -> 'warning: cannot parse <path>: <exc>' and (False,
  ['<syntax-error>']); otherwise offending = sorted import names not in
  STDLIB_MODULES and verdict (not offending, offending).
- Reporting: display each file as its resolved path relative to the current
  directory when possible, else the original path. Stdlib-only files print
  to stdout, one per line; offending files print to stderr as
  '<rel>  [3rd-party: <mod1, mod2, ...>]' (two spaces before the bracket).
- '--save' writes onlystdlib.txt in the cwd: the stdlib-only paths joined
  with '\n' plus a trailing '\n' when non-empty (empty file otherwise),
  utf-8, then prints '\nSaved <n> file(s) to onlystdlib.txt' to stderr.
- Exit code is always 0. __main__ guard: raise SystemExit(main()).

PUBLIC INTERFACE
- BUILTIN_MODULES: set[str] = set(sys.builtin_module_names).
- STDLIB_PATH: str = sysconfig.get_paths()['stdlib'].
- STDLIB_MODULES: set[str] = builtin names plus stdlib names (with the
  pkgutil fallback described above).
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: shared glob helper, specified under ARCHITECTURE.
- extract_imports(tree: ast.AST) -> set[str]: top-level module names per the
  extraction rules.
- is_stdlib_only(file_path: Path) -> tuple[bool, list[str]]: verdict and
  sorted offending module names (or the sentinel lists above).
- iter_python_files(paths: list[Path]) -> Iterator[Path]: a file input is
  yielded only when suffixed '.py'; a directory yields the sorted recursive
  '*.py' matches; anything else warns 'warning: path not found: <path>' on
  stderr.
- main() -> int.

ARCHITECTURE & ALGORITHMS
- One AST parse per file; the stdlib name set is computed once at import and
  consulted as a set membership test.
- _scandir_glob reproduces Path.glob()/Path.rglob() semantics exactly ('*',
  '?', '[...]', whole-component '**'; dotfiles matched; '**' never descends
  into symlinked directories) but walks with os.scandir so entries are
  classified without extra stat() calls; OSError per entry or directory is
  swallowed; a non-directory root yields nothing. Validation: leading '/' ->
  NotImplementedError('Non-relative patterns are unsupported'); empty
  pattern in non-recursive mode -> ValueError(f'Unacceptable pattern:
  {pattern!r}'); '**' inside a larger component -> ValueError("Invalid
  pattern: '**' can only be an entire path component"). Split on '/' dropping
  empty and '.' parts; trailing '/' appends an empty part; recursive=True
  prepends '**'; matchers are re.compile(translate(part)).match cached per
  distinct component (excluding '', '**', '..'; '..' recurses into
  directory/'..'); iter_dirs() yields a directory then its subdirectories
  depth-first (children from os.scandir with is_dir(follow_symlinks=False));
  select() descends one component at a time, matching directories only when
  components remain, deduping double-'**' results via a seen set.

EDGE CASES & ERROR HANDLING
- Unreadable or unparsable files are never listed as stdlib-only; they are
  reported on stderr with sentinel markers and never abort the run.
- Non-.py file inputs are silently ignored; missing paths warn on stderr.
- The save file is written even when the clean list is empty (empty file).

NON-FUNCTIONAL
- Read-only scan except for the optional onlystdlib.txt; deterministic
  (sorted directory listings, sorted offending lists); stdout carries only
  the clean-file listing so it can be piped."""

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
