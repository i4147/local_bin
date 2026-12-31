#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: mini_black.py -- "mini-black", a stdlib-only single-file
Python formatter that demonstrates proposed Black changes: a tokenize-based formatting engine
(spacing, quotes, blank lines, indentation), git-ref ratchet mode, interactive apply, an
incremental mtime/size/hash cache, and pyproject.toml validation with typo hints.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI (shebang "#!/data/data/com.termux/files/usr/bin/env python"),
  standard library only. NOT a drop-in Black replacement: no line splitting/wrapping (the
  line-length setting is parsed but intentionally unused by the engine); multi-line
  expressions collapse to one line; slice-colon handling is heuristic; walrus/match/
  f-string/magic-trailing-comma edge cases are not all handled.
- Implemented formatting rules: 4-space indentation (re-derived from INDENT/DEDENT), no
  trailing whitespace, double quotes for simple strings, spaces around binary operators, no
  space around "=" in keyword arguments/defaults, no space inside brackets, one space after
  "," and ":", blank-line normalization (two blank lines before top-level def/class, one
  before nested), exactly one trailing newline.
- Must include the shared repo helper _scandir_glob(root: Path, pattern: str, *, recursive:
  bool = False) -> Iterator[Path]: drop-in for Path.glob()/rglob() (same semantics for *, ?,
  [...], whole-component **, dotfiles matched, ** never descends symlinked dirs) implemented
  with os.scandir(); raises NotImplementedError for leading "/", ValueError for embedded "**"
  components and for an empty non-recursive pattern.

PUBLIC INTERFACE (exact)
- @dataclass Config(line_length: int = 88, normalize_strings: bool = True, ratchet:
  Optional[str] = None, interactive: bool = False, verbose: bool = False).
- class FormatError(Exception).
- class FormatCache: __init__(self, path: Optional[Path] = None) -> None (default path
  ".black-cache.json"; loads existing JSON, tolerating JSONDecodeError/OSError as empty);
  get(self, file: Path, version: str) -> Optional[str] -- returns the stored content hash
  only when version matches and the file's current st_mtime and st_size match the entry;
  set(self, file: Path, version: str, content_hash: str) -> None -- records
  {"version", "mtime", "size", "hash"} keyed by the resolved path str; save(self) -> None --
  write_text(json.dumps(data, indent=2)), suppressing OSError.
- ratchet_ranges(file: Path, git_ref: str) -> Optional[list[tuple[int, int]]]: subprocess
  "git diff --unified=0 {git_ref} -- {file}" (capture, text, timeout 5, check False); None on
  subprocess failure or nonzero exit; otherwise parse every "@@ -a,b +c,d @@" hunk header
  into (c, c + count) with count defaulting to 1.
- Constants: BINARY_OPS = {+, -, *, /, //, %, **, @, &, |, ^, <<, >>, ==, !=, <, >, <=, >=};
  AUGMENTED = {+=, -=, *=, /=, //=, %=, **=, @=, &=, |=, ^=, <<=, >>=, :=}; BINARY_WORDS =
  {and, or, in, is}; KNOWN_KEYS = {line-length, target-version, skip-string-normalization,
  skip-magic-trailing-comma, preview, exclude, include, extend-exclude, force-exclude,
  required-version}; VERSION = "mini-black-1.0.0".
- _normalize_string(tok_str: str) -> str: regex ^([rRbBfFuU]*)("|')(.*?)\2$ (DOTALL); keep
  the token unchanged when already double-quoted, when the body contains a double quote, or
  when the body has a backslash AND an unescaped single quote; otherwise re-emit as
  prefix + '"' + body + '"'.
- _should_space(prev, curr, prev_prev, paren_depth, bracket_stack) -> bool: the spacing
  oracle over tokenize tokens -- always space before COMMENT; never before ",", ";", ")",
  "]", "}", or ":"; never between a NAME and "(" or "["; never after "(", "[", "{"; never
  around "."; after ":" space unless the innermost bracket is "[" (slice); after "," always
  space; around "=" space only at paren_depth == 0 (statement-level assignment); around
  AUGMENTED ops always; before a BINARY_OPS prev token space, except unary +, -, ~, *, **
  when the token before it is an opener, comma, colon, another operator, or a NEWLINE; after
  a BINARY_OPS curr token space, except unary +, -, ~ after openers/commas/colons/operators
  or the keywords return/yield/not/and/or/if/while/assert, and except * / ** directly after
  "(" or ","; around BINARY_WORDS always; NAME NAME, NAME NUMBER, NAME STRING, and
  NUMBER/STRING NAME pairs always space; otherwise no space.
- format_source(src: str, config: Config) -> str: normalize CRLF/CR to LF; tokenize with
  tokenize.generate_tokens (TokenError -> raise FormatError(str(e))). Single-pass emit with
  state: indent_stack [0] (INDENT pushes +1, DEDENT pops), paren_depth and bracket_stack
  updated on "([{" / ")]}" tokens, pending_blanks from blank NL lines at line start,
  statement-kind tracking (first NAME token of a statement classified def/class/import/from/
  other; "async" waits for the following def; a leading "@" OP means decorator), COMMENT
  tokens start the line and are appended after two spaces, strings pass through
  _normalize_string when config.normalize_strings, and a space is emitted between two tokens
  when _should_space says so (skipping when the buffer already ends with a space). NEWLINE
  flushes the logical line and resets token/bracket/statement state; ENDMARKER and the end
  flush the last line. flush_line decides blank lines: strip trailing empty lines from the
  output first; 0 blanks after a decorator line and before a decorator; 2 blanks before a
  top-level def/class (indent 0) and 1 before a nested def/class; 2 after a top-level
  def/class statement and 1 after a nested one; otherwise at most 1 blank from pending
  blanks. Lines start with 4 * indent spaces. The result joins with "\n" and appends a final
  "\n" when nonempty.
- show_diff(original, formatted, filename) -> str: difflib.unified_diff (keepends) with
  fromfile "a/{filename}", tofile "b/{filename}".
- interactive_apply(original, formatted, filename) -> bool: False when identical; print the
  diff, prompt input("Apply? [y/N] "), EOFError -> False, accept "y"/"yes" (lowercased).
- load_config(path: Path) -> Config: tomllib load of pyproject.toml (missing file or any
  parse exception -> defaults); read data["tool"]["black"]; warn on stderr for every unknown
  key as f"warning: unknown key [tool.black].{k}" plus a hint " " + chr(8212) + " did you
  mean {match!r}?" when difflib.get_close_matches(k, KNOWN_KEYS, n=1, cutoff=0.6) finds one;
  apply "line-length" (int) and "skip-string-normalization" (inverts normalize_strings).
- _iter_py_files(paths: list[Path]) -> Iterator[Path]: plain files need suffix ".py";
  directories expand via _scandir_glob(p, "*.py", recursive=True) skipping any path with a
  .git, __pycache__, .venv, or venv component.
- process_file(path, config, cache: Optional[FormatCache], check_only: bool) -> tuple[bool,
  bool] (changed, errored): read UTF-8 (OSError -> stderr "error: {path}: {e}", (False,
  True)); sha256 of the original; when a cache hit matches, return (False, False); format
  (FormatError -> stderr error, (False, True)); when config.ratchet is set, fetch
  ratchet_ranges and (when available) merge via _apply_ratchet; when changed: interactive
  mode prompts per file (writing and cache.set only on accept), otherwise write unless
  check_only, then cache.set with the sha256 of the FORMATTED text.
- _apply_ratchet(original, formatted, ranges) -> str: line-wise merge keeping original lines
  except 1-based line numbers inside any [start, end) range; when the line counts differ,
  conservatively return the original unchanged.
- main(argv: Optional[list[str]] = None) -> int; __main__ guard: sys.exit(main()).

CLI SURFACE (argparse; prog "mini-black")
- paths: nargs "*", default [Path()].
- --check ("Exit 1 if changes are needed; don't write"); --diff ("Print a unified diff to
  stdout"); --line-length: int, default None; --interactive / -i ("Prompt before applying
  each file"); --ratchet: metavar GIT_REF, default None ("Only format lines changed since
  GIT_REF"); --no-cache: store_true; --config: type Path, default Path("pyproject.toml").
- Flow: load_config(args.config); --line-length overrides; --interactive/--ratchet flow into
  Config. cache = None when --no-cache else FormatCache(). Collect files; empty -> stderr
  "No Python files found." and return 0. --diff mode: per file read (errors="replace"),
  format, print the unified diff when nonempty and mark changed; errors count. Normal mode:
  process_file per file; --check prints "would reformat {f}" for changed files. Save the
  cache. Exit codes: 123 when any file errored; 1 when --check and any file would change; 0
  otherwise.

EDGE CASES & ERROR HANDLING
- Unbalanced tokens raise FormatError (reported as per-file errors, never aborting the run).
- Ratchet merge bails out to the original when formatting changed the line count.
- Corrupt or unwritable cache degrades to no caching.
- pyproject.toml parse failures silently use defaults; unknown [tool.black] keys warn with a
  closest-match hint instead of failing.
- Comment lines are preserved with two separating spaces and never lose their line.

NON-FUNCTIONAL
- Deterministic pure-function formatting; identical input yields identical output.
- Incremental cache keyed by resolved path with VERSION + mtime + size + content hash.
- Stdlib only (tokenize, difflib, hashlib, tomllib); no third-party deps; runs on Termux.
- --check is CI-friendly (exit 1), 123 reserved for hard errors, mirroring real Black."""

from __future__ import annotations
import argparse
import contextlib
from dataclasses import dataclass
import difflib
from fnmatch import translate
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tokenize
from typing import Iterator, Optional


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


# =============================================================================
# Config
# =============================================================================


@dataclass
class Config:
    line_length: int = 88
    normalize_strings: bool = True
    ratchet: Optional[str] = None
    interactive: bool = False
    verbose: bool = False


class FormatError(Exception):
    pass


# =============================================================================
# Change #4: incremental cache
# =============================================================================


class FormatCache:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or Path(".black-cache.json")
        self.data: dict[str, dict] = {}
        if self.path.exists():
            try:
                self.data = json.loads(self.path.read_text())
            except (json.JSONDecodeError, OSError):
                self.data = {}

    def get(self, file: Path, version: str) -> Optional[str]:
        entry = self.data.get(str(file.resolve()))
        if not entry or entry.get("version") != version:
            return None
        try:
            st = file.stat()
        except OSError:
            return None
        if entry.get("mtime") != st.st_mtime or entry.get("size") != st.st_size:
            return None
        return entry.get("hash")

    def set(self, file: Path, version: str, content_hash: str) -> None:
        try:
            st = file.stat()
        except OSError:
            return
        self.data[str(file.resolve())] = {
            "version": version,
            "mtime": st.st_mtime,
            "size": st.st_size,
            "hash": content_hash,
        }

    def save(self) -> None:
        with contextlib.suppress(OSError):
            self.path.write_text(json.dumps(self.data, indent=2))


# =============================================================================
# Change #1: --ratchet mode
# =============================================================================


def ratchet_ranges(file: Path, git_ref: str) -> Optional[list[tuple[int, int]]]:
    import subprocess

    try:
        result = subprocess.run(
            ["git", "diff", "--unified=0", git_ref, "--", str(file)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (subprocess.SubprocessError, FileNotFoundError):
        return None
    if result.returncode != 0:
        return None
    ranges: list[tuple[int, int]] = []
    for line in result.stdout.splitlines():
        m = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
        if m:
            start = int(m.group(1))
            count = int(m.group(2)) if m.group(2) else 1
            ranges.append((start, start + count))
    return ranges


# =============================================================================
# Formatting core
# =============================================================================

BINARY_OPS = {"+", "-", "*", "/", "//", "%", "**", "@", "&", "|", "^", "<<", ">>", "==", "!=", "<", ">", "<=", ">="}
AUGMENTED = {"+=", "-=", "*=", "/=", "//=", "%=", "**=", "@=", "&=", "|=", "^=", "<<=", ">>=", ":="}
BINARY_WORDS = {"and", "or", "in", "is"}


def _normalize_string(tok_str: str) -> str:
    """Convert single-quoted simple strings to double-quoted."""
    m = re.match(r'^([rRbBfFuU]*)("|\')(.*)\2$', tok_str, re.DOTALL)
    if not m:
        return tok_str
    prefix, quote, body = m.group(1), m.group(2), m.group(3)
    if quote == '"' or '"' in body:
        return tok_str
    if "\\" in body and "'" in body.replace("\\'", ""):
        return tok_str
    return f'{prefix}"{body}"'


def _should_space(prev, curr, prev_prev, paren_depth, bracket_stack) -> bool:
    if prev is None:
        return False
    pt, ps = prev.type, prev.string
    ct, cs = curr.type, curr.string

    if ct == tokenize.COMMENT:
        return True
    if cs in (",", ";", ")", "]", "}"):
        return False
    if cs == ":":
        return False
    if cs in ("(", "[") and pt == tokenize.NAME:
        return False
    if ps in ("(", "[", "{"):
        return False
    if ps == "." or cs == ".":
        return False
    if ps == ":":
        return not (bracket_stack and bracket_stack[-1] == "[")
    if ps == ",":
        return True
    if ps == "=" or cs == "=":
        return paren_depth == 0
    if ps in AUGMENTED or cs in AUGMENTED:
        return True
    if ps in BINARY_OPS:
        if ps in ("+", "-", "~", "*", "**") and prev_prev is not None:
            pps = prev_prev.string
            if pps in ("(", "[", "{", ",", ":") or pps in BINARY_OPS or prev_prev.type == tokenize.NEWLINE:
                return False
        return True
    if cs in BINARY_OPS:
        if cs in ("+", "-", "~"):
            if ps in ("(", "[", "{", ",", ":") or ps in BINARY_OPS:
                return False
            if ps in ("return", "yield", "not", "and", "or", "if", "while", "assert"):
                return False
        return not (cs in ("*", "**") and ps in ("(", ","))
    if ps in BINARY_WORDS or cs in BINARY_WORDS:
        return True
    if pt == tokenize.NAME and ct == tokenize.NAME:
        return True
    if pt == tokenize.NAME and ct in (tokenize.NUMBER, tokenize.STRING):
        return True
    return bool(pt in (tokenize.NUMBER, tokenize.STRING) and ct == tokenize.NAME)


def format_source(src: str, config: Config) -> str:
    src = src.replace("\r\n", "\n").replace("\r", "\n")
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(src).readline))
    except tokenize.TokenError as e:
        raise FormatError(str(e))

    out: list[str] = []
    indent_stack = [0]
    line_buf: list[str] = []
    paren_depth = 0
    bracket_stack: list[str] = []
    prev_tok = None
    prev_prev = None
    at_line_start = True
    pending_blanks = 0
    prev_stmt_kind: Optional[str] = None
    current_stmt_kind: Optional[str] = None
    current_stmt_indent: Optional[int] = None

    def flush_line() -> None:
        nonlocal line_buf, at_line_start, prev_stmt_kind
        if not line_buf:
            return
        content = "".join(line_buf)
        blanks = 0
        if out:  # not the first line
            kind = current_stmt_kind
            indent = current_stmt_indent or 0
            if prev_stmt_kind == "decorator":
                blanks = 0
            elif kind == "decorator":
                blanks = 2 if indent == 0 else 1
            elif kind in ("def", "class") and indent == 0:
                blanks = 2
            elif kind in ("def", "class"):
                blanks = 1
            elif prev_stmt_kind in ("def", "class") and indent == 0:
                blanks = 2
            elif prev_stmt_kind in ("def", "class"):
                blanks = 1
            elif pending_blanks > 0:
                blanks = 1
        while out and out[-1] == "":
            out.pop()
        for _ in range(blanks):
            out.append("")
        out.append(content)
        line_buf = []
        at_line_start = True
        prev_stmt_kind = current_stmt_kind

    def start_line() -> None:
        nonlocal at_line_start, current_stmt_indent
        if at_line_start:
            ind = indent_stack[-1]
            line_buf.append("    " * ind)
            at_line_start = False
            if current_stmt_indent is None:
                current_stmt_indent = ind

    for tok in tokens:
        ttype, tstr, _tstart, _tend, _tline = tok

        if ttype == tokenize.ENCODING:
            continue
        if ttype == tokenize.INDENT:
            indent_stack.append(indent_stack[-1] + 1)
            continue
        if ttype == tokenize.DEDENT:
            indent_stack.pop()
            continue
        if ttype == tokenize.NEWLINE:
            flush_line()
            prev_tok = prev_prev = None
            paren_depth = 0
            bracket_stack = []
            current_stmt_kind = None
            current_stmt_indent = None
            continue
        if ttype == tokenize.NL:
            if at_line_start:
                pending_blanks += 1
            continue
        if ttype == tokenize.ENDMARKER:
            flush_line()
            continue
        if ttype == tokenize.COMMENT:
            start_line()
            if line_buf and not line_buf[-1].endswith(" "):
                line_buf.append("  ")
            line_buf.append(tstr)
            continue

        start_line()

        # Statement-kind detection (for blank-line rules)
        if current_stmt_kind is None and ttype == tokenize.NAME:
            if tstr in ("def", "class"):
                current_stmt_kind = tstr
            elif tstr in ("import", "from"):
                current_stmt_kind = "import"
            elif tstr == "async":
                pass  # wait for the following `def`
            else:
                current_stmt_kind = "other"
        elif current_stmt_kind is None and ttype == tokenize.OP and tstr == "@":
            current_stmt_kind = "decorator"

        if tstr in "([{":
            paren_depth += 1
            bracket_stack.append(tstr)
        elif tstr in ")]}":
            if bracket_stack:
                bracket_stack.pop()
            paren_depth = max(0, paren_depth - 1)

        if ttype == tokenize.STRING and config.normalize_strings:
            tstr = _normalize_string(tstr)

        if prev_tok is not None and line_buf and not line_buf[-1].endswith(" "):
            if _should_space(prev_tok, tok, prev_prev, paren_depth, bracket_stack):
                line_buf.append(" ")

        line_buf.append(tstr)
        prev_prev = prev_tok
        prev_tok = tok

    flush_line()

    result = "\n".join(out)
    if result and not result.endswith("\n"):
        result += "\n"
    return result


# =============================================================================
# Change #2: interactive apply
# =============================================================================


def show_diff(original: str, formatted: str, filename: str) -> str:
    return "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            formatted.splitlines(keepends=True),
            fromfile=f"a/{filename}",
            tofile=f"b/{filename}",
        )
    )


def interactive_apply(original: str, formatted: str, filename: str) -> bool:
    if original == formatted:
        return False
    print(show_diff(original, formatted, filename))
    try:
        ans = input("Apply? [y/N] ").strip().lower()
    except EOFError:
        return False
    return ans in ("y", "yes")


# =============================================================================
# Change #3: config validation with typo hints
# =============================================================================

KNOWN_KEYS = {
    "line-length",
    "target-version",
    "skip-string-normalization",
    "skip-magic-trailing-comma",
    "preview",
    "exclude",
    "include",
    "extend-exclude",
    "force-exclude",
    "required-version",
}


def load_config(path: Path) -> Config:
    import tomllib

    cfg = Config()
    if not path.exists():
        return cfg
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except Exception:
        return cfg
    section = data.get("tool", {}).get("black", {})
    if not section:
        return cfg
    for k in section:
        if k not in KNOWN_KEYS:
            matches = difflib.get_close_matches(k, KNOWN_KEYS, n=1, cutoff=0.6)
            hint = f" — did you mean {matches[0]!r}?" if matches else ""
            print(f"warning: unknown key [tool.black].{k}{hint}", file=sys.stderr)
    if "line-length" in section:
        cfg.line_length = int(section["line-length"])
    if "skip-string-normalization" in section:
        cfg.normalize_strings = not bool(section["skip-string-normalization"])
    return cfg


# =============================================================================
# CLI
# =============================================================================

VERSION = "mini-black-1.0.0"


def _iter_py_files(paths: list[Path]) -> Iterator[Path]:
    for p in paths:
        if p.is_file() and p.suffix == ".py":
            yield p
        elif p.is_dir():
            for f in _scandir_glob(p, "*.py", recursive=True):
                if any(part in (".git", "__pycache__", ".venv", "venv") for part in f.parts):
                    continue
                yield f


def process_file(path: Path, config: Config, cache: Optional[FormatCache], check_only: bool) -> tuple[bool, bool]:
    """Return (changed, errored)."""
    try:
        original = path.read_text(encoding="utf-8")
    except OSError as e:
        print(f"error: {path}: {e}", file=sys.stderr)
        return False, True

    content_hash = hashlib.sha256(original.encode()).hexdigest()
    if cache is not None and cache.get(path, VERSION) == content_hash:
        return False, False

    try:
        formatted = format_source(original, config)
    except FormatError as e:
        print(f"error: {path}: {e}", file=sys.stderr)
        return False, True

    if config.ratchet:
        ranges = ratchet_ranges(path, config.ratchet)
        if ranges is not None:
            formatted = _apply_ratchet(original, formatted, ranges)

    changed = original != formatted
    if changed:
        if config.interactive:
            if interactive_apply(original, formatted, str(path)):
                path.write_text(formatted, encoding="utf-8")
                if cache is not None:
                    cache.set(path, VERSION, hashlib.sha256(formatted.encode()).hexdigest())
        elif not check_only:
            path.write_text(formatted, encoding="utf-8")
            if cache is not None:
                cache.set(path, VERSION, hashlib.sha256(formatted.encode()).hexdigest())
    return changed, False


def _apply_ratchet(original: str, formatted: str, ranges: list[tuple[int, int]]) -> str:
    """Only apply formatted lines inside the ratchet ranges."""
    orig_lines = original.splitlines(keepends=True)
    new_lines = formatted.splitlines(keepends=True)
    if len(orig_lines) != len(new_lines):
        return original  # Conservative: line counts drifted, skip
    out: list[str] = []
    for i, (o, n) in enumerate(zip(orig_lines, new_lines), start=1):
        if any(start <= i < end for start, end in ranges):
            out.append(n)
        else:
            out.append(o)
    return "".join(out)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="mini-black")
    parser.add_argument("paths", nargs="*", default=[Path()])
    parser.add_argument("--check", action="store_true", help="Exit 1 if changes are needed; don't write")
    parser.add_argument("--diff", action="store_true", help="Print a unified diff to stdout")
    parser.add_argument("--line-length", type=int, default=None)
    parser.add_argument("--interactive", "-i", action="store_true", help="Prompt before applying each file")
    parser.add_argument("--ratchet", metavar="GIT_REF", default=None, help="Only format lines changed since GIT_REF")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--config", type=Path, default=Path("pyproject.toml"))

    args = parser.parse_args(argv)
    config = load_config(args.config)
    if args.line_length is not None:
        config.line_length = args.line_length
    config.interactive = args.interactive
    config.ratchet = args.ratchet

    cache = None if args.no_cache else FormatCache()
    files = list(_iter_py_files([Path(p) for p in args.paths]))
    if not files:
        print("No Python files found.", file=sys.stderr)
        return 0

    any_changed = False
    any_error = False

    for f in files:
        if args.diff:
            try:
                original = f.read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                print(f"error: {f}: {e}", file=sys.stderr)
                any_error = True
                continue
            try:
                formatted = format_source(original, config)
            except FormatError as e:
                print(f"error: {f}: {e}", file=sys.stderr)
                any_error = True
                continue
            diff = show_diff(original, formatted, str(f))
            if diff:
                print(diff)
                any_changed = True
        else:
            changed, errored = process_file(f, config, cache, check_only=args.check)
            any_changed |= changed
            any_error |= errored
            if changed and args.check:
                print(f"would reformat {f}")

    if cache is not None:
        cache.save()

    if any_error:
        return 123
    if args.check and any_changed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
