#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: hformat.py, a tree-sitter based in-place formatter that
rewrites HTML/XML/SVG files with one tag per line and deterministic indentation.

PURPOSE & SCOPE
- Single-file Termux/Linux CLI (first line is the env-python shebang pointing at
  /data/data/com.termux/files/usr/bin/env). It parses each file with tree-sitter (HTML
  or XML grammar), pretty-prints the document with a fixed indent, and writes it back
  only when the output differs -- and only when the squashed (whitespace-free) text of
  input and output match, proving the rewrite is a pure re-indentation.
- Third-party deps: tree_sitter (Language, Node, Parser imported at module level);
  optional, individually guarded imports (try/except ImportError setting the name to
  None) for tspack, tree_sitter_html and tree_sitter_xml; loguru is imported lazily
  inside process_file() and main() for logging.
- Grammars are resolved at import time into module constants: HTML_LANGUAGE and
  XML_LANGUAGE (import fails with RuntimeError when no grammar source is available).

SHARED GLOB HELPER
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  drop-in replacement for Path.glob()/Path.rglob() that walks the tree with os.scandir
  (entries classified from directory data, no extra stat() calls); pathlib pattern
  semantics: *, ?, [...] and whole-component ** wildcards; dotfiles are matched; **
  never descends into symlinked directories; recursive=True prepends a ** component
  (rglob behavior); raises NotImplementedError if the pattern starts with "/", ValueError
  for an empty non-recursive pattern or for ** embedded in a larger component; ".." parts
  are traversed literally, never pattern-matched; yields nothing when root is not a
  directory; de-duplicates (keeping first occurrence) when two ** components occur.

PUBLIC INTERFACE
- _resolve_language(tspack_name: str, binding, factory_name: str) -> Language: when the
  tspack module imported, try tspack.get_language(tspack_name) (LookupError falls
  through); when the per-language binding module is None raise RuntimeError(f"No grammar
  source for {tspack_name}: install tspack or the per-language binding"); otherwise
  return Language(getattr(binding, factory_name)()).
- Module constants: HTML_LANGUAGE = _resolve_language("html", tree_sitter_html,
  "language"); XML_LANGUAGE = _resolve_language("xml", tree_sitter_xml,
  "language_xml"); XML_EXTENSIONS: set[str] = {".xml", ".svg", ".xsd", ".xslt", ".xsl",
  ".rng"}; HTML_EXTENSIONS: set[str] = {".html", ".htm"}; RAW_TEXT_TAGS: set[str] =
  {"script", "style"}; VOID_TAGS: set[str] = {"area", "base", "br", "col", "embed",
  "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"} (VOID_TAGS
  is defined but not consulted by the algorithm; self-closing tags are detected from the
  parse tree instead).
- _has_error(node: Node) -> bool: True when node.type == "ERROR" or node.is_missing, or
  recursively when any child has an error.
- class UnsafeOutput(Exception): raised when a rewrite would be unsafe.
- _squash(text: str) -> str: "".join(text.split()) -- removes all whitespace.
- class Formatter with:
  - __init__(self, indent_size: int = 2) -> None: self.indent = " " * indent_size.
  - format(self, source: str, language: Language) -> str: encode utf-8, parse with
    Parser(language); on any parse error (via _has_error on the root) raise
    UnsafeOutput("parse errors; refusing to rewrite"); walk the root into a line list,
    join with "\n" plus a trailing "\n"; when _squash(source) != _squash(out) raise
    UnsafeOutput("round-trip mismatch; refusing to rewrite"); else return out.
  - _slice(self, node: Node, raw: bytes) -> str: decode raw[node.start_byte :
    node.end_byte] as utf-8.
  - _walk(self, node, raw, depth, lines): pad = indent * depth. Node dispatch by type:
    "element" delegates to _element; "text"/"CharData" emit the stripped slice at pad
    when non-empty; the comment/declaration family ("comment", "Comment", "xmldecl",
    "XMLDecl", "doctype", "doctypedecl", "processing_instruction", "PI", "cdata_section",
    "CDSect", "erroneous_end_tag") emits the stripped slice at pad when non-empty; any
    other leaf (child_count == 0) emits its stripped slice when non-empty (fallback so
    nothing is ever dropped); other nodes recurse into children at the same depth.
  - _child(self, node: Node, *types: str) -> Node | None: first child whose type is in
    *types*.
  - _tag_name(self, start_tag: Node, raw: bytes) -> str: slice of the first
    "tag_name"/"Name" child, lowercased; "" when absent.
  - _element(self, node, raw, depth, lines): find start_tag ("start_tag"/"STag"),
    end_tag ("end_tag"/"ETag") and self_closing ("self_closing_tag"/"EmptyElemTag")
    children; a self-closing tag emits its own stripped slice on one line and returns;
    an element without a start tag emits its whole stripped slice; otherwise emit the
    start tag line, then the inner children (all children except the tag nodes):
    when an end tag exists and the lowercased tag name is in RAW_TEXT_TAGS, inner
    children are emitted verbatim (stripped slice) at depth + 1 without further
    walking; otherwise inner children are walked at depth + 1; finally emit the end tag
    line at pad when present, and when no end tag exists just walk inner at depth + 1.
- process_file(path: Path) -> None: read utf-8 (OSError/UnicodeDecodeError ->
  logger.error(f"Failed to read {path}: {e}") and return); pick XML_LANGUAGE when the
  lowercased suffix is in XML_EXTENSIONS else HTML_LANGUAGE; format with Formatter();
  UnsafeOutput -> logger.warning(f"Skipped {path}: {e}"); other Exception ->
  logger.error(f"Failed to format {path}: {e}"); when the formatted text differs, write
  it back with encoding="utf-8" and logger.info(f"Formatted {path}").
- collect_files(paths: list[Path]) -> list[Path]: supported = HTML_EXTENSIONS union
  XML_EXTENSIONS; directories contribute every file from _scandir_glob(path, "*",
  recursive=True) with a supported lowercased suffix; plain files are appended as-is;
  result sorted; nonexistent paths are silently ignored.
- main() -> None: lazy loguru import; argparse(description="Format HTML/XML/SVG
  in-place with tree-sitter; one tag per line") with positional paths (nargs="*",
  type=Path, help "Files or directories (default: current directory)"); default input
  [Path()]; no files -> logger.warning("No supported files found") and sys.exit(0);
  otherwise run process_file on each.

ENTRY POINT
- Standard guard: if __name__ == "__main__": raise SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Safety model: the formatter never guesses -- a rewrite is emitted only when the parse
  tree is error-free AND the whitespace-squashed input equals the squashed output, so
  the transformation is provably limited to whitespace.
- Language selection is purely suffix-based (XML grammar for .xml/.svg/.xsd/.xslt/
  .xsl/.rng, HTML grammar otherwise).
- Grammar loading prefers the tspack aggregator and degrades to per-language binding
  packages; a missing binding surfaces as RuntimeError at import.

EDGE CASES & ERROR HANDLING
- Parse errors and round-trip mismatches skip the file with a warning instead of
  corrupting it; unexpected exceptions log an error and the run continues.
- Script/style contents are treated as opaque text (emitted verbatim, merely indented),
  never re-walked as markup.
- Self-closing tags and missing end tags (HTML void elements) stay on one line / are
  handled without inventing closers.
- Leaf nodes of unknown type (entities, references) are emitted rather than dropped.
- Files are written only when the formatted output actually differs from the source.

NON-FUNCTIONAL
- In-place, non-atomic writes (write_text) only on changed files; deterministic output
  (fixed two-space indent, one tag per line); loguru for logging with default sink
  (stderr); no config beyond the CLI positional paths."""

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
