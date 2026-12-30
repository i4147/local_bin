#!/data/data/com.termux/files/usr/bin/env python
"""
replace_flags.py - Replace -a/--apply argparse flags with -w/--write.

Rules (applied per add_argument(...) call): * "--apply" -> "--write"
always (unambiguous) * "-a" -> "-w" ONLY if "--apply" is in the same
call (i.e. -a is confirmed to be the short form of --apply, not e.g.
--attach)

Non-argparse occurrences (-a in strings, comments, docstrings,
substrings like 'data-a', other add_argument flags) are never touched.

Usage:
    python replace_flags.py # apply changes in-place python
    replace_flags.py --check # exit 1 if changes needed, 0 otherwise
    python replace_flags.py --dry-run # show what would change, no
    writes python replace_flags.py --diff # show colored unified diff

"""

from __future__ import annotations
import argparse
import difflib
from fnmatch import translate
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING

import libcst as cst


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


class FlagReplacer(cst.CSTTransformer):
    """Rewrite -a/--apply flag literals inside add_argument(...) calls."""

    def leave_Call(self, original_node, updated_node):
        func = updated_node.func
        # Only consider `<anything>.add_argument(...)`
        if not (isinstance(func, cst.Attribute) and func.attr.value == "add_argument"):
            return updated_node

        # Positional string literals only — skip keyword args like default=,
        # help=, metavar=, etc.
        positional: list[tuple[int, str]] = []
        for i, arg in enumerate(updated_node.args):
            if arg.keyword is None and isinstance(arg.value, cst.SimpleString):
                ev = arg.value.evaluated_value
                if isinstance(ev, str):
                    positional.append((i, ev))

        values = {ev for _, ev in positional}
        has_apply = "--apply" in values

        if not has_apply:
            # No --apply in this call. `-a` is therefore *not* the short form
            # of --apply — it could be --attach, --all, --add, etc. Skip.
            return updated_node

        # --apply is present. Replace --apply unconditionally, and replace -a
        # too since we've now confirmed it's paired with --apply.
        new_args = []
        for arg in updated_node.args:
            if arg.keyword is None and isinstance(arg.value, cst.SimpleString):
                ev = arg.value.evaluated_value
                if ev == "--apply":
                    new_args.append(arg.with_changes(value=_rewrite(arg.value, "--write")))
                    continue
                if ev == "-a":
                    new_args.append(arg.with_changes(value=_rewrite(arg.value, "-w")))
                    continue
            new_args.append(arg)

        return updated_node.with_changes(args=new_args)


def _rewrite(node: cst.SimpleString, new_evaluated: str) -> cst.SimpleString:
    """Rebuild a SimpleString literal with new content, preserving prefix/quote."""
    return node.with_changes(value=f"{node.prefix}{node.quote}{new_evaluated}{node.quote}")


def transform(source: str) -> str:
    """Return `source` with argparse flag literals rewritten."""
    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError:
        return source  # unparseable → leave it alone
    return module.visit(FlagReplacer()).code


def colored_diff(old: str, new: str, filename: Path) -> str:
    RED, GREEN, CYAN, BOLD, RESET = ("\033[31m", "\033[32m", "\033[36m", "\033[1m", "\033[0m")
    lines = difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True), fromfile=str(filename), tofile=str(filename), n=3
    )
    out = []
    for line in lines:
        if line.startswith(("+++", "---")):
            out.append(f"{BOLD}{CYAN}{line}{RESET}")
        elif line.startswith("@@"):
            out.append(f"{CYAN}{line}{RESET}")
        elif line.startswith("+"):
            out.append(f"{GREEN}{line}{RESET}")
        elif line.startswith("-"):
            out.append(f"{RED}{line}{RESET}")
        else:
            out.append(line)
    return "".join(out)


def collect_py_files(paths: list[str]) -> list[Path]:
    """Expand paths to files: directories are scanned recursively for *.py."""
    out: list[Path] = []
    seen: set[Path] = set()
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            cands = sorted(q for q in _scandir_glob(p, "*.py", recursive=True) if q.is_file())
        elif p.is_file():
            cands = [p]
        else:
            print(f"warning: path not found: {raw}", file=sys.stderr)
            continue
        for f in cands:
            resolved = f.resolve()
            if resolved not in seen:
                seen.add(resolved)
                out.append(f)
    return out


def process_files(paths: list[str], check: bool, dry_run: bool, show_diff: bool) -> int:
    changed, errors = 0, 0

    for path in collect_py_files(paths):
        if not path.is_file():
            continue

        try:
            original = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            print(f"error reading {path}: {e}", file=sys.stderr)
            errors += 1
            continue

        updated = transform(original)
        if updated == original:
            continue

        changed += 1

        if show_diff:
            print(colored_diff(original, updated, path), end="")
        elif dry_run or check:
            print(f"would modify: {path}")
        else:
            path.write_text(updated, encoding="utf-8")
            print(f"modified: {path}")

    if errors:
        return 2
    if check and changed:
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Replace -a/--apply argparse flags with -w/--write.")
    parser.add_argument("--check", action="store_true", help="Exit 1 if any file would change, 0 otherwise. No writes.")
    parser.add_argument("--dry-run", action="store_true", help="Show what would change without modifying files.")
    parser.add_argument("--diff", action="store_true", help="Show a colored unified diff of changes.")
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        metavar="PATH",
        help=".py file(s) or director(y/ies) to process (default: current directory, recursive)",
    )
    args = parser.parse_args()

    if args.check and args.diff:
        print("error: --check and --diff are mutually exclusive", file=sys.stderr)
        return 2

    return process_files(args.paths, args.check, args.dry_run, args.diff)


if __name__ == "__main__":
    sys.exit(main())
