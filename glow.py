#!/data/data/com.termux/files/usr/bin/env python

"""
Render Markdown in your terminal, page through it, and convert between
Markdown and HTML.
No subprocess / os.system is used.

"""

from __future__ import annotations
import argparse
import contextlib
from dataclasses import dataclass
from enum import IntEnum
from fnmatch import translate
import glob
import html
import html.parser
import importlib.metadata
import importlib.util
import io
import os
from pathlib import Path
import platform
import re
import select
import shutil
from string import Template
import sys
from typing import TYPE_CHECKING, Any, Final, Literal, NoReturn, TypeAlias
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from bs4 import BeautifulSoup, Comment, Doctype, NavigableString, Tag
from dh import atomic_write


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence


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
    from loguru import logger
except ImportError as _exc:
    sys.stderr.write(
        "glow.py: 'loguru' is required. Install dependencies with:\n"
        "  pip install loguru rich markdown-it-py markdownify beautifulsoup4 "
        "linkify-it-py pygments\n"
        "or run with:  uv run glow.py --help\n"
    )
    raise SystemExit(3) from _exc

if sys.platform != "win32":
    import termios
    import tty
else:
    termios = None
    tty = None

ColorMode: TypeAlias = Literal["auto", "always", "never"]
ThemeName: TypeAlias = Literal["dark", "light", "mono"]
BackendName: TypeAlias = Literal["auto", "rich", "builtin"]
ConvertMode: TypeAlias = Literal["render", "to-html", "to-markdown"]
InputFormat: TypeAlias = Literal["auto", "markdown", "html"]
DocFormat: TypeAlias = Literal["markdown", "html"]
Align: TypeAlias = Literal["left", "center", "right", "none"]
SgrCodes: TypeAlias = tuple[str, ...]


class ExitCode(IntEnum):
    "Enumerate the supported ExitCode values."

    OK = 0
    ERROR = 1
    USAGE = 2
    DEPENDENCY = 3
    INTERRUPTED = 130


APP_NAME: Final = "glow.py"
VERSION: Final = "1.0.0"
DEFAULT_WIDTH: Final = 80
MIN_WIDTH: Final = 20
MAX_WIDTH: Final = 1000
DEFAULT_TIMEOUT: Final = 15.0
DEFAULT_MAX_BYTES: Final = 25 * 1024 * 1024
HTML_EXTS: Final = frozenset({".html", ".htm", ".xhtml", ".shtml"})
DOC_EXTS: Final = frozenset({".md", ".markdown", ".mdown", ".mkd", ".mdx", ".txt", ".html", ".htm", ".xhtml"})

ANSI_RE: Final = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]" r"|\x1b\][^\x07]*(?:\x07|\x1b\\)" r"|\x1b[@-Z\\-_]")
TAG_RE: Final = re.compile(r"<[^>]*>")
RESET: Final = "\x1b[0m"

CSS: Final = """
:root { color-scheme: light dark; --fg:#1f2328; --bg:#ffffff; --muted:#59636e;
        --border:#d1d9e0; --accent:#0969da; --code:#f6f8fa; }
@media (prefers-color-scheme: dark) {
  :root { --fg:#e6edf3; --bg:#0d1117; --muted:#9198a1; --border:#3d444d;
          --accent:#4493f8; --code:#161b22; }
}
* { box-sizing: border-box; }
body { margin:0; padding:2rem 1rem 6rem; background:var(--bg); color:var(--fg);
       font:16px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,
       "Noto Sans",sans-serif; }
main { max-width: 52rem; margin:0 auto; }
a { color:var(--accent); text-decoration:none; } a:hover { text-decoration:underline; }
h1,h2,h3,h4,h5,h6 { line-height:1.25; margin:1.8em 0 .6em; font-weight:650; }
h1 { font-size:2em; border-bottom:1px solid var(--border); padding-bottom:.3em; }
h2 { font-size:1.5em; border-bottom:1px solid var(--border); padding-bottom:.3em; }
p,ul,ol,blockquote,table,pre { margin:0 0 1em; }
blockquote { margin-left:0; padding:.2em 1em; color:var(--muted);
             border-left:.25em solid var(--border); }
code,pre { font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
           font-size:.9em; background:var(--code); border-radius:6px; }
code { padding:.15em .35em; }
pre { padding:1em; overflow:auto; border:1px solid var(--border); }
pre code { padding:0; background:none; }
table { border-collapse:collapse; width:100%; display:block; overflow:auto; }
th,td { border:1px solid var(--border); padding:.5em .75em; text-align:left; }
th { background:var(--code); font-weight:650; }
img { max-width:100%; height:auto; }
hr { border:0; border-top:1px solid var(--border); margin:2em 0; }
input[type=checkbox] { margin-right:.4em; }
li>ul,li>ol { margin:.25em 0 .25em 1.2em; }
.doc-source { color:var(--muted); font-size:.85em; border-bottom:1px dashed
              var(--border); padding-bottom:.4em; margin-bottom:2em; }
.doc-separator { margin:4em 0; opacity:.4; }
footer { max-width:52rem; margin:4em auto 0; color:var(--muted); font-size:.8em;
         border-top:1px solid var(--border); padding-top:1em; }
"""

HTML_TEMPLATE: Final = Template("""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="glow.py $version">
<title>$title</title>
<style>$css</style>
</head>
<body>
<main>
$body
</main>
<footer>Generated by glow.py $version &middot; no external assets.</footer>
</body>
</html>
""")

PAGER_HELP: Final[str] = """glow.py pager -- keyboard reference

  q  Esc  Ctrl-C   quit
  Space  f  PageDown   next page        b  Ctrl-B  PageUp   previous page
  j  Down  Ctrl-N     next line        k  Up    Ctrl-P    previous line
  d  Ctrl-D           half page down   u  Ctrl-U          half page up
  g  Home             go to top        G  End            go to bottom
  /                  search (case-insensitive)
  n                  next search match (or next page when no search)
  N                  previous search match
  :                  go to line number
  h  ?               this help screen  r  Ctrl-L          redraw

  Press any key to return to the document.
"""


class GlowError(Exception):
    "Signal an error raised by this module."


class UsageError(GlowError):
    """Signal an error raised by this module."""


class InputError(GlowError):
    """Signal an error raised by this module."""


class DependencyError(GlowError):
    """Signal an error raised by this module."""


class ConversionError(GlowError):
    """Signal an error raised by this module."""


@dataclass(slots=True, frozen=True)
class Options:
    "Store sources, pager, convert, input_format, output and related state."

    sources: tuple[str, ...]
    pager: bool
    convert: ConvertMode
    input_format: InputFormat
    output: Path | None
    standalone: bool
    title: str | None
    width: int
    no_wrap: bool
    color: ColorMode
    theme: ThemeName
    backend: BackendName
    encoding: str
    timeout: float
    max_bytes: int
    allow_html: bool
    show_links: bool
    raw_html: bool
    log_file: Path | None
    verbose: bool
    doctor: bool

    @property
    def writes_to_file(self) -> bool:
        """Return the writes to file."""
        return self.output is not None and str(self.output) != "-"

    @property
    def log_colorize(self) -> bool:
        """Return the log colorize."""
        if self.color == "always":
            return True
        if self.color == "never":
            return False
        if os.environ.get("NO_COLOR") is not None:
            return False
        return sys.stderr.isatty()


@dataclass(slots=True, frozen=True)
class Dependency:
    "Store distribution, import_name, purpose, required."

    distribution: str
    import_name: str
    purpose: str
    required: bool


DEPENDENCIES: Final[tuple[Dependency, ...]] = (
    Dependency("loguru", "loguru", "error logging", True),
    Dependency("rich", "rich", "primary terminal Markdown renderer", False),
    Dependency("markdown-it-py", "markdown_it", "CommonMark -> HTML backend", False),
    Dependency("linkify-it-py", "linkify_it", "autolinks in HTML output", False),
    Dependency("markdownify", "markdownify", "HTML -> Markdown backend", False),
    Dependency("beautifulsoup4", "bs4", "HTML cleaning / fallback converter", False),
    Dependency("pygments", "pygments", "code-block highlighting in rich", False),
)


def has_module(name: str) -> bool:
    "Return whether module."
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def module_version(distribution: str) -> str:

    with contextlib.suppress(importlib.metadata.PackageNotFoundError):
        return importlib.metadata.version(distribution)
    return "-"


def resolve_backend(opts: Options) -> Literal["rich", "builtin"]:
    "Resolve backend."
    if opts.backend == "builtin":
        return "builtin"
    if has_module("rich"):
        return "rich"
    if opts.backend == "rich":
        logger.warning("rich is not installed; using the builtin renderer")
    return "builtin"


def char_width(ch: str) -> int:

    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1


def strip_ansi(text: str) -> str:
    "Strip ansi."
    return ANSI_RE.sub("", text)


def visible_len(text: str) -> int:
    return sum(char_width(ch) for ch in strip_ansi(text))


def truncate_ansi(text: str, width: int) -> str:
    """Truncate ansi."""
    if visible_len(text) <= width:
        return text
    out: list[str] = []
    used = 0
    i = 0
    n = len(text)
    while i < n and used < width:
        m = ANSI_RE.match(text, i)
        if m:
            out.append(m.group(0))
            i = m.end()
            continue
        w = char_width(text[i])
        if used + w > width:
            break
        out.append(text[i])
        used += w
        i += 1
    out.append(RESET)
    return "".join(out)


def pad_ansi(text: str, width: int) -> str:
    """Pad ansi."""
    missing = width - visible_len(text)
    if missing <= 0:
        return truncate_ansi(text, width)
    pad = " " * missing
    if text.endswith(RESET):
        return text[: -len(RESET)] + pad + RESET
    return text + pad


def ansi(codes: SgrCodes, text: str, *, enabled: bool = True) -> str:
    if not enabled or not codes:
        return text
    return f"\x1b[0m\x1b[{';'.join(codes)}m{text}\x1b[0m"


@dataclass(slots=True, frozen=True)
class Palette:
    "Store h1, h2, heading, code_fg, code_bg and related state."

    h1: str
    h2: str
    heading: str
    code_fg: str
    code_bg: str
    link: str
    quote: str
    bullet: str
    rule: str
    table: str
    image: str
    strike: str
    dim: str


DARK_PALETTE: Final = Palette(
    h1="38;5;111",
    h2="38;5;114",
    heading="38;5;183",
    code_fg="38;5;147",
    code_bg="48;5;236",
    link="38;5;110",
    quote="38;5;244",
    bullet="38;5;215",
    rule="38;5;240",
    table="38;5;109",
    image="38;5;176",
    strike="38;5;244",
    dim="38;5;244",
)
LIGHT_PALETTE: Final = Palette(
    h1="38;5;19",
    h2="38;5;22",
    heading="38;5;54",
    code_fg="38;5;52",
    code_bg="48;5;254",
    link="38;5;25",
    quote="38;5;242",
    bullet="38;5;94",
    rule="38;5;247",
    table="38;5;24",
    image="38;5;90",
    strike="38;5;242",
    dim="38;5;242",
)
MONO_PALETTE: Final = Palette("", "", "", "", "", "", "", "", "", "", "", "", "")


def get_palette(theme: ThemeName) -> Palette:
    "Return palette."
    return {"dark": DARK_PALETTE, "light": LIGHT_PALETTE, "mono": MONO_PALETTE}[theme]


def resolve_color(opts: Options) -> bool:
    "Resolve color."
    if opts.color == "always":
        return True
    if opts.color == "never":
        return False
    if os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("TERM", "").lower() == "dumb":
        return False
    if opts.writes_to_file:
        return False
    return sys.stdout.isatty()


def resolve_width(opts: Options, text: str | None = None) -> int:
    "Resolve width."

    if opts.width:
        return max(MIN_WIDTH, min(MAX_WIDTH, opts.width))
    terminal = shutil.get_terminal_size((DEFAULT_WIDTH, 24)).columns
    if opts.no_wrap and text:
        longest = max((visible_len(line) for line in text.splitlines()), default=0)
        terminal = max(terminal, longest + 2)
    return max(MIN_WIDTH, min(MAX_WIDTH, terminal))


def clamp_width(value: int) -> int:
    """Clamp width."""
    return max(MIN_WIDTH, min(MAX_WIDTH, value))


def bootstrap_logging() -> None:
    logger.remove()
    logger.add(
        sys.stderr,
        level="WARNING",
        colorize=sys.stderr.isatty(),
        format="<level>{level: <8}</level> | <level>{message}</level>",
    )


def configure_logging(opts: Options) -> None:
    "Configure logging."

    logger.remove()
    level = "DEBUG" if opts.verbose else "WARNING"
    logger.add(
        sys.stderr,
        level=level,
        colorize=opts.log_colorize,
        format=("<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>"),
    )
    if opts.log_file is not None:
        try:
            opts.log_file.parent.mkdir(parents=True, exist_ok=True)
            logger.add(
                str(opts.log_file),
                level="DEBUG",
                rotation="5 MB",
                retention=3,
                encoding="utf-8",
                format=("{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{function}:{line} | {message}"),
            )
        except OSError as exc:
            msg = f"cannot open log file {opts.log_file}: {exc}"
            raise InputError(msg) from exc
    logger.debug("glow.py {} on Python {}", VERSION, platform.python_version())


@dataclass(slots=True, frozen=True)
class Text:
    "Store text."

    text: str


@dataclass(slots=True, frozen=True)
class CodeSpan:
    "Store text."

    text: str


@dataclass(slots=True, frozen=True)
class Strong:
    "Store body."

    body: tuple[InlineNode, ...]


@dataclass(slots=True, frozen=True)
class Emph:
    "Store body."

    body: tuple[InlineNode, ...]


@dataclass(slots=True, frozen=True)
class Strike:
    "Store body."

    body: tuple[InlineNode, ...]


@dataclass(slots=True, frozen=True)
class Link:
    "Store body, href, title."

    body: tuple[InlineNode, ...]
    href: str
    title: str | None = None


@dataclass(slots=True, frozen=True)
class Image:
    "Store alt, src, title."

    alt: str
    src: str
    title: str | None = None


@dataclass(slots=True, frozen=True)
class SoftBreak:
    pass


@dataclass(slots=True, frozen=True)
class HardBreak:
    pass


@dataclass(slots=True, frozen=True)
class RawHtml:
    "Store html."

    html: str


InlineNode: TypeAlias = Text | CodeSpan | Strong | Emph | Strike | Link | Image | SoftBreak | HardBreak | RawHtml


@dataclass(slots=True, frozen=True)
class Heading:
    "Store level, body."

    level: int
    body: tuple[InlineNode, ...]


@dataclass(slots=True, frozen=True)
class Paragraph:
    "Store body."

    body: tuple[InlineNode, ...]


@dataclass(slots=True, frozen=True)
class CodeBlock:
    "Store language, code."

    language: str
    code: str


@dataclass(slots=True, frozen=True)
class QuoteBlock:
    "Store blocks."

    blocks: tuple[Block, ...]


@dataclass(slots=True, frozen=True)
class ListItem:
    "Store marker, checked, blocks."

    marker: str
    checked: bool | None
    blocks: tuple[Block, ...]


@dataclass(slots=True, frozen=True)
class ListBlock:
    "Store ordered, start, items."

    ordered: bool
    start: int
    items: tuple[ListItem, ...]


@dataclass(slots=True, frozen=True)
class TableBlock:
    "Store headers, aligns, rows."

    headers: tuple[tuple[InlineNode, ...], ...]
    aligns: tuple[Align, ...]
    rows: tuple[tuple[tuple[InlineNode, ...], ...], ...]


@dataclass(slots=True, frozen=True)
class RuleBlock:
    "Store char."

    char: str


@dataclass(slots=True, frozen=True)
class HtmlBlock:
    "Store raw."

    raw: str


Block: TypeAlias = Heading | Paragraph | CodeBlock | QuoteBlock | ListBlock | TableBlock | RuleBlock | HtmlBlock
LinkRef: TypeAlias = tuple[str, str | None]

_REF_RE: Final = re.compile(
    r"^ {0,3}\[(?P<label>[^\]]+)\]:\s*<?(?P<url>[^>\s]+)>?"
    r"(?:\s+(?:\"(?P<t1>.*?)\"|'(?P<t2>.*?)'|\((?P<t3>.*?)\)))?\s*$"
)
_INLINE_RE: Final = re.compile(
    r"""
      (?P<escape>\\[\\`*_{}\[\]()#+\-.!>~|/])
    | (?P<code>(?P<fence>`+)(?P<codebody>.*?)(?P=fence))
    | (?P<hard>[ ]{2,}\n|\\\n)
    | (?P<soft>\n[ ]*)
    | (?P<autolink><(?P<autourl>(?:https?://|ftp://|mailto:)[^<>\s]+|[^<>\s@]+@[^<>\s@]+\.[^<>\s@]+)>)
    | (?P<html><!--.*?-->|</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*?)?/?>)
    | (?P<image>!\[(?P<imgalt>[^\]]*)\]\(\s*(?P<imgsrc>(?:\\.|[^\s()\\])+)(?:\s+(?P<imgq>["'])(?P<imgtitle>.*?)(?P=imgq))?\s*\)|!\[(?P<imgalt2>[^\]]*)\]\[(?P<imgref>[^\]]*)\])
    | (?P<link>\[(?P<ltext>[^\]]*)\]\(\s*(?P<lhref>(?:\\.|[^\s()\\])+)(?:\s+(?P<lq>["'])(?P<ltitle>.*?)(?P=lq))?\s*\)|\[(?P<ltext2>[^\]]+)\]\[(?P<lref>[^\]]*)\]|\[(?P<shortcut>[^\]]+)\](?!\())
    | (?P<strongemph>\*\*\*(?P<sebody>.+?)\*\*\*|___(?P<sebody2>.+?)___)
    | (?P<strong>\*\*(?P<sbody>.+?)\*\*|__(?P<sbody2>.+?)__)
    | (?P<strike>~~(?P<stbody>.+?)~~)
    | (?P<emph>\*(?P<ebody>[^*\n]+?)\*|_(?P<ebody2>[^_\n]+?)_)
    | (?P<entity>&(?:\#\d+|\#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);)
    """,
    re.VERBOSE | re.DOTALL,
)

_FENCE_RE: Final = re.compile(r"^(?P<indent> {0,3})(?P<fence>`{3,}|~{3,})(?P<lang>[^`\n]*)$")
_FENCE_CLOSE_RE: Final = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})\s*$")
_ATX_RE: Final = re.compile(r"^ {0,3}(?P<hashes>#{1,6})(?:\s+(?P<text>.*?))?\s*$")
_SETEXT_RE: Final = re.compile(r"^ {0,3}(?P<underline>=+|-+)\s*$")
_HR_RE: Final = re.compile(r"^ {0,3}(?P<char>\*|-|_)(?:\s*(?P=char)){2,}\s*$")
_QUOTE_RE: Final = re.compile(r"^ {0,3}>[ ]?(?P<content>.*)$")
_LIST_RE: Final = re.compile(
    r"^(?P<indent>[ \t]{0,12})(?P<marker>(?P<num>\d{1,9})[.)]|[-+*])" r"(?P<space>[ \t]+)(?P<content>.*)$"
)
_TASK_RE: Final = re.compile(r"^\[(?P<x>[ xX])\]\s*(?P<rest>.*)$")
_TABLE_DELIM_RE: Final = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(?:\|\s*:?-{1,}:?\s*)*\|?\s*$")
_HTML_BLOCK_RE: Final = re.compile(
    r"^ {0,3}<(?:/?(?:div|table|pre|p|h[1-6]|ul|ol|li|blockquote|section|"
    r"article|header|footer|main|aside|hr|br|img|figure|details|summary|"
    r"script|style|head|body|html|!--)\b)",
    re.IGNORECASE,
)


def normalise_label(label: str) -> str:
    return " ".join(label.lower().split())


def collect_refs(lines: Sequence[str]) -> dict[str, LinkRef]:
    "Collect refs."
    refs: dict[str, LinkRef] = {}
    for line in lines:
        m = _REF_RE.match(line)
        if m:
            title = m.group("t1") or m.group("t2") or m.group("t3")
            refs[normalise_label(m.group("label"))] = (m.group("url"), title)
    return refs


def _strip_tags(raw: str) -> str:
    return html.unescape(TAG_RE.sub("", raw))


def parse_inline(source: str, refs: Mapping[str, LinkRef], *, allow_html: bool = True) -> tuple[InlineNode, ...]:
    "Parse inline."
    nodes: list[InlineNode] = []
    pos = 0

    def add_text(value: str) -> None:
        "Add text."
        if value:
            nodes.append(Text(html.unescape(value)))

    for m in _INLINE_RE.finditer(source):
        if m.start() > pos:
            add_text(source[pos : m.start()])
        pos = m.end()

        if m.group("escape") is not None:
            nodes.append(Text(m.group("escape")[1:]))
        elif m.group("fence") is not None:
            body = m.group("codebody").replace("\n", " ")
            if len(body) > 1 and body.startswith(" ") and body.endswith(" ") and body.strip():
                body = body[1:-1]
            nodes.append(CodeSpan(body))
        elif m.group("hard") is not None:
            nodes.append(HardBreak())
        elif m.group("soft") is not None:
            nodes.append(SoftBreak())
        elif m.group("autolink") is not None:
            url = m.group("autourl")
            href = f"mailto:{url}" if "@" in url and "://" not in url else url
            nodes.append(Link((Text(url),), href))
        elif m.group("html") is not None:
            raw = m.group("html")
            if raw.lower() in {"<br>", "<br/>", "<br />"}:
                nodes.append(HardBreak())
            elif allow_html:
                nodes.append(RawHtml(raw))
            else:
                nodes.append(Text(_strip_tags(raw)))
        elif m.group("image") is not None:
            alt = m.group("imgalt") or m.group("imgalt2") or ""
            src = m.group("imgsrc")
            title = m.group("imgtitle")
            if src is None:
                ref = refs.get(normalise_label(m.group("imgref") or alt))
                src, title = ref or (alt, None)
            nodes.append(Image(alt, src, title))
        elif m.group("link") is not None:
            text = m.group("ltext")
            href = m.group("lhref")
            title = m.group("ltitle")
            if text is None:
                text = m.group("ltext2") or m.group("shortcut") or ""
                ref = refs.get(normalise_label(m.group("lref") or text))
                if ref:
                    href, title = ref
                else:
                    nodes.append(Text(f"[{text}]"))
                    continue
            nodes.append(Link(parse_inline(text, refs, allow_html=allow_html), href, title))
        elif m.group("strongemph") is not None:
            body = m.group("sebody") or m.group("sebody2") or ""
            nodes.append(Strong((Emph(parse_inline(body, refs, allow_html=allow_html)),)))
        elif m.group("strong") is not None:
            body = m.group("sbody") or m.group("sbody2") or ""
            nodes.append(Strong(parse_inline(body, refs, allow_html=allow_html)))
        elif m.group("strike") is not None:
            body = m.group("stbody") or ""
            nodes.append(Strike(parse_inline(body, refs, allow_html=allow_html)))
        elif m.group("emph") is not None:
            body = m.group("ebody") or m.group("ebody2") or ""
            nodes.append(Emph(parse_inline(body, refs, allow_html=allow_html)))
        elif m.group("entity") is not None:
            nodes.append(Text(html.unescape(m.group("entity"))))

    if pos < len(source):
        add_text(source[pos:])
    return tuple(nodes)


def _list_kind(m: re.Match[str]) -> Literal["ordered", "unordered"]:
    return "ordered" if m.group("num") else "unordered"


def _split_table_row(line: str) -> list[str]:
    s = line.strip()
    s = s.removeprefix("|")
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", s)]


def _table_aligns(cells: Sequence[str]) -> list[Align]:
    out: list[Align] = []
    for cell in cells:
        c = cell.strip()
        left, right = c.startswith(":"), c.endswith(":")
        out.append("center" if left and right else "right" if right else "left" if left else "none")
    return out


def _paragraph_line(line: str) -> str:
    stripped = line.strip()
    raw = line.rstrip("\r\n")
    if raw.endswith("\\"):
        return stripped
    if len(raw) - len(raw.rstrip(" ")) >= 2:
        return stripped + "  "
    return stripped


def _starts_block(line: str, next_line: str) -> bool:
    if not line.strip():
        return False
    return bool(
        _FENCE_RE.match(line)
        or _ATX_RE.match(line)
        or _HR_RE.match(line)
        or _SETEXT_RE.match(line)
        or _QUOTE_RE.match(line)
        or _LIST_RE.match(line)
        or _REF_RE.match(line)
        or _HTML_BLOCK_RE.match(line)
        or (_TABLE_DELIM_RE.match(next_line) and "|" in line)
    )


def parse_list(
    lines: Sequence[str], start: int, refs: Mapping[str, LinkRef], *, allow_html: bool
) -> tuple[ListBlock, int]:
    "Parse list."
    first = _LIST_RE.match(lines[start])
    assert first is not None
    indent = len(first.group("indent"))
    kind = _list_kind(first)
    ordered = kind == "ordered"
    start_num = int(first.group("num")) if ordered else 1
    items: list[ListItem] = []
    i = start
    n = len(lines)

    while i < n:
        m = _LIST_RE.match(lines[i])
        if m is None or len(m.group("indent")) != indent or _list_kind(m) != kind:
            break
        marker = m.group("marker")
        content = m.group("content")
        checked: bool | None = None
        task = _TASK_RE.match(content)
        if task:
            checked = task.group("x").lower() == "x"
            content = task.group("rest")
        item_lines: list[str] = [content]
        i += 1

        while i < n:
            cur = lines[i]
            if not cur.strip():
                j = i + 1
                while j < n and not lines[j].strip():
                    j += 1
                if j < n and (len(lines[j]) - len(lines[j].lstrip())) > indent:
                    item_lines.append("")
                    i += 1
                    continue
                i += 1
                break
            cur_indent = len(cur) - len(cur.lstrip())
            if cur_indent > indent:
                item_lines.append(cur[indent + 2 :])
                i += 1
            else:
                nm = _LIST_RE.match(cur)
                if cur_indent == indent and nm is not None:
                    break
                item_lines.append(cur.strip())
                i += 1

        items.append(ListItem(marker, checked, parse_blocks(item_lines, refs, allow_html=allow_html)))
        while i < n and not lines[i].strip():
            i += 1
        if i >= n:
            break
        nm = _LIST_RE.match(lines[i])
        if nm is None or len(nm.group("indent")) != indent or _list_kind(nm) != kind:
            break

    return ListBlock(ordered, start_num, tuple(items)), i


def parse_table(
    lines: Sequence[str], start: int, refs: Mapping[str, LinkRef], *, allow_html: bool
) -> tuple[TableBlock, int]:
    "Parse table."
    header_cells = _split_table_row(lines[start])
    delim_cells = _split_table_row(lines[start + 1])
    aligns = _table_aligns(delim_cells)
    if len(aligns) < len(header_cells):
        aligns += ["none"] * (len(header_cells) - len(aligns))
    aligns = aligns[: len(header_cells)]
    headers = tuple(parse_inline(cell, refs, allow_html=allow_html) for cell in header_cells)
    i = start + 2
    rows: list[tuple[tuple[InlineNode, ...], ...]] = []
    while i < len(lines) and lines[i].strip() and "|" in lines[i]:
        cells = _split_table_row(lines[i])
        cells = (cells + [""] * len(header_cells))[: len(header_cells)]
        rows.append(tuple(parse_inline(cell, refs, allow_html=allow_html) for cell in cells))
        i += 1
    return TableBlock(headers, tuple(aligns), tuple(rows)), i


def parse_blocks(lines: Sequence[str], refs: Mapping[str, LinkRef], *, allow_html: bool = True) -> tuple[Block, ...]:
    "Parse blocks."
    out: list[Block] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue

        m = _FENCE_RE.match(line)
        if m:
            fence_char = m.group("fence")[0]
            fence_len = len(m.group("fence"))
            indent = len(m.group("indent"))
            lang = m.group("lang").strip().split()[0] if m.group("lang").strip() else ""
            i += 1
            code: list[str] = []
            while i < n:
                close = _FENCE_CLOSE_RE.match(lines[i])
                if close and close.group("fence")[0] == fence_char and len(close.group("fence")) >= fence_len:
                    i += 1
                    break
                code.append(lines[i][indent:] if lines[i].startswith(" " * indent) else lines[i])
                i += 1
            out.append(CodeBlock(lang, "\n".join(code)))
            continue

        m = _ATX_RE.match(line)
        if m:
            body = (m.group("text") or "").strip()
            body = re.sub(r"\s+#+\s*$", "", body).rstrip()
            out.append(Heading(len(m.group("hashes")), parse_inline(body, refs, allow_html=allow_html)))
            i += 1
            continue

        if i + 1 < n and line.strip() and _SETEXT_RE.match(lines[i + 1]):
            level = 1 if lines[i + 1].strip().startswith("=") else 2
            out.append(Heading(level, parse_inline(line.strip(), refs, allow_html=allow_html)))
            i += 2
            continue

        if _HR_RE.match(line.strip()):
            out.append(RuleBlock(line.strip()[0]))
            i += 1
            continue

        if _QUOTE_RE.match(line):
            quoted: list[str] = []
            while i < n:
                qm = _QUOTE_RE.match(lines[i])
                if qm:
                    quoted.append(qm.group("content"))
                    i += 1
                elif not lines[i].strip() and i + 1 < n and _QUOTE_RE.match(lines[i + 1]):
                    quoted.append("")
                    i += 1
                else:
                    break
            out.append(QuoteBlock(parse_blocks(quoted, refs, allow_html=allow_html)))
            continue

        if _LIST_RE.match(line):
            block, i = parse_list(lines, i, refs, allow_html=allow_html)
            out.append(block)
            continue

        if i + 1 < n and "|" in line and _TABLE_DELIM_RE.match(lines[i + 1]):
            table, i = parse_table(lines, i, refs, allow_html=allow_html)
            out.append(table)
            continue

        if _HTML_BLOCK_RE.match(line):
            raw: list[str] = []
            while i < n and lines[i].strip():
                raw.append(lines[i])
                i += 1
            out.append(HtmlBlock("\n".join(raw)))
            continue

        if _REF_RE.match(line):
            i += 1
            continue

        para = [_paragraph_line(line)]
        i += 1
        while i < n and lines[i].strip():
            nxt = lines[i + 1] if i + 1 < n else ""
            if _starts_block(lines[i], nxt):
                break
            para.append(_paragraph_line(lines[i]))
            i += 1
        out.append(Paragraph(parse_inline("\n".join(para), refs, allow_html=allow_html)))

    return tuple(out)


def parse_markdown(text: str, *, allow_html: bool = True) -> tuple[Block, ...]:
    "Parse markdown."
    lines = text.replace("\r\n", "\n").replace("\r", "\n").expandtabs(4).split("\n")
    return parse_blocks(lines, collect_refs(lines), allow_html=allow_html)


@dataclass(slots=True, frozen=True)
class Segment:
    "Store text, codes."

    text: str
    codes: SgrCodes = ()


StyledLine: TypeAlias = list[Segment]


def _merge_lines(target: list[StyledLine], extra: list[StyledLine]) -> None:
    target[-1].extend(extra[0])
    for line in extra[1:]:
        target.append(line)


def inline_to_lines(
    nodes: Iterable[InlineNode], base: SgrCodes, pal: Palette, *, show_links: bool, allow_html: bool
) -> list[StyledLine]:
    result: list[StyledLine] = [[]]
    for node in nodes:
        if isinstance(node, Text):
            result[-1].append(Segment(node.text, base))
        elif isinstance(node, CodeSpan):
            codes = base + tuple(c for c in (pal.code_fg, pal.code_bg, "1") if c)
            result[-1].append(Segment(f" {node.text} ", codes))
        elif isinstance(node, Strong):
            _merge_lines(
                result, inline_to_lines(node.body, base + ("1",), pal, show_links=show_links, allow_html=allow_html)
            )
        elif isinstance(node, Emph):
            _merge_lines(
                result, inline_to_lines(node.body, base + ("3",), pal, show_links=show_links, allow_html=allow_html)
            )
        elif isinstance(node, Strike):
            codes = base + tuple(c for c in (pal.strike, "9") if c)
            _merge_lines(result, inline_to_lines(node.body, codes, pal, show_links=show_links, allow_html=allow_html))
        elif isinstance(node, Link):
            codes = base + tuple(c for c in (pal.link, "4") if c)
            _merge_lines(result, inline_to_lines(node.body, codes, pal, show_links=show_links, allow_html=allow_html))
            if show_links and node.href:
                result[-1].append(Segment(f" ({node.href})", base + tuple(c for c in (pal.dim,) if c)))
        elif isinstance(node, Image):
            codes = base + tuple(c for c in (pal.image, "1") if c)
            label = f"[image: {node.alt or 'unnamed'}]"
            result[-1].append(Segment(label, codes))
            if show_links and node.src:
                result[-1].append(Segment(f" ({node.src})", base + tuple(c for c in (pal.dim,) if c)))
        elif isinstance(node, SoftBreak):
            result[-1].append(Segment(" ", base))
        elif isinstance(node, HardBreak):
            result.append([])
        elif isinstance(node, RawHtml):
            raw = node.html
            if raw.lower() in {"<br>", "<br/>", "<br />"}:
                result.append([])
            elif allow_html:
                result[-1].append(Segment(_strip_tags(raw), base))
            else:
                result[-1].append(Segment(_strip_tags(raw), base))
    return result


def _group_chars(chars: list[tuple[str, SgrCodes]]) -> StyledLine:
    out: StyledLine = []
    for ch, codes in chars:
        if out and out[-1].codes == codes:
            out[-1] = Segment(out[-1].text + ch, codes)
        else:
            out.append(Segment(ch, codes))
    return out


def wrap_styled(line: StyledLine, width: int) -> list[StyledLine]:
    "Wrap styled."
    width = max(1, width)
    chars: list[tuple[str, SgrCodes]] = []
    for seg in line:
        chars.extend((ch, seg.codes) for ch in seg.text)
    if not chars:
        return [[]]
    out: list[StyledLine] = []
    i = 0
    n = len(chars)
    while i < n:
        used = 0
        end = i
        while end < n and used < width:
            used += char_width(chars[end][0])
            end += 1
        next_i = end
        if end < n:
            j = end - 1
            while j > i and chars[j][0] not in " \t":
                j -= 1
            if j > i and chars[j][0] in " \t":
                end = j
                next_i = j + 1
        chunk = chars[i:end]
        while chunk and chunk[-1][0] in " \t":
            chunk.pop()
        out.append(_group_chars(chunk))
        i = next_i
        while i < n and chars[i][0] in " \t":
            i += 1
    return out or [[]]


def segments_to_ansi(line: StyledLine, *, color: bool) -> str:
    if not color:
        return "".join(seg.text for seg in line)
    parts: list[str] = []
    current: SgrCodes = ()
    for seg in line:
        if not seg.text:
            continue
        if seg.codes != current:
            parts.append(RESET + (f"\x1b[{';'.join(seg.codes)}m" if seg.codes else ""))
            current = seg.codes
        parts.append(seg.text)
    if current:
        parts.append(RESET)
    return "".join(parts)


def _style_line(line: StyledLine, *, width: int, color: bool, pad_codes: SgrCodes = ()) -> str:
    if pad_codes:
        missing = width - sum(len(seg.text) for seg in line)
        if missing > 0:
            line = [*line, Segment(" " * missing, pad_codes)]
    return segments_to_ansi(line, color=color)


class BuiltinRenderer:
    def __init__(self, *, width: int, pal: Palette, color: bool, opts: Options) -> None:
        "Initialize the instance state from the supplied arguments."
        self.width = width
        self.pal = pal
        self.color = color
        self.opts = opts

    def render(self, blocks: Sequence[Block]) -> list[str]:
        lines: list[str] = []
        for block in blocks:
            produced = self._block(block)
            if not produced:
                continue
            if lines and strip_ansi(lines[-1]).strip():
                lines.append("")
            lines.extend(produced)
        while lines and not strip_ansi(lines[-1]).strip():
            lines.pop()
        return lines

    def _inline(self, nodes: Iterable[InlineNode]) -> list[StyledLine]:
        return inline_to_lines(nodes, (), self.pal, show_links=self.opts.show_links, allow_html=self.opts.allow_html)

    def _wrapped(self, nodes: Iterable[InlineNode], *, base: SgrCodes = ()) -> list[str]:
        result: list[str] = []
        for line in self._inline(nodes):
            if base:
                line = [Segment(seg.text, base + seg.codes) for seg in line]
            for wrapped in wrap_styled(line, self.width):
                result.append(segments_to_ansi(wrapped, color=self.color))
        return result

    def _rule(self, codes: SgrCodes, char: str = "─") -> str:
        return ansi(codes, char * self.width, enabled=self.color)

    def _block(self, block: Block) -> list[str]:
        if isinstance(block, Heading):
            return self._heading(block)
        if isinstance(block, Paragraph):
            return self._wrapped(block.body)
        if isinstance(block, CodeBlock):
            return self._code(block)
        if isinstance(block, QuoteBlock):
            return self._quote(block)
        if isinstance(block, ListBlock):
            return self._list(block)
        if isinstance(block, TableBlock):
            return self._table(block)
        if isinstance(block, RuleBlock):
            return [self._rule(tuple(c for c in (self.pal.rule,) if c))]
        if isinstance(block, HtmlBlock):
            return self._html_block(block)
        return []

    def _heading(self, block: Heading) -> list[str]:
        colour = self.pal.h1 if block.level == 1 else self.pal.h2 if block.level == 2 else self.pal.heading
        codes: SgrCodes = tuple(c for c in (colour, "1") if c)
        lines = self._wrapped(block.body, base=codes)
        underline_char = "━" if block.level == 1 else "─" if block.level == 2 else ""
        if underline_char:
            lines.append(self._rule(tuple(c for c in (colour,) if c), underline_char))
        return lines

    def _code(self, block: CodeBlock) -> list[str]:
        bg = self.pal.code_bg
        fg = self.pal.code_fg
        codes: SgrCodes = tuple(c for c in (bg, fg) if c)
        label = f"─ {block.language} " if block.language else ""
        top = label + "─" * max(0, self.width - visible_len(label))
        out: list[str] = [ansi(tuple(c for c in (self.pal.rule,) if c), top, enabled=self.color)]
        inner_width = max(1, self.width - 2)
        for raw in (block.code or "").split("\n"):
            for piece in wrap_styled([Segment(raw, codes)], inner_width):
                line: StyledLine = [Segment("  ", codes), *piece]
                out.append(_style_line(line, width=self.width, color=self.color, pad_codes=codes))
        out.append(self._rule(tuple(c for c in (self.pal.rule,) if c)))
        return out

    def _quote(self, block: QuoteBlock) -> list[str]:
        inner = BuiltinRenderer(width=max(1, self.width - 2), pal=self.pal, color=self.color, opts=self.opts).render(
            block.blocks
        )
        prefix = ansi(tuple(c for c in (self.pal.quote,) if c), "│ ", enabled=self.color)
        return [prefix + line for line in inner]

    def _list(self, block: ListBlock) -> list[str]:
        out: list[str] = []
        bullet_codes: SgrCodes = tuple(c for c in (self.pal.bullet, "1") if c)
        for idx, item in enumerate(block.items):
            if item.checked is True:
                marker = "☒ "
            elif item.checked is False:
                marker = "☐ "
            elif block.ordered:
                marker = f"{block.start + idx}. "
            else:
                marker = "• "
            mw = len(marker)
            inner = BuiltinRenderer(
                width=max(1, self.width - mw), pal=self.pal, color=self.color, opts=self.opts
            ).render(item.blocks)
            while inner and not strip_ansi(inner[-1]).strip():
                inner.pop()
            for pos, line in enumerate(inner):
                head = ansi(bullet_codes, marker, enabled=self.color) if pos == 0 else " " * mw
                out.append(head + line)
            if idx < len(block.items) - 1:
                out.append("")
        return out

    def _fit_columns(self, widths: list[int], available: int) -> list[int]:
        widths = [max(3, w) for w in widths]
        while sum(widths) > available and max(widths) > 3:
            i = widths.index(max(widths))
            widths[i] -= 1
        return widths

    def _table(self, block: TableBlock) -> list[str]:
        n = len(block.headers)
        if not n:
            return []
        border_codes: SgrCodes = tuple(c for c in (self.pal.table,) if c)
        header_codes: SgrCodes = tuple(c for c in (self.pal.table, "1") if c)

        def cell_text(nodes: Iterable[InlineNode]) -> str:
            return " ".join(strip_ansi(segments_to_ansi(line, color=False)) for line in self._inline(nodes)).strip()

        def cell_ansi(nodes: Iterable[InlineNode], codes: SgrCodes) -> str:
            return " ".join(
                segments_to_ansi([Segment(seg.text, codes + seg.codes) for seg in line], color=self.color)
                for line in self._inline(nodes)
            ).strip()

        widths = [len(cell_text(h)) for h in block.headers]
        for row in block.rows:
            for i, cell in enumerate(row[:n]):
                widths[i] = max(widths[i], len(cell_text(cell)))
        widths = self._fit_columns(widths, max(n * 3, self.width - (n + 1) * 3))
        widths = [min(w, max(3, self.width // n)) for w in widths]

        def border(left: str, mid: str, right: str) -> str:
            raw = left + mid.join("─" * (w + 2) for w in widths) + right
            return ansi(border_codes, raw, enabled=self.color)

        def pad(cell: str, width: int, align: Align) -> str:
            gap = max(0, width - visible_len(cell))
            if align == "right":
                return " " * gap + cell
            if align == "center":
                left = gap // 2
                return " " * left + cell + " " * (gap - left)
            return cell + " " * gap

        def row_line(cells: Sequence[str]) -> str:
            parts: list[str] = []
            for i, w in enumerate(widths):
                align = block.aligns[i] if i < len(block.aligns) else "none"
                parts.append(" " + pad(cells[i], w, align) + " ")
            raw = "│" + "│".join(parts) + "│"
            return raw

        out: list[str] = [border("┌", "┬", "┐")]
        headers = [cell_ansi(h, header_codes) if self.color else cell_text(h) for h in block.headers]
        out.append(ansi(border_codes, row_line(headers), enabled=self.color))
        out.append(border("├", "┼", "┤"))
        for row in block.rows:
            cells = (list(row) + [()] * n)[:n]
            out.append(ansi(border_codes, row_line([cell_text(c) for c in cells]), enabled=self.color))
        out.append(border("└", "┴", "┘"))
        return out

    def _html_block(self, block: HtmlBlock) -> list[str]:
        if self.opts.raw_html:
            return self._code(CodeBlock("html", block.raw)).copy()
        return self._wrapped(parse_inline(_strip_tags(block.raw), {}, allow_html=False))


def render_markdown_builtin(text: str, opts: Options) -> str:
    "Render markdown builtin."
    renderer = BuiltinRenderer(
        width=resolve_width(opts, text), pal=get_palette(opts.theme), color=resolve_color(opts), opts=opts
    )
    blocks = parse_markdown(text, allow_html=opts.allow_html)
    return "\n".join(renderer.render(blocks))


_SAFE_SCHEMES: Final = frozenset({"http", "https", "mailto", "ftp", "ftps", "tel", ""})


def safe_href(url: str) -> str:
    value = url.strip()
    if not value:
        return ""
    parsed = urllib.parse.urlparse(value)
    scheme = parsed.scheme.lower()
    if scheme in {"javascript", "vbscript", "file", "data"}:
        return ""
    if scheme and scheme not in _SAFE_SCHEMES:
        return ""
    return value


def _attr(value: str) -> str:
    return html.escape(value, quote=True)


def inline_to_html(nodes: Iterable[InlineNode], *, allow_html: bool) -> str:
    parts: list[str] = []
    for node in nodes:
        if isinstance(node, Text):
            parts.append(html.escape(node.text, quote=False))
        elif isinstance(node, CodeSpan):
            parts.append(f"<code>{html.escape(node.text)}</code>")
        elif isinstance(node, Strong):
            parts.append(f"<strong>{inline_to_html(node.body, allow_html=allow_html)}</strong>")
        elif isinstance(node, Emph):
            parts.append(f"<em>{inline_to_html(node.body, allow_html=allow_html)}</em>")
        elif isinstance(node, Strike):
            parts.append(f"<del>{inline_to_html(node.body, allow_html=allow_html)}</del>")
        elif isinstance(node, Link):
            body = inline_to_html(node.body, allow_html=allow_html)
            href = safe_href(node.href)
            if not href:
                parts.append(body)
            else:
                title = f' title="{_attr(node.title)}"' if node.title else ""
                parts.append(f'<a href="{_attr(href)}"{title}>{body}</a>')
        elif isinstance(node, Image):
            src = safe_href(node.src)
            if not src:
                parts.append(html.escape(node.alt))
            else:
                title = f' title="{_attr(node.title)}"' if node.title else ""
                parts.append(f'<img src="{_attr(src)}" alt="{_attr(node.alt)}"{title}>')
        elif isinstance(node, SoftBreak):
            parts.append("\n")
        elif isinstance(node, HardBreak):
            parts.append("<br>\n")
        elif isinstance(node, RawHtml):
            parts.append(node.html if allow_html else html.escape(_strip_tags(node.html)))
    return "".join(parts)


def blocks_to_html(blocks: Sequence[Block], *, allow_html: bool) -> str:
    parts: list[str] = []
    for block in blocks:
        if isinstance(block, Heading):
            level = min(6, max(1, block.level))
            parts.append(f"<h{level}>{inline_to_html(block.body, allow_html=allow_html)}</h{level}>")
        elif isinstance(block, Paragraph):
            parts.append(f"<p>{inline_to_html(block.body, allow_html=allow_html)}</p>")
        elif isinstance(block, CodeBlock):
            cls = f' class="language-{_attr(block.language)}"' if block.language else ""
            parts.append(f"<pre><code{cls}>{html.escape(block.code)}</code></pre>")
        elif isinstance(block, QuoteBlock):
            inner = blocks_to_html(block.blocks, allow_html=allow_html)
            parts.append(f"<blockquote>\n{inner}\n</blockquote>")
        elif isinstance(block, ListBlock):
            tag = "ol" if block.ordered else "ul"
            start = f' start="{block.start}"' if block.ordered and block.start != 1 else ""
            items: list[str] = []
            for item in block.items:
                chunks: list[str] = []
                for idx, sub in enumerate(item.blocks):
                    if idx == 0 and isinstance(sub, Paragraph):
                        chunks.append(inline_to_html(sub.body, allow_html=allow_html))
                    else:
                        chunks.append(blocks_to_html([sub], allow_html=allow_html))
                inner = "\n".join(chunks).strip()
                if item.checked is not None:
                    checked = " checked" if item.checked else ""
                    inner = f'<input type="checkbox" disabled{checked}> {inner}'
                    items.append(f'<li class="task-list-item">{inner}</li>')
                else:
                    items.append(f"<li>{inner}</li>")
            parts.append(f"<{tag}{start}>\n" + "\n".join(items) + f"\n</{tag}>")
        elif isinstance(block, TableBlock):
            parts.append(_table_to_html(block, allow_html=allow_html))
        elif isinstance(block, RuleBlock):
            parts.append("<hr>")
        elif isinstance(block, HtmlBlock):
            parts.append(block.raw if allow_html else f"<p>{html.escape(_strip_tags(block.raw))}</p>")
    return "\n".join(parts)


def _table_to_html(block: TableBlock, *, allow_html: bool) -> str:

    def th(cell: tuple[InlineNode, ...], align: Align) -> str:
        attr = f' style="text-align:{align}"' if align in {"left", "right", "center"} else ""
        return f"<th{attr}>{inline_to_html(cell, allow_html=allow_html)}</th>"

    def td(cell: tuple[InlineNode, ...], align: Align) -> str:
        attr = f' style="text-align:{align}"' if align in {"left", "right", "center"} else ""
        return f"<td{attr}>{inline_to_html(cell, allow_html=allow_html)}</td>"

    aligns = block.aligns
    head = "\n".join(th(cell, aligns[i] if i < len(aligns) else "none") for i, cell in enumerate(block.headers))
    rows = "\n".join(
        "<tr>\n"
        + "\n".join(
            td(cell, aligns[i] if i < len(aligns) else "none") for i, cell in enumerate(row[: len(block.headers)])
        )
        + "\n</tr>"
        for row in block.rows
    )
    return "<table>\n<thead>\n<tr>\n" + head + "\n</tr>\n</thead>\n<tbody>\n" + rows + "\n</tbody>\n</table>"


def markdown_to_html_builtin(text: str, opts: Options) -> str:
    return blocks_to_html(parse_markdown(text, allow_html=opts.allow_html), allow_html=opts.allow_html).rstrip() + "\n"


def _taskify_html(fragment: str) -> str:
    fragment = re.sub(r"(<li>)\s*\[ \]\s*", r'\1<input type="checkbox" disabled> ', fragment)
    fragment = re.sub(r"(<li>)\s*\[[xX]\]\s*", r'\1<input type="checkbox" checked disabled> ', fragment)
    return fragment.replace('<li><input type="checkbox"', '<li class="task-list-item"><input type="checkbox"')


def markdown_to_html(text: str, opts: Options) -> str:

    from markdown_it import MarkdownIt

    if opts.allow_html:
        logger.warning(
            "--allow-html is on: raw HTML (including scripts) is passed through "
            "unsanitised; only use it with trusted input"
        )
    if has_module("markdown_it"):
        try:
            md = MarkdownIt(
                "commonmark",
                {"html": opts.allow_html, "linkify": has_module("linkify_it"), "typographer": True, "breaks": False},
            )
            for rule in ("table", "strikethrough", "linkify"):
                with contextlib.suppress(ValueError, KeyError):
                    md.enable(rule)
            fragment = md.render(text)
            return _taskify_html(fragment).rstrip() + "\n"
        except Exception as exc:
            logger.warning("markdown-it-py backend failed ({}); using builtin converter", exc)
    else:
        logger.debug("markdown-it-py missing; using builtin Markdown -> HTML")
    try:
        return markdown_to_html_builtin(text, opts)
    except Exception as exc:
        msg = f"Markdown -> HTML conversion failed: {exc}"
        raise ConversionError(msg) from exc


_SKIP_TAGS: Final = frozenset({"script", "style", "head", "noscript", "iframe", "svg", "canvas", "template"})
_HTML_BLOCK_TAGS: Final = frozenset({
    "p",
    "div",
    "section",
    "article",
    "header",
    "footer",
    "main",
    "aside",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "ul",
    "ol",
    "li",
    "blockquote",
    "pre",
    "table",
    "tr",
    "hr",
    "figure",
    "figcaption",
    "details",
    "summary",
})


def clean_html(text: str) -> tuple[str, str]:
    "Clean html."
    title = ""
    tm = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
    if tm:
        title = html.unescape(TAG_RE.sub("", tm.group(1))).strip()
    if has_module("bs4"):
        try:
            soup = BeautifulSoup(text, "html.parser")
            for node in soup.find_all(string=lambda s: isinstance(s, (Comment, Doctype))):
                node.extract()
            for node in soup.find_all(list(_SKIP_TAGS)):
                node.decompose()
            for checkbox in soup.find_all("input", attrs={"type": "checkbox"}):
                mark = "[x] " if checkbox.has_attr("checked") else "[ ] "
                checkbox.replace_with(soup.new_string(mark))
            if not title and soup.title and soup.title.string:
                title = soup.title.string.strip()
            if not title:
                h1 = soup.find("h1")
                if h1:
                    title = h1.get_text(" ", strip=True)
            html_out = str(soup.body) if soup.body else str(soup)
            return html_out, title
        except Exception as exc:
            logger.debug("BeautifulSoup cleaning failed: {}", exc)
    cleaned = re.sub(
        r"<(script|style|head|noscript|iframe|svg|canvas|template)\b[^>]*>.*?</\1>",
        "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    cleaned = re.sub(r"<!--.*?-->", "", cleaned, flags=re.DOTALL)
    return cleaned, title


def _code_language(pre: Any) -> str:
    try:
        code = pre.find("code")
        classes = (code.get("class") if code else pre.get("class")) or []
        for cls in classes if isinstance(classes, list) else str(classes).split():
            for prefix in ("language-", "lang-", "highlight-"):
                if cls.startswith(prefix):
                    return cls[len(prefix) :]
    except Exception:
        pass
    return ""


def html_to_markdown_markdownify(cleaned: str, opts: Options) -> str:

    from markdownify import markdownify

    result: str = markdownify(
        cleaned,
        heading_style="ATX",
        bullets="-",
        strong_em_symbol="*",
        autolinks=True,
        default_title=False,
        strip_pre="strip",
        code_language_callback=_code_language,
        escape_asterisks=True,
        escape_underscores=True,
        wrap=opts.width > 0,
        wrap_width=resolve_width(opts),
        table_infer_header=True,
    )
    return result


def html_to_markdown_bs4(cleaned: str, opts: Options) -> str:

    soup = BeautifulSoup(cleaned, "html.parser")

    def collapse(value: str) -> str:
        return re.sub(r"[ \t\r\n]+", " ", value)

    def inline(node: Any) -> str:
        return "".join(convert(child, depth=0) for child in node.children)

    def text_of(node: Any) -> str:
        return collapse(node.get_text(" ", strip=False))

    def block(content: str) -> str:
        body = content.strip()
        return f"\n\n{body}\n\n" if body else "\n\n"

    def render_list(node: Tag, depth: int) -> str:
        "Render list."
        ordered = node.name == "ol"
        try:
            start_attr = node.get("start", "1")
            start = int(start_attr) if isinstance(start_attr, str) else 1
        except (TypeError, ValueError):
            start = 1
        lines: list[str] = []
        for idx, li in enumerate(node.find_all("li", recursive=False)):
            marker = f"{start + idx}. " if ordered else "- "
            inner = "".join(convert(child, depth + 1) for child in li.children).strip()
            parts = inner.split("\n")
            lines.append("  " * depth + marker + parts[0].lstrip())
            for extra in parts[1:]:
                lines.append("  " * depth + " " * len(marker) + extra.lstrip())
        return block("\n".join(lines))

    def render_table(node: Tag) -> str:
        "Render table."
        rows: list[list[str]] = []
        header_count = 0
        for tr in node.find_all("tr"):
            cells = tr.find_all(["th", "td"], recursive=False)
            rows.append([inline(c).strip().replace("|", "\\|") for c in cells])
            if tr.find("th"):
                header_count = max(header_count, len(cells))
        if not rows:
            return ""
        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows]
        out = ["| " + " | ".join(rows[0]) + " |", "| " + " | ".join(["---"] * width) + " |"]
        for row in rows[1:]:
            out.append("| " + " | ".join(row) + " |")
        return block("\n".join(out))

    def convert(node: Any, depth: int) -> str:
        if isinstance(node, NavigableString):
            return collapse(str(node))
        if not isinstance(node, Tag):
            return ""
        name = node.name.lower()
        if name in _SKIP_TAGS:
            return ""
        if name == "br":
            return "  \n"
        if name == "hr":
            return block("---")
        if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            return block("#" * int(name[1]) + " " + inline(node).strip())
        if name == "pre":
            lang = _code_language(node)
            body = node.get_text().strip("\n")
            return block(f"```{lang}\n{body}\n```")
        if name == "code":
            return "`" + text_of(node).strip() + "`"
        if name in {"strong", "b"}:
            return "**" + inline(node).strip() + "**"
        if name in {"em", "i"}:
            return "*" + inline(node).strip() + "*"
        if name in {"del", "s", "strike"}:
            return "~~" + inline(node).strip() + "~~"
        if name == "a":
            href = safe_href(str(node.get("href", "")))
            label = inline(node).strip()
            title = str(node.get("title", ""))
            if not href:
                return label
            suffix = f' "{title}"' if title else ""
            return f"[{label}]({href}{suffix})"
        if name == "img":
            src = safe_href(str(node.get("src", "")))
            alt = str(node.get("alt", ""))
            title = str(node.get("title", ""))
            suffix = f' "{title}"' if title else ""
            return f"![{alt}]({src}{suffix})" if src else alt
        if name in {"ul", "ol"}:
            return render_list(node, depth)
        if name == "blockquote":
            inner = "".join(convert(c, depth) for c in node.children).strip()
            quoted = "\n".join(("> " + line.lstrip()) if line.strip() else ">" for line in inner.split("\n"))
            return block(quoted)
        if name == "table":
            return render_table(node)
        if name in _HTML_BLOCK_TAGS:
            return block("".join(convert(c, depth) for c in node.children))
        return inline(node)

    return convert(soup, 0)


def html_to_markdown_plain(text: str) -> str:

    class _Parser(html.parser.HTMLParser):
        def __init__(self) -> None:
            "Initialize the instance state from the supplied arguments."
            super().__init__(convert_charrefs=True)
            self.out: list[str] = []
            self.skip = 0
            self.pre = 0
            self.list_depth = 0

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            "Handle starttag."
            if tag in _SKIP_TAGS:
                self.skip += 1
                return
            if self.skip:
                return
            if tag in {"p", "div", "br", "li", "tr", "table", "ul", "ol", "blockquote", "pre", "hr"}:
                self.out.append("\n")
            if re.fullmatch(r"h[1-6]", tag):
                self.out.append("\n" + "#" * int(tag[1]) + " ")
            if tag == "li":
                self.out.append("- ")
            if tag == "hr":
                self.out.append("---\n")
            if tag in {"strong", "b"}:
                self.out.append("**")
            if tag in {"em", "i"}:
                self.out.append("*")
            if tag == "code" and not self.pre:
                self.out.append("`")
            if tag == "pre":
                self.pre += 1
                self.out.append("\n```\n")
            if tag == "a":
                href = safe_href(dict(attrs).get("href") or "")
                self.out.append("[")
                self._href = href
            if tag == "img":
                src = safe_href(dict(attrs).get("src") or "")
                alt = dict(attrs).get("alt") or ""
                self.out.append(f"![{alt}]({src})")

        def handle_endtag(self, tag: str) -> None:
            "Handle endtag."
            if tag in _SKIP_TAGS:
                self.skip = max(0, self.skip - 1)
                return
            if self.skip:
                return
            if tag in {"strong", "b"}:
                self.out.append("**")
            if tag in {"em", "i"}:
                self.out.append("*")
            if tag == "code" and not self.pre:
                self.out.append("`")
            if tag == "pre":
                self.pre = max(0, self.pre - 1)
                self.out.append("\n```\n")
            if tag == "a":
                self.out.append(f"]({getattr(self, '_href', '')})")
            if tag in {"p", "div", "li", "tr", "table", "ul", "ol", "blockquote", "pre"}:
                self.out.append("\n")
            if re.fullmatch(r"h[1-6]", tag):
                self.out.append("\n")

        def handle_data(self, data: str) -> None:
            "Handle data."
            if self.skip:
                return
            if self.pre:
                self.out.append(data)
            else:
                self.out.append(re.sub(r"\s+", " ", data))

    parser = _Parser()
    parser.feed(text)
    parser.close()
    return "".join(parser.out)


def normalise_markdown(md: str) -> str:
    md = md.replace("\r\n", "\n").replace("\r", "\n")
    md = re.sub(r"[ \t]+\n", "\n", md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    md = re.sub(r"\*\*[ \t]+(\S.*?\S)[ \t]+\*\*", r"**\1**", md)
    md = re.sub(r"(?<!\*)\*[ \t]+(\S.*?\S)[ \t]+\*(?!\*)", r"*\1*", md)
    return md.strip() + "\n"


def html_to_markdown(text: str, opts: Options) -> str:
    cleaned, _ = clean_html(text)
    backend = "markdownify"
    try:
        if has_module("markdownify"):
            result = html_to_markdown_markdownify(cleaned, opts)
        elif has_module("bs4"):
            backend = "beautifulsoup4"
            result = html_to_markdown_bs4(cleaned, opts)
        else:
            backend = "stdlib"
            result = html_to_markdown_plain(cleaned)
    except Exception as exc:
        logger.opt(exception=opts.verbose).warning(
            "HTML -> Markdown ({}) failed: {}; using simple fallback", backend, exc
        )
        try:
            result = html_to_markdown_plain(cleaned)
        except Exception as inner:
            msg = f"HTML -> Markdown conversion failed: {inner}"
            raise ConversionError(msg) from inner
    else:
        logger.debug("HTML -> Markdown backend: {}", backend)
    return normalise_markdown(result)


_TASK_LINE_RE: Final = re.compile(r"^(\s*(?:[-+*]|\d{1,9}[.)])\s+)\[([ xX])\]\s+(.*)$")


def preprocess_for_rich(text: str) -> str:
    out: list[str] = []
    fence_char = ""
    for line in text.splitlines():
        fm = _FENCE_RE.match(line)
        if fm:
            char = fm.group("fence")[0]
            if not fence_char:
                fence_char = char
            elif char == fence_char:
                fence_char = ""
            out.append(line)
            continue
        if not fence_char:
            task = _TASK_LINE_RE.match(line)
            if task:
                box = "☒" if task.group(2).lower() == "x" else "☐"
                line = f"{task.group(1)}{box} {task.group(3)}"
        out.append(line)
    return "\n".join(out)


def render_with_rich(text: str, opts: Options) -> str:
    "Render with rich."

    from rich.console import Console
    from rich.markdown import Markdown
    from rich.theme import Theme

    text = preprocess_for_rich(text)

    color = resolve_color(opts)
    width = resolve_width(opts, text)
    code_theme = "monokai" if opts.theme != "light" else "default"
    theme = Theme({"markdown.h1": "bold", "markdown.h2": "bold", "markdown.code": "bold", "markdown.link": "underline"})
    buf = io.StringIO()
    console = Console(
        file=buf,
        width=width,
        force_terminal=color,
        color_system="truecolor" if color else None,
        no_color=opts.theme == "mono",
        theme=theme,
        highlight=False,
        soft_wrap=opts.no_wrap,
    )
    console.print(
        Markdown(text, code_theme=code_theme, hyperlinks=opts.show_links and color, inline_code_theme=code_theme),
        soft_wrap=opts.no_wrap,
    )
    return buf.getvalue().rstrip("\n")


def render_markdown(text: str, opts: Options) -> str:
    "Render markdown."
    backend = resolve_backend(opts)
    if backend == "rich":
        try:
            return render_with_rich(text, opts)
        except Exception as exc:
            logger.opt(exception=opts.verbose).warning("rich renderer failed ({}); using builtin renderer", exc)
    return render_markdown_builtin(text, opts)


def separator_line(width: int, pal: Palette, color: bool) -> str:
    return ansi(tuple(c for c in (pal.rule,) if c), "─" * width, enabled=color)


@dataclass(slots=True, frozen=True)
class Source:
    "Store label, kind, path, url."

    label: str
    kind: Literal["stdin", "file", "url"]
    path: Path | None = None
    url: str | None = None


@dataclass(slots=True, frozen=True)
class Document:
    "Store source, text, fmt, title."

    source: Source
    text: str
    fmt: DocFormat
    title: str


def expand_sources(patterns: Sequence[str]) -> list[Source]:
    """Expand sources."""

    if not patterns:
        patterns = ["."]
    found: list[Source] = []
    seen: set[str] = set()

    def add(src: Source) -> None:
        key = str(src.path) if src.path else (src.url or src.label)
        if key not in seen:
            seen.add(key)
            found.append(src)

    for pattern in patterns:
        if pattern == "-":
            add(Source("<stdin>", "stdin"))
            continue
        parsed = urllib.parse.urlparse(pattern)
        if parsed.scheme in {"http", "https", "ftp"}:
            add(Source(pattern, "url", url=pattern))
            continue
        if parsed.scheme == "file":
            path = Path(urllib.request.url2pathname(parsed.path))
            add(Source(str(path), "file", path=path))
            continue
        if any(ch in pattern for ch in "*?["):
            matches = sorted(p for p in glob.glob(pattern, recursive=True) if Path(p).is_file())
            if not matches:
                msg = f"no files match pattern: {pattern}"
                raise InputError(msg)
            for match in matches:
                add(Source(match, "file", path=Path(match)))
            continue
        path = Path(pattern).expanduser()
        if path.is_dir():
            files = sorted(
                p for p in _scandir_glob(path, "*", recursive=True) if p.is_file() and p.suffix.lower() in DOC_EXTS
            )
            if not files:
                msg = f"no Markdown/HTML files in directory: {path}"
                raise InputError(msg)
            for file in files:
                add(Source(str(file), "file", path=file))
            continue
        if not path.is_file():
            msg = f"input not found: {path}"
            raise InputError(msg)
        add(Source(str(path), "file", path=path))
    if not found:
        msg = "no input sources"
        raise InputError(msg)
    return found


def decode_bytes(data: bytes, encoding: str, label: str) -> str:
    "Decode bytes."
    candidates: list[str] = []
    if encoding:
        candidates.append(encoding)
    candidates += ["utf-8-sig", "utf-8", "latin-1"]
    for enc in candidates:
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError) as exc:
            logger.debug("{} is not {}: {}", label, enc, exc)
    return data.decode("utf-8", errors="replace")


def read_source(src: Source, opts: Options, stdin_cache: dict[str, str]) -> tuple[str, str | None]:
    "Read source."
    if src.kind == "stdin":
        if "<stdin>" in stdin_cache:
            return stdin_cache["<stdin>"], None
        try:
            data = sys.stdin.buffer.read(opts.max_bytes + 1)
        except OSError as exc:
            msg = f"cannot read stdin: {exc}"
            raise InputError(msg) from exc
        if len(data) > opts.max_bytes:
            msg = f"stdin exceeds --max-bytes ({opts.max_bytes}); increase the limit"
            raise InputError(msg)
        text = decode_bytes(data, opts.encoding, "<stdin>")
        stdin_cache["<stdin>"] = text
        return text, None

    if src.kind == "url":
        url = src.url or src.label
        request = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{VERSION}"})
        try:
            with urllib.request.urlopen(request, timeout=opts.timeout) as response:
                raw = response.read(opts.max_bytes + 1)
                content_type = response.headers.get_content_type()
                charset = response.headers.get_content_charset()
        except urllib.error.HTTPError as exc:
            msg = f"HTTP {exc.code} for {url}: {exc.reason}"
            raise InputError(msg) from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            msg = f"cannot fetch {url}: {exc}"
            raise InputError(msg) from exc
        if len(raw) > opts.max_bytes:
            msg = f"{url} exceeds --max-bytes ({opts.max_bytes}); increase the limit"
            raise InputError(msg)
        text = decode_bytes(raw, charset or opts.encoding, url)
        return text, content_type

    assert src.path is not None
    try:
        raw = src.path.read_bytes()
    except OSError as exc:
        msg = f"cannot read {src.path}: {exc}"
        raise InputError(msg) from exc
    if len(raw) > opts.max_bytes:
        msg = f"{src.path} exceeds --max-bytes ({opts.max_bytes}); increase the limit"
        raise InputError(msg)
    return decode_bytes(raw, opts.encoding, str(src.path)), None


def detect_format(src: Source, text: str, declared: str | None, opts: Options) -> DocFormat:
    "Detect format."
    if opts.input_format != "auto":
        return opts.input_format
    if declared and "html" in declared.lower():
        return "html"
    if src.path and src.path.suffix.lower() in HTML_EXTS:
        return "html"
    head = text.lstrip()[:1024].lower()
    if head.startswith(("<!doctype html", "<html")):
        return "html"
    if re.match(r"<(?:head|body|div|p|h[1-6]|table|ul|ol|blockquote|pre|section|article)\b", head):
        return "html"
    return "markdown"


def extract_title(text: str, fmt: DocFormat, fallback: str) -> str:
    "Extract title."
    if fmt == "markdown":
        m = re.search(r"^#{1,6}\s+(.+?)\s*#*\s*$", text, re.MULTILINE)
        if m:
            title = TAG_RE.sub("", m.group(1))
            title = re.sub(r"[*_`~\[\]]", "", title).strip()
            if title:
                return title
    else:
        _, found = clean_html(text)
        if found:
            return found
    stem = Path(fallback).stem if fallback != "<stdin>" else "stdin"
    return stem or APP_NAME


def load_documents(opts: Options) -> list[Document]:
    "Load documents."
    sources = expand_sources(opts.sources)
    cache: dict[str, str] = {}
    docs: list[Document] = []
    for src in sources:
        text, declared = read_source(src, opts, cache)
        fmt = detect_format(src, text, declared, opts)
        title = extract_title(text, fmt, src.label)
        docs.append(Document(src, text, fmt, title))
        logger.debug("loaded {} ({} chars, {})", src.label, len(text), fmt)
    return docs


def html_body_fragment(text: str) -> str:
    if has_module("bs4"):
        try:
            soup = BeautifulSoup(text, "html.parser")
            if soup.body:
                return "".join(str(child) for child in soup.body.contents)
        except Exception as exc:
            logger.debug("body extraction failed: {}", exc)
    m = re.search(r"<body[^>]*>(.*?)</body>", text, re.IGNORECASE | re.DOTALL)
    return m.group(1) if m else text


def standalone_html(fragments: Sequence[tuple[str, str]], opts: Options) -> str:
    title = opts.title or (fragments[0][0] if fragments else APP_NAME)
    body_parts: list[str] = []
    for doc_title, fragment in fragments:
        chunk = ""
        if len(fragments) > 1:
            chunk += f'<div class="doc-source">{html.escape(doc_title)}</div>\n'
        chunk += f"<article>\n{fragment.strip()}\n</article>"
        body_parts.append(chunk)
    body = '\n<hr class="doc-separator">\n'.join(body_parts)
    return HTML_TEMPLATE.substitute(version=VERSION, title=html.escape(title, quote=True), css=CSS.strip(), body=body)


def run_to_html(docs: Sequence[Document], opts: Options) -> str:
    "Run to html."
    fragments: list[tuple[str, str]] = []
    for doc in docs:
        if doc.fmt == "html":
            logger.warning("{} is already HTML; passing it through", doc.source.label)
            fragment = html_body_fragment(doc.text) if opts.standalone else doc.text
        else:
            fragment = markdown_to_html(doc.text, opts)
        fragments.append((doc.title, fragment))
    if opts.standalone:
        return standalone_html(fragments, opts)
    if len(fragments) == 1:
        return fragments[0][1].rstrip() + "\n"
    return (
        '\n\n<hr class="doc-separator">\n\n'.join(
            f"<!-- {html.escape(title)} -->\n\n{fragment.strip()}" for title, fragment in fragments
        )
        + "\n"
    )


def run_to_markdown(docs: Sequence[Document], opts: Options) -> str:
    "Run to markdown."
    parts: list[str] = []
    for doc in docs:
        if doc.fmt == "markdown":
            logger.warning("{} is already Markdown; passing it through", doc.source.label)
            md_text = doc.text
        else:
            md_text = html_to_markdown(doc.text, opts)
        if len(docs) > 1:
            label = doc.source.label.replace("--", "- -")
            parts.append(f"<!-- source: {label} -->\n\n{md_text.strip()}")
        else:
            parts.append(md_text.strip())
    return "\n\n---\n\n".join(parts) + "\n"


def run_render(docs: Sequence[Document], opts: Options) -> str:
    "Run render."
    parts: list[str] = []
    for doc in docs:
        if doc.fmt == "html":
            logger.info("{} looks like HTML; converting to Markdown for display", doc.source.label)
            text = html_to_markdown(doc.text, opts)
        else:
            text = doc.text
        if len(docs) > 1:
            label = doc.source.label.replace("`", "'").replace("\n", " ")
            text = f"`{label}`\n\n{text}"
        parts.append(render_markdown(text, opts))
    if len(parts) == 1:
        return parts[0]
    sep = separator_line(resolve_width(opts), get_palette(opts.theme), resolve_color(opts))
    return f"\n\n{sep}\n\n".join(parts)


class Pager:
    _NEXT_PAGE = frozenset({" ", "f", "\x06", "\x1b[6~", "J"})
    _PREV_PAGE = frozenset({"b", "\x02", "\x1b[5~", "B"})
    _NEXT_LINE = frozenset({"j", "\x0e", "\x1b[B"})
    _PREV_LINE = frozenset({"k", "\x10", "\x1b[A"})
    _HALF_DOWN = frozenset({"d", "\x04"})
    _HALF_UP = frozenset({"u", "\x15"})
    _TOP = frozenset({"g", "<", "\x1b[H", "\x1b[1~", "\x1bOH"})
    _BOTTOM = frozenset({"G", ">", "\x1b[F", "\x1b[4~", "\x1bOF"})

    def __init__(self, lines: Sequence[str], *, color: bool) -> None:
        "Initialize the instance state from the supplied arguments."
        self.lines: list[str] = list(lines) or [""]
        self.color = color
        self.top = 0
        self.query: str = ""
        self.matches: list[int] = []
        self.help_mode = False
        self.help_lines: list[str] = PAGER_HELP.strip("\n").split("\n")
        self._fd: int | None = None
        self._old_attrs: Any = None

    def run(self) -> None:

        if termios is None or tty is None or not sys.stdin.isatty() or not sys.stdout.isatty():
            self._dump()
            return
        self._fd = sys.stdin.fileno()
        self._old_attrs = termios.tcgetattr(self._fd)
        try:
            tty.setraw(self._fd)
            self._emit("\x1b[?1049h\x1b[?25l\x1b[2J\x1b[H")
            while True:
                size = shutil.get_terminal_size((DEFAULT_WIDTH, 24))
                self._render(size)
                key = self._read_key()
                if not self._handle_key(key, size):
                    break
        finally:
            with contextlib.suppress(Exception):
                termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old_attrs)
            self._emit("\x1b[?25h" + RESET + "\x1b[?1049l")

    def _emit(self, text: str) -> None:

        with contextlib.suppress(BrokenPipeError, OSError):
            sys.stdout.write(text)
            sys.stdout.flush()

    def _dump(self) -> None:

        with contextlib.suppress(BrokenPipeError, OSError):
            sys.stdout.write("\n".join(self.lines))
            if not self.lines[-1].endswith("\n"):
                sys.stdout.write("\n")
            sys.stdout.flush()

    def _read_key(self) -> str:

        assert self._fd is not None
        first = os.read(self._fd, 1)
        if not first:
            return "q"
        if first != b"\x1b":
            return first.decode("utf-8", "replace")
        seq = ""
        while len(seq) < 12:
            ready, _, _ = select.select([self._fd], [], [], 0.04)
            if not ready:
                break
            byte = os.read(self._fd, 1)
            if not byte:
                break
            seq += byte.decode("utf-8", "replace")
            if seq and seq[0] in "[O" and (seq[-1].isalpha() or seq[-1] == "~"):
                break
        return "\x1b" + seq

    def _content_height(self, size: os.terminal_size) -> int:
        return max(1, size.lines - 1)

    def _max_top(self, height: int) -> int:
        return max(0, len(self._active_lines()) - height)

    def _active_lines(self) -> list[str]:
        return self.help_lines if self.help_mode else self.lines

    def _render(self, size: os.terminal_size) -> None:
        height = self._content_height(size)
        width = max(MIN_WIDTH, size.columns)
        lines = self._active_lines()
        self.top = min(max(0, self.top), self._max_top(height))
        out: list[str] = ["\x1b[H"]
        for row in range(height):
            idx = self.top + row
            raw = lines[idx] if idx < len(lines) else ""
            out.append("\x1b[2K" + pad_ansi(raw, width))
            if row < height - 1:
                out.append("\r\n")
        out.append("\x1b[2K" + self._status(width, height))
        out.append("\x1b[J")
        self._emit("".join(out))

    def _status(self, width: int, height: int) -> str:
        lines = self._active_lines()
        first = self.top + 1
        last = min(self.top + height, len(lines))
        if self.help_mode:
            info = "HELP -- press any key to return"
        elif self.query:
            info = f"/{self.query}  ({len(self.matches)} matches)"
        else:
            info = f"{first}-{last}/{len(lines)}"
        text = f" {APP_NAME}  {info}  |  q:quit  /:search  n:next  h:help "
        text = truncate_ansi(text, width)
        pad = " " * max(0, width - visible_len(text))
        if not self.color:
            return text + pad
        return f"\x1b[7m{text}{pad}{RESET}"

    def _handle_key(self, key: str, size: os.terminal_size) -> bool:
        height = self._content_height(size)
        half = max(1, height // 2)
        max_top = self._max_top(height)

        if self.help_mode:
            self.help_mode = False
            self.top = 0
            return True
        if key in {"q", "Q", "\x1b", "\x03"}:
            return False
        if key in {"h", "?"}:
            self.help_mode = True
            self.top = 0
            return True
        if key in {"/", ":"}:
            self._prompt(key, height)
            return True
        if key in {"n", "N"}:
            if self.query:
                self._jump_match(1 if key == "n" else -1, height)
            else:
                self.top = min(max_top, self.top + (height if key == "n" else -height))
            return True
        if key in self._NEXT_PAGE:
            self.top = min(max_top, self.top + height)
        elif key in self._PREV_PAGE:
            self.top = max(0, self.top - height)
        elif key in self._NEXT_LINE:
            self.top = min(max_top, self.top + 1)
        elif key in self._PREV_LINE:
            self.top = max(0, self.top - 1)
        elif key in self._HALF_DOWN:
            self.top = min(max_top, self.top + half)
        elif key in self._HALF_UP:
            self.top = max(0, self.top - half)
        elif key in self._TOP:
            self.top = 0
        elif key in self._BOTTOM:
            self.top = max_top
        return True

    def _prompt(self, kind: str, height: int) -> None:
        assert self._fd is not None
        prompt = "/" if kind == "/" else ":"
        self._emit(f"\x1b[{height + 1};1H\x1b[2K\x1b[?25h{prompt}")
        chars: list[str] = []
        while True:
            byte = os.read(self._fd, 1)
            if not byte:
                break
            ch = byte.decode("utf-8", "replace")
            if ch in {"\r", "\n"}:
                break
            if ch in {"\x03", "\x1b"}:
                chars = []
                break
            if ch in {"\x7f", "\b"}:
                if chars:
                    chars.pop()
                    self._emit("\b \b")
                continue
            if ch < " " or ch == "\x7f":
                continue
            chars.append(ch)
            self._emit(ch)
        answer = "".join(chars)
        self._emit("\x1b[?25l")
        if kind == "/":
            self.query = answer.strip()
            if self.query:
                needle = self.query.lower()
                self.matches = [i for i, line in enumerate(self.lines) if needle in strip_ansi(line).lower()]
                self._jump_match(1, height)
        elif answer.strip().isdigit():
            self.top = min(self._max_top(height), max(0, int(answer.strip()) - 1))

    def _jump_match(self, direction: int, height: int) -> None:
        if not self.matches:
            self.query = ""
            return
        if direction > 0:
            target = next((m for m in self.matches if m >= self.top + 1), None)
            if target is None:
                target = self.matches[0]
        else:
            target = next((m for m in reversed(self.matches) if m <= self.top - 1), None)
            if target is None:
                target = self.matches[-1]
        self.top = min(self._max_top(height), max(0, target - height // 3))


def write_output(text: str, opts: Options) -> None:
    "Write output."

    payload = text if text.endswith("\n") else text + "\n"
    if opts.output is None or str(opts.output) == "-":
        if opts.pager and not opts.writes_to_file:
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                logger.warning("-p needs an interactive terminal; printing the full document")
            else:
                Pager(payload.splitlines(), color=resolve_color(opts)).run()
                return
        sys.stdout.write(payload)
        sys.stdout.flush()
        return
    assert opts.output is not None
    try:
        opts.output.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(opts.output, payload, encoding="utf-8")
    except OSError as exc:
        msg = f"cannot write {opts.output}: {exc}"
        raise InputError(msg) from exc
    logger.info("wrote {}", opts.output)


def print_doctor(opts: Options) -> None:
    "Print doctor."

    rows: list[tuple[str, str, str]] = [
        ("glow.py", VERSION, ""),
        ("Python", platform.python_version(), ">=3.12 required"),
        ("platform", platform.platform(), ""),
        (
            "terminal",
            f"{shutil.get_terminal_size((DEFAULT_WIDTH, 24)).columns}x{shutil.get_terminal_size((DEFAULT_WIDTH, 24)).lines}",
            "",
        ),
    ]
    for dep in DEPENDENCIES:
        ok = has_module(dep.import_name)
        version = module_version(dep.distribution) if ok else "missing"
        role = dep.purpose + (" (required)" if dep.required else " (optional)")
        rows.append((dep.distribution, version, role))
    rows += [
        ("render backend", resolve_backend(opts), "live"),
        ("color", f"{opts.color} -> {resolve_color(opts)}", "live"),
        ("width", str(resolve_width(opts)), "live"),
        ("md -> html", "markdown-it-py" if has_module("markdown_it") else "builtin", ""),
        ("html -> md", "markdownify" if has_module("markdownify") else "bs4" if has_module("bs4") else "stdlib", ""),
    ]
    name_w = max(len(r[0]) for r in rows)
    ver_w = max(len(r[1]) for r in rows)
    print(f"{'component':<{name_w}}  {'version':<{ver_w}}  note")
    print(f"{'-' * name_w}  {'-' * ver_w}  {'-' * 24}")
    for name, version, note in rows:
        print(f"{name:<{name_w}}  {version:<{ver_w}}  {note}")


class GlowArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise UsageError(message)


def build_parser() -> GlowArgumentParser:
    "Build parser."
    parser = GlowArgumentParser(
        prog=APP_NAME,
        description=(
            "Render Markdown in your terminal, page through it, and convert "
            "between Markdown and HTML.  No subprocess / os.system is used."
        ),
        epilog=(
            "examples:\n"
            "  glow.py README.md\n"
            "  glow.py -p docs/                 browse page by page\n"
            "  glow.py --to-html README.md -o README.html --standalone\n"
            "  glow.py --to-markdown page.html -o page.md\n"
            "  curl-less: glow.py https://example.com/README.md -p\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument(
        "-p", "--pager", action="store_true", help="browse the output page by page (in-process pager, like less)"
    )

    convert = parser.add_mutually_exclusive_group()
    convert.add_argument(
        "-t", "--to-html", "-m", "--md2html", dest="to_html", action="store_true", help="convert Markdown input to HTML"
    )
    convert.add_argument(
        "-T",
        "--to-markdown",
        "--html2md",
        dest="to_markdown",
        action="store_true",
        help="convert HTML input to Markdown",
    )
    parser.add_argument(
        "-i",
        "--input-format",
        choices=("auto", "markdown", "html"),
        default="auto",
        help="force the input format (default: auto-detect)",
    )
    parser.add_argument(
        "-s", "--standalone", action="store_true", help="with --to-html: emit a complete self-contained HTML document"
    )
    parser.add_argument("-I", "--title", default=None, help="document title for --standalone HTML")
    parser.add_argument(
        "-o", "--output", type=Path, default=None, help="write to FILE instead of stdout ('-' = stdout)"
    )

    look = parser.add_argument_group("appearance")
    look.add_argument(
        "-w",
        "--width",
        type=int,
        default=0,
        metavar="COLS",
        help=f"render width (default: terminal width, {MIN_WIDTH}-{MAX_WIDTH})",
    )
    look.add_argument("-n", "--no-wrap", action="store_true", help="do not wrap long lines")
    look.add_argument(
        "-c", "--color", choices=("auto", "always", "never"), default="auto", help="ANSI colour policy (default: auto)"
    )
    look.add_argument(
        "-H", "--theme", choices=("dark", "light", "mono"), default="dark", help="colour theme (default: dark)"
    )
    look.add_argument(
        "-b", "--backend", choices=("auto", "rich", "builtin"), default="auto", help="renderer backend (default: auto)"
    )
    look.add_argument(
        "-S",
        "--show-links",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="show link/image URLs and enable OSC-8 hyperlinks",
    )
    look.add_argument(
        "-r",
        "--raw-html",
        action="store_true",
        help="show raw HTML blocks instead of their text in the builtin renderer",
    )

    io_group = parser.add_argument_group("input / output")
    io_group.add_argument(
        "-e",
        "--encoding",
        default="",
        metavar="ENC",
        help="input text encoding (default: utf-8-sig, then utf-8, latin-1)",
    )
    io_group.add_argument(
        "-M",
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        metavar="SEC",
        help=f"network timeout (default: {DEFAULT_TIMEOUT})",
    )
    io_group.add_argument(
        "-a",
        "--max-bytes",
        type=int,
        default=DEFAULT_MAX_BYTES,
        metavar="N",
        help=f"maximum input size (default: {DEFAULT_MAX_BYTES})",
    )
    io_group.add_argument(
        "-A",
        "--allow-html",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="allow raw HTML inside Markdown (default: escape it)",
    )

    diag = parser.add_argument_group("diagnostics")
    diag.add_argument("-v", "--verbose", action="store_true", help="verbose loguru logging")
    diag.add_argument("-l", "--log-file", type=Path, default=None, metavar="FILE", help="also log to FILE")
    diag.add_argument("-d", "--doctor", action="store_true", help="print dependency/backend information and exit")
    parser.add_argument(
        "sources",
        nargs="*",
        metavar="SOURCE",
        help="file, directory, glob, URL, or '-' for stdin (default: current directory, recursive)",
    )
    return parser


def parse_args(argv: Sequence[str]) -> Options:
    "Parse args."
    parser = build_parser()
    ns = parser.parse_args(list(argv))

    convert: ConvertMode = "render"
    if ns.to_html:
        convert = "to-html"
    elif ns.to_markdown:
        convert = "to-markdown"

    if ns.standalone and convert != "to-html":
        msg = "--standalone requires --to-html"
        raise UsageError(msg)
    if ns.title and convert != "to-html":
        logger.warning("--title is only used with --to-html --standalone")
    if ns.width and not (MIN_WIDTH <= ns.width <= MAX_WIDTH):
        msg = f"--width must be between {MIN_WIDTH} and {MAX_WIDTH}"
        raise UsageError(msg)
    if ns.timeout <= 0:
        msg = "--timeout must be positive"
        raise UsageError(msg)
    if ns.max_bytes <= 0:
        msg = "--max-bytes must be positive"
        raise UsageError(msg)

    opts = Options(
        sources=tuple(ns.sources),
        pager=bool(ns.pager),
        convert=convert,
        input_format=ns.input_format,
        output=ns.output,
        standalone=bool(ns.standalone),
        title=ns.title,
        width=int(ns.width),
        no_wrap=bool(ns.no_wrap),
        color=ns.color,
        theme=ns.theme,
        backend=ns.backend,
        encoding=str(ns.encoding or ""),
        timeout=float(ns.timeout),
        max_bytes=int(ns.max_bytes),
        allow_html=bool(ns.allow_html),
        show_links=bool(ns.show_links),
        raw_html=bool(ns.raw_html),
        log_file=ns.log_file,
        verbose=bool(ns.verbose),
        doctor=bool(ns.doctor),
    )
    if opts.pager and opts.writes_to_file:
        logger.warning("-p is ignored when -o points at a file")
    return opts


def run(opts: Options) -> ExitCode:
    if opts.doctor:
        print_doctor(opts)
        return ExitCode.OK
    docs = load_documents(opts)
    if opts.convert == "to-html":
        result = run_to_html(docs, opts)
    elif opts.convert == "to-markdown":
        result = run_to_markdown(docs, opts)
    else:
        result = run_render(docs, opts)
    write_output(result, opts)
    return ExitCode.OK


def _silence_broken_pipe() -> None:

    with contextlib.suppress(Exception):
        sys.stdout.close()
    with contextlib.suppress(Exception):
        sys.stdout = open(os.devnull, "w", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    "Run the command-line interface."
    bootstrap_logging()
    opts: Options | None = None
    try:
        opts = parse_args(list(argv) if argv is not None else sys.argv[1:])
        configure_logging(opts)
        logger.debug("options: {}", opts)
        return int(run(opts))
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else (0 if code is None else 1)
    except UsageError as exc:
        logger.error("invalid arguments: {}", exc)
        logger.info("run '{} --help' for usage", Path(sys.argv[0]).name)
        return int(ExitCode.USAGE)
    except KeyboardInterrupt:
        logger.warning("interrupted by user")
        return int(ExitCode.INTERRUPTED)
    except BrokenPipeError:
        _silence_broken_pipe()
        return int(ExitCode.OK)
    except GlowError as exc:
        logger.error("{}", exc)
        if opts is not None and opts.verbose:
            logger.opt(exception=True).debug("traceback for the error above")
        return int(ExitCode.ERROR)
    except Exception as exc:
        logger.opt(exception=True).error("unexpected error: {}", exc)
        return int(ExitCode.ERROR)


if __name__ == "__main__":
    raise SystemExit(main())
