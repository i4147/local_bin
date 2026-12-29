#!/data/data/com.termux/files/usr/bin/env python

"""
Extract inline <style>/<script> from HTML files into assets/, replace
with links.
In-place.

"""

from __future__ import annotations
import argparse
import hashlib
from multiprocessing import Pool
from os.path import relpath
from pathlib import Path
import re
import sys
from typing import Any

ROOT: Path = Path(".")
ASSETS = ROOT / "assets"
CSS_DIR = ASSETS / "css"
JS_DIR = ASSETS / "js"

STYLE_RE = re.compile(r"[ \t]*<style\b[^>]*>(.*?)</style>[ \t]*\n?", re.S | re.I)
SCRIPT_RE = re.compile(r"[ \t]*<script\b(?![^>]*\bsrc=)[^>]*>(.*?)</script>[ \t]*\n?", re.S | re.I)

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
            cands = [q for q in p.rglob("*.html") if q.is_file() and ASSETS not in q.parents]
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
