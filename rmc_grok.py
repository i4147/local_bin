#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: rmc_grok.py, a LibCST comment/docstring stripper CLI.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI (Termux shebang) that removes comments and/or docstrings
  from Python source files using LibCST (libcst as cst, cst.RemovalSentinel,
  libcst.metadata.PositionProvider) with rich (Console, Text) for output.
- Default behaviour with no flags: strip only INLINE comments (comments sharing a line
  with code); leave full-line comments, shebangs, coding directives, type/fmt comments
  and all docstrings alone. Commented-out code is never treated specially and never
  uncommented.
- The argparse parser uses formatter_class=argparse.RawDescriptionHelpFormatter with
  epilog=__doc__ (the module docstring is reproduced verbatim as the help epilog) and the
  literal description "Strip comments and/or docstrings from Python files (LibCST).".

FUNCTIONAL REQUIREMENTS -- CLI SURFACE (build_parser)
- paths: nargs="*", type=Path, help "Files or directories to process (default: current
  directory)".
- Group "what to strip": -c/--comments (strip all comments, still respecting the
  preserve flags); -d/--docstrings (strip all docstrings); -a/--all (equivalent to
  -c -d).
- Group "preserve options" (all respected whenever present): --preserve-shebang /
  --no-preserve-shebang (dest preserve_shebang, default True); --preserve-coding /
  --no-preserve-coding (default True; keeps coding:/encoding: directives);
  --preserve-type-comments / --no-preserve-type-comments (default True; keeps
  "# type:" comments); --preserve-fmt-comments / --no-preserve-fmt-comments (default
  True; keeps "# fmt:", "# noqa", "# pylint:" etc.); --preserve-module-docstring (keep
  the module-level docstring even under -d/--all); --preserve-all-special (shortcut
  that forces the four special-comment preserve flags on).
- Group "output control": -i/--inplace (store_true, default True; accepted for
  compatibility, currently a no-op -- writing is governed solely by -n/--dry-run);
  -n/--dry-run (report only, never write); -j/--jobs (int, default None = CPU count);
  -q/--quiet (minimal output); -v/--verbose (accepted; every non-quiet line is shown
  either way).
- Group "filtering": --exclude GLOB (append; skip matching paths); --include GLOB
  (append; only process matching paths).

FUNCTIONAL REQUIREMENTS -- COMMENT/DOCSTRING SEMANTICS
- Config (frozen dataclass): strip_inline_comments=True (always, as constructed by
  main), strip_all_comments=False, strip_docstrings=False, preserve_shebang=True,
  preserve_coding=True, preserve_type_comments=True, preserve_fmt_comments=True,
  preserve_module_docstring=False, dry_run=False, quiet=False, verbose=False.
- SPECIAL_PREFIXES = ("# type:", "# TYPE:", "# fmt:", "# noqa", "# pylint:",
  "# pyright:", "# mypy:", "# flake8:", "# isort:", "# black:", "# ruff:").
- is_shebang(comment): lstripped text startswith "#!". is_coding_directive(comment):
  comment.lstrip("#").strip().lower() startswith "coding" or "encoding".
  is_special_comment(comment): lstripped text startswith any SPECIAL_PREFIXES.
- should_keep_comment(text, cfg): shebang when preserve_shebang; coding directive when
  preserve_coding; "# type:"/"# TYPE:" when preserve_type_comments; special comment when
  preserve_fmt_comments.
- StripTransformer(cst.CSTTransformer), METADATA_DEPENDENCIES = (PositionProvider,):
  - _filter_comment(comment) applies to comments attached to statements (inline
    comments): kept when should_keep_comment; removed when strip_all_comments; removed
    in default mode because strip_inline_comments is always True; removed comments
    increment removed_comments.
  - leave_TrailingWhitespace rewrites the node with the filtered comment.
  - _filter_empty_line(el) applies to full-line comments (EmptyLine nodes): kept when
    should_keep_comment; removed only under strip_all_comments (default mode keeps
    them); removal returns None (drops the whole EmptyLine) and counts.
  - leave_EmptyLine delegates to _filter_empty_line.
  - _is_docstring(node: cst.SimpleStatementLine): exactly one body statement that is a
    cst.Expr wrapping cst.SimpleString, cst.ConcatenatedString or cst.FormattedString.
  - leave_SimpleStatementLine: first filters the trailing comment; when
    strip_docstrings and the statement is a docstring, keep it only when
    preserve_module_docstring is set AND the statement is the module's first statement
    (detected via PositionProvider metadata with start line <= 3 at module level);
    otherwise return RemovalSentinel.REMOVE and increment removed_docstrings.
  - leave_Module: filters the module header EmptyLines through the same rule and, when
    the body became empty, substitutes a single pass statement
    (cst.SimpleStatementLine(body=[cst.Pass()])).
  - leave_IndentedBlock: when the block body became empty after docstring removal,
    insert the same pass statement.
- process_source(source, cfg) -> (new_source, removed_comments, removed_docstrings):
  cst.parse_module (cst.ParserSyntaxError re-raised as SyntaxError(str(e))), then
  cst.MetadataWrapper(module).visit(StripTransformer(cfg)); the new source is
  modified.code.

FUNCTIONAL REQUIREMENTS -- FILE PROCESSING
- process_file(path, cfg) -> (path, bytes_delta, changed): read the file as UTF-8 (any
  exception -> (path, 0, False)); run process_source (SyntaxError -> (path, 0, False));
  MANDATORY verification: ast.parse(new_source) must succeed (SyntaxError -> (path, 0,
  False), nothing written); bytes_delta = original_bytes - new_bytes (positive = freed);
  changed = new_source != original; when changed and not dry_run, write the file back
  as UTF-8 (write failure -> (path, 0, False)).
- walk_py_files(root, excludes, includes): os.walk with followlinks=False pruning the
  directory names {".git", "__pycache__", ".hg", ".svn", ".tox", ".mypy_cache",
  ".pytest_cache", ".ruff_cache", "node_modules", "venv", ".venv"}; only "*.py" files;
  the match path is relative to root unless root.resolve() == Path.cwd() (then the full
  path); a file is yielded only when (no includes or any fnmatch include) and (no
  fnmatch exclude match).
- collect_files(paths, excludes, includes): existing paths only; explicit files must
  end ".py"; directories are walked; dedupe by resolved path preserving order.

FUNCTIONAL REQUIREMENTS -- OUTPUT & EXIT CODES
- main(argv=None): console = Console(stderr=False) (stdout). No files found: print
  "[dim]No Python files found.[/dim]" (unless quiet) and return 0.
- Execution: sequential when --jobs 1 or a single file; otherwise
  concurrent.futures.ProcessPoolExecutor(max_workers=args.jobs) with results kept in
  submission order via a future->index map and as_completed.
- Progress lines: column widths computed from the terminal (col_idx = len of
  "[{total}/{total}]"; reserved = col_idx + 2 + 2 + 12 + 2; col_name = max(12,
  (console.width or 80) - reserved)); each result line is "[{i}/{total}]"
  left-justified (bold) + two spaces + filename left-justified (truncated to
  col_name - 1 chars plus chr(8230), the horizontal ellipsis) + two spaces + the byte
  delta colored by format_bytes_delta (positive = yellow, negative = green, zero =
  dim). Quiet mode skips results with delta 0 and not changed.
- Summary (unless quiet): blank line then "Total space freed: {n} bytes" (bold + yellow
  bold) when the net delta is positive; "Total space occupied more: {n} bytes" (green
  bold) when negative; "Total space change: 0 bytes" (dim) when zero. With --dry-run an
  additional dim line "(dry-run -- no files were modified)" (source uses an en dash,
  chr(0x2013), between "dry-run" and "no").
- Exit code is always 0 unless argparse fails; unreadable/unparsable files are silently
  reported as no-change.
- Entry point: if __name__ == "__main__": raise SystemExit(main()).

PUBLIC INTERFACE (exact signatures)
- @dataclass(frozen=True) class Config: strip_inline_comments: bool = True;
  strip_all_comments: bool = False; strip_docstrings: bool = False; preserve_shebang:
  bool = True; preserve_coding: bool = True; preserve_type_comments: bool = True;
  preserve_fmt_comments: bool = True; preserve_module_docstring: bool = False;
  dry_run: bool = False; quiet: bool = False; verbose: bool = False
- SPECIAL_PREFIXES: tuple[str, ...]
- def is_shebang(comment: str) -> bool; def is_coding_directive(comment: str) -> bool;
  def is_special_comment(comment: str) -> bool; def should_keep_comment(text: str,
  cfg: Config) -> bool; def process_source(source: str, cfg: Config) -> tuple[str, int,
  int]; def process_file(path: Path, cfg: Config) -> tuple[Path, int, bool];
  def walk_py_files(root: Path, excludes: Sequence[str], includes: Sequence[str]) ->
  Iterator[Path]; def collect_files(paths: Sequence[Path], excludes: Sequence[str],
  includes: Sequence[str]) -> list[Path]; def format_bytes_delta(delta: int) -> Text;
  def print_progress_line(console: Console, index: int, total: int, filename: str,
  delta: int, col_idx: int, col_name: int) -> None; def build_parser() ->
  argparse.ArgumentParser; def main(argv: Optional[Sequence[str]] = None) -> int
- class StripTransformer(cst.CSTTransformer): __init__(self, cfg: Config) -> None;
  _filter_comment(self, comment: Optional[cst.Comment]) -> Optional[cst.Comment];
  _filter_trailing_whitespace(self, tw: cst.TrailingWhitespace) ->
  cst.TrailingWhitespace; _filter_empty_line(self, el: cst.EmptyLine) ->
  Optional[cst.EmptyLine]; _is_docstring(self, node: cst.SimpleStatementLine) -> bool;
  leave_EmptyLine(self, original_node, updated_node) -> Optional[cst.EmptyLine];
  leave_TrailingWhitespace(self, original_node, updated_node) ->
  cst.TrailingWhitespace; leave_SimpleStatementLine(self, original_node, updated_node)
  -> cst.BaseStatement | RemovalSentinel; leave_Module(self, original_node,
  updated_node) -> cst.Module; leave_IndentedBlock(self, original_node, updated_node)
  -> cst.IndentedBlock; _is_first_statement_of_module(self, node:
  cst.SimpleStatementLine) -> bool (PositionProvider metadata, start line <= 3)
- Imports: argparse, ast, fnmatch, os, libcst, dataclasses.dataclass, pathlib.Path,
  typing Iterator/Optional/Sequence, __future__ annotations.

ARCHITECTURE & ALGORITHMS
- One LibCST transformer holds all removal logic; counting happens inside the filter
  helpers; process_source is the pure transform (easy to test), process_file adds IO,
  verification and writing; discovery (walk/collect) is separate from processing.
- Parallelism uses ProcessPoolExecutor with Config pickled to workers; results are
  re-ordered to submission order before printing.
- Verification is mandatory before any write: the transformed source must re-parse with
  the stdlib ast module.

EDGE CASES & ERROR HANDLING
- Read failures, LibCST parse errors and ast verification failures all degrade to a
  (path, 0, False) no-op result; no stack traces leak to the user.
- Bodies emptied by docstring removal gain a pass statement (both module and indented
  blocks) so the output stays syntactically valid.
- Shebangs and coding directives live in the module header and are preserved by default
  even under -c (respective --no-preserve-* flags disable that).
- Symlinked directories are not followed; VCS/cache/venv directories are pruned.
- Commented-out code is just a comment: removed under -c, kept by default.

NON-FUNCTIONAL
- -n/--dry-run performs the full parse/transform/verify pipeline but never writes.
- Byte deltas are exact (UTF-8 encoded lengths); progress output is aligned to the
  terminal width and safe for filenames of any length (ellipsis truncation).
- Stdlib ast double-check plus LibCST's structure preservation keep formatting of
  untouched code byte-stable."""

from __future__ import annotations
import argparse
import ast
from dataclasses import dataclass
import fnmatch
import os
from pathlib import Path
from typing import Iterator, Optional, Sequence

import libcst as cst
from libcst import RemovalSentinel
from libcst.metadata import PositionProvider
from rich.console import Console
from rich.text import Text


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Config:
    strip_inline_comments: bool = True
    strip_all_comments: bool = False
    strip_docstrings: bool = False
    preserve_shebang: bool = True
    preserve_coding: bool = True
    preserve_type_comments: bool = True
    preserve_fmt_comments: bool = True
    preserve_module_docstring: bool = False
    dry_run: bool = False
    quiet: bool = False
    verbose: bool = False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SPECIAL_PREFIXES: tuple[str, ...] = (
    "# type:",
    "# TYPE:",
    "# fmt:",
    "# noqa",
    "# pylint:",
    "# pyright:",
    "# mypy:",
    "# flake8:",
    "# isort:",
    "# black:",
    "# ruff:",
)


def is_shebang(comment: str) -> bool:
    return comment.lstrip().startswith("#!")


def is_coding_directive(comment: str) -> bool:
    text = comment.lstrip("#").strip().lower()
    return text.startswith(("coding", "encoding"))


def is_special_comment(comment: str) -> bool:
    stripped = comment.lstrip()
    return any(stripped.startswith(p) for p in SPECIAL_PREFIXES)


def should_keep_comment(text: str, cfg: Config) -> bool:
    """Return True when this comment must be preserved."""
    if cfg.preserve_shebang and is_shebang(text):
        return True
    if cfg.preserve_coding and is_coding_directive(text):
        return True
    if cfg.preserve_type_comments and text.lstrip().startswith(("# type:", "# TYPE:")):
        return True
    return bool(cfg.preserve_fmt_comments and is_special_comment(text))


# ---------------------------------------------------------------------------
# LibCST Transformer
# ---------------------------------------------------------------------------


class StripTransformer(cst.CSTTransformer):
    """
    Remove comments and/or docstrings according to Config.

    • Inline comments are those attached to a non-empty statement line.
    • Full-line comments live in leading_lines / trailing_whitespace etc.
    """

    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, cfg: Config) -> None:
        super().__init__()
        self.cfg = cfg
        self.removed_comments = 0
        self.removed_docstrings = 0
        self._in_module = False

    # ---- comment helpers -------------------------------------------------

    def _filter_comment(self, comment: Optional[cst.Comment]) -> Optional[cst.Comment]:
        if comment is None:
            return None
        text = comment.value
        if should_keep_comment(text, self.cfg):
            return comment
        # Decide whether to strip
        if self.cfg.strip_all_comments:
            self.removed_comments += 1
            return None
        # Default mode: only strip *inline* comments.
        # LibCST already separates full-line comments into EmptyLine nodes, so
        # any Comment that reaches us here (attached to a statement) is inline.
        if self.cfg.strip_inline_comments:
            self.removed_comments += 1
            return None
        return comment

    def _filter_trailing_whitespace(self, tw: cst.TrailingWhitespace) -> cst.TrailingWhitespace:
        new_comment = self._filter_comment(tw.comment)
        return tw.with_changes(comment=new_comment)

    def _filter_empty_line(self, el: cst.EmptyLine) -> Optional[cst.EmptyLine]:
        """Return None to drop the whole EmptyLine (full-line comment)."""
        if el.comment is None:
            return el
        text = el.comment.value
        if should_keep_comment(text, self.cfg):
            return el
        if self.cfg.strip_all_comments:
            self.removed_comments += 1
            return None
        # Full-line comments are kept in default (inline-only) mode
        return el

    # ---- docstring detection ---------------------------------------------

    def _is_docstring(self, node: cst.SimpleStatementLine) -> bool:
        """True when the statement is a lone string expression (a docstring)."""
        if len(node.body) != 1:
            return False
        expr = node.body[0]
        return isinstance(expr, cst.Expr) and isinstance(
            expr.value, (cst.SimpleString, cst.ConcatenatedString, cst.FormattedString)
        )

    # ---- visitors --------------------------------------------------------

    def leave_EmptyLine(self, original_node: cst.EmptyLine, updated_node: cst.EmptyLine) -> Optional[cst.EmptyLine]:
        return self._filter_empty_line(updated_node)

    def leave_TrailingWhitespace(
        self, original_node: cst.TrailingWhitespace, updated_node: cst.TrailingWhitespace
    ) -> cst.TrailingWhitespace:
        return self._filter_trailing_whitespace(updated_node)

    def leave_SimpleStatementLine(
        self, original_node: cst.SimpleStatementLine, updated_node: cst.SimpleStatementLine
    ) -> cst.BaseStatement | RemovalSentinel:
        # Strip trailing comment on the statement itself
        new_tw = self._filter_trailing_whitespace(updated_node.trailing_whitespace)
        updated_node = updated_node.with_changes(trailing_whitespace=new_tw)

        # Docstring removal
        if self.cfg.strip_docstrings and self._is_docstring(updated_node):
            # Module-level docstring preservation
            if (
                self.cfg.preserve_module_docstring
                and self._in_module
                and self._is_first_statement_of_module(original_node)
            ):
                return updated_node

            self.removed_docstrings += 1
            return RemovalSentinel.REMOVE

        return updated_node

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        self._in_module = True
        # Filter header comments (shebang, coding, etc.)
        new_header = []
        for el in updated_node.header:
            kept = self._filter_empty_line(el)
            if kept is not None:
                new_header.append(kept)

        # Ensure the module is not left completely empty after docstring removal
        body = list(updated_node.body)
        if not body:
            body = [cst.SimpleStatementLine(body=[cst.Pass()])]

        return updated_node.with_changes(header=new_header, body=body)

    def leave_IndentedBlock(
        self, original_node: cst.IndentedBlock, updated_node: cst.IndentedBlock
    ) -> cst.IndentedBlock:
        body = list(updated_node.body)
        if not body:
            # Empty body after docstring removal → insert pass
            pass_stmt = cst.SimpleStatementLine(body=[cst.Pass()])
            body = [pass_stmt]
        return updated_node.with_changes(body=body)

    # Helper used only for module-docstring detection
    def _is_first_statement_of_module(self, node: cst.SimpleStatementLine) -> bool:
        pos = self.get_metadata(PositionProvider, node, None)
        if pos is None:
            return False
        return pos.start.line <= 3


# ---------------------------------------------------------------------------
# File processing
# ---------------------------------------------------------------------------


def process_source(source: str, cfg: Config) -> tuple[str, int, int]:
    """
    Parse *source*, apply the transformer, return
    (new_source, removed_comments, removed_docstrings).
    """
    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError as e:
        raise SyntaxError(str(e)) from e

    transformer = StripTransformer(cfg)
    wrapper = cst.MetadataWrapper(module)
    modified = wrapper.visit(transformer)

    new_source = modified.code
    return new_source, transformer.removed_comments, transformer.removed_docstrings


def process_file(path: Path, cfg: Config) -> tuple[Path, int, bool]:
    """
    Returns (path, bytes_delta, changed).

    bytes_delta > 0  → file became smaller (bytes freed)
    bytes_delta < 0  → file became larger (bytes added)
    bytes_delta == 0 → no size change
    """
    try:
        original = path.read_text(encoding="utf-8")
    except Exception as exc:
        return path, 0, False

    original_bytes = len(original.encode("utf-8"))

    try:
        new_source, _n_comm, _n_doc = process_source(original, cfg)
    except SyntaxError:
        return path, 0, False

    # Mandatory verification before any write
    try:
        ast.parse(new_source)
    except SyntaxError:
        return path, 0, False

    new_bytes = len(new_source.encode("utf-8"))
    bytes_delta = original_bytes - new_bytes  # positive = freed
    changed = new_source != original

    if changed and not cfg.dry_run:
        try:
            path.write_text(new_source, encoding="utf-8")
        except Exception:
            return path, 0, False

    return path, bytes_delta, changed


# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------


def walk_py_files(root: Path, excludes: Sequence[str], includes: Sequence[str]) -> Iterator[Path]:
    skip_dirs = {
        ".git",
        "__pycache__",
        ".hg",
        ".svn",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "node_modules",
        "venv",
        ".venv",
    }

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]

        for name in filenames:
            if not name.endswith(".py"):
                continue
            p = Path(dirpath) / name
            try:
                rel = str(p.relative_to(root) if root.resolve() != Path.cwd() else p)
            except ValueError:
                rel = str(p)

            if includes and not any(fnmatch.fnmatch(rel, g) for g in includes):
                continue
            if any(fnmatch.fnmatch(rel, g) for g in excludes):
                continue
            yield p


def collect_files(paths: Sequence[Path], excludes: Sequence[str], includes: Sequence[str]) -> list[Path]:
    files: list[Path] = []
    for p in paths:
        if not p.exists():
            continue
        if p.is_file():
            if p.suffix == ".py":
                files.append(p)
        elif p.is_dir():
            files.extend(walk_py_files(p, excludes, includes))

    seen = set()
    unique = []
    for f in files:
        rp = f.resolve()
        if rp not in seen:
            seen.add(rp)
            unique.append(f)
    return unique


# ---------------------------------------------------------------------------
# Pretty output helpers (rich)
# ---------------------------------------------------------------------------


def format_bytes_delta(delta: int) -> Text:
    """Return a coloured Text for the byte-delta column."""
    if delta > 0:
        return Text(f"{delta}", style="yellow")
    if delta < 0:
        return Text(f"{delta}", style="green")
    return Text("0", style="dim")


def print_progress_line(
    console: Console, index: int, total: int, filename: str, delta: int, col_idx: int, col_name: int
) -> None:
    """Print one aligned progress line."""
    idx_str = f"[{index}/{total}]".ljust(col_idx)
    name_str = filename.ljust(col_name)
    line = Text.assemble((idx_str, "bold"), "  ", (name_str, ""), "  ", format_bytes_delta(delta))
    console.print(line)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Strip comments and/or docstrings from Python files (LibCST).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("paths", nargs="*", type=Path, help="Files or directories to process (default: current directory)")

    mode = p.add_argument_group("what to strip")
    mode.add_argument(
        "-c", "--comments", action="store_true", help="Strip all comments (still respects preserve-* flags)"
    )
    mode.add_argument("-d", "--docstrings", action="store_true", help="Strip all docstrings")
    mode.add_argument(
        "-a", "--all", action="store_true", help="Strip both comments and docstrings (shortcut for -c -d)"
    )

    preserve = p.add_argument_group("preserve options")
    preserve.add_argument(
        "--preserve-shebang", action="store_true", default=True, help="Keep shebang lines (default: on)"
    )
    preserve.add_argument(
        "--no-preserve-shebang", action="store_false", dest="preserve_shebang", help="Do not keep shebang lines"
    )
    preserve.add_argument(
        "--preserve-coding", action="store_true", default=True, help="Keep coding/encoding directives (default: on)"
    )
    preserve.add_argument("--no-preserve-coding", action="store_false", dest="preserve_coding")
    preserve.add_argument(
        "--preserve-type-comments", action="store_true", default=True, help="Keep # type: comments (default: on)"
    )
    preserve.add_argument("--no-preserve-type-comments", action="store_false", dest="preserve_type_comments")
    preserve.add_argument(
        "--preserve-fmt-comments",
        action="store_true",
        default=True,
        help="Keep # fmt:, # noqa, # pylint: etc. (default: on)",
    )
    preserve.add_argument("--no-preserve-fmt-comments", action="store_false", dest="preserve_fmt_comments")
    preserve.add_argument(
        "--preserve-module-docstring",
        action="store_true",
        help="Keep the module-level docstring even when -d/--all is used",
    )
    preserve.add_argument(
        "--preserve-all-special", action="store_true", help="Shortcut: keep shebang, coding, type and fmt comments"
    )

    output = p.add_argument_group("output control")
    output.add_argument(
        "-i", "--inplace", action="store_true", default=True, help="Write changes back to the files (default)"
    )
    output.add_argument("-n", "--dry-run", action="store_true", help="Report changes only; do not write any files")
    output.add_argument("-j", "--jobs", type=int, default=None, help="Number of parallel workers (default: CPU count)")
    output.add_argument("-q", "--quiet", action="store_true", help="Minimal output")
    output.add_argument("-v", "--verbose", action="store_true", help="Show every file examined")

    filt = p.add_argument_group("filtering")
    filt.add_argument(
        "--exclude", action="append", default=[], metavar="GLOB", help="Skip paths matching GLOB (can be repeated)"
    )
    filt.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="GLOB",
        help="Only process paths matching GLOB (can be repeated)",
    )

    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    from concurrent.futures import ProcessPoolExecutor, as_completed

    parser = build_parser()
    args = parser.parse_args(argv)

    console = Console(stderr=False)

    strip_all_comments = args.comments or args.all
    strip_docstrings = args.docstrings or args.all

    if args.preserve_all_special:
        args.preserve_shebang = True
        args.preserve_coding = True
        args.preserve_type_comments = True
        args.preserve_fmt_comments = True

    cfg = Config(
        strip_inline_comments=True,
        strip_all_comments=strip_all_comments,
        strip_docstrings=strip_docstrings,
        preserve_shebang=args.preserve_shebang,
        preserve_coding=args.preserve_coding,
        preserve_type_comments=args.preserve_type_comments,
        preserve_fmt_comments=args.preserve_fmt_comments,
        preserve_module_docstring=args.preserve_module_docstring,
        dry_run=args.dry_run,
        quiet=args.quiet,
        verbose=args.verbose,
    )

    paths = args.paths or [Path()]
    files = collect_files(paths, args.exclude, args.include)

    if not files:
        if not cfg.quiet:
            console.print("[dim]No Python files found.[/dim]")
        return 0

    total = len(files)

    # Pre-compute column widths based on terminal size
    term_width = console.width or 80
    # Reserve space for: "[xx/yy]  " + "  " + delta (up to ~12 chars) + margins
    idx_sample = f"[{total}/{total}]"
    col_idx = len(idx_sample)
    reserved = col_idx + 2 + 2 + 12 + 2  # idx + gaps + delta + safety
    col_name = max(12, term_width - reserved)

    total_delta = 0  # positive = net bytes freed

    # Process (optionally in parallel) and collect results in submission order
    results: list[tuple[Path, int, bool]] = []

    if args.jobs == 1 or total == 1:
        for f in files:
            results.append(process_file(f, cfg))
    else:
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            future_map = {pool.submit(process_file, f, cfg): i for i, f in enumerate(files)}
            ordered: list[Optional[tuple[Path, int, bool]]] = [None] * total
            for fut in as_completed(future_map):
                idx = future_map[fut]
                ordered[idx] = fut.result()
            results = [r for r in ordered if r is not None]

    # Emit progress lines
    for i, (path, delta, changed) in enumerate(results, start=1):
        if cfg.quiet and delta == 0 and not changed:
            continue
        if not cfg.verbose and delta == 0 and not changed:
            # Still show zero-delta lines only when verbose; otherwise skip pure no-ops
            # but the user asked for a numbered list, so we show every file.
            pass

        fname = path.name
        # Truncate long names to fit the column
        if len(fname) > col_name:
            fname = fname[: col_name - 1] + "…"

        print_progress_line(
            console, index=i, total=total, filename=fname, delta=delta, col_idx=col_idx, col_name=col_name
        )
        total_delta += delta

    # Final summary
    if not cfg.quiet:
        console.print()
        if total_delta > 0:
            summary = Text.assemble(("Total space freed: ", "bold"), (f"{total_delta} bytes", "yellow bold"))
        elif total_delta < 0:
            summary = Text.assemble(("Total space occupied more: ", "bold"), (f"{-total_delta} bytes", "green bold"))
        else:
            summary = Text("Total space change: 0 bytes", style="dim")
        console.print(summary)

        if cfg.dry_run:
            console.print("[dim](dry-run – no files were modified)[/dim]")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
