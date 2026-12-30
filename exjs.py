#!/data/data/com.termux/files/usr/bin/env python

"""
Extract inline <style>/<script> from HTML files into assets/, replace
with links.
In-place.

"""

from __future__ import annotations
import argparse
from fnmatch import translate
import hashlib
import os
from os.path import relpath
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any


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


ROOT: Path = Path()
ASSETS = ROOT / "assets"
CSS_DIR = ASSETS / "css"
JS_DIR = ASSETS / "js"

STYLE_RE = re.compile(r"[ \t]*<style\b[^>]*>(.*?)</style>[ \t]*\n?", re.DOTALL | re.IGNORECASE)
SCRIPT_RE = re.compile(r"[ \t]*<script\b(?![^>]*\bsrc=)[^>]*>(.*?)</script>[ \t]*\n?", re.DOTALL | re.IGNORECASE)

seen: dict[str, Any] = {}  # hash -> relative asset path (dedupe across all files)


def asset_for(kind: str, content: str) -> Path:
    """Return path in assets/ for content, writing file only on first occurrence."""
    h = hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]
    d = CSS_DIR if kind == "css" else JS_DIR
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"extracted_{h}.{kind}"
    if h not in seen:
        if not path.exists():
            path.write_text(content, encoding="utf-8")
        seen[h] = path
    return path


def rel_link(target: Path, html_path: Path) -> str:
    """Relative link from the HTML file to the asset."""

    return Path(relpath(target, html_path.parent)).as_posix()


def process(html_path: Path) -> str:
    try:
        html = html_path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError) as e:
        return f"SKIP {html_path}: {e}"

    changed = False

    def sub_style(m: re.Match[str]) -> str:
        nonlocal changed
        content = m.group(1).strip()
        if not content:
            return m.group(0)
        changed = True
        href = rel_link(asset_for("css", content), html_path)
        return f'<link rel="stylesheet" href="{href}">\n'

    def sub_script(m: re.Match[str]) -> str:
        nonlocal changed
        content = m.group(1).strip()
        if not content:
            return m.group(0)
        changed = True
        src = rel_link(asset_for("js", content), html_path)
        return f'<script src="{src}"></script>\n'

    new = STYLE_RE.sub(sub_style, html)
    new = SCRIPT_RE.sub(sub_script, new)

    if changed:
        html_path.write_text(new, encoding="utf-8")
        return f"OK   {html_path}"
    return f"PASS {html_path}"


def collect_html_files(paths) -> list:
    """Collect *.html files from the given files/directories (directories recursively)."""
    out = []
    seen = set()
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            cands = [q for q in _scandir_glob(p, "*.html", recursive=True) if q.is_file() and ASSETS not in q.parents]
        elif p.is_file():
            cands = [p]
        else:
            print(f"warning: path not found: {p}", file=sys.stderr)
            continue
        for f in cands:
            if f.resolve() not in seen:
                seen.add(f.resolve())
                out.append(f)
    return out


def main() -> None:
    from multiprocessing import Pool

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        metavar="PATH",
        help="HTML file(s) or director(ies) to process (default: current directory, recursive)",
    )
    args = parser.parse_args()
    html_files = collect_html_files(args.paths)
    print(f"Found {len(html_files)} HTML files")
    with Pool() as pool:
        for line in pool.imap_unordered(process, html_files):
            print(line)


if __name__ == "__main__":
    raise SystemExit(main())
