#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: uncomment.py -- a tree-sitter based CLI that strips
comments (and Python docstrings) from source files in place across many languages,
verifies the stripped result still parses, and reports per-file byte reductions;
single-file tool for Linux/Termux (shebang
'#!/data/data/com.termux/files/usr/bin/env python'), Python 3.11+.

PURPOSE & SCOPE
- Remove comment nodes (and Python docstrings) from .py, .js, .ts, .tsx, .html, .css,
  .go, .rs, .c, .cpp, .java, .rb, .php, .sh, .json, .lua, .toml, .cs files; rewrite
  files in place only when the result differs and passes verification; also supports
  stdin-to-stdout stripping with an explicit language.
- Hard dependencies: the tree_sitter package, a language-grammar provider (import tspack
  unconditionally at module top level and use tspack.get_language(name) first, falling
  back to per-language tree_sitter_* modules), and the Python stdlib ast module for
  Python compaction and verification.

FUNCTIONAL REQUIREMENTS
- Exact argparse surface (main, description "Strip comments and documentation from
  source files in-place."): path (nargs="*", help "File(s) or directory/ies to process
  (default: '.')"); --json (store_true, default False, "Output as JSON"); --include
  (append, default None, glob patterns to include); --exclude (append, default None,
  glob patterns to exclude); --no-default-excludes (store_true); --no-compact
  (dest="compact", store_false, default True, "Disable Python whitespace compaction
  (keep original layout)"); --stdin (store_true); -l/--lang (default None, "Language/
  extension for stdin mode (e.g. py, .py, python)"); --stdin-filename (default
  "<stdin>", display name for stdin output).
- Stdin mode: --lang is required ("Error: --lang is required when using --stdin" on
  stderr, exit 2). Read all of stdin; strip; on success print the stripped content to
  stdout (end="") and "Bytes reduced: {n} ({orig} -> {new} bytes)" to stderr; with
  --json print format_json([result]) instead; a note (grammar missing/verification
  failed) prints as "-- {note} --" plus a blank line before the content; exit 0.
- File mode: default path list is ["."]. Existing files are processed directly;
  existing directories are walked (files only); non-existing path arguments fall back
  to glob.glob(path, recursive=True) keeping files and applying default excludes;
  no matches at all prints "Error: path not found: {path}" to stderr and exits 2.
- Plain output: per file "{path}: {bytes_reduced} bytes reduced ({note})" when a note
  exists else "{path}: {bytes_reduced} bytes reduced ({original} -> {new} bytes)";
  final line "Total: {total} bytes reduced across {n} file(s)"; joined with newlines
  and one trailing newline. --json prints json.dumps(list, indent=2) of dicts with
  keys path, original_bytes, new_bytes, bytes_reduced, content, note. Zero results
  exits 0 with no output. Unexpected exceptions print "Error: {exc}" to stderr and
  exit 1.
- Python specifics: when compact is True (default), Python files are processed with
  compact_python (ast-based: strip docstrings from Module/ClassDef/FunctionDef/
  AsyncFunctionDef -- replacing an emptied body with a single pass statement --
  ast.unparse, drop blank lines, join with "\n" plus trailing newline, "" when
  empty); on any exception fall back to tree-sitter strip_comments. With --no-compact,
  Python uses strip_comments like other languages.
- Verification gate (_verify_result): .py -- when the original parses as Python, the
  result must ast.parse AND compile (else fail); .json -- when the original
  json.loads, the result must too; all extensions -- when the original tree-sitter
  tree has no errors, reparsing the result must also have none. Failure keeps the
  file unchanged with note "Verification failed; file left unchanged" (stdin:
  "Verification failed; content left unchanged").
- Missing grammar (GrammarNotInstalledError or UnsupportedExtensionError) keeps the
  file unchanged with note "Stripping not available for {ext}" (or "Stripping not
  available" when the extension is empty); the tool never aborts for this.
- Exit codes: 0 success (including all-skipped files), 1 unexpected error, 2 usage
  errors (missing --lang with --stdin, path not found).

PUBLIC INTERFACE
- Version constants: __version__ = version = "2026.9.9"; __version_tuple__ =
  version_tuple = (2026, 9, 9); __commit_id__ = commit_id = "ga22946a14";
  DEFAULT_WORKERS: int = 4.
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]
  (types under TYPE_CHECKING from collections.abc and tree_sitter): os.scandir-based
  drop-in for Path.glob/Path.rglob with identical semantics -- *, ?, [...] and
  whole-component ** wildcards; dotfiles matched; ** does not descend into symlinked
  directories; names matched via re.compile(fnmatch.translate(part)).match.
  Non-relative patterns raise NotImplementedError("Non-relative patterns are
  unsupported"); empty pattern with recursive=False raises ValueError
  f"Unacceptable pattern: {pattern!r}"; "**" only as a whole component; recursive
  prepends "**"; trailing "/" matches directories only; OSError while listing is
  skipped.
- @dataclass(frozen=True) FileResult(path: str, content: str, original_bytes: int =
  0, new_bytes: int = 0, bytes_reduced: int = 0, note: str = "").
- format_plain(files: list[FileResult]) -> str; format_json(files: list[FileResult])
  -> str as described above.
- @dataclass(frozen=True) LanguageConfig(comment_types: set[str], docstring_types:
  set[str], docstring_detector: Callable[[Node], bool] | None = None).
- _is_python_docstring(node: Node) -> bool: an "expression_statement" whose first
  child is a "string", whose parent is a "module" or "block", and which is the first
  named non-"comment" child of that parent.
- LANGUAGE_MAP: dict[str, LanguageConfig] keyed by extension: .py uses
  comment_types={"comment"} plus docstring_detector=_is_python_docstring; .rs uses
  {"line_comment", "block_comment"}; .java uses {"comment", "line_comment",
  "block_comment"}; .json uses an empty comment set; every other listed extension
  uses {"comment"}.
- get_language_config(ext: str) -> LanguageConfig: LANGUAGE_MAP lookup with a
  {"comment"} default for unknown extensions.
- GrammarNotInstalledError(Exception) with __init__(self, ext: str, package: str)
  storing both and messaging f"Grammar for '{ext}' is not installed. Run: pip install
  {package}"; UnsupportedExtensionError(Exception) with __init__(self, ext: str)
  messaging f"Unsupported extension: {ext}. Supported: {', '.join(sorted(
  _EXTENSION_TO_MODULE.keys()))}".
- _EXTENSION_TO_MODULE: dict[str, tuple[str, str, str]] mapping each supported
  extension to (module_name, attribute_name, pip package): .py (tree_sitter_python,
  language, tree-sitter-python); .js (tree_sitter_javascript, language,
  tree-sitter-javascript); .ts (tree_sitter_typescript, language_typescript,
  tree-sitter-typescript); .tsx (tree_sitter_typescript, language_tsx,
  tree-sitter-typescript); .html/.css/.go/.rs/.c/.rb/.sh/.json/.lua/.toml use the
  matching tree_sitter_* module with "language"; .cpp (tree_sitter_cpp, language,
  tree-sitter-cpp); .java (tree_sitter_java, language, tree-sitter-java); .php
  (tree_sitter_php, language_php, tree-sitter-php); .cs (tree_sitter_c_sharp,
  language, tree-sitter-c-sharp).
- _TSPACK_NAMES: dict[str, str] mapping extension to tspack language name: python,
  javascript, typescript, tsx, html, css, go, rust, c, cpp, java, ruby, php, bash,
  json, lua, toml, c_sharp.
- load_language(ext: str) -> Any: unsupported extension raises
  UnsupportedExtensionError; try tspack.get_language(tspack_name) catching ImportError
  and LookupError; otherwise importlib.import_module the tree_sitter_* module
  (ImportError wrapped as GrammarNotInstalledError) and call its attribute.
- parse(source: str, language: Any) -> Any: from tree_sitter import Language, Parser;
  wrap non-Language values in Language(...); Parser(language).parse of the utf-8
  encoded source.
- _strip_docstrings(tree: ast.Module) -> None (in-place); compact_python(source: str)
  -> str; walk_tree(node: Node, callback: Callable[[Node], None]) -> None (recursive
  pre-order); _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]
  (sort by (start, end), merge when start <= last_end); _is_whitespace_only(data:
  bytes, start: int, end: int) -> bool.
- strip_comments(tree: Tree, config: LanguageConfig, source: str) -> str: walk the
  tree collecting byte ranges of nodes whose type is in comment_types or
  docstring_types or for which docstring_detector returns True; when everything else
  on the node's line (before and after) is whitespace, expand the range to the whole
  line including its newline; merge overlapping ranges, delete them from the utf-8
  source, then rstrip every remaining line and drop empty lines; return the joined
  lines with one trailing newline ("" when nothing remains).
- _verify_result(ext: str, original: str, result: str, lang: Any, original_tree: Any)
  -> bool as described above.
- DEFAULT_EXCLUDES: list[str] = [".git", "node_modules", "__pycache__", ".venv",
  "venv", ".tox", "dist", "build", ".eggs", ".mypy_cache", ".pytest_cache",
  ".ruff_cache", ".idea", ".vscode", "*.egg-info"].
- _is_default_excluded(path_obj: Path) -> bool: fnmatch any path part except the
  last against any DEFAULT_EXCLUDES pattern.
- _collect_files(directory: str, include: list[str] | None, exclude: list[str] |
  None, no_default_excludes: bool = False) -> list[str]: all files below the
  directory via _scandir_glob(dir, "*", recursive=True); apply default excludes
  unless disabled, then include (keep when path.match(p) or fnmatch(name, p)), then
  exclude (drop on the same match logic); sorted result.
- _normalize_lang(lang: str) -> str: lowercased/stripped; leading "." kept as is;
  name aliases map to extensions (py/python -> .py, js/javascript -> .js, ts/
  typescript -> .ts, tsx, html, css, go/golang -> .go, rs/rust -> .rs, c, cpp/c++ ->
  .cpp, java, rb/ruby -> .rb, php, sh/bash -> .sh, json, lua, toml, cs/csharp/c# ->
  .cs); unknown names become ".{lang}".
- process_file(path: str, args: argparse.Namespace) -> FileResult: skip (return None)
  when the file has no extension; read bytes; decode utf-8 (UnicodeDecodeError
  re-raised as ValueError f"Binary or non-text file: {path}"); load language and
  parse; choose compact_python or strip_comments; verify; write back only when bytes
  differ; return the FileResult (see notes above for unchanged results).
- _process_files_parallel(files: list[str], args: argparse.Namespace, max_workers:
  int = DEFAULT_WORKERS) -> list[FileResult]: dedupe preserving order; ThreadPoolExecutor
  maps process_file, converting ValueError to None; None results are dropped.
- process_directory(path: str, args: argparse.Namespace) -> list[FileResult]:
  _collect_files then parallel processing.
- process_stdin(args: argparse.Namespace) -> FileResult: normalize args.lang, read
  stdin, same pipeline as process_file but never writes and reports under
  args.stdin_filename.
- main(argv: list[str] | None = None) -> int: full CLI as described above.
- Guard "if __name__ == '__main__': raise SystemExit(main())".

ARCHITECTURE & ALGORITHMS
- Two-stage Python path (ast compact by default, tree-sitter fallback) and a
  tree-sitter path for all other languages; both feed the same verification gate
  before any write.
- Byte-range deletion (not per-line regex) so multi-line block comments are removed
  atomically; whole-line removal only when the remainder of the line is whitespace.
- Language loading order: tspack first, then per-language tree_sitter_* module;
  grammar failure degrades to a no-op result, never a crash.
- Concurrency: threads (DEFAULT_WORKERS = 4) via executor.map; order preserved by
  map semantics.
- Lazy imports inside functions: importlib, tree_sitter.Language/Parser,
  concurrent.futures.ThreadPoolExecutor; stdlib and tspack imported at module level.

EDGE CASES & ERROR HANDLING
- Non-utf-8 files raise ValueError (binary guard) and are silently dropped from the
  parallel run.
- Files whose stripped form fails verification are never modified.
- .json has no comment types, so stripping is a no-op except for whitespace-line
  cleanup; the JSON verification still applies.
- Directory walking skips default directories by fnmatch on each path component;
  --no-default-excludes disables it.
- Empty result content is "" (not a lone newline); zero-byte reductions still emit
  FileResult entries.

NON-FUNCTIONAL
- Deterministic, sorted file lists; stable dedup (dict.fromkeys).
- Writes are byte-exact and only when content changed (new_raw != raw_bytes).
- Parallel processing is thread-based and capped at DEFAULT_WORKERS."""

from __future__ import annotations
import argparse
import ast
from dataclasses import dataclass
import fnmatch
from fnmatch import translate
import glob
import json
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any

import tspack


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from tree_sitter import Node, Tree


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


version: str
__version__: str
__version_tuple__: tuple[int | str, ...]
version_tuple: tuple[int | str, ...]
commit_id: str | None
__commit_id__: str | None
__version__ = version = "2026.9.9"
__version_tuple__ = version_tuple = (2026, 9, 9)
__commit_id__ = commit_id = "ga22946a14"
DEFAULT_WORKERS: int = 4


@dataclass(frozen=True)
class FileResult:
    path: str
    content: str
    original_bytes: int = 0
    new_bytes: int = 0
    bytes_reduced: int = 0
    note: str = ""


def format_plain(files: list[FileResult]) -> str:
    parts: list[str] = []
    total_reduced = 0
    for f in files:
        total_reduced += f.bytes_reduced
        if f.note:
            parts.append(f"{f.path}: {f.bytes_reduced} bytes reduced ({f.note})")
        else:
            parts.append(f"{f.path}: {f.bytes_reduced} bytes reduced ({f.original_bytes} -> {f.new_bytes} bytes)")
    parts.append(f"Total: {total_reduced} bytes reduced across {len(files)} file(s)")
    return "\n".join(parts) + "\n"


def format_json(files: list[FileResult]) -> str:

    data: list[dict[str, Any]] = [
        {
            "path": f.path,
            "original_bytes": f.original_bytes,
            "new_bytes": f.new_bytes,
            "bytes_reduced": f.bytes_reduced,
            "content": f.content,
            "note": f.note,
        }
        for f in files
    ]
    return json.dumps(data, indent=2)


@dataclass(frozen=True)
class LanguageConfig:
    comment_types: set[str]
    docstring_types: set[str]
    docstring_detector: Callable[[Node], bool] | None = None


def _is_python_docstring(node: Node) -> bool:
    if node.type != "expression_statement":
        return False
    if not node.children or node.children[0].type != "string":
        return False
    parent = node.parent
    if parent is None or parent.type not in ("module", "block"):
        return False
    for child in parent.children:
        if not child.is_named or child.type == "comment":
            continue
        return child == node
    return False


LANGUAGE_MAP: dict[str, LanguageConfig] = {
    ".py": LanguageConfig(comment_types={"comment"}, docstring_types=set(), docstring_detector=_is_python_docstring),
    ".js": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
    ".ts": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
    ".tsx": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
    ".html": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
    ".css": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
    ".go": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
    ".rs": LanguageConfig(comment_types={"line_comment", "block_comment"}, docstring_types=set()),
    ".c": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
    ".cpp": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
    ".java": LanguageConfig(comment_types={"comment", "line_comment", "block_comment"}, docstring_types=set()),
    ".rb": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
    ".php": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
    ".sh": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
    ".json": LanguageConfig(comment_types=set(), docstring_types=set()),
    ".lua": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
    ".toml": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
    ".cs": LanguageConfig(comment_types={"comment"}, docstring_types=set()),
}


def get_language_config(ext: str) -> LanguageConfig:
    if ext in LANGUAGE_MAP:
        return LANGUAGE_MAP[ext]
    return LanguageConfig(comment_types={"comment"}, docstring_types=set())


class GrammarNotInstalledError(Exception):
    def __init__(self, ext: str, package: str) -> None:
        self.ext = ext
        self.package = package
        super().__init__(f"Grammar for '{ext}' is not installed. Run: pip install {package}")


class UnsupportedExtensionError(Exception):
    def __init__(self, ext: str) -> None:
        self.ext = ext
        super().__init__(f"Unsupported extension: {ext}. Supported: {', '.join(sorted(_EXTENSION_TO_MODULE.keys()))}")


_EXTENSION_TO_MODULE: dict[str, tuple[str, str, str]] = {
    ".py": ("tree_sitter_python", "language", "tree-sitter-python"),
    ".js": ("tree_sitter_javascript", "language", "tree-sitter-javascript"),
    ".ts": ("tree_sitter_typescript", "language_typescript", "tree-sitter-typescript"),
    ".tsx": ("tree_sitter_typescript", "language_tsx", "tree-sitter-typescript"),
    ".html": ("tree_sitter_html", "language", "tree-sitter-html"),
    ".css": ("tree_sitter_css", "language", "tree-sitter-css"),
    ".go": ("tree_sitter_go", "language", "tree-sitter-go"),
    ".rs": ("tree_sitter_rust", "language", "tree-sitter-rust"),
    ".c": ("tree_sitter_c", "language", "tree-sitter-c"),
    ".cpp": ("tree_sitter_cpp", "language", "tree-sitter-cpp"),
    ".java": ("tree_sitter_java", "language", "tree-sitter-java"),
    ".rb": ("tree_sitter_ruby", "language", "tree-sitter-ruby"),
    ".php": ("tree_sitter_php", "language_php", "tree-sitter-php"),
    ".sh": ("tree_sitter_bash", "language", "tree-sitter-bash"),
    ".json": ("tree_sitter_json", "language", "tree-sitter-json"),
    ".lua": ("tree_sitter_lua", "language", "tree-sitter-lua"),
    ".toml": ("tree_sitter_toml", "language", "tree-sitter-toml"),
    ".cs": ("tree_sitter_c_sharp", "language", "tree-sitter-c-sharp"),
}


_TSPACK_NAMES: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".html": "html",
    ".css": "css",
    ".go": "go",
    ".rs": "rust",
    ".c": "c",
    ".cpp": "cpp",
    ".java": "java",
    ".rb": "ruby",
    ".php": "php",
    ".sh": "bash",
    ".json": "json",
    ".lua": "lua",
    ".toml": "toml",
    ".cs": "c_sharp",
}


def load_language(ext: str) -> Any:

    import importlib

    if ext not in _EXTENSION_TO_MODULE:
        raise UnsupportedExtensionError(ext)
    tspack_name = _TSPACK_NAMES.get(ext)
    if tspack_name is not None:
        try:
            return tspack.get_language(tspack_name)
        except (ImportError, LookupError):
            pass
    module_name, attr_name, package_name = _EXTENSION_TO_MODULE[ext]
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise GrammarNotInstalledError(ext, package_name) from exc
    language_func = getattr(module, attr_name)
    return language_func()


def parse(source: str, language: Any) -> Any:

    from tree_sitter import Language, Parser

    if not isinstance(language, Language):
        language = Language(language)
    parser = Parser(language)
    return parser.parse(source.encode("utf-8"))


def _strip_docstrings(tree: ast.Module) -> None:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        body = node.body
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            if isinstance(node, ast.Module):
                node.body = body[1:]
            else:
                node.body = body[1:] or [ast.Pass()]


def compact_python(source: str) -> str:
    tree = ast.parse(source)
    _strip_docstrings(tree)
    unparsed = ast.unparse(tree)
    lines = [line for line in unparsed.splitlines() if line.strip()]
    return "\n".join(lines) + "\n" if lines else ""


def walk_tree(node: Node, callback: Callable[[Node], None]) -> None:
    callback(node)
    for child in node.children:
        walk_tree(child, callback)


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not ranges:
        return []
    sorted_ranges = sorted(ranges, key=lambda r: (r[0], r[1]))
    merged = [sorted_ranges[0]]
    for start, end in sorted_ranges[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged


def _is_whitespace_only(data: bytes, start: int, end: int) -> bool:
    return data[start:end].strip() == b""


def strip_comments(tree: Tree, config: LanguageConfig, source: str) -> str:
    source_bytes = source.encode("utf-8")
    ranges_to_remove: list[tuple[int, int]] = []

    def collect(node: Node) -> None:
        is_comment = node.type in config.comment_types
        is_docstring = node.type in config.docstring_types or (
            config.docstring_detector is not None and config.docstring_detector(node)
        )
        if not (is_comment or is_docstring):
            return
        start_byte = node.start_byte
        end_byte = node.end_byte
        line_start = start_byte
        while line_start > 0 and source_bytes[line_start - 1] != ord("\n"):
            line_start -= 1
        line_end = end_byte
        while line_end < len(source_bytes) and source_bytes[line_end] != ord("\n"):
            line_end += 1
        if line_end < len(source_bytes):
            line_end += 1
        before = _is_whitespace_only(source_bytes, line_start, start_byte)
        after = _is_whitespace_only(source_bytes, end_byte, line_end)
        if before and after:
            start_byte = line_start
            end_byte = line_end
        ranges_to_remove.append((start_byte, end_byte))

    walk_tree(tree.root_node, collect)
    if ranges_to_remove:
        merged = _merge_ranges(ranges_to_remove)
        buf = bytearray()
        prev_end = 0
        for start, end in merged:
            buf.extend(source_bytes[prev_end:start])
            prev_end = end
        buf.extend(source_bytes[prev_end:])
        text = buf.decode("utf-8")
    else:
        text = source
    result_lines = []
    for line in text.splitlines():
        stripped = line.rstrip()
        if stripped:
            result_lines.append(stripped)
    return "\n".join(result_lines) + "\n" if result_lines else ""


def _verify_result(ext: str, original: str, result: str, lang: Any, original_tree: Any) -> bool:

    if ext == ".py":
        try:
            ast.parse(original)
            original_valid_py = True
        except SyntaxError:
            original_valid_py = False
        if original_valid_py:
            try:
                parsed = ast.parse(result)
                compile(parsed, "<verify>", "exec")
            except Exception:
                return False
    elif ext == ".json":
        try:
            json.loads(original)
            original_valid_json = True
        except Exception:
            original_valid_json = False
        if original_valid_json:
            try:
                json.loads(result)
            except Exception:
                return False
    if not getattr(original_tree.root_node, "has_error", False):
        verified_tree = parse(result, lang)
        if getattr(verified_tree.root_node, "has_error", False):
            return False
    return True


DEFAULT_EXCLUDES: list[str] = [
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".tox",
    "dist",
    "build",
    ".eggs",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".idea",
    ".vscode",
    "*.egg-info",
]


def _is_default_excluded(path_obj: Path) -> bool:

    for part in path_obj.parts[:-1]:
        for pattern in DEFAULT_EXCLUDES:
            if fnmatch.fnmatch(part, pattern):
                return True
    return False


def _collect_files(
    directory: str, include: list[str] | None, exclude: list[str] | None, no_default_excludes: bool = False
) -> list[str]:

    dir_path = Path(directory)
    all_files = [str(p) for p in _scandir_glob(dir_path, "*", recursive=True) if p.is_file()]
    files = []
    for str_path in all_files:
        path_obj = Path(str_path)
        if not no_default_excludes and _is_default_excluded(path_obj):
            continue
        if include:
            matched = any((path_obj.match(p) or fnmatch.fnmatch(path_obj.name, p) for p in include))
            if not matched:
                continue
        if exclude:
            excluded = any((path_obj.match(p) or fnmatch.fnmatch(path_obj.name, p) for p in exclude))
            if excluded:
                continue
        files.append(str_path)
    return sorted(files)


def _normalize_lang(lang: str) -> str:
    lang = lang.lower().strip()
    if lang.startswith("."):
        return lang
    mapping = {
        "py": ".py",
        "python": ".py",
        "js": ".js",
        "javascript": ".js",
        "ts": ".ts",
        "typescript": ".ts",
        "tsx": ".tsx",
        "html": ".html",
        "css": ".css",
        "go": ".go",
        "golang": ".go",
        "rs": ".rs",
        "rust": ".rs",
        "c": ".c",
        "cpp": ".cpp",
        "c++": ".cpp",
        "java": ".java",
        "rb": ".rb",
        "ruby": ".rb",
        "php": ".php",
        "sh": ".sh",
        "bash": ".sh",
        "json": ".json",
        "lua": ".lua",
        "toml": ".toml",
        "cs": ".cs",
        "csharp": ".cs",
        "c#": ".cs",
    }
    return mapping.get(lang, f".{lang}")


def process_file(path: str, args: argparse.Namespace) -> FileResult:

    _, ext = os.path.splitext(path)
    if ext == "".py:
        return None
    file_path = Path(path)
    raw_bytes = file_path.read_bytes()
    original_bytes = len(raw_bytes)
    try:
        source = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        msg = f"Binary or non-text file: {path}"
        raise ValueError(msg) from exc
    try:
        lang = load_language(ext)
    except (GrammarNotInstalledError, UnsupportedExtensionError):
        note = f"Stripping not available for {ext}" if ext else "Stripping not available"
        return FileResult(
            path=path,
            content=source,
            original_bytes=original_bytes,
            new_bytes=original_bytes,
            bytes_reduced=0,
            note=note,
        )
    config = get_language_config(ext)
    tree = parse(source, lang)
    if ext == ".py" and getattr(args, "compact", True):
        try:
            content = compact_python(source)
        except Exception:
            content = strip_comments(tree, config, source)
    else:
        content = strip_comments(tree, config, source)
    if not _verify_result(ext, source, content, lang, tree):
        return FileResult(
            path=path,
            content=source,
            original_bytes=original_bytes,
            new_bytes=original_bytes,
            bytes_reduced=0,
            note="Verification failed; file left unchanged",
        )
    new_raw = content.encode("utf-8")
    new_bytes = len(new_raw)
    if new_raw != raw_bytes:
        file_path.write_bytes(new_raw)
    return FileResult(
        path=path,
        content=content,
        original_bytes=original_bytes,
        new_bytes=new_bytes,
        bytes_reduced=original_bytes - new_bytes,
    )


def _process_files_parallel(
    files: list[str], args: argparse.Namespace, max_workers: int = DEFAULT_WORKERS
) -> list[FileResult]:

    from concurrent.futures import ThreadPoolExecutor

    unique_files = list(dict.fromkeys(files))
    if not unique_files:
        return []

    def _run_one(file_path: str) -> FileResult | None:
        try:
            return process_file(file_path, args)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        results = list(executor.map(_run_one, unique_files))
    return [r for r in results if r is not None]


def process_directory(path: str, args: argparse.Namespace) -> list[FileResult]:
    files = _collect_files(path, args.include, args.exclude, args.no_default_excludes)
    return _process_files_parallel(files, args, max_workers=DEFAULT_WORKERS)


def process_stdin(args: argparse.Namespace) -> FileResult:
    ext = _normalize_lang(args.lang)
    source = sys.stdin.read()
    original_bytes = len(source.encode("utf-8"))
    try:
        lang = load_language(ext)
    except (GrammarNotInstalledError, UnsupportedExtensionError):
        note = f"Stripping not available for {ext}" if ext else "Stripping not available"
        return FileResult(
            path=args.stdin_filename,
            content=source,
            original_bytes=original_bytes,
            new_bytes=original_bytes,
            bytes_reduced=0,
            note=note,
        )
    config = get_language_config(ext)
    tree = parse(source, lang)
    if ext == ".py" and getattr(args, "compact", True):
        try:
            content = compact_python(source)
        except Exception:
            content = strip_comments(tree, config, source)
    else:
        content = strip_comments(tree, config, source)
    if not _verify_result(ext, source, content, lang, tree):
        return FileResult(
            path=args.stdin_filename,
            content=source,
            original_bytes=original_bytes,
            new_bytes=original_bytes,
            bytes_reduced=0,
            note="Verification failed; content left unchanged",
        )
    new_bytes = len(content.encode("utf-8"))
    return FileResult(
        path=args.stdin_filename,
        content=content,
        original_bytes=original_bytes,
        new_bytes=new_bytes,
        bytes_reduced=original_bytes - new_bytes,
    )


def main(argv: list[str] | None = None) -> int:

    parser = argparse.ArgumentParser(description="Strip comments and documentation from source files in-place.")
    parser.add_argument("path", nargs="*", help="File(s) or directory/ies to process (default: '.')")
    parser.add_argument("--json", action="store_true", default=False, help="Output as JSON")
    parser.add_argument("--include", action="append", default=None, help="Include files matching glob pattern")
    parser.add_argument("--exclude", action="append", default=None, help="Exclude files matching glob pattern")
    parser.add_argument(
        "--no-default-excludes",
        action="store_true",
        default=False,
        help="Do not exclude common directories (e.g. node_modules, __pycache__, .venv)",
    )
    parser.add_argument(
        "--no-compact",
        dest="compact",
        action="store_false",
        default=True,
        help="Disable Python whitespace compaction (keep original layout)",
    )
    parser.add_argument("--stdin", action="store_true", default=False, help="Read source from stdin")
    parser.add_argument("-l", "--lang", default=None, help="Language/extension for stdin mode (e.g. py, .py, python)")
    parser.add_argument("--stdin-filename", default="<stdin>", help="Display name for stdin output")
    args = parser.parse_args(argv)
    if args.stdin:
        if not args.lang:
            print("Error: --lang is required when using --stdin", file=sys.stderr)
            return 2
        result = process_stdin(args)
        if args.json:
            print(format_json([result]))
        else:
            if result.note:
                print(f"-- {result.note} --")
                print()
            print(result.content, end="")
            print(
                f"Bytes reduced: {result.bytes_reduced} ({result.original_bytes} -> {result.new_bytes} bytes)",
                file=sys.stderr,
            )
        return 0
    paths = args.path or ["."]
    files = []
    for path in paths:
        if os.path.exists(path):
            if os.path.isfile(path):
                files.append(path)
            else:
                files.extend(_collect_files(path, args.include, args.exclude, args.no_default_excludes))
        else:
            matched = glob.glob(path, recursive=True)
            matched_files = [p for p in matched if os.path.isfile(p)]
            if not args.no_default_excludes:
                matched_files = [p for p in matched_files if not _is_default_excluded(Path(p))]
            if matched_files:
                files.extend(matched_files)
            else:
                print(f"Error: path not found: {path}", file=sys.stderr)
                return 2
    try:
        results = _process_files_parallel(files, args, max_workers=DEFAULT_WORKERS)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if not results:
        return 0
    if args.json:
        print(format_json(results))
    else:
        print(format_plain(results), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
