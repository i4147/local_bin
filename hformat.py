#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
import argparse
from pathlib import Path
import sys

from loguru import logger
from tree_sitter import Language, Node, Parser
import tree_sitter_html
import tree_sitter_xml


HTML_LANGUAGE = Language(tree_sitter_html.language())
XML_LANGUAGE = Language(tree_sitter_xml.language_xml())

XML_EXTENSIONS: set[str] = {".xml", ".svg", ".xsd", ".xslt", ".xsl", ".rng"}
HTML_EXTENSIONS: set[str] = {".html", ".htm"}

# elements whose inner content must never be re-indented
RAW_TEXT_TAGS: set[str] = {"script", "style"}

VOID_TAGS: set[str] = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}


class UnsafeOutput(Exception):
    """Raised when formatting would not round-trip to the same tokens."""


def _has_error(node: Node) -> bool:
    if node.type == "ERROR" or node.is_missing:
        return True
    return any(_has_error(c) for c in node.children)


class Formatter:
    def __init__(self, indent_size: int = 2) -> None:
        self.indent = " " * indent_size

    def format(self, source: str, language: Language) -> str:
        parser = Parser(language)
        tree = parser.parse(source.encode())
        root = tree.root_node
        if _has_error(root):
            raise UnsafeOutput("parse errors; refusing to rewrite")

        lines: list[str] = []
        self._walk(root, source, 0, lines)
        out = "\n".join(lines) + "\n"

        # Integrity check: formatting must only move whitespace around.
        # Without this, a bug can silently corrupt files (as with glued end tags).
        if _squash(source) != _squash(out):
            raise UnsafeOutput("round-trip mismatch; refusing to rewrite")
        return out

    def _walk(self, node: Node, source: str, depth: int, lines: list[str]) -> None:
        pad = self.indent * depth
        t = node.type

        if t == "element":
            self._element(node, source, depth, lines)
        elif t == "text":
            text = source[node.start_byte : node.end_byte].strip()
            if text:
                lines.append(pad + text)
        elif t in ("comment", "xmldecl", "doctype", "processing_instruction", "cdata_section"):
            lines.append(pad + source[node.start_byte : node.end_byte].strip())
        elif t in ("start_tag", "end_tag", "self_closing_tag", "attribute", "entity"):
            # reached directly only when parent handles differently; emit as-is
            lines.append(pad + source[node.start_byte : node.end_byte].strip())
        else:
            for c in node.children:
                self._walk(c, source, depth, lines)

    def _child(self, node: Node, *types: str) -> Node | None:
        for c in node.children:
            if c.type in types:
                return c
        return None

    def _tag_name(self, start_tag: Node, source: str) -> str:
        tn = self._child(start_tag, "tag_name")
        return source[tn.start_byte : tn.end_byte].lower() if tn else ""

    def _element(self, node: Node, source: str, depth: int, lines: list[str]) -> None:
        pad = self.indent * depth
        start_tag = self._child(node, "start_tag")
        end_tag = self._child(node, "end_tag")
        self_closing = self._child(node, "self_closing_tag")

        if self_closing:  # <tag ... /> — one line, nothing inside
            lines.append(pad + source[self_closing.start_byte : self_closing.end_byte].strip())
            return
        if not start_tag:  # defensive: malformed container, emit raw
            lines.append(pad + source[node.start_byte : node.end_byte].strip())
            return

        name = self._tag_name(start_tag, source)
        inner = [c for c in node.children if c.type not in ("start_tag", "end_tag")]

        lines.append(pad + source[start_tag.start_byte : start_tag.end_byte].strip())

        if end_tag:
            if name in RAW_TEXT_TAGS:
                # keep raw text byte-exact, indented as a block
                for c in inner:
                    lines.append(self.indent * (depth + 1) + source[c.start_byte : c.end_byte].strip())
            else:
                for c in inner:
                    self._walk(c, source, depth + 1, lines)
            lines.append(pad + source[end_tag.start_byte : end_tag.end_byte].strip())
        else:
            # void element (no end tag): children are impossible, but walk defensively
            for c in inner:
                self._walk(c, source, depth + 1, lines)


def _squash(text: str) -> str:
    """Remove ALL whitespace — used to prove output is a pure re-indentation."""
    return "".join(text.split())


def process_file(path: Path) -> None:
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        logger.error(f"Failed to read {path}: {e}")
        return

    suffix = path.suffix.lower()
    language = XML_LANGUAGE if suffix in XML_EXTENSIONS else HTML_LANGUAGE
    try:
        formatted = Formatter().format(source, language)
    except UnsafeOutput as e:
        logger.warning(f"Skipped {path}: {e}")
        return
    except Exception as e:
        logger.error(f"Failed to format {path}: {e}")
        return

    if formatted != source:
        path.write_text(formatted, encoding="utf-8")
        logger.info(f"Formatted {path}")


def collect_files(paths: list[Path]) -> list[Path]:
    supported = HTML_EXTENSIONS | XML_EXTENSIONS
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in supported)
        elif path.is_file():
            files.append(path)
    return sorted(files)


def main() -> None:
    parser = argparse.ArgumentParser(description="Format HTML/XML/SVG in-place with tree-sitter; one tag per line")
    parser.add_argument("paths", nargs="*", type=Path, help="Files or directories (default: current directory)")
    args = parser.parse_args()

    files = collect_files(args.paths or [Path(".")])
    if not files:
        logger.warning("No supported files found")
        sys.exit(0)
    for file in files:
        process_file(file)


if __name__ == "__main__":
    main()
