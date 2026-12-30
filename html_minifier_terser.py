#!/data/data/com.termux/files/usr/bin/env python

"""
Single-file Python port of html-minifier-terser (Python 3.12+).

"""

from __future__ import annotations
import argparse
from dataclasses import dataclass
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any

from dh import atomic_write
from loguru import logger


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


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

__version__: str = "1.0.0"
try:
    import rcssmin
except ImportError:
    rcssmin = None
try:
    import rjsmin
except ImportError:
    rjsmin = None


class HTMLMinifierError(ValueError):
    """Signal an error raised by this module."""


BOOLEAN_ATTRS: set[str] = {
    "allowfullscreen",
    "async",
    "autofocus",
    "autoplay",
    "checked",
    "compact",
    "controls",
    "declare",
    "default",
    "defaultchecked",
    "defaultmuted",
    "defaultselected",
    "defer",
    "disabled",
    "enabled",
    "formnovalidate",
    "hidden",
    "indeterminate",
    "inert",
    "ismap",
    "itemscope",
    "loop",
    "multiple",
    "muted",
    "nohref",
    "noresize",
    "noshade",
    "novalidate",
    "nowrap",
    "open",
    "pauseonexit",
    "readonly",
    "required",
    "reversed",
    "scoped",
    "seamless",
    "selected",
    "sortable",
    "truespeed",
    "typemustmatch",
    "visible",
}
REDUNDANT_ATTRS: dict[tuple[Any, ...], str] = {("input", "type"): "text", ("form", "method"): "get"}
VOID_ELEMENTS: set[str] = {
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
TOKEN_RE = re.compile(
    r"<!--(?P<comment>.*?)-->|<(?P<cdata>!\[CDATA\[.*?\]\])>|<!(?P<declaration>[^>]*)>|</(?P<close>[a-zA-Z][^\s>/]*)\s*>|<(?P<open>[a-zA-Z][^\s>/]*)((?P<attrs>[^>]*?)(?P<self>/?)>)",
    re.DOTALL | re.IGNORECASE,
)
ATTR_RE = re.compile(r"""([^\s=/>"']+)(?:\s*=\s*("([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?""")


@dataclass
class Options:
    """Store caseSensitive, collapseBooleanAttributes, collapseInlineTagWhitespace, collapseWhitespace, conservativeCollapse and related state."""

    caseSensitive: bool = False
    collapseBooleanAttributes: bool = False
    collapseInlineTagWhitespace: bool = False
    collapseWhitespace: bool = False
    conservativeCollapse: bool = False
    continueOnParseError: bool = False
    customAttrAssign: list[str] | None = None
    customAttrCollapse: list[str] | None = None
    customAttrSurround: list[list[str]] | None = None
    customEventAttributes: list[str] | None = None
    decodeEntities: bool = False
    html5: bool = True
    ignoreCustomComments: list[str] | None = None
    ignoreCustomFragments: list[str] | None = None
    includeAutoGeneratedTags: bool = True
    keepClosingSlash: bool = False
    maxLineLength: int = 0
    minifyCSS: bool | dict[str, Any] = False
    minifyJS: bool | dict[str, Any] = False
    minifyURLs: bool | str | dict[str, Any] = False
    newlinesBeforeTagClose: bool = True
    preserveLineBreaks: bool = False
    preventAttributesEscaping: bool = False
    processConditionalComments: bool = False
    processScripts: list[str] | None = None
    quoteCharacter: str = '"'
    removeAttributeQuotes: bool = False
    removeComments: bool = False
    removeEmptyAttributes: bool = False
    removeEmptyElements: bool = False
    removeOptionalTags: bool = False
    removeRedundantAttributes: bool = False
    removeScriptTypeAttributes: bool = False
    removeStyleLinkTypeAttributes: bool = False
    removeTagWhitespace: bool = False
    sortAttributes: bool = False
    sortClassName: bool = False
    trimCustomFragments: bool = False
    useShortDoctype: bool = False


def _patterns(values: list[Any] | None):
    out = []
    for v in values or []:
        out.append(
            re.compile(v[1:-1]) if v.startswith("/") and v.endswith("/") and len(v) > 1 else re.compile(re.escape(v))
        )
    return out


def _jsonish(v: str):
    v = v.strip()
    if not v or v.lower() == "true":
        return True
    if v.lower() == "false":
        return False
    try:
        return json.loads(v)
    except json.JSONDecodeError:
        return v


def _css(css: str, _) -> str:
    if not css.strip():
        return css
    return rcssmin.cssmin(css) if rcssmin else re.sub(r"\s+", " ", css).strip()


def _js(js: str, _) -> str:
    if not js.strip():
        return js
    return rjsmin.jsmin(js) if rjsmin else re.sub(r"\s+", " ", js).strip()


def _escape_attr(value: str, quote: str, prevent: Any) -> str:
    if prevent:
        return value
    value = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return value.replace('"', "&quot;") if quote == '"' else value.replace("'", "&#39;")


def _unquotable(v: str) -> bool:
    return bool(v) and not re.search(r"""[\s"'=<>`&]""", v)


def _parse_attrs(text: str):
    attrs = []
    pos = 0
    while pos < len(text):
        m = ATTR_RE.search(text, pos)
        if not m:
            break
        name = m.group(1)
        if m.group(2) is None:
            attrs.append((name, None, None))
        elif m.group(3) is not None:
            attrs.append((name, m.group(3), '"'))
        elif m.group(4) is not None:
            attrs.append((name, m.group(4), "'"))
        else:
            attrs.append((name, m.group(5), None))
        pos = m.end()
    return attrs


class _Minifier:
    def __init__(self, o: Options) -> None:
        self.o = o
        self.ignore_comments = _patterns(o.ignoreCustomComments)
        self.fragments = _patterns(o.ignoreCustomFragments)

    def minify(self, html: str) -> str:
        placeholders = {}
        for i, p in enumerate(self.fragments):
            key = f"\x00F{i}\x00"

            def repl(m: re.Match[str], key: str = key) -> str:
                placeholders[key] = m.group(0)
                return key

            html = p.sub(repl, html)
        out = []
        pos = 0
        stack = []
        for m in TOKEN_RE.finditer(html):
            if m.start() < pos:
                continue
            out.append(self._text(html[pos : m.start()], bool(stack)))
            pos = m.end()
            if m.group("comment") is not None:
                out.append(self._comment(m.group(0), m.group("comment")))
            elif m.group("cdata") is not None:
                out.append(m.group(0))
            elif m.group("declaration") is not None:
                out.append(self._declaration(m.group(0)))
            elif m.group("close") is not None:
                name = m.group("close").lower()
                if stack and stack[-1] == name:
                    stack.pop()
                out.append(f"</{name}>")
            else:
                name = m.group("open").lower()
                out.append(self._tag(name, m.group("attrs") or "", m.group("self") == "/"))
                if name in {"pre", "script", "style", "textarea"} and m.group("self") != "/":
                    close = re.compile(rf"</{re.escape(name)}\s*>", re.IGNORECASE).search(html, pos)
                    if close:
                        out.append(html[pos : close.start()])
                        out.append(close.group(0))
                        pos = close.end()
                    else:
                        out.append(html[pos:])
                        pos = len(html)
                elif name not in VOID_ELEMENTS and m.group("self") != "/":
                    stack.append(name)
        out.append(self._text(html[pos:], bool(stack)))
        result = "".join(out)
        for k, v in placeholders.items():
            result = result.replace(k, v)
        return result

    def _text(self, t: str, in_el: Any) -> str:
        if not self.o.collapseWhitespace:
            return t
        if self.o.conservativeCollapse:
            return re.sub(r"\s+", " ", t)
        if self.o.preserveLineBreaks and "\n" in t:
            return re.sub(r"[ \t\r]*\n\s*", "\n", t).strip()
        return re.sub(r"\s+", " ", t).strip()

    def _comment(self, whole: Any, body: str) -> str:
        if self.o.removeComments and not any(p.search(body.lstrip()) for p in self.ignore_comments):
            return ""
        return whole

    def _declaration(self, w: Any) -> str:
        return "<!doctype html>" if self.o.useShortDoctype and re.match(r"<!doctype\s+html", w, re.IGNORECASE) else w

    def _tag(self, name: str, attrs_text: str, self_close: Any) -> str:
        rendered = []
        for raw, value, quote in _parse_attrs(attrs_text):
            a = raw if self.o.caseSensitive else raw.lower()
            if self.o.removeEmptyAttributes and value is not None and not value.strip():
                continue
            if value is not None:
                if (
                    name == "script"
                    and a == "type"
                    and self.o.removeScriptTypeAttributes
                    and value.lower()
                    in {
                        "text/javascript",
                        "text/ecmascript",
                        "text/jscript",
                        "application/javascript",
                        "application/x-javascript",
                        "application/ecmascript",
                    }
                ):
                    continue
                if (
                    name in {"style", "link"}
                    and a == "type"
                    and self.o.removeStyleLinkTypeAttributes
                    and value.lower() == "text/css"
                ):
                    continue
            if self.o.removeRedundantAttributes and value is not None:
                if REDUNDANT_ATTRS.get((name, a)) == value.lower():
                    continue
            if self.o.collapseBooleanAttributes and a in BOOLEAN_ATTRS:
                rendered.append(a)
                continue
            if value is None:
                rendered.append(a)
                continue
            if self.o.minifyCSS and name == "style" and a == "style":
                value = _css(value, self.o.minifyCSS)
            if self.o.minifyJS and a.startswith("on") and len(a) > 2:
                value = _js(value, self.o.minifyJS)
            if self.o.removeAttributeQuotes and quote and _unquotable(value):
                rendered.append(f"{a}={value}")
                continue
            q = self.o.quoteCharacter if quote else '"'
            rendered.append(f"{a}={q}{_escape_attr(value, q, self.o.preventAttributesEscaping)}{q}")
        if self.o.sortAttributes:
            rendered.sort()
        part = (" " + " ".join(rendered)) if rendered else ""
        if self.o.removeTagWhitespace:
            part = re.sub(r"\s+", " ", part)
        slash = "/" if self_close and (self.o.keepClosingSlash or name in VOID_ELEMENTS) else ""
        return f"<{name}{part}{slash}>"


async def minify(value: str, options: Options | dict[str, Any] | None = None) -> str:
    opts = options if isinstance(options, Options) else Options(**(options or {}))
    return _Minifier(opts).minify(value)


def minify_sync(value: str, options: Options | dict[str, Any] | None = None) -> str:
    """Minify sync."""
    opts = options if isinstance(options, Options) else Options(**(options or {}))
    return _Minifier(opts).minify(value)


CLI_FLAGS: list[tuple[Any, ...]] = [
    ("--case-sensitive", "caseSensitive", "store_true", None),
    ("--collapse-boolean-attributes", "collapseBooleanAttributes", "store_true", None),
    ("--collapse-inline-tag-whitespace", "collapseInlineTagWhitespace", "store_true", None),
    ("--collapse-whitespace", "collapseWhitespace", "store_true", None),
    ("--conservative-collapse", "conservativeCollapse", "store_true", None),
    ("--continue-on-parse-error", "continueOnParseError", "store_true", None),
    ("--custom-attr-assign", "customAttrAssign", "append", "value"),
    ("--custom-attr-collapse", "customAttrCollapse", "append", "value"),
    ("--custom-attr-surround", "customAttrSurround", "append", "value"),
    ("--custom-event-attributes", "customEventAttributes", "append", "value"),
    ("--decode-entities", "decodeEntities", "store_true", None),
    ("--no-html5", "html5", "store_false", None),
    ("--ignore-custom-comments", "ignoreCustomComments", "append", "value"),
    ("--ignore-custom-fragments", "ignoreCustomFragments", "append", "value"),
    ("--no-include-auto-generated-tags", "includeAutoGeneratedTags", "store_false", None),
    ("--keep-closing-slash", "keepClosingSlash", "store_true", None),
    ("--max-line-length", "maxLineLength", None, "value"),
    ("--minify-css", "minifyCSS", None, "[value]"),
    ("--minify-js", "minifyJS", None, "[value]"),
    ("--minify-urls", "minifyURLs", None, "[value]"),
    ("--no-newlines-before-tag-close", "newlinesBeforeTagClose", "store_false", None),
    ("--preserve-line-breaks", "preserveLineBreaks", "store_true", None),
    ("--prevent-attributes-escaping", "preventAttributesEscaping", "store_true", None),
    ("--process-conditional-comments", "processConditionalComments", "store_true", None),
    ("--process-scripts", "processScripts", "append", "value"),
    ("--quote-character", "quoteCharacter", None, "value"),
    ("--remove-attribute-quotes", "removeAttributeQuotes", "store_true", None),
    ("--remove-comments", "removeComments", "store_true", None),
    ("--remove-empty-attributes", "removeEmptyAttributes", "store_true", None),
    ("--remove-empty-elements", "removeEmptyElements", "store_true", None),
    ("--remove-optional-tags", "removeOptionalTags", "store_true", None),
    ("--remove-redundant-attributes", "removeRedundantAttributes", "store_true", None),
    ("--remove-script-type-attributes", "removeScriptTypeAttributes", "store_true", None),
    ("--remove-style-link-type-attributes", "removeStyleLinkTypeAttributes", "store_true", None),
    ("--remove-tag-whitespace", "removeTagWhitespace", "store_true", None),
    ("--sort-attributes", "sortAttributes", "store_true", None),
    ("--sort-style-class", "sortClassName", "store_true", None),
    ("--use-short-doctype", "useShortDoctype", "store_true", None),
]


def build_parser():
    """Build parser."""
    p = argparse.ArgumentParser(
        prog="html-minifier-terser", description="Minify HTML, CSS and JavaScript in HTML files."
    )
    p.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument(
        "files",
        nargs="*",
        help="input HTML files or directories (default: current directory, recursive); '-' for stdin",
    )
    p.add_argument("-o", "--output", help="output file (default: stdout)")
    p.add_argument("-c", "--config-file", help="JSON configuration file")
    p.add_argument("-i", "--input-dir", help="input directory")
    p.add_argument("-O", "--output-dir", help="output directory")
    p.add_argument("-f", "--file-ext", default="html", help="file extension to read, e.g. html")
    for flag, dest, action, meta in CLI_FLAGS:
        if action in ("store_true", "store_false"):
            p.add_argument(flag, dest=dest, action=action, default=None)
        else:
            p.add_argument(flag, dest=dest, action=action, metavar=meta)
    return p


def _config(path: Path):
    if not path:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        msg = "config file must contain a JSON object"
        raise HTMLMinifierError(msg)
    return data


def _options(args: Any) -> Options:
    data = _config(args.config_file)
    for _, dest, action, _ in CLI_FLAGS:
        v = getattr(args, dest)
        if v is None:
            continue
        if dest in {
            "customAttrAssign",
            "customAttrCollapse",
            "customAttrSurround",
            "customEventAttributes",
            "ignoreCustomComments",
            "ignoreCustomFragments",
            "processScripts",
        }:
            data[dest] = v
        elif dest in {"minifyCSS", "minifyJS", "minifyURLs"}:
            data[dest] = _jsonish(v)
        elif dest == "maxLineLength":
            data[dest] = int(v)
        else:
            data[dest] = v
    try:
        return Options(**data)
    except TypeError as e:
        msg = f"invalid option: {e}"
        raise HTMLMinifierError(msg) from e


def _files(args: Any) -> list[Path]:
    """Expand CLI inputs into a list of HTML files; '-' means standard input."""
    if args.input_dir:
        root = Path(args.input_dir)
        return sorted(p for p in _scandir_glob(root, f"*.{args.file_ext.lstrip('.')}", recursive=True) if p.is_file())
    ext = args.file_ext.lstrip(".")
    out: list[Path] = []
    seen: set[str] = set()
    for raw in [str(x) for x in args.files] or ["."]:
        if raw == "-":
            if "-" not in seen:
                seen.add("-")
                out.append(Path("-"))
            continue
        path = Path(raw)
        if path.is_dir():
            candidates = sorted(p for p in _scandir_glob(path, f"*.{ext}", recursive=True) if p.is_file())
        elif path.is_file():
            candidates = [path]
        else:
            print(f"html-minifier-terser: warning: path not found: {raw}", file=sys.stderr)
            continue
        for candidate in candidates:
            key = str(candidate)
            if key not in seen:
                seen.add(key)
                out.append(candidate)
    return out


def main(argv: list[str] | None = None) -> int:
    """Run the command-line interface."""
    p = build_parser()
    args = p.parse_args(argv)
    try:
        opts = _options(args)
        files = _files(args)
        if not files:
            if sys.stdin.isatty():
                print("html-minifier-terser: no input files found", file=sys.stderr)
                return 1
            result = minify_sync(sys.stdin.read(), opts)
            (atomic_write(Path(args.output), result, encoding="utf-8") if args.output else sys.stdout.write(result))
            return 0
        for src in files:
            if str(src) == "-":
                result = minify_sync(sys.stdin.read(), opts)
                (atomic_write(Path(args.output), result, encoding="utf-8") if args.output else sys.stdout.write(result))
                continue
            result = minify_sync(src.read_text(encoding="utf-8"), opts)
            if args.output_dir:
                dst = Path(args.output_dir) / src.name
                dst.parent.mkdir(parents=True, exist_ok=True)
                atomic_write(dst, result, encoding="utf-8")
            elif args.output:
                atomic_write(Path(args.output), result, encoding="utf-8")
            else:
                sys.stdout.write(result)
        return 0
    except (OSError, json.JSONDecodeError, HTMLMinifierError) as e:
        print(f"html-minifier-terser: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
