#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
import argparse
from fnmatch import translate
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING

from tree_sitter import Language, Node, Parser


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


try:
    import tspack
except ImportError:
    tspack = None
try:
    import tree_sitter_html
except ImportError:
    tree_sitter_html = None
try:
    import tree_sitter_xml
except ImportError:
    tree_sitter_xml = None


def _resolve_language(tspack_name: str, binding, factory_name: str) -> Language:
    """Grammar via tspack, falling back to the per-language binding."""
    if tspack is not None:
        try:
            return tspack.get_language(tspack_name)
        except LookupError:
            pass
    if binding is None:
        msg = f"No grammar source for {tspack_name}: install tspack or the per-language binding"
        raise RuntimeError(msg)
    return Language(getattr(binding, factory_name)())


HTML_LANGUAGE = _resolve_language("html", tree_sitter_html, "language")
XML_LANGUAGE = _resolve_language("xml", tree_sitter_xml, "language_xml")

XML_EXTENSIONS: set[str] = {".xml", ".svg", ".xsd", ".xslt", ".xsl", ".rng"}
HTML_EXTENSIONS: set[str] = {".html", ".htm"}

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


def _has_error(node: Node) -> bool:
    if node.type == "ERROR" or node.is_missing:
        return True
    return any(_has_error(c) for c in node.children)


class UnsafeOutput(Exception):
    pass


def _has_error(node: Node) -> bool:
    if node.type == "ERROR" or node.is_missing:
        return True
    return any(_has_error(c) for c in node.children)


def _squash(text: str) -> str:
    """Remove ALL whitespace — used to prove output is a pure re-indentation."""
    return "".join(text.split())


class Formatter:
    def __init__(self, indent_size: int = 2) -> None:
        self.indent = " " * indent_size

    def format(self, source: str, language: Language) -> str:
        raw = source.encode("utf-8")
        parser = Parser(language)
        tree = parser.parse(raw)
        root = tree.root_node

        if _has_error(root):
            msg = "parse errors; refusing to rewrite"
            raise UnsafeOutput(msg)

        lines: list[str] = []
        self._walk(root, raw, 0, lines)
        out = "\n".join(lines) + "\n"

        if _squash(source) != _squash(out):
            msg = "round-trip mismatch; refusing to rewrite"
            raise UnsafeOutput(msg)
        return out

    def _slice(self, node: Node, raw: bytes) -> str:
        return raw[node.start_byte : node.end_byte].decode("utf-8")

    def _walk(self, node: Node, raw: bytes, depth: int, lines: list[str]) -> None:
        pad = self.indent * depth
        t = node.type

        if t == "element":
            self._element(node, raw, depth, lines)
        elif t in ("text", "CharData"):
            text = self._slice(node, raw).strip()
            if text:
                lines.append(pad + text)
        elif t in (
            "comment",
            "Comment",
            "xmldecl",
            "XMLDecl",
            "doctype",
            "doctypedecl",
            "processing_instruction",
            "PI",
            "cdata_section",
            "CDSect",
            "erroneous_end_tag",
        ):
            text = self._slice(node, raw).strip()
            if text:
                lines.append(pad + text)
        elif node.child_count == 0:
            # Fallback for any leaf node (entities, references, etc.) so nothing is ever dropped
            text = self._slice(node, raw).strip()
            if text:
                lines.append(pad + text)
        else:
            for c in node.children:
                self._walk(c, raw, depth, lines)

    def _child(self, node: Node, *types: str) -> Node | None:
        for c in node.children:
            if c.type in types:
                return c
        return None

    def _tag_name(self, start_tag: Node, raw: bytes) -> str:
        tn = self._child(start_tag, "tag_name", "Name")
        return self._slice(tn, raw).lower() if tn else ""

    def _element(self, node: Node, raw: bytes, depth: int, lines: list[str]) -> None:
        pad = self.indent * depth
        start_tag = self._child(node, "start_tag", "STag")
        end_tag = self._child(node, "end_tag", "ETag")
        self_closing = self._child(node, "self_closing_tag", "EmptyElemTag")

        if self_closing:
            lines.append(pad + self._slice(self_closing, raw).strip())
            return

        if not start_tag:
            lines.append(pad + self._slice(node, raw).strip())
            return

        name = self._tag_name(start_tag, raw)
        inner = [c for c in node.children if c not in (start_tag, end_tag)]

        lines.append(pad + self._slice(start_tag, raw).strip())

        if end_tag:
            if name in RAW_TEXT_TAGS:
                for c in inner:
                    text = self._slice(c, raw).strip()
                    if text:
                        lines.append(self.indent * (depth + 1) + text)
            else:
                for c in inner:
                    self._walk(c, raw, depth + 1, lines)
            lines.append(pad + self._slice(end_tag, raw).strip())
        else:
            for c in inner:
                self._walk(c, raw, depth + 1, lines)


def process_file(path: Path) -> None:

    from loguru import logger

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
            files.extend(
                p for p in _scandir_glob(path, "*", recursive=True) if p.is_file() and p.suffix.lower() in supported
            )
        elif path.is_file():
            files.append(path)
    return sorted(files)


def _squash(text: str) -> str:
    """Remove ALL whitespace — used to prove output is a pure re-indentation."""
    return "".join(text.split())


def main() -> None:

    from loguru import logger

    parser = argparse.ArgumentParser(description="Format HTML/XML/SVG in-place with tree-sitter; one tag per line")
    parser.add_argument("paths", nargs="*", type=Path, help="Files or directories (default: current directory)")
    args = parser.parse_args()

    files = collect_files(args.paths or [Path()])
    if not files:
        logger.warning("No supported files found")
        sys.exit(0)
    for file in files:
        process_file(file)


if __name__ == "__main__":
    raise SystemExit(main())
