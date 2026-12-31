#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: prettier.py - pure-Python single-file Prettier-style formatter.

PURPOSE & SCOPE
- Implement prettier.py, a zero-dependency (stdlib only) reimplementation of the
  Prettier code formatter for JavaScript/TypeScript, JSON/JSONC/JSON5, CSS/SCSS/LESS,
  HTML, Vue SFC, Markdown/MDX, GraphQL and YAML, exposing both a Prettier-like CLI and
  a small library API. Python 3.11+, single file, Termux/Linux friendly.
- __version__ = "1.1.0".

FUNCTIONAL REQUIREMENTS - CLI
- argparse (prog="prettier", description="A pure-Python, single-file reimplementation
  of the Prettier code formatter.", add_help=True); build via _build_parser().
- Positional files: nargs="*", help "Files, glob patterns or directories to format."
- Flags, exactly: -w/--write (store_true, "Edit files in-place."); -c/--check
  (store_true, "Check if files are formatted (exit 1 if not)."); -l/--list-different
  (store_true, "List files that differ (and exit 1)."); --parser (str, help "Parser to
  use (babel, typescript, json, css, html, markdown, graphql, yaml, ...)."); --config
  (metavar="PATH", "Path to a JSON config file (e.g. .prettierrc)."); --no-config
  (store_true); --ignore-path (metavar="PATH", default=None, "Path to a
  .prettierignore-style file (default: .prettierignore)."); --no-ignore (store_true);
  --print-width (type=int, default=None, metavar="WIDTH", "Line width (default: 80).");
  --tab-width (type=int, default=None, metavar="WIDTH", "Tab width (default: 2).");
  --use-tabs; --single-quote; --no-semi and --semi (both dest="semi", store_false/
  store_true, parser set_defaults(semi=None)); --trailing-comma (choices ["none",
  "es5","all"], default=None); --no-bracket-spacing and --bracket-spacing (dest=
  "bracket_spacing", set_defaults(bracket_spacing=None)); --bracket-same-line
  (store_true, "Put the > of a multi-line tag at the end of the previous line.");
  --end-of-line (choices ["lf","crlf","cr","auto"], default=None); --color (choices
  ["always","never","auto"], default="auto"); --no-error-on-unmatched-pattern;
  --stdin-filepath (metavar="PATH"); --version (action="version",
  version=f"prettier {__version__}").
- Behavior of main(argv: list[str] | None = None) -> int:
  - Colors on when --color always, or auto and sys.stderr.isatty(); _Color holds
    dim/red/reset ANSI escapes ("\x1b[2m","\x1b[31m","\x1b[0m") or empty strings.
  - base = Options() with --no-config, else load_config(args.config); CLI flags
    override via _options_from_args (only non-None values, dataclasses.replace).
  - No positional files: if stdin is a tty print parser help and return 0; else read
    stdin, format with path=args.stdin_filepath for inference, write result to stdout;
    ValueError -> "[error] {exc}" on stderr, exit 2.
  - --write together with --check or --list-different -> "[error] --write cannot be
    combined with --check or --list-different." on stderr, exit 2.
  - File set = resolve_paths(args.files, load_ignore_patterns(args.ignore_path,
    not args.no_ignore)). Empty set: exit 0 with --no-error-on-unmatched-pattern,
    else "[error] No files matched the given path(s)." on stderr, exit 2.
  - format_files() ValueError (unknown parser) -> "[error] {exc}" on stderr, exit 2.
  - --write: rewrite each changed file (write_text utf-8) and print
    "{path}{dim} {ms}ms{reset}" (ms = f"{r.elapsed * 1000:.0f}"); return 0.
  - --list-different: print the path of every changed file; return 1 if any else 0.
  - --check: print "Checking formatting...", then "{red}[warn]{reset} {path}" per
    changed file; with differences print "{red}[warn]{reset} Code style issues found
    in {n} file(s). Run Prettier with --write to fix." (unit "file" when n == 1);
    otherwise print "All matched files use Prettier code style!"; return 1 if any
    change else 0.
  - Default: print formatted text to stdout; with multiple results separate entries
    by a blank line and a "# --- {path} ---" header line; return 0.
- Guard: if __name__ == "__main__": raise SystemExit(main()).

FUNCTIONAL REQUIREMENTS - CONFIG, IGNORE, PATHS
- load_config(config_path: str | None) -> Options: read the given file, else the
  first existing of _CONFIG_NAMES = (".prettierrc", ".prettierrc.json",
  "prettier.config.json", ".prettierrc.json5"); parse JSON (invalid -> "[error]
  Invalid config file {cand}: {exc}" on stderr, SystemExit(2)); map camelCase keys
  via _CONFIG_KEY_MAP {printWidth, tabWidth, useTabs, singleQuote, trailingComma,
  semi, bracketSpacing, bracketSameLine, endOfLine, insertPragma, parser} to
  snake_case Options fields; drop keys that are not Options field names.
- load_ignore_patterns(ignore_path, use_ignore) -> list[str]: empty when not
  use_ignore; default file ".prettierignore"; per line: strip, skip blanks and "#"
  comments, rstrip("/").
- _is_ignored(path, patterns): posix-path fnmatch, basename fnmatch, "/**"-suffixed
  patterns match by prefix, and any parent directory matched by fnmatch or exact
  name (gitignore-like).
- resolve_paths(args: list[str], patterns: list[str]) -> list[Path]: arguments
  containing any of "*?[" are glob-expanded (magic-free directory prefix kept as
  base, pattern matched non-recursively, files only, sorted by str); directories are
  walked recursively keeping only files whose lowercase suffix is in EXT_PARSERS and
  whose path contains no ALWAYS_IGNORED_DIRS component; plain files are added
  directly; deduplicate by str(path); ignored paths never added.
- ALWAYS_IGNORED_DIRS = {"node_modules", ".git", ".hg", ".svn", "dist", ".tox",
  ".venv", "__pycache__"}; DEFAULT_IGNORE_FILE = ".prettierignore".

PUBLIC INTERFACE - LIBRARY API
- @dataclass(frozen=True) class Options: print_width: int = 80; tab_width: int = 2;
  use_tabs: bool = False; single_quote: bool = False; trailing_comma: str = "es5";
  semi: bool = True; bracket_spacing: bool = True; bracket_same_line: bool = False;
  end_of_line: str = "lf"; insert_pragma: bool = False; parser: str | None = None;
  plus def with_parser(self, parser: str | None) -> "Options" (returns self when
  parser is None or unchanged, else a replaced copy).
- class FormatResult with __slots__ ("path","parser","original","formatted",
  "elapsed"), __init__(self, path: Path, parser: str, original: str, formatted: str,
  elapsed: float) and @property changed -> bool (original != formatted).
- EXT_PARSERS: dict[str, str] mapping suffixes to parsers: .js .jsx .mjs .cjs ->
  babel; .ts .mts .cts .tsx -> typescript; .json .jsonc .json5 -> json; .css -> css;
  .scss -> scss; .less -> less; .html .htm -> html; .vue -> vue; .md .markdown ->
  markdown; .mdx -> mdx; .graphql .gql -> graphql; .yml .yaml -> yaml.
- def infer_parser(path: str | os.PathLike[str] | None) -> str | None (suffix map,
  lowercased).
- def resolve_parser(text: str, options: Options, path: str | None = None) -> str:
  options.parser wins, then infer_parser(path), then _infer_from_text (empty text ->
  "json"; leading "{"/"[" -> "json"; "<" -> "html"; "#" or "*" -> markdown; "-" ->
  yaml; else "babel").
- def format_for_parser(parser: str, text: str, options: Options) -> str: dispatch
  through _PARSERS; unknown parser raises ValueError f"Unknown parser '{parser}'.
  Supported: {', '.join(sorted(_PARSERS))}".
- def format(text: str, options: Options | None = None, path: str | None = None)
  -> str: resolve parser, format, then _normalize_newlines (end_of_line "auto" picks
  crlf when "\r\n" occurs in the first 8000 chars else lf; all modes first collapse
  "\r\n"/"\r" to "\n"; crlf re-expands, cr replaces with "\r").
- def format_file(path, options=None) -> str and def check(path, options=None) ->
  bool: read utf-8; check compares format() output to the original bytes-as-text.
- def format_files(paths: list[Path], options: Options) -> list[FormatResult]: per
  file read utf-8, resolve parser, time with time.perf_counter(); non-ValueError
  exceptions print "[error] Failed to format {p}: {exc}" to stderr and fall back to
  the original text; ValueError propagates.
- Per-language entry points, all (text: str, options: Options) -> str and all ending
  with exactly one "\n": format_json, format_js, format_css, format_html, format_vue,
  format_markdown, format_graphql, format_yaml. _PARSERS registers them under json/
  jsonc/json5, babel/babel-flow/flow/typescript, css/scss/less, html, vue, markdown/
  mdx, graphql, yaml.

FORMATTING SEMANTICS - JSON (format_json)
- Parse with json.loads; on ValueError retry after _strip_comments_and_trailing
  (stateful scanner removing // and /* */ comments outside strings and trailing
  commas before "}" or "]").
- Render via _json_render: empty dict/list as "{}"/"[]"; flat collections whose
  inline form (dicts as "{ k: v, ... }", lists as "[ a, b ]", spaces inside braces)
  fits max(print_width, 20) stay inline; otherwise one entry per line, entries
  indented one level, closing brace at parent level; commas on every entry except
  the last unless trailing_comma == "all". Keys printed with json.dumps(str(k),
  ensure_ascii=False); scalars null/true/false else json.dumps(ensure_ascii=False).

FORMATTING SEMANTICS - CSS/SCSS/LESS (format_css)
- Tokenize into ws/comment ("/*...*/" and "//...")/string (quote-aware with
  backslash escapes)/at-rule ("@" + alnum/-/_ run)/punct (characters in
  _STRUCT = set('{};:(),>+~[]{}"'))/word tokens.
- Render top level: comments on their own line; a "selector {" header (selectors
  normalized: ", " between selectors, " > " around child combinators, no space
  inside parens, single spaces collapsed) then the body indented one level, then
  "}" at the selector level; nested blocks recurse; at-rule statements ("@...")
  pass through with ": " spacing and "( " after the name; plain declarations render
  as "prop: value;" with _format_value collapsing whitespace, ", " after commas,
  "(...)" without inner padding; properties starting "--" keep their raw value.

FORMATTING SEMANTICS - HTML (format_html) AND VUE (format_vue)
- Tokenizer events: text, comments ("<!--" ... "-->"), doctype ("<!" ... ">"), end
  tags ("</" ... ">"), start tags (quote-aware scan to ">"; parsed by
  _START_TAG_RE r"<\s*([A-Za-z][A-Za-z0-9:-]*)(.*)$" with DOTALL), and raw blocks:
  non-self-closing script/style/pre/textarea tags capture everything up to their
  case-insensitive closing tag.
- Constants: VOID = {area, base, br, col, embed, hr, img, input, link, meta, param,
  source, track, wbr}; INLINE = {a, abbr, b, bdi, bdo, br, cite, code, data, dfn,
  em, i, kbd, mark, q, rp, rt, ruby, s, samp, small, span, strong, sub, sup, time,
  u, var, wbr, img, input, label, button, select, option, textarea, output,
  progress, meter}; RAW_BLOCKS = {script, style, pre, textarea};
  WHITESPACE_SENSITIVE = {pre, textarea}.
- Tag normalization (_format_tag): VOID or "/"-terminated tags close with " />"
  else ">"; attributes re-split with _ATTR_RE (regex matching one attribute name
  optionally followed by "=" and a double-quoted, single-quoted or unquoted value,
  i.e. the character class run [^\s=/]+ then an optional group of \s*=\s* and one of
  a double-quoted string, a single-quoted string or a [^\s>]* run) and joined by
  single spaces after the tag name.
- Layout: doctype and comments on their own lines; block start tags push a stack and
  indent by len(stack); INLINE tags and their text buffer on one line (flushed as a
  single stripped segment); stray end tags close any open ancestors first; text runs
  have [\t\r\n ]+ collapsed to one space; raw blocks: the opening tag, then for
  pre/textarea the body verbatim with edge blank lines trimmed, for others each
  non-blank body line trimmed and indented one level, then the closing tag.
- format_vue: split SFC into (template|script|style) blocks by regex pairs; template
  -> format_html, style -> format_css, script -> format_js; each block re-emitted as
  "<kind>\n" + body formatted and indented one level + "\n</kind>"; unknown block
  kinds and header/footer content are dropped; with no blocks fall back to
  format_html.

FORMATTING SEMANTICS - JAVASCRIPT/TYPESCRIPT (format_js)
- lex(text) -> list[tuple[str, str]] tokens: comments ("//..." to end of line,
  rstripped; "/*...*/"), strings ("...", '...', and template literals with ${}
  brace tracking), keywords vs idents (KEYWORDS set: as async await break case catch
  class const continue debugger default delete do else enum export extends false
  finally for from function get if implements import in instanceof interface let new
  null of return set static super switch this throw true try typeof undefined var
  void while with yield type namespace declare readonly abstract public private
  protected keyof infer is satisfies), numbers (digits with optional exponent sign),
  regex literals (when the previous token is an operator or the chars = ( [ { , : ;
  ! & | ? => return), the "?:" punct pair, multi-char OPERATORS tried in order
  (>>>=, ===, !==, **=, <<=, >>=, &&=, ||=, ??=, ..., >>>, <=, >=, =>, ==, !=, &&,
  ||, ++, --, +=, -=, *=, /=, %=, &=, |=, ^=, **, <<, >>, ?., ??), then single
  punct chars from "(){}[];,:.><=+-*/%&|^!~?@".
- _build_tree folds tokens into _Leaf(text) and _Group(open, is_object, is_block)
  nodes; "()" "[]" "{}" pairs collapse into single leaves; a "{" group is an object
  when the previous token is in _OBJECT_TRIGGERS = {"=", "(", "[", ",", ":",
  "return", "import", "export", "const", "let", "var", "=>"} unless that token is
  ")" or one of else/catch/finally/do/try/function/class/extends/"=>"; otherwise it
  is a block. Strings are pre-converted by _fmt_string: with --single-quote a double
  quoted string whose body has no '"' becomes single quoted.
- _render_block emits lines: line comments on their own line; ";" terminates the
  current line (kept only when options.semi; without semi, lines that are exactly
  ";" are dropped); blocks print "{" at the current position, recurse one level
  deeper, and continue after "}"; after a block, glue tokens _GLUE = {"else",
  "catch", "finally", "while"} attach to the closing brace; groups (arrays, objects,
  parens) render inline via _join_tokens/_js_space when the joined text fits
  max(options.print_width, 20), contains no newline and no "//"; otherwise the open
  bracket ends the line, each item goes on its own line one level deeper, separated
  by commas, with a trailing comma on the last item when trailing_comma != "none"
  (objects/arrays) or == "all" (parens). _js_space decides inter-token spaces (no
  space before closing brackets, after "(" "[" ".", "!", after "{" when opening
  expressions; space around operators from _OPERATOR_CHARS = set("=+-*/%&|^!~<>?"),
  after keywords in _SPACE_AFTER = {if for while switch catch with return throw case
  typeof void do else try finally class function new export import extends delete in
  of instanceof as from yield await const let var infer async get set this true
  false null}, etc.); statements starting with _STMT_START tokens {function const
  let var class if for while switch try do else finally throw return break continue
  debugger import export case default async interface type namespace enum static
  abstract public private protected readonly} begin a fresh line after a value.
- Output is stripped; empty input formats to "\n".

FORMATTING SEMANTICS - MARKDOWN, GRAPHQL, YAML
- format_markdown: fenced regions (``` or ~~~ opener, closed by a line starting
  with the same marker) pass through untouched; headings normalized to "#"*n + " "
  + text; list lines (regex r"^(\s*)([-*+]|\d+[.)])\s+(.*)$") re-joined as indent +
  marker + " " + inner (a "#" run inside a list item is collapsed to "#" + text);
  at most one blank line, inserted between block/heading/list transitions; trailing
  blank lines removed.
- format_graphql: tokenizer (whitespace skipped, "#" comments, strings, $variables,
  punct "{}();,:[@"); brace depth drives indentation; "(" / "[" raise a paren depth
  so commas stay on one line; words at paren depth 0 inside a block start a new
  line; joining uses _gql_space (no space before ")]},.!" and after "([{.!@$",
  space after ",", after ":" values, around "=", space before "(" only after
  query/mutation/subscription/fragment/on).
- format_yaml: per line: comments preserved; scalar lines (regex r"^(\s*)([^#][^:
  \n]*?):\s*(.*)$") become "{indent}{key}: {value}" (or "{key}:{' ' + value}" when
  the value starts with "#", bare "{key}:" when empty); dash items
  r"^(\s*)([-+?])\s+(.*)$" become "{indent}{dash} {value}"; everything else rstrips;
  runs of blank lines collapse to one; trailing blanks removed.

ARCHITECTURE & ALGORITHMS
- Stdlib only: argparse, dataclasses (dataclass, replace), fnmatch (+ fnmatch.translate
  for the glob helper), json (imported as _json), os, re, sys, time, pathlib.Path,
  typing (TYPE_CHECKING, Any, Iterable, Sequence; collections.abc.Iterator under
  TYPE_CHECKING). No third-party imports anywhere.
- All formatters are token-stream -> line-renderer pipelines; no AST is built for
  JS (token tree of leaves/groups instead); every formatter returns text whose only
  newline is the final one, and the public format() applies end-of-line conversion
  once at the end.
- Indentation via _indent(options, level): "\t".repeat(level) with --use-tabs, else
  " " * options.tab_width per level.
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: os.scandir-based drop-in for Path.glob/rglob with identical
  pattern semantics (*, ?, [...], whole-component **, dotfiles matched, no descent
  into symlinked dirs); raises NotImplementedError for patterns starting with "/",
  ValueError for an empty non-recursive pattern or "**" inside a component; yields
  nothing when root is not a directory. Used for directory walking and glob
  expansion.
- Helper groups (exact signatures for the load-bearing ones):
  - CSS: _css_tokenize(text), _join(tokens), _find_matching(tokens, start,
    open_char, close_char), _format_value(value_text, options), _format_selector(
    selector_text, options), _render_top/_render_item/_render_body/_emit_statement/
    _print_decl.
  - HTML: _find_tag_end(text, i) (quote-aware), _parse_start_tag(raw) -> dict |
    None, _format_tag(raw, options), _normalise_text(text), _html_tokenize(text),
    _split_sfc(text), _wrap(kind, body, formatter, options).
  - JS: _is_regex_start(tokens), _prev_is_value(prev), _is_operator(v), _js_space(
    prev, tok), _build_tree(toks, options=None), _flatten(node, out), _join_tokens(
    toks), _inline(node), _split_children(children), _render_inline_item(item),
    _render_block(nodes, level, options, width), _fmt_string(val, options); classes
    _Leaf(text) and _Group(open_char, is_object=False, is_block=False) with
    __slots__.
  - JSON: _strip_comments_and_trailing(text), _json_inline(value, options,
    trailing), _json_atomic(value), _json_render(value, level, options,
    print_width, trailing), _json_is_flat(value).
  - Registry/API helpers: _infer_from_text(text), _normalize_newlines(text,
    options), _has_magic(s), _expand_magic(pattern), _is_ignored(path, patterns),
    _options_from_args(args, base), _format_stdin(options, stdin_filepath) -> int.
- Timing: FormatResult.elapsed measured with time.perf_counter() around format().

EDGE CASES & ERROR HANDLING
- Unknown --parser value only fails at format time with exit 2 (ValueError path);
  inference never raises.
- Files that cannot be read as utf-8 raise; files whose formatter crashes keep their
  original content with a stderr note ("[error] Failed to format {p}: {exc}").
- --check and -l are read-only; --write only touches files whose content changes.
- Unmatched glob with --no-error-on-unmatched-pattern exits 0 silently.
- Config files with unknown keys silently drop them; invalid JSON is a hard exit 2.
- Empty input: stdin formats to "\n" (json parser by inference); an empty file set
  is an error unless suppressed.
- Lexer tolerates unterminated strings/comments/regexes (scan to end of input).

NON-FUNCTIONAL
- Deterministic, side-effect-free formatting: same input + options give identical
  output; only --write and config reading touch the filesystem.
- Output always ends with exactly one newline before end-of-line conversion.
- No recursion-depth-sensitive algorithms beyond the token-tree renderers; single
  pass per file; performance is linear-ish in input size (regex/token loops, no
  backtracking parsers).
- CLI mirrors upstream prettier flag names and exit codes (1 = differences, 2 =
  errors) so it can be a drop-in in scripts and editors."""

from __future__ import annotations
import argparse
from dataclasses import dataclass, replace
import fnmatch
from fnmatch import translate
import json as _json
import os
from pathlib import Path
import re
import sys
import time
from typing import TYPE_CHECKING, Any, Iterable, Sequence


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


__version__: str = "1.1.0"

EXT_PARSERS: dict[str, str] = {
    ".js": "babel",
    ".jsx": "babel",
    ".mjs": "babel",
    ".cjs": "babel",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "typescript",
    ".json": "json",
    ".jsonc": "json",
    ".json5": "json",
    ".css": "css",
    ".scss": "scss",
    ".less": "less",
    ".html": "html",
    ".htm": "html",
    ".vue": "vue",
    ".md": "markdown",
    ".markdown": "markdown",
    ".mdx": "mdx",
    ".graphql": "graphql",
    ".gql": "graphql",
    ".yml": "yaml",
    ".yaml": "yaml",
}

DEFAULT_IGNORE_FILE: str = ".prettierignore"
ALWAYS_IGNORED_DIRS: set[str] = {"node_modules", ".git", ".hg", ".svn", "dist", ".tox", ".venv", "__pycache__"}


# ---------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Options:
    print_width: int = 80
    tab_width: int = 2
    use_tabs: bool = False
    single_quote: bool = False
    trailing_comma: str = "es5"
    semi: bool = True
    bracket_spacing: bool = True
    bracket_same_line: bool = False
    end_of_line: str = "lf"
    insert_pragma: bool = False
    parser: str | None = None

    def with_parser(self, parser: str | None) -> "Options":
        if parser is None or self.parser == parser:
            return self
        return replace(self, parser=parser)


def _indent(options: Options, level: int) -> str:
    ind = "\t" if options.use_tabs else " " * options.tab_width
    return ind * level


# ---------------------------------------------------------------------------
# CSS / SCSS / LESS
# ---------------------------------------------------------------------------
_STRUCT = set('{};:(),>+~[]{}"')


def _css_tokenize(text: str):
    tokens = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            tokens.append(("ws", " "))
            while i < n and text[i].isspace():
                i += 1
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end == -1 else end + 2
            tokens.append(("comment", text[i:end]))
            i = end
            continue
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = n if end == -1 else end
            tokens.append(("comment", text[i:end]))
            i = end
            continue
        if c in "\"'":
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == c:
                    break
                j += 1
            j = min(j + 1, n)
            tokens.append(("string", text[i:j]))
            i = j
            continue
        if c == "@":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in "-_"):
                j += 1
            tokens.append(("at", text[i:j]))
            i = j
            continue
        if c in _STRUCT:
            tokens.append(("punct", c))
            i += 1
            continue
        j = i
        while (
            j < n
            and not text[j].isspace()
            and text[j] not in _STRUCT
            and not text.startswith("/*", j)
            and not text.startswith("//", j)
        ):
            j += 1
        tokens.append(("word", text[i:j]))
        i = j
    return tokens


def _join(tokens: list[Any]) -> str:
    return "".join(raw for _, raw in tokens)


def _find_matching(tokens: list[Any], start: int, open_char: str, close_char: str):
    depth = 0
    for idx in range(start, len(tokens)):
        k, raw = tokens[idx]
        if k == "punct":
            if raw == open_char:
                depth += 1
            elif raw == close_char:
                depth -= 1
                if depth == 0:
                    return idx
    return len(tokens)


def _format_value(value_text: str, options: Options) -> str:
    v = re.sub(r"\s*,\s*", ", ", value_text.strip())
    v = re.sub(r"\s*([>+~])\s*", r" \1 ", v)
    v = re.sub(r"[ \t]+", " ", v)
    v = re.sub(r"\s*\(\s*", "(", v)
    v = re.sub(r"\s*\)\s*", ")", v)
    v = re.sub(r"\s*:\s*", ": ", v)
    v = re.sub(r"([:#])\s+", r"\1", v)
    v = re.sub(r"[ \t]{2,}", " ", v)
    return v.strip()


def _format_selector(selector_text: str, options: Options) -> str:
    s = selector_text.strip()
    is_at = s.startswith("@")
    if is_at:
        s = re.sub(r"\s*,\s*", ", ", s)
        s = re.sub(r"(^@[A-Za-z-]+)\s*\(\s*", r"\1 (", s)
        s = re.sub(r"\s*:\s*", ": ", s)
        s = re.sub(r"\s+([)])", r"\1", s)
        s = re.sub(r"[ \t]+", " ", s)
        return s.strip()
    s = re.sub(r"\s*,\s*", ", ", s)
    s = re.sub(r"\s*([>+~])\s*", r" \1 ", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\s*\(\s*", "(", s)
    s = re.sub(r"\s*\)\s*", ")", s)
    return s.strip()


def format_css(text: str, options: Options) -> str:
    tokens = _css_tokenize(text)
    result = _render_top(tokens, options, 0).strip()
    return result + "\n"


def _render_top(tokens: list[Any], options: Options, level: int) -> str:
    lines = []
    pad = _indent(options, level)
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok[0] == "comment":
            lines.append(pad + tok[1])
            i += 1
            continue
        i = _render_item(tokens, i, options, level, lines, pad)
    return "\n".join(lines)


def _render_item(tokens: list[Any], start: int, options: Options, level: int, lines: list[Any], pad: str) -> int:
    i = start
    header = []
    while i < len(tokens):
        tok = tokens[i]
        if tok[0] == "comment":
            header.append(tok)
            i += 1
            continue
        if tok[0] == "punct":
            raw = tok[1]
            if raw == "{":
                close_idx = _find_matching(tokens, i, "{", "}")
                body = tokens[i + 1 : close_idx]
                header_text = _format_selector(_join(header), options)
                if header_text:
                    lines.append(pad + header_text + " {")
                    lines.extend(_render_body(body, options, level + 1))
                    lines.append(pad + "}")
                return close_idx + 1
            if raw == ";":
                _emit_statement(lines, pad, header, options)
                return i + 1
            if raw == "}" and not header:
                return i + 1
        header.append(tok)
        i += 1
    if header:
        _emit_statement(lines, pad, header, options)
    return i


def _emit_statement(lines: list[Any], pad: Any, header: Any, options: Options) -> None:
    text = _join(header).strip()
    if not text:
        return
    if not text.startswith("@"):
        text = _print_decl(text, options)
    lines.append(pad + text + ";")


def _render_body(body: list[Any], options: Options, level: int) -> list:
    lines = []
    pad = _indent(options, level)
    i = 0
    n = len(body)
    while i < n:
        if body[i][0] == "comment":
            lines.append(pad + body[i][1])
            i += 1
            continue
        j = i
        header = []
        advanced = False
        while j < n:
            t = body[j]
            if t[0] == "comment":
                header.append(t)
                j += 1
                continue
            if t[0] == "punct":
                raw = t[1]
                if raw == "{":
                    close_idx = _find_matching(body, j, "{", "}")
                    text = _join(header).strip()
                    lines.append(pad + _format_selector(text, options) + " {")
                    lines.extend(_render_body(body[j + 1 : close_idx], options, level + 1))
                    lines.append(pad + "}")
                    i = close_idx + 1
                    advanced = True
                    break
                if raw == ";":
                    decl = _print_decl(_join(header), options)
                    if decl:
                        lines.append(pad + decl + ";")
                    i = j + 1
                    advanced = True
                    break
            header.append(t)
            j += 1
        if not advanced:
            if header:
                decl = _print_decl(_join(header), options)
                if decl:
                    lines.append(pad + decl + ";")
            i = n
    return lines


def _print_decl(decl: str, options: Options) -> str:
    decl = decl.strip()
    if not decl:
        return ""
    if ":" not in decl:
        return decl.strip()
    prop, value = decl.split(":", 1)
    prop = prop.strip()
    if prop.startswith("--"):
        return f"{prop}: {value.strip()}"
    return f"{prop}: {_format_value(value, options)}"


# ---------------------------------------------------------------------------
# GraphQL
# ---------------------------------------------------------------------------
_PUNCT = set("{}();,:[@")


def _gql_tokenize(text: str):
    tokens = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if text.startswith("#", i):
            end = text.find("\n", i)
            end = n if end == -1 else end
            tokens.append(("comment", text[i:end]))
            i = end
            continue
        if c in "\"'":
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == c:
                    break
                j += 1
            j = min(j + 1, n)
            tokens.append(("string", text[i:j]))
            i = j
            continue
        if c == "$":
            m = re.match(r"\$[A-Za-z_][A-Za-z0-9_]*", text[i:])
            if m:
                tokens.append(("var", m.group(0)))
                i += len(m.group(0))
                continue
        if c in _PUNCT:
            tokens.append(("punct", c))
            i += 1
            continue
        m = re.match(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+(?:\.[0-9]+)?", text[i:])
        if m:
            tokens.append(("word", m.group(0)))
            i += len(m.group(0))
            continue
        tokens.append(("char", c))
        i += 1
    return tokens


def _gql_space(prev: str, tok: str) -> bool:
    if not prev:
        return False
    if prev in ("(", "[", "{", ".", "!", "@", "$"):
        return False
    if prev == ",":
        return True
    if tok in (")", "]", "}", ",", ".", "!"):
        return False
    if tok == "(":
        return prev in ("query", "mutation", "subscription", "fragment", "on")
    if tok == "{":
        return prev not in ("(", "[", "{", "@", ".", "!")
    if tok == ":":
        return False
    if prev == ":":
        return True
    if prev == "=" or tok == "=":
        return True
    return tok != "@"


def format_graphql(text: str, options: Options) -> str:
    tokens = _gql_tokenize(text)
    lines: list[str] = []
    level = 0
    paren = 0

    def join(segs: Iterable[str]) -> str:
        out = ""
        p = ""
        for s in segs:
            if out and _gql_space(p, s):
                out += " "
            out += s
            p = s
        return out.rstrip()

    def flush(segs: list[str], ind: int) -> None:
        s = join(segs)
        if s:
            lines.append(_indent(options, ind) + s)

    cur: list[str] = []
    i = 0
    n = len(tokens)
    while i < n:
        kind, val = tokens[i]
        if kind == "comment":
            flush(cur, level)
            cur = []
            lines.append(_indent(options, level) + val)
            i += 1
            continue
        if val == "{":
            if cur:
                cur.append("{")
                flush(cur, level)
                cur = []
            else:
                flush(["{"], level)
            level += 1
            i += 1
            continue
        if val == "}":
            flush(cur, level)
            cur = []
            level = max(level - 1, 0)
            flush(["}"], level)
            i += 1
            continue
        if val in ("(", "["):
            cur.append(val)
            paren += 1
            i += 1
            continue
        if val in (")", "]"):
            cur.append(val)
            paren = max(paren - 1, 0)
            i += 1
            continue
        if val == ",":
            if paren > 0:
                cur.append(",")
            else:
                flush(cur, level)
                cur = []
            i += 1
            continue
        if val == ";":
            cur.append(";")
            flush(cur, level)
            cur = []
            i += 1
            continue
        if kind in ("word", "var") and paren == 0 and level > 0:
            if cur and cur[-1] not in ("{", "(", "[", ",", ":", "=", "?", "!", "."):
                flush(cur, level)
                cur = []
        cur.append(val)
        i += 1
    flush(cur, level)
    out = "\n".join(lines).strip()
    return out + "\n"


# ---------------------------------------------------------------------------
# HTML / Vue
# ---------------------------------------------------------------------------
VOID: set[str] = {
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
INLINE: set[str] = {
    "a",
    "abbr",
    "b",
    "bdi",
    "bdo",
    "br",
    "cite",
    "code",
    "data",
    "dfn",
    "em",
    "i",
    "kbd",
    "mark",
    "q",
    "rp",
    "rt",
    "ruby",
    "s",
    "samp",
    "small",
    "span",
    "strong",
    "sub",
    "sup",
    "time",
    "u",
    "var",
    "wbr",
    "img",
    "input",
    "label",
    "button",
    "select",
    "option",
    "textarea",
    "output",
    "progress",
    "meter",
}
RAW_BLOCKS: set[str] = {"script", "style", "pre", "textarea"}
WHITESPACE_SENSITIVE: set[str] = {"pre", "textarea"}


def _find_tag_end(text: str, i: int) -> int:
    """Return index just past the '>' closing the tag starting at i, quote-aware."""
    n = len(text)
    j = i + 1
    quote = ""
    while j < n:
        c = text[j]
        if quote:
            if c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        elif c == ">":
            return j + 1
        j += 1
    return n


_START_TAG_RE = re.compile(r"<\s*([A-Za-z][A-Za-z0-9:-]*)(.*)$", re.DOTALL)
_END_TAG_NAME_RE = re.compile(r"</\s*([A-Za-z][A-Za-z0-9:-]*)")


_ATTR_RE = re.compile(r"""[^\s=/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]*))?""")


def _parse_start_tag(raw: str) -> dict[str, Any] | None:
    m = _START_TAG_RE.match(raw)
    if not m:
        return None
    name = m.group(1)
    rest = m.group(2)
    # `raw` covers exactly one tag, so everything after the name is attrs + ">"
    rest = rest.removesuffix(">")
    rest = rest.rstrip()
    selfclosing = rest.endswith("/")
    if selfclosing:
        rest = rest[:-1].rstrip()
    attrs = rest.strip()
    return {"name": name, "attrs": attrs, "selfclosing": selfclosing}


def _format_tag(raw: str, options: Options) -> str:
    parsed = _parse_start_tag(raw)
    if parsed is None:
        return raw
    name = parsed["name"]
    attrs = parsed["attrs"]
    selfclosing = parsed["selfclosing"] or (not parsed["selfclosing"] and name in VOID)
    close = " />" if selfclosing else ">"
    if not attrs:
        return f"<{name}{close}"
    parts = [p.strip() for p in _ATTR_RE.findall(attrs) if p.strip()]
    return f"<{name} " + " ".join(parts) + close


def _normalise_text(text: str) -> str:
    return re.sub(r"[\t\r\n ]+", " ", text)


def _html_tokenize(text: str):
    events = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "<":
            end = text.find("<", i)
            end = n if end == -1 else end
            events.append({"type": "text", "raw": text[i:end]})
            i = end
            continue
        if text.startswith("<!--", i):
            end = text.find("-->", i + 4)
            end = n if end == -1 else end + 3
            events.append({"type": "comment", "raw": text[i:end]})
            i = end
            continue
        if text.startswith("<!", i):
            end = text.find(">", i)
            end = n if end == -1 else end + 1
            events.append({"type": "doctype", "raw": text[i:end]})
            i = end
            continue
        if text.startswith("</", i):
            end = text.find(">", i)
            end = n if end == -1 else end + 1
            events.append({"type": "end", "raw": text[i:end]})
            i = end
            continue
        end = _find_tag_end(text, i)
        raw = text[i:end]
        parsed = _parse_start_tag(raw)
        if parsed is None:
            events.append({"type": "text", "raw": raw})
            i = end
            continue
        name = parsed["name"]
        selfclosing = parsed["selfclosing"] or name in VOID
        if name in RAW_BLOCKS and not selfclosing:
            close = re.compile(r"</\s*" + re.escape(name) + r"\s*>", re.IGNORECASE)
            m = close.search(text, end)
            if m:
                events.append({
                    "type": "raw",
                    "name": name,
                    "raw": raw,
                    "selfclosing": selfclosing,
                    "body": text[end : m.start()],
                    "end": m.group(0),
                })
                i = m.end()
                continue
        events.append({"type": "start", "name": name, "raw": raw, "attrs": parsed["attrs"], "selfclosing": selfclosing})
        i = end
    return events


def format_html(text: str, options: Options) -> str:
    events = _html_tokenize(text)
    lines: list[str] = []
    stack: list[str] = []
    inline_depth: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            segment = "".join(buf).strip()
            if segment:
                lines.append(_indent(options, len(stack)) + segment)
            buf.clear()

    for ev in events:
        t = ev["type"]
        if t == "doctype":
            flush()
            lines.append(ev["raw"].strip())
            continue
        if t == "comment":
            flush()
            lines.append(_indent(options, len(stack)) + ev["raw"].strip())
            continue
        if t == "text":
            norm = _normalise_text(ev["raw"])
            if norm.strip():
                buf.append(norm)
            continue
        if t == "raw":
            flush()
            pad = _indent(options, len(stack))
            lines.append(pad + _format_tag(ev["raw"], options))
            body_lines = ev["body"].split("\n")
            if ev["name"] in WHITESPACE_SENSITIVE:
                # whitespace-sensitive blocks (pre, textarea): keep content verbatim,
                # but trim blank lines at both ends so output is stable
                while body_lines and not body_lines[0].strip():
                    body_lines.pop(0)
                while body_lines and not body_lines[-1].strip():
                    body_lines.pop()
                lines.extend(body_lines)
            else:
                for bl in body_lines:
                    if bl.strip():
                        lines.append(_indent(options, len(stack) + 1) + bl.strip())
            lines.append(_indent(options, len(stack)) + ev["end"].strip())
            continue
        if t == "start":
            name = ev["name"]
            tag = _format_tag(ev["raw"], options)
            if ev["selfclosing"]:
                buf.append(tag)
                continue
            if name in INLINE:
                buf.append(tag)
                inline_depth.append(name)
                continue
            flush()
            lines.append(_indent(options, len(stack)) + tag)
            stack.append(name)
            continue
        if t == "end":
            m = _END_TAG_NAME_RE.match(ev["raw"])
            name = m.group(1).lower() if m else ""
            if name in INLINE and inline_depth:
                inline_depth.pop()
                buf.append(ev["raw"].strip())
                continue
            flush()
            if name in stack:
                while stack and stack[-1] != name:
                    lines.append(_indent(options, len(stack)) + f"</{stack.pop()}>")
                if stack and stack[-1] == name:
                    stack.pop()
                    lines.append(_indent(options, len(stack)) + ev["raw"].strip())
            else:
                lines.append(_indent(options, len(stack)) + ev["raw"].strip())
            continue
    flush()
    return "\n".join(lines).strip() + "\n"


def format_vue(text: str, options: Options) -> str:
    blocks = _split_sfc(text)
    if not blocks:
        return format_html(text, options)
    output = []
    for kind, body in blocks:
        if kind == "template":
            fmt = format_html
        elif kind == "style":
            fmt = format_css
        elif kind == "script":
            fmt = format_js
        else:
            fmt = None
        output.append(_wrap(kind, body, fmt, options))
    return "\n".join(output) + "\n"


def _wrap(kind: str, body: str, formatter: Any, options: Options) -> str:
    if formatter:
        inner = formatter(body, options).rstrip("\n")
        indent = _indent(options, 1)
        inner_lines = [indent + ln if ln else "" for ln in inner.split("\n")]
        return f"<{kind}>\n" + "\n".join(inner_lines) + f"\n</{kind}>"
    return f"<{kind}>\n{body}\n</{kind}>"


def _split_sfc(text: str):
    out = []
    pos = 0
    n = len(text)
    tag_re = re.compile(r"<\s*(template|script|style)\b[^>]*>", re.IGNORECASE)
    while True:
        m = tag_re.search(text, pos)
        if not m:
            break
        tag = m.group(1).lower()
        close_re = re.compile(r"</\s*" + tag + r"\s*>", re.IGNORECASE)
        endm = close_re.search(text, m.end())
        if not endm:
            break
        out.append((tag, text[m.end() : endm.start()]))
        pos = endm.end()
    return out


# ---------------------------------------------------------------------------
# JavaScript / TypeScript tokenizer
# ---------------------------------------------------------------------------
KEYWORDS: set[str] = {
    "as",
    "async",
    "await",
    "break",
    "case",
    "catch",
    "class",
    "const",
    "continue",
    "debugger",
    "default",
    "delete",
    "do",
    "else",
    "enum",
    "export",
    "extends",
    "false",
    "finally",
    "for",
    "from",
    "function",
    "get",
    "if",
    "implements",
    "import",
    "in",
    "instanceof",
    "interface",
    "let",
    "new",
    "null",
    "of",
    "return",
    "set",
    "static",
    "super",
    "switch",
    "this",
    "throw",
    "true",
    "try",
    "typeof",
    "undefined",
    "var",
    "void",
    "while",
    "with",
    "yield",
    "type",
    "namespace",
    "declare",
    "readonly",
    "abstract",
    "public",
    "private",
    "protected",
    "keyof",
    "infer",
    "is",
    "satisfies",
}
OPERATORS: list[str] = [
    ">>>=",
    "===",
    "!==",
    "**=",
    "<<=",
    ">>=",
    "&&=",
    "||=",
    "??=",
    "...",
    ">>>",
    "<=",
    ">=",
    "=>",
    "==",
    "!=",
    "&&",
    "||",
    "++",
    "--",
    "+=",
    "-=",
    "*=",
    "/=",
    "%=",
    "&=",
    "|=",
    "^=",
    "**",
    "<<",
    ">>",
    "?.",
    "??",
]
_PUNCT_STR: str = "(){}[];,:.><=+-*/%&|^!~?@"


def lex(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = n if end == -1 else end
            tokens.append(("comment", text[i:end].rstrip()))
            i = end
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end == -1 else end + 2
            tokens.append(("comment", text[i:end]))
            i = end
            continue
        if c in "\"'":
            start = i
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == c:
                    i += 1
                    break
                i += 1
            tokens.append(("string", text[start:i]))
            continue
        if c == "`":
            start = i
            i += 1
            expr_depth = 0
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == "$" and i + 1 < n and text[i + 1] == "{":
                    expr_depth += 1
                    i += 2
                    continue
                if expr_depth > 0:
                    if text[i] == "{":
                        expr_depth += 1
                    elif text[i] == "}":
                        expr_depth -= 1
                    i += 1
                    continue
                if text[i] == "`":
                    i += 1
                    break
                i += 1
            tokens.append(("string", text[start:i]))
            continue
        if c.isalpha() or c in "_$":
            start = i
            i += 1
            while i < n and (text[i].isalnum() or text[i] in "_$"):
                i += 1
            word = text[start:i]
            tokens.append(("keyword" if word in KEYWORDS else "ident", word))
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            start = i
            i += 1
            while i < n:
                ch = text[i]
                if ch.isalnum() or ch in "._":
                    i += 1
                    continue
                if ch in "+-" and text[i - 1] in "eE":
                    i += 1
                    continue
                break
            tokens.append(("number", text[start:i]))
            continue
        if c == "/" and _is_regex_start(tokens):
            start = i
            i += 1
            in_class = False
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == "[":
                    in_class = True
                elif text[i] == "]":
                    in_class = False
                elif text[i] == "/" and not in_class:
                    i += 1
                    break
                elif text[i] == "\n":
                    break
                i += 1
            tokens.append(("regex", text[start:i]))
            continue
        if c == "?" and i + 1 < n and text[i + 1] == ":":
            tokens.append(("punct", "?:"))
            i += 2
            continue
        matched = False
        for op in OPERATORS:
            if text.startswith(op, i):
                tokens.append(("op", op))
                i += len(op)
                matched = True
                break
        if matched:
            continue
        tokens.append(("punct", c))
        i += 1
    return tokens


def _is_regex_start(tokens: list[tuple[str, str]]) -> bool:
    if not tokens:
        return False
    kind, val = tokens[-1]
    return val in {"=", "(", "[", "{", ",", ":", ";", "!", "&", "|", "?", "=>", "return"} or kind in {"keyword", "op"}


# ---------------------------------------------------------------------------
# JavaScript / TypeScript formatter
# ---------------------------------------------------------------------------
_OBJECT_TRIGGERS: set[str] = {"=", "(", "[", ",", ":", "return", "import", "export", "const", "let", "var", "=>"}
_SPACE_AFTER: set[str] = {
    "if",
    "for",
    "while",
    "switch",
    "catch",
    "with",
    "return",
    "throw",
    "case",
    "typeof",
    "void",
    "do",
    "else",
    "try",
    "finally",
    "class",
    "function",
    "new",
    "export",
    "import",
    "extends",
    "delete",
    "in",
    "of",
    "instanceof",
    "as",
    "from",
    "yield",
    "await",
    "const",
    "let",
    "var",
    "infer",
    "async",
    "get",
    "set",
    "this",
    "true",
    "false",
    "null",
}
_GLUE: set[str] = {"else", "catch", "finally", "while"}
_OPERATOR_CHARS = set("=+-*/%&|^!~<>?")
_STMT_START: set[str] = {
    "function",
    "const",
    "let",
    "var",
    "class",
    "if",
    "for",
    "while",
    "switch",
    "try",
    "do",
    "else",
    "finally",
    "throw",
    "return",
    "break",
    "continue",
    "debugger",
    "import",
    "export",
    "case",
    "default",
    "async",
    "interface",
    "type",
    "namespace",
    "enum",
    "static",
    "abstract",
    "public",
    "private",
    "protected",
    "readonly",
}


def _prev_is_value(prev: str) -> bool:
    if not prev:
        return False
    if prev in (")", "]", "}", "this", "true", "false", "null", "undefined"):
        return True
    if prev in _SPACE_AFTER:
        return False
    if prev in ("(", "[", ",", ";", ":", ".", "!"):
        return False
    if _is_operator(prev):
        return False
    return bool(prev[0].isalnum() or prev[0] in ('"', "'", "`"))


class _Leaf:
    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text


class _Group:
    __slots__ = ("children", "close", "is_block", "is_object", "open")

    def __init__(self, open_char: str, is_object: bool = False, is_block: bool = False) -> None:
        self.open = open_char
        self.close = ""
        self.children: list[Any] = []
        self.is_object = is_object
        self.is_block = is_block


def _is_operator(v: str) -> bool:
    if not v:
        return False
    if v in ("++", "--"):
        return False
    if v in (
        "=>",
        "==",
        "===",
        "!=",
        "!==",
        "&&",
        "||",
        "<=",
        ">=",
        "...",
        "??",
        "?.",
        "+=",
        "-=",
        "*=",
        "/=",
        "%=",
        "&=",
        "|=",
        "^=",
        "**",
    ):
        return True
    return len(v) == 1 and v[0] in _OPERATOR_CHARS


def _js_space(prev: str, tok: str) -> bool:
    if not prev:
        return False
    if prev.startswith(("//", "/*")):
        return True
    if tok.startswith("/*") and prev not in ("(", "[", "{", ".", "!", "~"):
        return True
    if prev in ("(", "[", ".", "!", "~"):
        return False
    if tok in {"?:", "!"}:
        return False
    if tok == "?.":
        return False
    if prev == "?.":
        return False
    if prev == "?":
        return True
    if prev == "?:":
        return True
    if tok in (")", "]", ";", ".", ","):
        return False
    if tok == ":":
        return False
    if tok == "{":
        return prev not in ("(", "[", ".", "=>", "?", "!")
    if prev == "{":
        return True
    if tok == "}":
        return True
    if prev == "}":
        return tok not in (")", "]", ";", ".", ",", "}", "{", "(")
    if prev in (",", ";", ":"):
        return True
    if prev in _SPACE_AFTER or tok in _SPACE_AFTER:
        return True
    if _is_operator(prev) or _is_operator(tok):
        return True
    if prev == "=>" or tok == "=>":
        return True
    return bool((prev[0].isalnum() or prev in "_$") and (tok[0].isalnum() or tok in "_$"))


def _build_tree(toks: Sequence[tuple[str, str]], options: Options | None = None):
    nodes: list[Any] = []
    stack = [nodes]
    groups: list[_Group] = []
    prev = ""
    i = 0
    n = len(toks)
    while i < n:
        kind, val = toks[i]
        if val in ("(", "[", "{") and i + 1 < n and toks[i + 1][0] == "punct" and toks[i + 1][1] in (")", "]", "}"):
            nxt = toks[i + 1][1]
            stack[-1].append(_Leaf(val + nxt))
            prev = nxt
            i += 2
            continue
        if val in ("(", "["):
            g = _Group(val)
            stack[-1].append(g)
            stack.append(g.children)
            groups.append(g)
            prev = val
            i += 1
            continue
        if val == "{":
            is_object = prev in _OBJECT_TRIGGERS
            if prev in (")", "else", "catch", "finally", "do", "try", "function", "class", "extends", "=>"):
                is_object = False
            g = _Group("{", is_object=is_object, is_block=not is_object)
            stack[-1].append(g)
            stack.append(g.children)
            groups.append(g)
            prev = val
            i += 1
            continue
        if val in (")", "]", "}"):
            if groups:
                g = groups.pop()
                stack.pop()
                g.close = val
            prev = val
            i += 1
            continue
        if kind == "comment":
            stack[-1].append(_Leaf(val))
            prev = val
            i += 1
            continue
        if kind == "string":
            stack[-1].append(_Leaf(_fmt_string(val, options) if options else val))
            prev = val
            i += 1
            continue
        stack[-1].append(_Leaf(val))
        prev = val
        i += 1
    return nodes


def _flatten(node: Any, out: list[str]) -> None:
    if isinstance(node, _Leaf):
        out.append(node.text)
        return
    out.append(node.open)
    for child in node.children:
        _flatten(child, out)
    out.append(node.close)


def _join_tokens(toks: Iterable[str]) -> str:
    out = ""
    prev = ""
    for t in toks:
        if out and _js_space(prev, t):
            out += " "
        out += t
        prev = t
    return out


def _inline(node: Any) -> str:
    toks: list[str] = []
    _flatten(node, toks)
    text = _join_tokens(toks)
    if node.open == "[" and not node.is_object:
        text = text.replace("[ ", "[", 1)
        if text.endswith(" ]"):
            text = text[:-2] + "]"
    elif node.open == "(":
        text = text.replace("( ", "(", 1)
        if text.endswith(" )"):
            text = text[:-2] + ")"
    return text


def _split_children(children: Iterable[Any]):
    items = []
    cur: list[Any] = []
    for child in children:
        if isinstance(child, _Leaf) and child.text == ",":
            items.append(cur)
            cur = []
            continue
        cur.append(child)
    items.append(cur)
    return items


def _render_inline_item(item: Iterable[Any]) -> str:
    toks: list[str] = []
    for child in item:
        _flatten(child, toks)
    return _join_tokens(toks)


def format_js(text: str, options: Options) -> str:
    toks = lex(text)
    tree = _build_tree(toks, options)
    print_width = max(options.print_width, 20)
    lines = _render_block(tree, 0, options, print_width)
    out = "\n".join(lines)
    out = out.strip()
    if not out:
        return "\n"
    if not options.semi:
        out = "\n".join(ln for ln in out.split("\n") if ln.strip() != ";")
    return out + "\n"


def _render_block(nodes: Sequence[Any], level: int, options: Options, width: int) -> list[str]:
    ind = _indent(options, level)
    lines: list[str] = []
    cur: list[str] = []
    cur_indent = ind
    prev = ""
    after_block = False

    def flush() -> None:
        nonlocal cur
        if cur:
            lines.append(cur_indent + "".join(cur).rstrip())
            cur = []

    i = 0
    n = len(nodes)
    while i < n:
        node = nodes[i]
        if isinstance(node, _Leaf):
            text = node.text
            if text.startswith("//"):
                flush()
                lines.append(ind + text)
                prev = ""
                after_block = False
                i += 1
                continue
            if text == ";":
                if not options.semi:
                    after_block = False
                    prev = ";"
                    i += 1
                    continue
                if after_block and cur:
                    cur.append(";")
                    flush()
                    after_block = False
                    prev = ";"
                    i += 1
                    continue
                if cur:
                    cur.append(";")
                    flush()
                else:
                    lines.append(cur_indent + ";")
                prev = ";"
                i += 1
                continue
            if after_block:
                if text in _GLUE and prev == "}":
                    cur.append(" " + text)
                    prev = text
                    i += 1
                    continue
                flush()
                after_block = False
            if text in _STMT_START and cur and _prev_is_value(prev):
                flush()
            if cur and _js_space(prev, text):
                cur.append(" ")
            cur.append(text)
            prev = text
            i += 1
            continue
        if node.is_block:
            if cur and not cur[-1].endswith((" ", "(")):
                cur.append(" ")
            cur.append("{")
            after_block = False
            flush()
            lines.extend(_render_block(node.children, level + 1, options, width))
            cur = [node.close]
            cur_indent = ind
            prev = node.close
            after_block = True
            i += 1
            continue
        inline_text = _inline(node)
        cur_width = len(cur_indent) + sum(len(s) for s in cur)
        if len(inline_text) + cur_width <= width and "\n" not in inline_text and "//" not in inline_text:
            if cur and _js_space(prev, node.open):
                cur.append(" ")
            cur.append(inline_text)
            prev = node.close
            after_block = False
            i += 1
            continue
        if cur and _js_space(prev, node.open):
            cur.append(" ")
        cur.append(node.open)
        flush()
        items = _split_children(node.children)
        item_texts = []
        for item in items:
            if all(isinstance(c, _Leaf) and c.text == "," for c in item) or not item:
                continue
            item_texts.append(_render_inline_item(item))
        trailing = options.trailing_comma != "none"
        last = len(item_texts) - 1
        for k, txt in enumerate(item_texts):
            body = txt.rstrip().rstrip(",")
            if k < last:
                body = body + ","
            elif node.is_object or node.open == "[":
                if trailing:
                    body = body + ","
            elif node.open == "(" and options.trailing_comma == "all":
                body = body + ","
            lines.append(_indent(options, level + 1) + body)
        cur = [node.close]
        cur_indent = ind
        prev = node.close
        after_block = True
        i += 1
    flush()
    return lines


def _fmt_string(val: str, options: Options) -> str:
    if not options.single_quote:
        return val
    if not val or val[0] != '"':
        return val
    inner = val[1:-1]
    if '"' in inner:
        return val
    return "'" + inner + "'"


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------
def _strip_comments_and_trailing(text: str) -> str:
    out = []
    i = 0
    n = len(text)
    in_string = False
    quote = ""
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                in_string = False
            i += 1
            continue
        if ch in "\"'":
            in_string = True
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i < n and not (text[i] == "*" and i + 1 < n and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    cleaned = "".join(out)
    cleaned = re.sub(r",(\s*[}\]])", r"\1", cleaned)
    return cleaned


def format_json(text: str, options: Options) -> str:
    try:
        value = _json.loads(text)
    except ValueError:
        value = _json.loads(_strip_comments_and_trailing(text))
    print_width = max(options.print_width, 20)
    trailing = options.trailing_comma == "all"
    return _json_render(value, 0, options, print_width, trailing) + "\n"


def _json_inline(value: Any, options: Options, trailing: bool) -> str:
    if isinstance(value, dict):
        if not value:
            return "{}"
        items = ", ".join(_json.dumps(str(k)) + ": " + _json_inline(v, options, trailing) for k, v in value.items())
        return "{ " + items + " }"
    if isinstance(value, list):
        if not value:
            return "[]"
        return "[ " + ", ".join(_json_inline(v, options, trailing) for v in value) + " ]"
    return _json_atomic(value)


def _json_atomic(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    return _json.dumps(value, ensure_ascii=False)


def _json_render(value: Any, level: int, options: Options, print_width: int, trailing: bool) -> str:
    pad = _indent(options, level)
    if isinstance(value, dict):
        if not value:
            return "{}"
        inline = _json_inline(value, options, trailing)
        if len(inline) <= print_width and _json_is_flat(value):
            return inline
        lines = ["{"]
        inner_pad = _indent(options, level + 1)
        keys = list(value.items())
        for idx, (k, v) in enumerate(keys):
            rendered_v = _json_render(v, level + 1, options, print_width, trailing)
            comma = "," if (trailing or idx < len(keys) - 1) else ""
            lines.append(f"{inner_pad}{_json.dumps(str(k), ensure_ascii=False)}: {rendered_v}{comma}")
        lines.append(pad + "}")
        return "\n".join(lines)
    if isinstance(value, list):
        if not value:
            return "[]"
        inline = _json_inline(value, options, trailing)
        if len(inline) <= print_width and _json_is_flat(value):
            return inline
        lines = ["["]
        inner_pad = _indent(options, level + 1)
        for idx, v in enumerate(value):
            rendered_v = _json_render(v, level + 1, options, print_width, trailing)
            comma = "," if (trailing or idx < len(value) - 1) else ""
            lines.append(f"{inner_pad}{rendered_v}{comma}")
        lines.append(pad + "]")
        return "\n".join(lines)
    return _json_atomic(value)


def _json_is_flat(value: Any) -> bool:
    if isinstance(value, dict):
        return all(not isinstance(v, (dict, list)) for v in value.values())
    if isinstance(value, list):
        return all(not isinstance(v, (dict, list)) for v in value)
    return True


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------
_LIST_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")


def _format_heading(line: str) -> str | None:
    m = re.match(r"^(#{1,6})\s*(.*?)\s*$", line)
    if m:
        return m.group(1) + " " + m.group(2).rstrip()
    return None


def format_markdown(text: str, options: Options) -> str:
    lines = text.split("\n")
    out: list[str] = []
    in_fence = False
    fence_marker = ""
    prev_type = ""
    for raw in lines:
        line = raw.rstrip()
        stripped = line.strip()
        if in_fence:
            out.append(line)
            if line.startswith(fence_marker):
                in_fence = False
            prev_type = "fence"
            continue
        fence = re.match(r"^\s*(```|~~~)", line)
        if fence:
            in_fence = True
            fence_marker = fence.group(1)
            out.append(line)
            prev_type = "fence"
            continue
        if not stripped:
            if prev_type != "blank":
                out.append("")
                prev_type = "blank"
            continue
        heading = _format_heading(line)
        if heading is not None:
            if prev_type not in ("blank", "heading"):
                out.append("")
            out.append(heading)
            prev_type = "heading"
            continue
        m = _LIST_RE.match(line)
        if m:
            inner = m.group(3)
            if inner.startswith("#"):
                inner = "#" + inner.strip("#").strip()
            new_line = m.group(1) + m.group(2) + " " + inner
            if prev_type in ("heading", "list"):
                out.append(new_line)
            else:
                if prev_type == "block":
                    out.append("")
                out.append(new_line)
            prev_type = "list"
            continue
        if prev_type in ("heading", "list", "fence"):
            out.append("")
        out.append(line)
        prev_type = "block"
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# YAML
# ---------------------------------------------------------------------------
_SCALAR_LINE = re.compile(r"^(\s*)([^#][^:\n]*?):\s*(.*)$")


def format_yaml(text: str, options: Options) -> str:
    lines = text.split("\n")
    out: list[str] = []
    prev_blank = True
    for raw in lines:
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            if not prev_blank:
                out.append("")
                prev_blank = True
            continue
        out.append(_normalize_yaml_line(line))
        prev_blank = False
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + "\n"


def _normalize_yaml_line(line: str) -> str:
    stripped = line.lstrip()
    if stripped.startswith("#"):
        return line.rstrip()
    m = _SCALAR_LINE.match(line)
    if m:
        indent, key, value = m.group(1), m.group(2).rstrip(), m.group(3).strip()
        if value == "" or value.startswith("#"):
            return f"{indent}{key}:{(' ' + value) if value else ''}"
        return f"{indent}{key}: {value}"
    m2 = re.match(r"^(\s*)([-+?])\s+(.*)$", line)
    if m2:
        indent, dash, value = m2.group(1), m2.group(2), m2.group(3).strip()
        return f"{indent}{dash} {value}"
    return line.rstrip()


# ---------------------------------------------------------------------------
# Parser registry & public API
# ---------------------------------------------------------------------------
_PARSERS: dict[str, Any] = {
    "json": format_json,
    "jsonc": format_json,
    "json5": format_json,
    "babel": format_js,
    "babel-flow": format_js,
    "flow": format_js,
    "typescript": format_js,
    "css": format_css,
    "scss": format_css,
    "less": format_css,
    "html": format_html,
    "vue": format_vue,
    "markdown": format_markdown,
    "mdx": format_markdown,
    "graphql": format_graphql,
    "yaml": format_yaml,
}


def format_for_parser(parser: str, text: str, options: Options) -> str:
    try:
        fn = _PARSERS[parser]
    except KeyError:
        msg = f"Unknown parser '{parser}'. Supported: {', '.join(sorted(_PARSERS))}"
        raise ValueError(msg) from None
    return fn(text, options)


def infer_parser(path: str | os.PathLike[str] | None) -> str | None:
    if path is None:
        return None
    return EXT_PARSERS.get(Path(path).suffix.lower())


def resolve_parser(text: str, options: Options, path: str | None = None) -> str:
    if options.parser:
        return options.parser
    inferred = infer_parser(path)
    if inferred:
        return inferred
    return _infer_from_text(text)


def _infer_from_text(text: str) -> str:
    stripped = text.lstrip()
    if not stripped:
        return "json"
    head = stripped[0]
    if head == "{":
        return "json"
    if head == "[":
        return "json"
    if head == "<":
        return "html"
    if head in "#*":
        return "markdown"
    if head == "-":
        return "yaml"
    return "babel"


def format(text: str, options: Options | None = None, path: str | None = None) -> str:
    options = options or Options()
    parser = resolve_parser(text, options, path)
    out = format_for_parser(parser, text, options)
    return _normalize_newlines(out, options)


def format_file(path: str | os.PathLike[str], options: Options | None = None) -> str:
    options = options or Options()
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    return format(text, options, path=str(p))


def check(path: str | os.PathLike[str], options: Options | None = None) -> bool:
    options = options or Options()
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    return format(text, options, path=str(p)) == text


def _normalize_newlines(text: str, options: Options) -> str:
    eol = options.end_of_line
    if eol == "auto":
        eol = "crlf" if "\r\n" in text[:8000] else "lf"
    normal = text.replace("\r\n", "\n").replace("\r", "\n")
    if eol == "crlf":
        return normal.replace("\n", "\r\n")
    if eol == "cr":
        return normal.replace("\n", "\r")
    return normal


# ---------------------------------------------------------------------------
# Config file support (.prettierrc / prettier.config.json)
# ---------------------------------------------------------------------------
_CONFIG_NAMES: tuple[str, str, str, str] = (
    ".prettierrc",
    ".prettierrc.json",
    "prettier.config.json",
    ".prettierrc.json5",
)

_CONFIG_KEY_MAP: dict[str, str] = {
    "printWidth": "print_width",
    "tabWidth": "tab_width",
    "useTabs": "use_tabs",
    "singleQuote": "single_quote",
    "trailingComma": "trailing_comma",
    "semi": "semi",
    "bracketSpacing": "bracket_spacing",
    "bracketSameLine": "bracket_same_line",
    "endOfLine": "end_of_line",
    "insertPragma": "insert_pragma",
    "parser": "parser",
}


def load_config(config_path: str | None) -> Options:
    """Build Options from a config file (or the default discovery locations)."""
    kwargs: dict[str, Any] = {}
    paths = [Path(config_path)] if config_path else [Path(name) for name in _CONFIG_NAMES]
    for cand in paths:
        if cand.is_file():
            try:
                data = _json.loads(cand.read_text(encoding="utf-8"))
            except ValueError as exc:
                print(f"[error] Invalid config file {cand}: {exc}", file=sys.stderr)
                raise SystemExit(2)
            for key, field in _CONFIG_KEY_MAP.items():
                if key in data:
                    kwargs[field] = data[key]
            break
    valid = {f.name for f in Options.__dataclass_fields__.values()}
    kwargs = {k: v for k, v in kwargs.items() if k in valid}
    return Options(**kwargs)


# ---------------------------------------------------------------------------
# .prettierignore support
# ---------------------------------------------------------------------------
def load_ignore_patterns(ignore_path: str | None, use_ignore: bool) -> list[str]:
    if not use_ignore:
        return []
    cand = Path(ignore_path) if ignore_path else Path(DEFAULT_IGNORE_FILE)
    if not cand.is_file():
        return []
    patterns = []
    for line in cand.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            patterns.append(line.rstrip("/"))
    return patterns


def _is_ignored(path: Path, patterns: list[str]) -> bool:
    s = path.as_posix()
    for pat in patterns:
        if pat.endswith("/**") and s.startswith(pat[:-3]):
            return True
        if fnmatch.fnmatch(s, pat) or fnmatch.fnmatch(path.name, pat):
            return True
        # match pattern against any trailing sub-path (gitignore semantics)
        for anc in path.parents:
            if fnmatch.fnmatch(anc.as_posix(), pat) or anc.name == pat:
                return True
    return False


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------
def _has_magic(s: str) -> bool:
    return any(c in s for c in "*?[")


def _expand_magic(pattern: str):
    first = min((i for i in (pattern.find(c) for c in "*?[") if i != -1), default=-1)
    slash = pattern.rfind("/", 0, first) if first >= 0 else -1
    base = Path(pattern[:slash]) if slash > 0 else Path()
    rel = pattern[slash + 1 :] if slash >= 0 else pattern
    matches = _scandir_glob(base, rel)
    return sorted((f for f in matches if f.is_file()), key=str)


def resolve_paths(args: list[str], patterns: list[str]) -> list[Path]:
    files: list[Path] = []
    seen: set[str] = set()

    def add(p: Path) -> None:
        key = str(p)
        if key not in seen and not _is_ignored(p, patterns):
            seen.add(key)
            files.append(p)

    for arg in args:
        if _has_magic(arg):
            for f in _expand_magic(arg):
                add(f)
        else:
            p = Path(arg).expanduser()
            if p.is_dir():
                for f in sorted(_scandir_glob(p, "*", recursive=True), key=str):
                    if f.is_file():
                        if any(part in ALWAYS_IGNORED_DIRS for part in f.parts):
                            continue
                        if f.suffix.lower() not in EXT_PARSERS:
                            continue
                        add(f)
            elif p.is_file():
                add(p)
    return files


# ---------------------------------------------------------------------------
# Batch formatting
# ---------------------------------------------------------------------------
class FormatResult:
    __slots__ = ("elapsed", "formatted", "original", "parser", "path")

    def __init__(self, path: Path, parser: str, original: str, formatted: str, elapsed: float) -> None:
        self.path = Path(path)
        self.parser = parser
        self.original = original
        self.formatted = formatted
        self.elapsed = elapsed

    @property
    def changed(self) -> bool:
        return self.original != self.formatted


def format_files(paths: list[Path], options: Options) -> list[FormatResult]:
    results = []
    for p in paths:
        text = p.read_text(encoding="utf-8")
        parser = resolve_parser(text, options, path=str(p))
        t0 = time.perf_counter()
        try:
            formatted = format(text, options, path=str(p))
        except ValueError as exc:
            raise
        except Exception as exc:
            print(f"[error] Failed to format {p}: {exc}", file=sys.stderr)
            formatted = text
        results.append(FormatResult(p, parser, text, formatted, time.perf_counter() - t0))
    return results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
class _Color:
    def __init__(self, enabled: bool) -> None:
        self.dim = "\x1b[2m" if enabled else ""
        self.red = "\x1b[31m" if enabled else ""
        self.reset = "\x1b[0m" if enabled else ""


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="prettier",
        description="A pure-Python, single-file reimplementation of the Prettier code formatter.",
        add_help=True,
    )
    p.add_argument("files", nargs="*", help="Files, glob patterns or directories to format.")
    p.add_argument("-w", "--write", action="store_true", help="Edit files in-place.")
    p.add_argument("-c", "--check", action="store_true", help="Check if files are formatted (exit 1 if not).")
    p.add_argument("-l", "--list-different", action="store_true", help="List files that differ (and exit 1).")
    p.add_argument("--parser", help="Parser to use (babel, typescript, json, css, html, markdown, graphql, yaml, ...).")
    p.add_argument("--config", metavar="PATH", help="Path to a JSON config file (e.g. .prettierrc).")
    p.add_argument("--no-config", action="store_true", help="Do not look for a config file.")
    p.add_argument(
        "--ignore-path",
        metavar="PATH",
        default=None,
        help="Path to a .prettierignore-style file (default: .prettierignore).",
    )
    p.add_argument("--no-ignore", action="store_true", help="Do not use .prettierignore.")
    p.add_argument("--print-width", type=int, default=None, metavar="WIDTH", help="Line width (default: 80).")
    p.add_argument("--tab-width", type=int, default=None, metavar="WIDTH", help="Tab width (default: 2).")
    p.add_argument("--use-tabs", action="store_true", help="Indent with tabs.")
    p.add_argument("--single-quote", action="store_true", help="Use single quotes.")
    p.add_argument("--no-semi", dest="semi", action="store_false", help="Do not print semicolons.")
    p.add_argument("--semi", dest="semi", action="store_true", help="Print semicolons (default).")
    p.set_defaults(semi=None)
    p.add_argument("--trailing-comma", choices=["none", "es5", "all"], default=None, help="Trailing comma style.")
    p.add_argument(
        "--no-bracket-spacing",
        dest="bracket_spacing",
        action="store_false",
        help="Do not print spaces between brackets.",
    )
    p.add_argument(
        "--bracket-spacing",
        dest="bracket_spacing",
        action="store_true",
        help="Print spaces between brackets (default).",
    )
    p.set_defaults(bracket_spacing=None)
    p.add_argument(
        "--bracket-same-line",
        action="store_true",
        help="Put the > of a multi-line tag at the end of the previous line.",
    )
    p.add_argument(
        "--end-of-line", choices=["lf", "crlf", "cr", "auto"], default=None, help="Line ending (default: lf)."
    )
    p.add_argument(
        "--color", choices=["always", "never", "auto"], default="auto", help="Colorize output (default: auto)."
    )
    p.add_argument(
        "--no-error-on-unmatched-pattern", action="store_true", help="Do not error when a glob matches no files."
    )
    p.add_argument("--stdin-filepath", metavar="PATH", help="Path to use for parser inference on stdin.")
    p.add_argument("--version", action="version", version=f"prettier {__version__}")
    return p


def _options_from_args(args: argparse.Namespace, base: Options) -> Options:
    kwargs: dict[str, Any] = {}
    if args.print_width is not None:
        kwargs["print_width"] = args.print_width
    if args.tab_width is not None:
        kwargs["tab_width"] = args.tab_width
    if args.use_tabs:
        kwargs["use_tabs"] = True
    if args.single_quote:
        kwargs["single_quote"] = True
    if args.trailing_comma is not None:
        kwargs["trailing_comma"] = args.trailing_comma
    if args.semi is not None:
        kwargs["semi"] = args.semi
    if args.bracket_spacing is not None:
        kwargs["bracket_spacing"] = args.bracket_spacing
    if args.bracket_same_line:
        kwargs["bracket_same_line"] = True
    if args.end_of_line is not None:
        kwargs["end_of_line"] = args.end_of_line
    if args.parser:
        kwargs["parser"] = args.parser
    return replace(base, **kwargs)


def _format_stdin(options: Options, stdin_filepath: str | None) -> int:
    text = sys.stdin.read()
    try:
        out = format(text, options, path=stdin_filepath)
    except ValueError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(out)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    use_color = args.color == "always" or (args.color == "auto" and sys.stderr.isatty())
    color = _Color(use_color)

    base = Options() if args.no_config else load_config(args.config)
    options = _options_from_args(args, base)

    if not args.files:
        if sys.stdin.isatty():
            parser.print_help()
            return 0
        return _format_stdin(options, args.stdin_filepath)

    if args.write and (args.check or args.list_different):
        print("[error] --write cannot be combined with --check or --list-different.", file=sys.stderr)
        return 2

    patterns = load_ignore_patterns(args.ignore_path, not args.no_ignore)
    files = resolve_paths(args.files, patterns)

    unmatched = not files
    if unmatched:
        if args.no_error_on_unmatched_pattern:
            return 0
        print("[error] No files matched the given path(s).", file=sys.stderr)
        return 2

    try:
        results = format_files(files, options)
    except ValueError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2

    if args.write:
        for r in results:
            if r.changed:
                r.path.write_text(r.formatted, encoding="utf-8")
            ms = f"{r.elapsed * 1000:.0f}"
            print(f"{r.path}{color.dim} {ms}ms{color.reset}")
        return 0

    if args.check or args.list_different:
        different = [r for r in results if r.changed]
        if args.list_different:
            for r in different:
                print(r.path)
        else:
            if not args.list_different:
                print("Checking formatting...")
            for r in results:
                if r.changed:
                    print(f"{color.red}[warn]{color.reset} {r.path}")
            if different:
                n = len(different)
                unit = "file" if n == 1 else "files"
                print(
                    f"{color.red}[warn]{color.reset} Code style issues found in {n} {unit}. "
                    "Run Prettier with --write to fix."
                )
            else:
                print("All matched files use Prettier code style!")
        return 1 if different else 0

    # default: print formatted output to stdout
    for idx, r in enumerate(results):
        if len(results) > 1:
            if idx:
                print()
            print(f"# --- {r.path} ---")
        sys.stdout.write(r.formatted)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
