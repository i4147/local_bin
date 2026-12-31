#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: py-monolith.py, a web page to single-file HTML inliner.

PURPOSE & SCOPE
- Single-file CLI and library (pure-stdlib port of the Rust monolith utility, limited to what
  the standard library supports) for Linux and Termux/Android; shebang
  "#!/data/data/com.termux/files/usr/bin/env python".
- Fetches a web page (or reads HTML from stdin / a string) and rewrites it into one
  self-contained HTML document: CSS (link stylesheets, inline styles, CSS url() and recursive
  @import), JavaScript, images, fonts, audio, video, favicons and (recursively) iframes are
  inlined as data: URIs or inline elements, leaving no external resource references.
- Dependencies: loguru ("from loguru import logger"; configured at import time) and
  atomic_write imported from the external helper module dh (a small shared utility used across
  this repo; contract: write bytes to a path atomically via a same-directory temp file and
  os.replace). Everything else is stdlib; network access goes through urllib.request behind a
  swappable fetcher callable so tests can inject fakes.
- Not ported and out of scope: browser rendering, cookies, domain allow/deny lists, MHTML,
  noscript extraction, selector-based removal, reader mode.

FUNCTIONAL REQUIREMENTS
- CLI: "py-monolith.py URL [-o OUTPUT] [flags]". URL may be "-" to read the document from
  stdin. Without -o the result is written to stdout (bytes). Exit 0 on success, 1 when
  processing fails (stderr "error: {exception}" prefixed by a red "error" when color is on;
  suppressed by -q/--silent).
- With -o OUTPUT the file is written atomically (dh.atomic_write); "-o -" means stdout; unless
  --silent, stderr gets "saved {n} bytes -> {path}" with "saved" colored green.
- Color on stderr is enabled when stderr is a tty and --no-color is absent; helper wraps text
  as ESC[{code}m...ESC[0m (32 green, 31 red).
- Exclusion flags drop the corresponding elements entirely: --no-audio, --no-css (stylesheets
  and style blocks), --no-fonts (font URLs inside CSS), --no-frames (iframes), --no-images
  (images and icons), --no-js (scripts), --no-links (anchor hrefs and non-stylesheet link
  hrefs), --no-video, --no-metadata (no provenance comment).
- --isolate injects a strict CSP meta tag; --encoding selects the output byte encoding
  (default UTF-8); --base-url overrides relative-URL resolution; --timeout (seconds, default
  30.0), --user-agent (default "monolith-py/2.0"), --insecure (accept invalid TLS certs),
  --ignore-network-errors (asset fetch failures become empty strings instead of fatal
  AssetFetchError; a failed main-document fetch is always fatal), --make-dirs (create missing
  output parent directories), --version -> "monolith.py 2.0.0".
- Flag letters deliberately diverge from upstream monolith where noted in help text: -s is
  no-css, -q is silent, -E is encoding, -e is ignore-network-errors; -a/-F/-l/-v/--no-color
  are Python extensions.

PUBLIC INTERFACE
- __all__ = ["AssetFetchError", "FetchResult", "Monolith", "default_fetcher"].
- Import-time side effects (required): register MIME types via mimetypes.add_type (font/woff
  for .woff, font/woff2 for .woff2, font/ttf for .ttf, font/otf for .otf,
  application/javascript for .mjs, image/svg+xml for .svg); reconfigure loguru by
  logger.remove() then logger.add(sys.stderr, level=os.environ.get("LOGURU_LEVEL", "INFO"),
  format "<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}
  </level>").
- Constants: DEPTH_LIMIT: int = 5 (iframe recursion); CSS_DEPTH_LIMIT: int = 5 (@import
  recursion); DEFAULT_USER_AGENT: str = "monolith-py/2.0"; DEFAULT_TIMEOUT: float = 30.0;
  Fetcher = Callable[..., FetchResult].
- @dataclass FetchResult: url: str, status: int, content: bytes, content_type: str = "",
  charset: str = "utf-8", headers: dict[str, str] = field(default_factory=dict).
- class AssetFetchError(Exception): raised for a failed asset fetch when
  ignore_network_errors is off.
- def default_fetcher(url: str, *, timeout: float, user_agent: str, insecure: bool, ctx:
  Monolith) -> FetchResult: urllib.request-based; URLs not starting with http://, https://,
  file:// or ftp:// are mapped to an existing local path's file:// URI or prefixed "http://";
  sends the User-Agent header; insecure uses ssl._create_unverified_context(); returns the
  final URL, status (default 200), content, Content-Type header, charset parsed from it, and
  all headers.
- Module helpers (exact signatures): _guess_mime(url: str) -> str (extension-based, query and
  fragment stripped, _EXT_MIME fallback, else application/octet-stream); _is_font(mime: str)
  -> bool (font/ prefix, "font" substring, or application/vnd.ms-fontobject /
  application/x-font-ttf); _is_image(mime: str) -> bool (image/ prefix); _data_uri(content:
  bytes, mime: str) -> str ("data:{mime};base64,{b64}"); _attr_escape(value: str) -> str (&
  then double-quote); _text_escape(text: str) -> str (&, <, >); _escape_js(text: str) -> str
  (rewrites "</script" case-insensitively to "<\/script" so it cannot terminate an inline
  script); _find_base(html: str) -> str (regex on <base ... href=...>); _charset_from_ct(
  content_type: str) -> str.
- Regexes: _CSS_IMPORT_RE matching @import url("x") / @import "x" forms (IGNORECASE, trailing
  media/semicolon consumed); _CSS_URL_RE matching url("x") / url('x') / url(x)
  (IGNORECASE); _BASE_RE matching <base ... href="..."> (IGNORECASE).
- class Monolith: construct Monolith(url: str, *, fetcher: Fetcher | None = None) (lazy, no
  I/O); chainable option setters returning self: no_css(), no_images(), no_js(), no_frames(),
  no_links(), no_metadata(), no_audio(), no_video(), no_fonts(), timeout(seconds: float),
  user_agent(ua: str), base_url(url: str), isolate(value: bool = True), encoding(enc: str),
  ignore_network_errors(value: bool = True), insecure(value: bool = True), make_dirs(value:
  bool = True). Accessors: ok() -> bool (processes once, catches every exception into
  self._error, never raises), html property -> str (UTF-8-ish decode of the result), data
  property -> bytes (self._encoding or utf-8, errors="replace"), error property ->
  Exception | None. save(path: str | Path) -> None ("-" writes to sys.stdout.buffer; creates
  parent dirs when make_dirs; otherwise dh.atomic_write). Classmethod from_string(html: str,
  base_url: str = "", *, fetcher: Fetcher | None = None) -> Monolith (no network for the
  body; base_url defaults to "about:blank" as the URL).
- def build_parser() -> argparse.ArgumentParser; def _ansi(code: str, text: str, enabled:
  bool) -> str; def main(argv: list[str] | None = None) -> int; guard
  "if __name__ == '__main__': raise SystemExit(main())".
- argparse (description "Save a web page as a single self-contained HTML file (pure-stdlib
  port of Y2Z/monolith)."): positional url; -o/--output default None; store-true flags -a/
  --no-audio, -s/--no-css, -f/--no-fonts, -F/--no-frames, -i/--no-images, -j/--no-js, -l/
  --no-links, -M/--no-metadata, -v/--no-video, -q/--silent, -I/--isolate, -n/--no-color,
  -D/--make-dirs, -e/--ignore-network-errors, -k/--insecure; -t/--timeout float default
  DEFAULT_TIMEOUT; -u/--user-agent default DEFAULT_USER_AGENT; -b/--base-url default None;
  -E/--encoding default None; -V/--version -> "monolith.py 2.0.0".

ARCHITECTURE & ALGORITHMS
- Parsing uses html.parser.HTMLParser with convert_charrefs=True via an internal _Rewriter
  (constructed as _Rewriter(ctx, base, depth)) that emits reconstructed HTML into a list and
  joins it; the void-element set {area, base, br, col, embed, hr, img, input, link, meta,
  param, source, track, wbr} gets no end tags; declarations, comments and processing
  instructions are re-emitted verbatim.
- The rewriter tracks a "skip until end tag" mode used after emitting a replacement element
  (inlined script or iframe) or dropping an element (no-js script, no-css style) so the
  original body and end tag are discarded; text data inside <style> is CSS-processed against
  the style base, inside <script> it is _escape_js'd, elsewhere _text_escape'd.
- Element handling: <base> tags are dropped (the href was consumed in a pre-pass via
  _find_base and joined onto the document base with urljoin); <link rel=stylesheet> becomes
  an inline <style> block holding the fetched, recursively processed CSS (newlines around
  the CSS); <link rel=icon> href becomes a data: URI (dropped under --no-images); any other
  <link> with an href is dropped under --no-links; external <script src> bodies are fetched
  and inlined; <img>/<source> inline src and srcset (kind images), <video> src/poster/srcset,
  <audio> src/srcset; srcset entries are comma-split, each URL inlined, descriptors kept,
  re-joined with ", "; <iframe src> is replaced by the fully processed sub-document;
  <a> hrefs are stripped under --no-links; every element's style="" attribute value is
  CSS-processed (url(...) inlined).
- URL classification: references starting with data:, javascript:, about:, #, mailto:, tel:
  or blob: (case-insensitive) are left untouched; everything else is resolved against the
  current base with urljoin and fetched.
- Fetch layer: _fetch_bytes caches per-URL bytes in a dict (_visited_assets) and raises
  AssetFetchError (chained from the original exception) unless ignore_network_errors, in
  which case callers substitute empty values; _fetch_data_uri wraps bytes as a data: URI
  using _guess_mime of the URL; _fetch_text decodes via _decode (utf-8, then latin-1, then
  utf-8 with errors="replace").
- Recursion guards: a single visited-URL set shared by iframe inlining and CSS @import
  prevents cycles; depth counters cap iframes at DEPTH_LIMIT and @import chains at
  CSS_DEPTH_LIMIT (over-limit imports are dropped).
- CSS processing (_process_css(css, base, depth)): first @import replacement (fetch the
  imported sheet, recursively process it, depth-limited and cycle-guarded), then url(...)
  replacement (skip data:/#/javascript: refs; resolve; under --no-fonts font-mimed URLs and
  under --no-images image-mimed URLs become "url()"; failed fetches also become "url()";
  otherwise url(data:...)).
- Document assembly (_process): source is either the injected string, stdin (url "-"), or a
  fetched main document (base = final fetched URL, overridden by an explicit base_url; a
  <base> tag inside the document is joined on top); the HTML is processed at depth 0 and the
  result passes through meta injection; any exception is stored and ok() becomes False.
- Meta injection (depth 0 only): unless --no-metadata, insert the comment
  "<!-- Saved by monolith.py from {source} at {timestamp} -->" right after a leading DOCTYPE
  (or at the very start), timestamp formatted "%Y-%m-%dT%H:%M:%SZ" in UTC, source being the
  original URL or "(stdin)"; then, when no <meta ... charset=...> exists, insert
  '<meta charset="{encoding or utf-8, lowercased}">' right after <head...> (or at the start);
  when isolated, additionally insert the CSP meta '<meta http-equiv="Content-Security-Policy"
  content="default-src 'none'; img-src data:; media-src data:; font-src data:; style-src
  'unsafe-inline'; script-src 'unsafe-inline';">' at the same position.
- main() wiring: apply only the store_true/string options that are set, always apply timeout,
  user_agent, ignore_network_errors, insecure and make_dirs; success writes via save() or
  stdout.buffer; failures exit 1.

EDGE CASES & ERROR HANDLING
- A failed main-document fetch always fails the run; asset failures are fatal by default and
  degrade to empty strings with --ignore-network-errors.
- Relative and scheme-less URLs: existing local paths become file:// URIs, other bare hosts
  are assumed http://.
- Inline scripts containing "</script" are escaped so the document stays parseable.
- Void elements never receive end tags; self-closing syntax is preserved with " /".
- Character data is HTML-escaped on re-emit; attribute values are ampersand/quote-escaped.
- stdin mode reads sys.stdin as text; "-" as output writes bytes to stdout.
- All processing exceptions are captured on the instance (never raised from ok()/html).

NON-FUNCTIONAL
- Deterministic output for fixed inputs: attribute order preserved from the source, base64
  data URIs without whitespace, optional metadata comment disabled by --no-metadata.
- Per-URL asset caching avoids refetching shared resources; depth caps bound recursion.
- Output writes are atomic (temp file + replace); stdout paths bypass the filesystem.
- Only stdlib + loguru + the dh helper; no CSS-selector engine or browser dependency."""

from __future__ import annotations
import argparse
import base64
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
import mimetypes
import os
from pathlib import Path
import re
import sys
from typing import Any
import urllib.error
import urllib.request

from dh import atomic_write
from loguru import logger


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

__all__: list[str] = ["AssetFetchError", "FetchResult", "Monolith", "default_fetcher"]

# Register a few MIME types that the stdlib doesn't know by default.
mimetypes.add_type("font/woff", ".woff")
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("font/ttf", ".ttf")
mimetypes.add_type("font/otf", ".otf")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("image/svg+xml", ".svg")

DEPTH_LIMIT: int = 5
CSS_DEPTH_LIMIT: int = 5
DEFAULT_USER_AGENT: str = "monolith-py/2.0"
DEFAULT_TIMEOUT: float = 30.0

# Void elements (no end tag). End tags for these are dropped on emit.
_VOID: set[str] = {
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

_EXT_MIME: dict[str, str] = {
    "woff": "font/woff",
    "woff2": "font/woff2",
    "ttf": "font/ttf",
    "otf": "font/otf",
    "eot": "application/vnd.ms-fontobject",
    "js": "application/javascript",
    "mjs": "application/javascript",
    "css": "text/css",
    "svg": "image/svg+xml",
}

# @import "x"; | @import url("x"); | @import url(x);  (optionally w/ media)
_CSS_IMPORT_RE = re.compile(
    r'@import\s+(?:url\(\s*["\']?([^"\')\s]+)["\']?\s*\)|["\']([^"\']+)["\'])' r"[^;]*;?", re.IGNORECASE
)
# url("x") | url('x') | url(x)
_CSS_URL_RE = re.compile(r'url\(\s*(["\']?)([^"\')]+)\1\s*\)', re.IGNORECASE)
_BASE_RE = re.compile(r'<base\s+[^>]*href\s*=\s*["\']?([^"\'>\s]+)', re.IGNORECASE)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _guess_mime(url: str) -> str:
    """Return the MIME type for ``url`` based on its path extension."""
    path = url.split("#", 1)[0].split("?", 1)[0]
    mime, _ = mimetypes.guess_type(path)
    if mime:
        return mime
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return _EXT_MIME.get(ext, "application/octet-stream")


def _is_font(mime: str) -> bool:
    return (
        mime.startswith("font/")
        or "font" in mime
        or mime in ("application/vnd.ms-fontobject", "application/x-font-ttf")
    )


def _is_image(mime: str) -> bool:
    return mime.startswith("image/")


def _data_uri(content: bytes, mime: str) -> str:
    """Encode ``content`` as a ``data:`` URI (base64, deterministic)."""
    return "data:{};base64,{}".format(mime, base64.b64encode(content).decode("ascii"))


def _attr_escape(value: str) -> str:
    return value.replace("&", "&amp;").replace('"', "&quot;")


def _text_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _escape_js(text: str) -> str:
    # Prevent ``</script>`` from terminating an inline script early.
    return re.sub(r"</(script)", r"<\/\1", text, flags=re.IGNORECASE)


def _find_base(html: str) -> str:
    m = _BASE_RE.search(html)
    return m.group(1) if m else ""


def _charset_from_ct(content_type: str) -> str:
    for part in content_type.split(";"):
        part = part.strip().lower()
        if part.startswith("charset="):
            return part.split("=", 1)[1].strip("\"'")
    return "utf-8"


# --------------------------------------------------------------------------- #
# Fetcher seam
# --------------------------------------------------------------------------- #
@dataclass
class FetchResult:
    """Result of fetching a single URL."""

    url: str
    status: int
    content: bytes
    content_type: str = ""
    charset: str = "utf-8"
    headers: dict[str, str] = field(default_factory=dict)


# A fetcher is called as ``fetcher(url, *, timeout, user_agent, insecure, ctx)``
# and returns a :class:`FetchResult`. Tests inject a fake to avoid network.
Fetcher = Callable[..., FetchResult]


class AssetFetchError(Exception):
    """Raised when an asset fetch fails and ``ignore_network_errors`` is off."""


def default_fetcher(url: str, *, timeout: float, user_agent: str, insecure: bool, ctx: Monolith) -> FetchResult:
    """Default network fetcher built on :mod:`urllib.request`."""
    import ssl

    if not url.startswith(("http://", "https://", "file://", "ftp://")):
        # Bare existing file path -> file URI; otherwise assume http.
        p = Path(url)
        if p.exists():
            url = p.resolve().as_uri()
        else:
            url = "http://" + url
    headers = {"User-Agent": user_agent or DEFAULT_USER_AGENT}
    req = urllib.request.Request(url, headers=headers)
    ssl_ctx = ssl._create_unverified_context() if insecure else None
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx) as resp:
        content = resp.read()
        ct = resp.headers.get("Content-Type", "")
        final_url = resp.geturl()
        status = getattr(resp, "status", 200) or 200
        return FetchResult(
            url=final_url,
            status=status,
            content=content,
            content_type=ct,
            charset=_charset_from_ct(ct),
            headers=dict(resp.headers),
        )


# --------------------------------------------------------------------------- #
# HTML rewriter (inlines everything)
# --------------------------------------------------------------------------- #
class _Rewriter(HTMLParser):
    """Streaming HTML rewriter that inlines external resources in place."""

    def __init__(self, ctx: Monolith, base: str, depth: int) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(convert_charrefs=True)
        self.ctx = ctx
        self._base = base
        self._depth = depth
        self.out: list[str] = []
        self._skip_until: str | None = None
        self._in_style = False
        self._style_base = base
        self._in_script = False

    # -- URL helpers ------------------------------------------------------- #
    def _resolve(self, href: str) -> str:
        from urllib.parse import urljoin

        if not href:
            return href
        return urljoin(self._base, href)

    def _is_external_ref(self, value: str) -> bool:
        v = (value or "").strip().lower()
        return not v.startswith(("data:", "javascript:", "about:", "#", "mailto:", "tel:", "blob:"))

    def _inline_url(self, value: str) -> str:
        """Fetch ``value`` and return a ``data:`` URI (or original if local)."""
        if not value or not self._is_external_ref(value):
            return value
        return self.ctx._fetch_data_uri(self._resolve(value))

    # -- HTMLParser callbacks --------------------------------------------- #
    def handle_decl(self, decl: str) -> None:
        "Handle decl."
        if self._skip_until:
            return
        self.out.append(f"<!{decl}>")

    def handle_comment(self, data: str) -> None:
        "Handle comment."
        if self._skip_until:
            return
        self.out.append(f"<!--{data}-->")

    def handle_pi(self, data: str) -> None:
        "Handle pi."
        if self._skip_until:
            return
        self.out.append(f"<?{data}>")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        "Handle starttag."
        self._dispatch(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        "Handle startendtag."
        self._dispatch(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        "Handle endtag."
        tag_l = tag.lower()
        if self._skip_until:
            if tag_l == self._skip_until:
                self._skip_until = None
            return
        if tag_l in _VOID:
            return
        if self._in_style and tag_l == "style":
            self._in_style = False
            self.out.append("</style>")
            return
        if self._in_script and tag_l == "script":
            self._in_script = False
            self.out.append("</script>")
            return
        self.out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        "Handle data."
        if self._skip_until:
            return
        if self._in_style:
            self.out.append(self.ctx._process_css(data, self._style_base, 0))
            return
        if self._in_script:
            self.out.append(_escape_js(data))
            return
        self.out.append(_text_escape(data))

    # -- dispatch ---------------------------------------------------------- #
    def _dispatch(self, tag: str, attrs: list[tuple[str, str | None]], self_closing: bool) -> None:
        if self._skip_until:
            return
        tag_l = tag.lower()
        if tag_l == "base":
            return  # base already consumed in pre-pass
        if tag_l == "link":
            out = self._handle_link(attrs, self_closing)
            if out is not None:
                self.out.append(out)
            return
        if tag_l == "script":
            out = self._handle_script(attrs, self_closing)
            if out is not None:
                self.out.append(out)
            return
        if tag_l == "style":
            out = self._handle_style(attrs, self_closing)
            if out is not None:
                self.out.append(out)
            return
        if tag_l == "img":
            out = self._handle_media(tag, attrs, self_closing, "images", ("src", "srcset"))
            if out is not None:
                self.out.append(out)
            return
        if tag_l == "source":
            out = self._handle_media(tag, attrs, self_closing, "images", ("src", "srcset"))
            if out is not None:
                self.out.append(out)
            return
        if tag_l == "video":
            out = self._handle_media(tag, attrs, self_closing, "video", ("src", "poster", "srcset"))
            if out is not None:
                self.out.append(out)
            return
        if tag_l == "audio":
            out = self._handle_media(tag, attrs, self_closing, "audio", ("src", "srcset"))
            if out is not None:
                self.out.append(out)
            return
        if tag_l == "iframe":
            out = self._handle_iframe(attrs, self_closing)
            if out is not None:
                self.out.append(out)
            return
        if tag_l == "a":
            attrs = self._handle_anchor(attrs)
        # generic: process inline style="" attribute, then emit
        attrs = self._process_style_attr(attrs)
        self.out.append(self._render(tag, attrs, self_closing))

    # -- tag-specific handlers -------------------------------------------- #
    def _handle_link(self, attrs: Iterable[Any], sc: Any) -> str | None:
        am = {k.lower(): v for k, v in attrs}
        rel = (am.get("rel") or "").lower()
        href = am.get("href")
        if href and self._is_external_ref(href):
            if "stylesheet" in rel:
                if self.ctx._no_css:
                    return None
                css = self.ctx._fetch_text(self._resolve(href))
                processed = self.ctx._process_css(css, self._resolve(href), 0)
                return f"<style>\n{processed}\n</style>"
            if "icon" in rel:
                if self.ctx._no_images:
                    return None
                uri = self._inline_url(href)
                new = [(k, v) for k, v in attrs if k.lower() != "href"]
                new.append(("href", uri))
                return self._render("link", new, sc)
        if self.ctx._no_links and href:
            return None  # drop non-stylesheet external <link> when stripping
        return self._render("link", attrs, sc)

    def _handle_script(self, attrs: Iterable[Any], sc: Any) -> str | None:
        am = {k.lower(): v for k, v in attrs}
        src = am.get("src")
        if self.ctx._no_js:
            if not sc:
                self._skip_until = "script"
            return None
        if src and self._is_external_ref(src):
            js = self.ctx._fetch_text(self._resolve(src))
            new = [(k, v) for k, v in attrs if k.lower() != "src"]
            attr_str = self._render_attrs(new)
            self._skip_until = "script"  # drop original (empty) body + endtag
            return f"<script{attr_str}>\n{_escape_js(js)}\n</script>"
        attr_str = self._render_attrs(attrs)
        self._in_script = True
        return f"<script{attr_str}>"

    def _handle_style(self, attrs: Any, sc: Any) -> str | None:
        if self.ctx._no_css:
            if not sc:
                self._skip_until = "style"
            return None
        attr_str = self._render_attrs(attrs)
        self._in_style = True
        self._style_base = self._base
        return f"<style{attr_str}>"

    def _handle_media(self, tag: str, attrs: Iterable[Any], sc: Any, kind: Any, url_attrs: Any) -> str | None:
        flag = {"images": self.ctx._no_images, "video": self.ctx._no_video, "audio": self.ctx._no_audio}[kind]
        if flag:
            return None
        new = []
        for k, v in attrs:
            kl = k.lower()
            if kl in url_attrs and v:
                if kl == "srcset":
                    new.append((k, self._inline_srcset(v)))
                else:
                    new.append((k, self._inline_url(v)))
            else:
                new.append((k, v))
        new = self._process_style_attr(new)
        return self._render(tag, new, sc)

    def _handle_iframe(self, attrs: Iterable[Any], sc: Any):
        if self.ctx._no_frames:
            return None
        am = {k.lower(): v for k, v in attrs}
        src = am.get("src")
        if not src or not self._is_external_ref(src):
            return self._render("iframe", attrs, sc)
        inlined = self.ctx._inline_iframe(self._resolve(src), self._depth)
        self._skip_until = "iframe"  # drop original fallback content + endtag
        return inlined

    def _handle_anchor(self, attrs: Iterable[Any]):
        if self.ctx._no_links:
            return [(k, v) for k, v in attrs if k.lower() != "href"]
        return attrs

    def _process_style_attr(self, attrs: Iterable[Any]):
        out = []
        for k, v in attrs:
            if k and k.lower() == "style" and v:
                out.append((k, self.ctx._process_css(v, self._base, 0)))
            else:
                out.append((k, v))
        return out

    def _inline_srcset(self, value: str) -> str:
        items = []
        for item in value.split(","):
            item = item.strip()
            if not item:
                continue
            bits = item.split(None, 1)
            url = bits[0]
            descriptor = bits[1] if len(bits) > 1 else ""
            if self._is_external_ref(url):
                uri = self.ctx._fetch_data_uri(self._resolve(url))
            else:
                uri = url
            items.append((f"{uri} {descriptor}").rstrip())
        return ", ".join(items)

    # -- rendering --------------------------------------------------------- #
    def _render_attrs(self, attrs: Iterable[Any]) -> str:
        parts = []
        for k, v in attrs:
            if v is None:
                parts.append(k)
            else:
                parts.append(f'{k}="{_attr_escape(v)}"')
        return (" " + " ".join(parts)) if parts else ""

    def _render(self, tag: str, attrs: Any, self_closing: bool) -> str:
        return "<{}{}{}>".format(tag, self._render_attrs(attrs), " /" if self_closing else "")


# --------------------------------------------------------------------------- #
# Monolith
# --------------------------------------------------------------------------- #
class Monolith:
    """Save a web page as a single self-contained HTML file.

    Construct with a URL (lazy -- no I/O). Chain option setters, then call
    :meth:`ok` to process. Read :attr:`html` / :attr:`data`, or call
    :meth:`save`.
    """

    def __init__(self, url: str, *, fetcher: Fetcher | None = None) -> None:
        "Initialize the instance state from the supplied arguments."
        self._url = url
        self._fetcher: Fetcher = fetcher or default_fetcher
        self._source_html: str | None = None
        self._source_url: str = url
        self._base_url_override: str | None = None
        # options
        self._no_css = False
        self._no_images = False
        self._no_js = False
        self._no_frames = False
        self._no_links = False
        self._no_metadata = False
        self._no_audio = False
        self._no_video = False
        self._no_fonts = False
        self._timeout: float = DEFAULT_TIMEOUT
        self._user_agent: str = DEFAULT_USER_AGENT
        self._insecure = False
        self._ignore_network_errors = False
        self._make_dirs = False
        self._isolate = False
        self._encoding: str | None = None
        # result
        self._ok: bool | None = None
        self._html: str = ""
        self._error: Exception | None = None
        # processing state (populated in _process)
        self._visited: set[str] = set()
        self._visited_assets: dict[str, bytes] = {}

    # -- chainable option setters (each returns self) --------------------- #
    def no_css(self) -> Monolith:
        self._no_css = True
        return self

    def no_images(self) -> Monolith:
        self._no_images = True
        return self

    def no_js(self) -> Monolith:
        self._no_js = True
        return self

    def no_frames(self) -> Monolith:
        self._no_frames = True
        return self

    def no_links(self) -> Monolith:
        self._no_links = True
        return self

    def no_metadata(self) -> Monolith:
        self._no_metadata = True
        return self

    def no_audio(self) -> Monolith:
        self._no_audio = True
        return self

    def no_video(self) -> Monolith:
        self._no_video = True
        return self

    def no_fonts(self) -> Monolith:
        self._no_fonts = True
        return self

    def timeout(self, seconds: float) -> Monolith:
        self._timeout = float(seconds)
        return self

    def user_agent(self, ua: str) -> Monolith:
        self._user_agent = ua
        return self

    def base_url(self, url: str) -> Monolith:
        self._base_url_override = url
        return self

    def isolate(self, value: bool = True) -> Monolith:
        self._isolate = value
        return self

    def encoding(self, enc: str) -> Monolith:
        self._encoding = enc
        return self

    def ignore_network_errors(self, value: bool = True) -> Monolith:
        self._ignore_network_errors = value
        return self

    def insecure(self, value: bool = True) -> Monolith:
        self._insecure = value
        return self

    def make_dirs(self, value: bool = True) -> Monolith:
        "Create dirs."
        self._make_dirs = value
        return self

    # -- result accessors -------------------------------------------------- #
    def ok(self) -> bool:
        """Process the document (idempotent). Return ``True`` on success."""
        if self._ok is None:
            self._process()
        return bool(self._ok)

    @property
    def html(self) -> str:
        """The serialized single-file HTML (str, UTF-8 decoded)."""
        if self._ok is None:
            self._process()
        return self._html

    @property
    def data(self) -> bytes:
        """The serialized HTML as bytes (encoded with ``encoding`` or UTF-8)."""
        enc = self._encoding or "utf-8"
        return self.html.encode(enc, errors="replace")

    @property
    def error(self) -> Exception | None:
        """The last exception, if processing failed (``None`` on success)."""
        return self._error

    def save(self, path: str | Path) -> None:
        """Write the result to ``path``. Use ``"-"`` for stdout."""
        if not self._ok:
            self.ok()
        target = str(path)
        data = self.data
        if target == "-":
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
            return
        p = Path(path)
        if self._make_dirs and p.parent and not p.parent.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(p, data)

    # -- classmethod for local input -------------------------------------- #
    @classmethod
    def from_string(cls, html: str, base_url: str = "", *, fetcher: Fetcher | None = None) -> Monolith:
        """Build a :class:`Monolith` from an HTML string (no network for body)."""
        m = cls(base_url or "about:blank", fetcher=fetcher)
        m._source_html = html
        m._base_url_override = base_url or None
        return m

    # -- internals --------------------------------------------------------- #
    def _process(self) -> None:
        from urllib.parse import urljoin

        try:
            self._visited = set()
            self._visited_assets = {}
            if self._source_html is not None:
                html = self._source_html
                base = self._base_url_override or self._source_url or ""
            else:
                url = self._url
                if url == "-":
                    html = sys.stdin.read()
                    base = self._base_url_override or ""
                else:
                    res = self._fetch_main(url)
                    html = self._decode(res.content)
                    base = res.url or url
                    if self._base_url_override:
                        base = self._base_url_override
            ibase = _find_base(html)
            if ibase:
                base = urljoin(base, ibase) if base else ibase
            self._html = self._process_html(html, base, 0)
            self._ok = True
        except Exception as exc:  # record, don't raise (CLI handles exit)
            self._error = exc
            self._ok = False

    def _fetch_main(self, url: str) -> FetchResult:
        return self._fetcher(url, timeout=self._timeout, user_agent=self._user_agent, insecure=self._insecure, ctx=self)

    def _fetch_bytes(self, url: str) -> bytes | None:
        """Fetch ``url`` bytes. Returns ``None`` if skipped (ignore-errors)."""
        if url in self._visited_assets:
            return self._visited_assets[url]
        try:
            res = self._fetcher(
                url, timeout=self._timeout, user_agent=self._user_agent, insecure=self._insecure, ctx=self
            )
        except Exception as exc:
            if self._ignore_network_errors:
                return None
            raise AssetFetchError(url) from exc
        content = res.content
        self._visited_assets[url] = content
        return content

    def _fetch_data_uri(self, url: str) -> str:
        content = self._fetch_bytes(url)
        if content is None:
            return ""
        return _data_uri(content, _guess_mime(url))

    def _fetch_text(self, url: str) -> str:
        content = self._fetch_bytes(url)
        if content is None:
            return ""
        return self._decode(content)

    def _decode(self, content: bytes) -> str:
        for enc in ("utf-8", "latin-1"):
            try:
                return content.decode(enc)
            except UnicodeDecodeError:
                continue
        return content.decode("utf-8", errors="replace")

    def _process_html(self, html: str, base: str, depth: int) -> str:
        rw = _Rewriter(self, base, depth)
        rw.feed(html)
        rw.close()
        out = "".join(rw.out)
        if depth == 0:
            out = self._inject_meta(out)
        return out

    def _inline_iframe(self, url: str, depth: int) -> str:
        from urllib.parse import urljoin

        if depth >= DEPTH_LIMIT or url in self._visited:
            return ""
        self._visited.add(url)
        content = self._fetch_bytes(url)
        if content is None:
            return ""
        html = self._decode(content)
        base = url
        ibase = _find_base(html)
        if ibase:
            base = urljoin(url, ibase)
        return self._process_html(html, base, depth + 1)

    def _process_css(self, css: str, base: str, depth: int) -> str:
        # @import (recursive)
        from urllib.parse import urljoin

        def import_repl(m: re.Match) -> str:
            u = m.group(1) or m.group(2)
            if not u:
                return m.group(0)
            if depth >= CSS_DEPTH_LIMIT:
                return ""
            resolved = urljoin(base, u)
            if resolved in self._visited:
                return ""
            self._visited.add(resolved)
            content = self._fetch_bytes(resolved)
            if content is None:
                return ""
            sub = self._decode(content)
            return self._process_css(sub, resolved, depth + 1)

        css = _CSS_IMPORT_RE.sub(import_repl, css)

        # url(...)
        def url_repl(m: re.Match) -> str:
            u = m.group(2).strip().strip("\"'")
            if (not u) or u.lower().startswith(("data:", "#", "javascript:")):
                return m.group(0)
            resolved = urljoin(base, u)
            mime = _guess_mime(resolved)
            if self._no_fonts and _is_font(mime):
                return "url()"
            if self._no_images and _is_image(mime):
                return "url()"
            content = self._fetch_bytes(resolved)
            if content is None:
                return "url()"
            return f"url({_data_uri(content, mime)})"

        css = _CSS_URL_RE.sub(url_repl, css)
        return css

    def _inject_meta(self, html: str) -> str:
        # 1. metadata comment (timestamp + source URL)
        if not self._no_metadata:
            ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            src = self._source_url or self._url or "(stdin)"
            comment = f"<!-- Saved by monolith.py from {src} at {ts} -->"
            m = re.match(r"\s*<!DOCTYPE[^>]*>\s*", html, re.IGNORECASE)
            if m:
                html = html[: m.end()] + comment + "\n" + html[m.end() :]
            else:
                html = comment + "\n" + html
        # 2. meta charset (if absent)
        if not re.search(r"<meta[^>]+charset\s*=", html, re.IGNORECASE):
            name = (self._encoding or "utf-8").lower()
            mc = f'<meta charset="{name}">'
            m = re.search(r"<head[^>]*>", html, re.IGNORECASE)
            if m:
                html = html[: m.end()] + mc + html[m.end() :]
            else:
                html = mc + html
        # 3. isolate CSP
        if self._isolate:
            csp = (
                '<meta http-equiv="Content-Security-Policy" '
                "content=\"default-src 'none'; img-src data:; "
                "media-src data:; font-src data:; "
                "style-src 'unsafe-inline'; script-src 'unsafe-inline';"
                '">'
            )
            m = re.search(r"<head[^>]*>", html, re.IGNORECASE)
            if m:
                html = html[: m.end()] + csp + html[m.end() :]
            else:
                html = csp + html
        return html


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    """Build parser."""
    parser = argparse.ArgumentParser(
        description="Save a web page as a single self-contained HTML file (pure-stdlib port of Y2Z/monolith)."
    )
    parser.add_argument("url", help="URL to fetch, or '-' to read HTML from stdin")
    parser.add_argument("-o", "--output", default=None, help="write output to file ('-' for stdout; default stdout)")
    parser.add_argument("-a", "--no-audio", action="store_true", default=False, help="exclude audio")
    parser.add_argument(
        "-s", "--no-css", action="store_true", default=False, help="exclude CSS (upstream: -s exclude styles)"
    )
    parser.add_argument("-f", "--no-fonts", action="store_true", default=False, help="exclude fonts")
    parser.add_argument("-F", "--no-frames", action="store_true", default=False, help="exclude iframes (extension)")
    parser.add_argument("-i", "--no-images", action="store_true", default=False, help="exclude images")
    parser.add_argument("-j", "--no-js", action="store_true", default=False, help="exclude JavaScript")
    parser.add_argument(
        "-l", "--no-links", action="store_true", default=False, help="strip link/anchor hrefs (extension)"
    )
    parser.add_argument(
        "-M", "--no-metadata", action="store_true", default=False, help="don't add timestamp/URL comment (upstream -M)"
    )
    parser.add_argument("-v", "--no-video", action="store_true", default=False, help="exclude video (extension)")
    parser.add_argument(
        "-q", "--silent", action="store_true", default=False, help="suppress informational output (upstream: -q quiet)"
    )
    parser.add_argument(
        "-t", "--timeout", type=float, default=DEFAULT_TIMEOUT, help="network request timeout in seconds"
    )
    parser.add_argument("-u", "--user-agent", default=DEFAULT_USER_AGENT, help="custom User-Agent string")
    parser.add_argument("-b", "--base-url", default=None, help="custom base URL for resolving relative refs")
    parser.add_argument("-E", "--encoding", default=None, help="output encoding (upstream -E; default utf-8)")
    parser.add_argument(
        "-I", "--isolate", action="store_true", default=False, help="isolate the document (inject strict CSP)"
    )
    parser.add_argument(
        "-n",
        "--no-color",
        action="store_true",
        default=False,
        help="suppress ANSI color in stderr messages (extension)",
    )
    parser.add_argument(
        "-D", "--make-dirs", action="store_true", default=False, help="create missing directories in the output path"
    )
    parser.add_argument(
        "-e",
        "--ignore-network-errors",
        action="store_true",
        default=False,
        help="ignore network errors when fetching assets",
    )
    parser.add_argument(
        "-k", "--insecure", action="store_true", default=False, help="accept invalid X.509 (TLS) certificates"
    )
    parser.add_argument(
        "-V", "--version", action="version", version="monolith.py 2.0.0", help="show program's version number and exit"
    )
    return parser


def _ansi(code: str, text: str, enabled: bool) -> str:
    if not enabled:
        return text
    return f"\033[{code}m{text}\033[0m"


def main(argv: list[str] | None = None) -> int:
    "Run the command-line interface."
    args = build_parser().parse_args(argv)
    use_color = (not args.no_color) and sys.stderr.isatty()
    m = Monolith(args.url)
    if args.no_audio:
        m.no_audio()
    if args.no_css:
        m.no_css()
    if args.no_fonts:
        m.no_fonts()
    if args.no_frames:
        m.no_frames()
    if args.no_images:
        m.no_images()
    if args.no_js:
        m.no_js()
    if args.no_links:
        m.no_links()
    if args.no_metadata:
        m.no_metadata()
    if args.no_video:
        m.no_video()
    if args.encoding:
        m.encoding(args.encoding)
    if args.base_url:
        m.base_url(args.base_url)
    if args.isolate:
        m.isolate(True)
    m.timeout(args.timeout)
    m.user_agent(args.user_agent)
    m.ignore_network_errors(args.ignore_network_errors)
    m.insecure(args.insecure)
    m.make_dirs(args.make_dirs)
    if m.ok():
        if args.output:
            m.save(args.output)
            if not args.silent:
                sys.stderr.write(_ansi("32", "saved", use_color) + " %d bytes -> %s\n" % (len(m.data), args.output))
                sys.stderr.flush()
        else:
            sys.stdout.buffer.write(m.data)
            sys.stdout.buffer.flush()
        return 0
    if not args.silent:
        sys.stderr.write(_ansi("31", "error", use_color) + f": {m.error}\n")
        sys.stderr.flush()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
