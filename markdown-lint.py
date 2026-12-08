#!/data/data/com.termux/files/usr/bin/env python

"""Check local Markdown links and heading anchors in a repository.

Requires Python 3.11+ and markdown-it-py:
    python -m pip install markdown-it-py

Examples:
    python doclink.py .
    python doclink.py docs/ --slug-fn mkdocs
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token


MARKDOWN_SUFFIXES: set[str] = {".md", ".markdown", ".mdown", ".mkd"}
IGNORED_DIRS: set[str] = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "site",
    "build",
    "dist",
}


@dataclass(frozen=True)
class MkDocsConfig:
    config_file: Path
    docs_dir: Path
    use_directory_urls: bool


@dataclass(frozen=True)
class Link:
    href: str
    line: int


@dataclass(frozen=True)
class Problem:
    source: Path
    line: int
    message: str


def _is_markdown(path: Path) -> bool:
    return path.suffix.lower() in MARKDOWN_SUFFIXES


def _read_mkdocs_config(root: Path) -> MkDocsConfig | None:
    """Read the small subset of MkDocs config needed here, without PyYAML."""
    config_file = next(
        (candidate for candidate in (root / "mkdocs.yml", root / "mkdocs.yaml") if candidate.is_file()),
        None,
    )
    if config_file is None:
        return None

    try:
        text = config_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None

    docs_dir_value = "docs"
    docs_dir_match = re.search(
        r"(?m)^\s*docs_dir\s*:\s*(['\"]?)([^#\r\n]*?)\1\s*(?:#.*)?$",
        text,
    )
    if docs_dir_match:
        value = docs_dir_match.group(2).strip()
        if value:
            docs_dir_value = value

    directory_urls = True
    urls_match = re.search(
        r"(?m)^\s*use_directory_urls\s*:\s*(true|false)\s*(?:#.*)?$",
        text,
        flags=re.IGNORECASE,
    )
    if urls_match:
        directory_urls = urls_match.group(1).lower() == "true"

    docs_dir = (root / docs_dir_value).resolve()
    return MkDocsConfig(
        config_file=config_file,
        docs_dir=docs_dir,
        use_directory_urls=directory_urls,
    )


def _github_slug(text: str) -> str:
    """Generate a GitHub-style heading slug.

    Lowercases text, turns whitespace into hyphens, and removes punctuation
    other than hyphens and underscores. Unicode letters and numbers remain.
    """
    text = unicodedata.normalize("NFC", text).casefold().strip()
    result: list[str] = []
    for char in text:
        if char.isspace():
            result.append("-")
        elif char in "-_":
            result.append(char)
        elif unicodedata.category(char)[0] in {"L", "N", "M"}:
            result.append(char)
        # Other punctuation and symbols are omitted.
    return "".join(result)


def _mkdocs_slug(text: str) -> str:
    """Approximate Python-Markdown's default TOC slugification.

    MkDocs' default TOC extension uses Python-Markdown-style slugs. Duplicate
    headings receive ``_1``, ``_2``, etc. This follows the common Unicode
    slugification behavior: keep word characters, spaces, and hyphens.
    """
    text = unicodedata.normalize("NFC", text).strip().lower()
    result: list[str] = []
    for char in text:
        if char.isspace():
            result.append("-")
        elif char == "-" or char == "_" or char.isalnum():
            result.append(char)
        # Python-Markdown drops punctuation and other symbols.
    return "".join(result)


def _heading_text(token: Token) -> str:
    """Extract visible heading text from an inline Markdown token."""
    pieces: list[str] = []
    for child in token.children or []:
        if child.type in {"text", "code_inline"}:
            pieces.append(child.content)
        elif child.type == "image":
            pieces.append(child.attrGet("alt") or "")
        elif child.type == "html_inline":
            # HTML tags in headings should not contribute their markup.
            pieces.append(re.sub(r"<[^>]*>", "", child.content))
    return "".join(pieces)


def _collect_links(tokens: list[Token]) -> list[Link]:
    links: list[Link] = []
    for token in tokens:
        if token.type != "inline":
            continue

        line = (token.map[0] + 1) if token.map else 1
        for child in token.children or []:
            if child.type == "link_open":
                href = child.attrGet("href")
                if href is not None:
                    links.append(Link(href=href, line=line))
    return links


def _collect_headings(
    tokens: list[Token],
    slug_fn: Any,
) -> set[str]:
    headings: set[str] = set()
    seen: dict[str, int] = {}

    for index, token in enumerate(tokens):
        if token.type != "heading_open":
            continue
        if index + 1 >= len(tokens) or tokens[index + 1].type != "inline":
            continue

        base = slug_fn(_heading_text(tokens[index + 1]))
        duplicate_number = seen.get(base, 0)
        seen[base] = duplicate_number + 1

        if duplicate_number == 0:
            headings.add(base)
        elif slug_fn is _mkdocs_slug:
            headings.add(f"{base}_{duplicate_number}")
        else:
            headings.add(f"{base}-{duplicate_number}")

    return headings


def _markdown_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for directory, dirnames, filenames in __import__("os").walk(root):
        dirnames[:] = sorted(name for name in dirnames if name not in IGNORED_DIRS)
        for filename in filenames:
            path = Path(directory) / filename
            if _is_markdown(path):
                files.append(path.resolve())
    return sorted(files)


def _inside_root(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _candidate_paths(
    source: Path,
    link_path: str,
    root: Path,
    mkdocs: MkDocsConfig | None,
) -> list[Path]:
    """Resolve a local link to plausible source Markdown paths."""
    decoded = unquote(link_path)
    if not decoded:
        return [source]

    # A leading slash is treated as repository-root-relative, so
    # /docs/guide.md resolves to <repo>/docs/guide.md.
    if decoded.startswith("/"):
        base = root / decoded.lstrip("/")
    else:
        base = source.parent / decoded

    candidates: list[Path] = []

    def add(path: Path) -> None:
        resolved = path.resolve()
        if _inside_root(resolved, root) and resolved not in candidates:
            candidates.append(resolved)

    add(base)

    if base.suffix.lower() in {".html", ".htm"} and mkdocs:
        # With use_directory_urls: false, MkDocs commonly emits guide.html
        # for docs/guide.md.
        add(mkdocs.docs_dir / (base.stem + ".md"))

    if not base.suffix:
        add(base.with_suffix(".md"))
        add(base / "index.md")
        add(base / "README.md")

        if mkdocs:
            # Also accept MkDocs site routes such as /guide/ or /guide.
            route_path = decoded.lstrip("/")
            if route_path:
                route_base = mkdocs.docs_dir / route_path.rstrip("/")
                add(route_base.with_suffix(".md"))
                add(route_base / "index.md")
                add(route_base / "README.md")

    return candidates


def _resolve_markdown_target(
    source: Path,
    link_path: str,
    root: Path,
    mkdocs: MkDocsConfig | None,
) -> tuple[Path | None, bool]:
    """Return (target, should_report_missing_target)."""
    candidates = _candidate_paths(source, link_path, root, mkdocs)

    for candidate in candidates:
        if candidate.is_file() and _is_markdown(candidate):
            return candidate, False

    decoded = unquote(link_path)
    path_suffix = Path(decoded).suffix.lower()

    # Report missing Markdown files and MkDocs HTML routes, but don't flag
    # arbitrary asset or website paths that this checker cannot map to source.
    looks_like_markdown = path_suffix in MARKDOWN_SUFFIXES
    looks_like_mkdocs_route = mkdocs is not None and path_suffix in {".html", ".htm"}
    if decoded and not path_suffix and mkdocs is not None:
        looks_like_mkdocs_route = True

    return None, looks_like_markdown or looks_like_mkdocs_route


def _parse_markdown(path: Path, parser: MarkdownIt) -> list[Token]:
    return parser.parse(path.read_text(encoding="utf-8"))


def check_repository(
    root: Path,
    slug_choice: str | None = None,
) -> tuple[list[Problem], str]:
    root = root.resolve()
    mkdocs = _read_mkdocs_config(root)

    if slug_choice == "github":
        slug_fn = _github_slug
        slug_name = "github"
    elif slug_choice == "mkdocs":
        slug_fn = _mkdocs_slug
        slug_name = "mkdocs"
    elif mkdocs:
        slug_fn = _mkdocs_slug
        slug_name = "mkdocs"
    else:
        slug_fn = _github_slug
        slug_name = "github"

    parser = MarkdownIt("commonmark")
    markdown_files = _markdown_files(root)
    headings_by_file: dict[Path, set[str]] = {}
    links_by_file: dict[Path, list[Link]] = {}
    problems: list[Problem] = []

    for path in markdown_files:
        try:
            tokens = _parse_markdown(path, parser)
        except (OSError, UnicodeError) as error:
            problems.append(Problem(path, 1, f"could not read Markdown file: {error}"))
            continue

        headings_by_file[path] = _collect_headings(tokens, slug_fn)
        links_by_file[path] = _collect_links(tokens)

    for source, links in links_by_file.items():
        for link in links:
            # External URLs, mailto:, data:, and other schemes are outside the
            # local repository link graph.
            parts = urlsplit(link.href)
            if parts.scheme or parts.netloc:
                continue

            fragment = unquote(parts.fragment)
            link_path = parts.path

            # A fragment-only link points back to the current document.
            target, report_missing = _resolve_markdown_target(source, link_path, root, mkdocs)
            if target is None:
                if report_missing:
                    problems.append(
                        Problem(
                            source,
                            link.line,
                            f"Markdown link target does not exist: {link.href}",
                        )
                    )
                continue

            if fragment:
                available = headings_by_file.get(target)
                if available is None:
                    continue

                # GitHub and MkDocs heading IDs are normally lowercase; use
                # case-insensitive matching to accept differently-cased links.
                normalized_fragment = fragment.casefold()
                normalized_headings = {heading.casefold() for heading in available}
                if normalized_fragment not in normalized_headings:
                    relative_target = target.relative_to(root).as_posix()
                    problems.append(
                        Problem(
                            source,
                            link.line,
                            f"heading anchor #{fragment} not found in {relative_target}",
                        )
                    )

    return problems, slug_name


def main(argv: list[str] | None = None) -> int:
    arg_parser = argparse.ArgumentParser(description="Check local Markdown links and heading anchors.")
    arg_parser.add_argument(
        "root",
        nargs="?",
        default=".",
        help="repository or documentation directory to scan (default: current directory)",
    )
    arg_parser.add_argument(
        "-s",
        "--slug-fn",
        choices=("github", "mkdocs"),
        help="override slug algorithm; otherwise detect mkdocs.yml/mkdocs.yaml",
    )
    args = arg_parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"doclink: not a directory: {root}", file=sys.stderr)
        return 2

    problems, slug_name = check_repository(root, args.slug_fn)
    for problem in problems:
        try:
            display_path = problem.source.relative_to(root).as_posix()
        except ValueError:
            display_path = str(problem.source)
        print(f"{display_path}:{problem.line}: {problem.message}")

    if problems:
        print(
            f"doclink: {len(problems)} problem(s) found (slug algorithm: {slug_name})",
            file=sys.stderr,
        )
        return 1

    print(f"doclink: no problems found (slug algorithm: {slug_name})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
