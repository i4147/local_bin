#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from docutils.core import publish_parts
from html_to_markdown import markdownify

from dh import atomic_write, get_files, mpf

if TYPE_CHECKING:
    from collections.abc import Sequence


def rst_to_html(content: str) -> str:
    """Convert reStructuredText source to an HTML body fragment."""
    parts = publish_parts(
        source=content,
        writer_name="html",
        settings_overrides={
            "initial_header_level": 2,
            "warning_stream": None,  # suppress stderr warnings
            "report_level": 5,       # silence everything below level 5
        },
    )
    return parts["html_body"]


def process_file(path: str | Path) -> None:
    """Convert one .rst file to .md and remove the original."""
    path = Path(path)
    content = path.read_text(encoding="utf-8")
    html_content = rst_to_html(content)
    md_content = markdownify(html_content)
    md_path = path.with_suffix(".md")
    atomic_write(md_path, md_content, encoding="utf-8")
    path.unlink()


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args:
        files = [Path(p) for p in args if p.endswith(".rst")]
    else:
        files = sorted(get_files(Path.cwd(), ext=[".rst"]))

    if not files:
        print("No .rst files found.", file=sys.stderr)
        return 1

    if len(files) == 1:
        process_file(files[0])
    else:
        mpf(process_file, files)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
