#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tree_sitter_html
import tree_sitter_xml
from loguru import logger
from tree_sitter import Language, Parser

HTML_LANGUAGE = Language(tree_sitter_html.language())
XML_LANGUAGE = Language(tree_sitter_xml.language_xml())

XML_EXTENSIONS: set[str] = {".xml", ".svg", ".xsd", ".xslt", ".xsl", ".rng"}
HTML_EXTENSIONS: set[str] = {".html", ".htm"}


@dataclass(slots=True)
class Formatter:
    indent_size: int = 2

    def format(self, source: str, language: Language) -> str:
        parser = Parser(language)
        tree = parser.parse(source.encode())
        lines: list[str] = []
        self._walk(tree.root_node, source, 0, lines)
        return "\n".join(lines) + "\n"

    def _walk(self, node: Any, source: str, depth: int, lines: list[str]) -> None:
        if node.type in ("element", "xmldecl", "doctype"):
            self._format_element(node, source, depth, lines)
        elif node.type == "text":
            text = source[node.start_byte:node.end_byte]
            if text.strip():
                lines.append(" " * (depth * self.indent_size) + text.strip())
        elif node.type == "comment":
            lines.append(" " * (depth * self.indent_size) + source[node.start_byte:node.end_byte])
        else:
            for child in node.children:
                self._walk(child, source, depth, lines)

    def _format_element(self, node: Any, source: str, depth: int, lines: list[str]) -> None:
        start_tag = self._find_child(node, "start_tag")
        end_tag = self._find_child(node, "end_tag")
        indent = " " * (depth * self.indent_size)

        if start_tag:
            lines.append(indent + source[start_tag.start_byte:start_tag.end_byte])

        if end_tag:
            children = [c for c in node.children if c.type not in ("start_tag", "end_tag")]
            if children:
                for child in children:
                    self._walk(child, source, depth + 1, lines)
                lines.append(indent + source[end_tag.start_byte:end_tag.end_byte])
            else:
                lines[-1] = lines[-1].rstrip() + source[end_tag.start_byte:end_tag.end_byte]
        else:
            for child in node.children:
                if child.type not in ("start_tag",):
                    self._walk(child, source, depth, lines)

    @staticmethod
    def _find_child(node: Any, child_type: str):
        for child in node.children:
            if child.type == child_type:
                return child
        return None


def process_file(path: Path) -> None:
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        logger.error(f"Failed to read {path}: {e}")
        return

    suffix = path.suffix.lower()
    language = XML_LANGUAGE if suffix in XML_EXTENSIONS else HTML_LANGUAGE
    formatter = Formatter()
    try:
        formatted = formatter.format(source, language)
    except Exception as e:
        logger.error(f"Failed to format {path}: {e}")
        return

    if formatted != source:
        path.write_text(formatted, encoding="utf-8")
        logger.info(f"Formatted {path}")


def collect_files(paths: list[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(
                p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in HTML_EXTENSIONS | XML_EXTENSIONS)
        elif path.is_file():
            files.append(path)
    return files


def main() -> None:
    parser = argparse.ArgumentParser(description="Format HTML/XML/SVG files in-place using tree-sitter")
    parser.add_argument("paths",
                        nargs="*",
                        type=Path,
                        help="Files or directories to format (default: current directory)")
    args = parser.parse_args()

    paths = args.paths if args.paths else [Path(".")]
    files = collect_files(paths)

    if not files:
        logger.warning("No supported files found")
        sys.exit(0)

    for file in files:
        process_file(file)


if __name__ == "__main__":
    main()
