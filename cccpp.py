#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
import argparse
from fnmatch import translate
import os
from pathlib import Path
import re
import sys
from typing import Any, Iterator

from loguru import logger
import tspack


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

CPP_EXTS = frozenset({".cc", ".cpp", ".cxx", ".c++", ".hpp", ".hh", ".hxx", ".h++", ".inl"})
C_EXTS = frozenset({".c", ".h"})
ALL_EXTS = C_EXTS | CPP_EXTS
WORKERS: int = 8
_PARSERS: dict[str, Any] = {}


def get_parser(ext: str):

    from tree_sitter import Language, Parser
    import tree_sitter_c
    import tree_sitter_cpp

    if ext not in _PARSERS:
        if ext not in ALL_EXTS:
            msg = f"Unsupported extension: {ext}"
            raise ValueError(msg)
        try:
            lang = tspack.get_language("cpp" if ext in CPP_EXTS else "c")
        except (ImportError, LookupError):
            lang = Language(tree_sitter_cpp.language() if ext in CPP_EXTS else tree_sitter_c.language())
        parser = Parser()
        parser.language = lang
        _PARSERS[ext] = parser
    return _PARSERS[ext]


def collect_comment_ranges(root: Path):
    ranges = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "comment":
            ranges.append((node.start_byte, node.end_byte))
            continue
        for child in reversed(node.children):
            stack.append(child)
    return ranges


def get_comment_info(content: str, ext: str):
    parser = get_parser(ext)
    tree = parser.parse(content)
    ranges = collect_comment_ranges(tree.root_node)
    comment_info = []
    for start, end in sorted(ranges, key=lambda r: r[0]):
        start_line = content[:start].count(b"\n") + 1
        end_line = content[:end].count(b"\n") + 1
        comment_text = content[start:end].decode("utf-8", errors="replace")
        context_start = max(0, content.rfind(b"\n", 0, start) + 1)
        context_end = content.find(b"\n", end)
        if context_end == -1:
            context_end = len(content)
        for _ in range(2):
            prev_newline = content.rfind(b"\n", 0, context_start)
            if prev_newline != -1:
                context_start = prev_newline + 1
            next_newline = content.find(b"\n", context_end)
            if next_newline != -1:
                context_end = next_newline + 1
        context = content[context_start:context_end].decode("utf-8", errors="replace")
        comment_info.append({
            "start": start,
            "end": end,
            "start_line": start_line,
            "end_line": end_line,
            "text": comment_text,
            "context": context,
        })
    return comment_info


def strip_comments(content: str, ext: str, selected_ranges: None | None = None):
    if selected_ranges is None:
        parser = get_parser(ext)
        tree = parser.parse(content)
        ranges = collect_comment_ranges(tree.root_node)
    else:
        ranges = selected_ranges
    if not ranges:
        return content, 0
    ranges.sort(key=lambda r: r[0])
    out = bytearray()
    last = 0
    for start, end in ranges:
        out.extend(content[last:start])
        last = end
    out.extend(content[last:])
    return bytes(out), len(ranges)


def process_file_interactive(path: Path, base: Path):
    try:
        path = Path(path).resolve()
        base = Path(base).resolve()
        content = path.read_bytes()
        ext = path.suffix.lower()
        comment_info = get_comment_info(content, ext)
        rel = str(path.relative_to(base))
        if not comment_info:
            return rel, 0, ""
        selected_ranges = []
        print("=" * 40)
        print(f"File: {rel}")
        print(f"Found {len(comment_info)} comment(s)")
        print("=" * 40)
        for i, info in enumerate(comment_info, 1):
            start = int(info["start"])
            end = int(info["end"])
            start_line = int(info["start_line"])
            end_line = int(info["end_line"])
            context = str(info["context"])
            print(f"\nComment {i}/{len(comment_info)}")
            print(f"Lines: {start_line}-{end_line}")
            print("Context:")
            print("-" * 40)
            print(context)
            print("-" * 40)
            while True:
                response = input("Remove ? [y/n/q]: ").lower().strip()
                if response in ("y", "yes"):
                    selected_ranges.append((start, end))
                    print("✓ Will remove")
                    break
                if response in ("n", "no"):
                    print("✗ Will keep")
                    break
                if response in ("q", "quit"):
                    print("\nQuitting interactive mode for this file...")
                    if selected_ranges:
                        new_content, count = strip_comments(content, ext, selected_ranges)
                        if new_content != content:
                            path.write_bytes(new_content)
                        return rel, count, ""
                    return rel, 0, ""
                logger.warning("Invalid input. Please enter 'y', 'n', or 'q'.")
        if selected_ranges:
            new_content, count = strip_comments(content, ext, selected_ranges)
            if new_content != content:
                path.write_bytes(new_content)
            return rel, count, ""
        return rel, 0, ""
    except Exception as exc:
        return str(path), 0, str(exc)


def process_file(path: Path, base: Path):
    try:
        content = path.read_bytes()
        ext = path.suffix.lower()
        new_content, count = strip_comments(content, ext)
        if new_content != content:
            path.write_bytes(new_content)
        try:
            rel = str(path.relative_to(base))
        except ValueError:
            rel = str(path)
        return rel, count, ""
    except Exception as exc:
        return str(path), 0, str(exc)


def iter_cc_files(paths: list[Path]) -> Iterator[Path]:
    seen = set()
    for p in paths:
        if p.is_file() and p.suffix.lower() in ALL_EXTS:
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                yield p
        elif p.is_dir():
            for f in sorted(_scandir_glob(p, "*", recursive=True)):
                if f.is_file() and f.suffix.lower() in ALL_EXTS:
                    rp = f.resolve()
                    if rp not in seen:
                        seen.add(rp)
                        yield f


def _run_batch(files: list[Path], base: Path) -> tuple[int, int, int]:

    from multiprocessing import Pool

    total_comments = 0
    files_changed = 0
    errors = 0
    with Pool(processes=WORKERS) as pool:
        results = [pool.apply_async(process_file, (p, base)) for p in files]
        for res in results:
            rel, count, err = res.get()
            if err:
                errors += 1
                logger.error(f"{rel}: ERROR: {err}")
                continue
            total_comments += count
            if count > 0:
                files_changed += 1
            print(f"{rel}: {count} comment(s) removed")
    return total_comments, files_changed, errors


def _run_interactive(files: list[Path], base: Path) -> tuple[int, int, int]:
    total_comments = 0
    files_changed = 0
    errors = 0
    print(f"Interactive mode: processing {len(files)} file(s)")
    for path in files:
        rel, count, err = process_file_interactive(path, base)
        if err:
            errors += 1
            logger.error(f"\n{rel}: ERROR: {err}")
            continue
        total_comments += count
        if count > 0:
            files_changed += 1
            print(f"\n{rel}: {count} comment(s) removed")
        else:
            print(f"\n{rel}: no comments removed")
    return total_comments, files_changed, errors


def main() -> int:

    ap = argparse.ArgumentParser(description="Remove comments from C/C++ files in place (tree-sitter powered).")
    ap.add_argument(
        "paths", nargs="*", type=Path, help="Files or directories. Defaults to current directory recursively."
    )
    ap.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="Interactive mode: show each comment and ask for confirmation before removal.",
    )
    args = ap.parse_args()
    inputs = list(args.paths) if args.paths else [Path()]
    files = list(iter_cc_files(inputs))
    if not files:
        logger.error("No C/C++ files to process.")
        return 1
    base = Path.cwd()
    if args.interactive:
        total_comments, files_changed, errors = _run_interactive(files, base)
    else:
        total_comments, files_changed, errors = _run_batch(files, base)
    print(
        f"\nSummary: {files_changed}/{len(files)} file(s) changed, "
        f"{total_comments} comment(s) removed, {errors} error(s)."
    )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
