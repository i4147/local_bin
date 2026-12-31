#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: build_stdlib_docs.py, a CLI that renders
the current interpreter's standard library modules with pydoc into one
styled single-file HTML document, optionally converting it to PDF via
weasyprint, xhtml2pdf, or pdfkit.

PURPOSE & SCOPE
- Single-file documentation generator (Linux/Termux, Python 3.11+);
  imports stdlib modules of the running interpreter at render time;
  third-party only for the PDF step; loguru for logging setup.

FUNCTIONAL REQUIREMENTS
- CLI: description is the module docstring (__doc__) with
  RawDescriptionHelpFormatter; '-p/--pdf' store_true help "Also generate
  a PDF version."; '-o/--output' default "stdlib.html" help "Output HTML
  path (default: stdlib.html).".
- Module discovery: prefer sys.stdlib_module_names; otherwise scan
  sysconfig.get_paths()["stdlib"] for *.py stems and package directories
  containing __init__.py; drop names starting with "_" and BLACKLIST
  members; return a sorted set.
- BLACKLIST (exactly): antigravity, this, __hello__, __phello__, idlelib,
  turtle, turtledemo, tkinter, test, test.support, unittest.test,
  ensurepip, venv, lib2to3.
- Rendering: import each module (importlib) and render
  pydoc.html.docmodule(module); any BaseException during import or render
  yields None and the module is omitted.
- Progress on stderr: "Python {version}: {N} stdlib modules to render.";
  "  [{i}/{N}] {name}" for every 25th module and the last one; "Rendered
  {M} modules. Writing HTML...".
- HTML document, lines joined with "\n": "<!DOCTYPE html>"; '<html
  lang="en"><head><meta charset="utf-8">'; "<title>Python {version}
  Standard Library</title>" (version = sys.version.split()[0]); a <style>
  element containing exactly, in order: body{font-family:system-ui,
  sans-serif;max-width:1000px;margin:2em auto;padding:0 1em;line-height:
  1.4;} h1{border-bottom:2px solid #333;} .module{margin-top:2.5em;
  border-top:1px solid #ccc;padding-top:1em;} pre{background:#f4f4f4;
  padding:.6em;overflow-x:auto;} .toc{columns:3;column-gap:2em;} .toc ul{
  padding-left:1.2em;margin:.3em 0;} .toc a{text-decoration:none;
  color:#0b5fbf;} a{color:#0b5fbf;} dt{font-family:monospace;} (wraps here
  are spec artifacts; emit each rule unbroken); "</head><body>"; "<h1>
  Python {version} Standard Library</h1>"; "<p>Generated {generated} on
  {sys.platform} &mdash; {M} modules.</p>" with generated =
  datetime.now().isoformat(timespec="seconds"); '<h2 id="toc">Index</h2>
  <div class="toc"><ul>' with one '<li><a href="#mod-{name}">{name}</a>
  </li>' per module; then one '<div class="module" id="mod-{name}">{body}
  </div>' per module; "</body></html>".
- Output: write HTML (UTF-8) to Path(args.output).resolve(); print "Wrote
  {path} ({size/1024:.1f} KB)". With -p: pdf path = html path with suffix
  ".pdf"; print "Generating PDF..." to stderr; success prints "Wrote
  {pdf} ({size/1024:.1f} KB) via {backend}"; when no backend works, print
  to stderr "PDF generation requires one of: weasyprint, xhtml2pdf, or
  pdfkit(+wkhtmltopdf).\nInstall with e.g.:  pip install weasyprint" and
  exit 1.

PUBLIC INTERFACE
- BLACKLIST: set[str] as above.
- get_module_names() -> sorted list[str] of public stdlib top-level names.
- render_module(name: str) -> str | None: pydoc HTML body or None.
- build_html(sections: Sequence[tuple[str, str]]) -> str: assemble the
  document from (name, body) pairs (Sequence from collections.abc under
  TYPE_CHECKING).
- html_to_pdf(html_path: Path, pdf_path: Path) -> str | None: import
  pdfkit, weasyprint.HTML and xhtml2pdf.pisa at function entry, then try
  weasyprint (HTML(filename=...).write_pdf), then xhtml2pdf
  (pisa.CreatePDF with html opened "rb" and pdf "wb"; result.err truthy ->
  None), then pdfkit.from_file; each attempt guarded by except ImportError
  (pdfkit additionally OSError); return the winning backend name or None.
  The entry imports mean a missing library raises ImportError to the
  caller rather than falling through.
- main() -> None: CLI driver; guard raises SystemExit(main()).
- Module level: logger.remove(); logger.add(sys.stderr, level=
  os.environ.get("LOGURU_LEVEL", "INFO"), format "<green>{time:HH:mm:ss}
  </green> | <level>{level: <8}</level> | <level>{message}</level>").

ARCHITECTURE & ALGORITHMS
- importlib and pydoc are imported inside render_module; rendering is
  sequential and import-driven (module import side effects accepted).
- Must use: argparse, sysconfig, pydoc, importlib, datetime, pathlib,
  sys, os, loguru.

EDGE CASES & ERROR HANDLING
- Modules that fail to import or render are silently skipped;
  interpreters without sys.stdlib_module_names use the directory-scan
  fallback; on PDF failure the HTML is still written, exit 1 with hint.

NON-FUNCTIONAL
- Deterministic module order (sorted names); self-contained document
  (inline CSS, no external assets).
- Shebang '#!/data/data/com.termux/files/usr/bin/env python'."""

from __future__ import annotations
import argparse
from datetime import datetime
import os
from pathlib import Path
import sys
import sysconfig
from typing import TYPE_CHECKING

from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Sequence


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

BLACKLIST: set[str] = {
    "antigravity",
    "this",
    "__hello__",
    "__phello__",
    "idlelib",
    "turtle",
    "turtledemo",
    "tkinter",
    "test",
    "test.support",
    "unittest.test",
    "ensurepip",
    "venv",
    "lib2to3",
}


def get_module_names():
    """Return sorted, public stdlib top-level module names."""
    if hasattr(sys, "stdlib_module_names"):
        names = list(sys.stdlib_module_names)
    else:
        names = []
        stdlib = Path(sysconfig.get_paths()["stdlib"])
        for full in stdlib.iterdir():
            if full.suffix == ".py":
                names.append(full.stem)
            elif full.is_dir() and (full / "__init__.py").exists():
                names.append(full.name)
    return sorted({n for n in names if not n.startswith("_") and n not in BLACKLIST})


def render_module(name: str) -> str | None:
    """Import a module and return its pydoc HTML body, or None on failure."""
    import importlib
    import pydoc

    try:
        module = importlib.import_module(name)
    except BaseException:
        return None
    try:
        body = pydoc.html.docmodule(module)
    except BaseException:
        return None
    return body or None


def build_html(sections: Sequence[tuple[str, str]]) -> str:
    """Build html."""
    version = sys.version.split()[0]
    generated = datetime.now().isoformat(timespec="seconds")
    out = []
    out.append("<!DOCTYPE html>")
    out.append('<html lang="en"><head><meta charset="utf-8">')
    out.append(f"<title>Python {version} Standard Library</title>")
    out.append(
        "<style>"
        "body{font-family:system-ui,sans-serif;max-width:1000px;"
        "margin:2em auto;padding:0 1em;line-height:1.4;}"
        "h1{border-bottom:2px solid #333;}"
        ".module{margin-top:2.5em;border-top:1px solid #ccc;padding-top:1em;}"
        "pre{background:#f4f4f4;padding:.6em;overflow-x:auto;}"
        ".toc{columns:3;column-gap:2em;}"
        ".toc ul{padding-left:1.2em;margin:.3em 0;}"
        ".toc a{text-decoration:none;color:#0b5fbf;}"
        "a{color:#0b5fbf;}"
        "dt{font-family:monospace;}"
        "</style>"
    )
    out.append("</head><body>")
    out.append(f"<h1>Python {version} Standard Library</h1>")
    out.append(f"<p>Generated {generated} on {sys.platform} &mdash; {len(sections)} modules.</p>")
    out.append('<h2 id="toc">Index</h2><div class="toc"><ul>')
    for name, _ in sections:
        out.append(f'<li><a href="#mod-{name}">{name}</a></li>')
    out.append("</ul></div>")
    for name, body in sections:
        out.append(f'<div class="module" id="mod-{name}">{body}</div>')
    out.append("</body></html>")
    return "\n".join(out)


def html_to_pdf(html_path: Path, pdf_path: Path) -> str | None:
    """Try several backends; return the backend name on success, else None."""
    import pdfkit
    from weasyprint import HTML
    from xhtml2pdf import pisa

    try:
        HTML(filename=html_path).write_pdf(pdf_path)
        return "weasyprint"
    except ImportError:
        pass
    try:
        with open(html_path, "rb") as src, open(pdf_path, "wb") as dst:
            result = pisa.CreatePDF(src, dest=dst)
        if result.err:
            return None
        return "xhtml2pdf"
    except ImportError:
        pass
    try:
        pdfkit.from_file(html_path, pdf_path)
        return "pdfkit"
    except (ImportError, OSError):
        pass
    return None


def main() -> None:
    """Run the command-line interface."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-p", "--pdf", action="store_true", help="Also generate a PDF version.")
    parser.add_argument("-o", "--output", default="stdlib.html", help="Output HTML path (default: stdlib.html).")
    args = parser.parse_args()
    version = sys.version.split()[0]
    names = get_module_names()
    print(f"Python {version}: {len(names)} stdlib modules to render.", file=sys.stderr)
    sections = []
    for i, name in enumerate(names, 1):
        if i % 25 == 0 or i == len(names):
            print(f"  [{i}/{len(names)}] {name}", file=sys.stderr)
        body = render_module(name)
        if body:
            sections.append((name, body))
    print(f"Rendered {len(sections)} modules. Writing HTML...", file=sys.stderr)
    html = build_html(sections)
    out_path = Path(args.output).resolve()
    out_path.write_text(html, encoding="utf-8")
    print(f"Wrote {out_path} ({out_path.stat().st_size / 1024:.1f} KB)")
    if args.pdf:
        pdf_path = out_path.with_suffix(".pdf")
        print("Generating PDF...", file=sys.stderr)
        backend = html_to_pdf(out_path, pdf_path)
        if backend:
            print(f"Wrote {pdf_path} ({pdf_path.stat().st_size / 1024:.1f} KB) via {backend}")
        else:
            print(
                "PDF generation requires one of: weasyprint, xhtml2pdf, or "
                "pdfkit(+wkhtmltopdf).\n"
                "Install with e.g.:  pip install weasyprint",
                file=sys.stderr,
            )
            sys.exit(1)


if __name__ == "__main__":
    raise SystemExit(main())
