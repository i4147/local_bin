#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: hasdoc.py -- "pyaudit", a Python source auditor that reports
leftover comments, docstrings, and bare string expressions per file, with LibCST-based
docstring detection, tokenizer-based comment collection, multiprocessing, rich terminal
rendering, and JSON output.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI for Linux/Termux (shebang
  "#!/data/data/com.termux/files/usr/bin/env python"). Dependencies: libcst (+ its
  libcst.metadata.PositionProvider), rich, loguru; stdlib argparse/ast/tokenize/io/json/os/re/
  sys/fnmatch.translate/functools.partial/multiprocessing.
- Reads files only; never modifies anything. Exit codes: 0 clean, 1 any actionable finding or
  per-file error, 2 nonexistent input path.

PUBLIC INTERFACE (exact)
- FindingKind(StrEnum) with values COMMENT="comment", DOCSTRING="docstring",
  BARE_STRING="bare_string", SHEBANG="shebang", ENCODING="encoding",
  ALLOWED_COMMENT="allowed_comment".
- @dataclass(frozen=True, slots=True) Finding(lineno: int, col: int, kind: FindingKind,
  text: str, scope: str | None = None) with property is_special -> kind in {SHEBANG, ENCODING,
  ALLOWED_COMMENT} and method preview(self, max_len: int = 72) -> str: first stripped line,
  truncated to max_len-1 chars plus chr(8230) when longer; "first (+{n} lines)" suffix when the
  text spans more lines; else the first line.
- @dataclass(slots=True) FileReport(path: Path, findings: list[Finding] =
  field(default_factory=list), errors: list[str] = field(default_factory=list)) with properties
  actionable_findings (non-special) and special_findings.
- @dataclass(frozen=True, slots=True) ScanConfig(ignore_comments: bool = False,
  ignore_docstrings: bool = False, ignore_bare_strings: bool = False, ignore_module_docstrings:
  bool = False, allow_patterns: tuple[str, ...] = ()).
- Constants: DEFAULT_WORKERS: int = 4; DEFAULT_SKIP_DIRS: frozenset[str] containing
  __pycache__, .git, .hg, .svn, .venv, venv, env, .tox, .nox, .mypy_cache, .pytest_cache,
  .ruff_cache, build, dist, .eggs, node_modules, site-packages; DEFAULT_ALLOW_COMMENT_PATTERNS:
  tuple of regexes r"^#\s*type:\s*ignore", r"^#\s*noqa\b", r"^#\s*pragma:\s*no\s*cover",
  r"^#\s*pylint:", r"^#\s*pyright:", r"^#\s*fmt:\s*(off|on|skip)".
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]: a
  drop-in replacement for Path.glob()/rglob() with identical pattern semantics (*, ?, [...],
  whole-component **; dotfiles matched; ** never descends symlinked directories) but walked
  with os.scandir() to avoid extra stat() calls. Must reject non-relative patterns with
  NotImplementedError("Non-relative patterns are unsupported"), reject "**" inside a component
  with ValueError("Invalid pattern: '**' can only be an entire path component") and an empty
  non-recursive pattern with ValueError; recursive mode prepends "**"; trailing "/" keeps an
  empty component; matchers built from re.compile(fnmatch.translate(part)).match; directories
  iterated depth-first yielding parent before children; OSError during scandir/is_dir is
  skipped; non-directory root yields nothing.
- _classify_comment(text: str, lineno: int, compiled_patterns: tuple[re.Pattern[str], ...]) ->
  FindingKind: SHEBANG when lineno == 1 and text starts with "#!"; ENCODING when lineno <= 2
  and ("coding:" in text[:30] or "coding=" in text[:30] or "-*-" in text[:25]); else
  ALLOWED_COMMENT when any compiled allow-pattern .search(text) matches; else COMMENT.
- _collect_comments(raw: bytes, report: FileReport, config: ScanConfig) -> None: run
  tokenize.tokenize over io.BytesIO(raw).readline; every COMMENT token becomes a Finding with
  lineno/col from tok.start and kind from _classify_comment; catch
  (tokenize.TokenError, SyntaxError, UnicodeDecodeError) and append "Tokenize error: {exc}" to
  report.errors.
- _first_expr(body: cst.BaseSuite | Sequence[cst.BaseStatement]) -> cst.Expr | None: the first
  statement of a suite when it is an expression statement (handles SimpleStatementSuite,
  IndentedBlock, plain sequences, SimpleStatementLine wrappers); else None.
- class _StringAuditor(cst.CSTVisitor) with METADATA_DEPENDENCIES = (PositionProvider,):
  __init__(self, config: ScanConfig) -> None; @staticmethod _string_value(expr) -> str | None
  accepts only cst.SimpleString/cst.ConcatenatedString and evaluates
  ast.literal_eval("(" + code_for_node + ")") (parenthesized so implicit multi-line
  concatenation parses), returning None on ValueError/SyntaxError or non-str; _handle_docstring(
  expr, scope, is_module=False) records the docstring expr id, suppresses the finding when
  config.ignore_docstrings or (is_module and config.ignore_module_docstrings), else appends a
  DOCSTRING Finding with PositionProvider start line/column and the given scope; visit_Module
  uses scope "module <module>", visit_ClassDef f"class {name}", visit_FunctionDef "def {name}"
  -- each on _first_expr(node.body); visit_Expr skips ids already handled as docstrings or when
  ignore_bare_strings, otherwise emits a BARE_STRING Finding (no scope) for string-valued
  expressions.
- _collect_strings(raw: bytes, path: Path, report: FileReport, config: ScanConfig) -> None:
  detect encoding via tokenize.detect_encoding, decode, cst.parse_module; on
  SyntaxError/UnicodeDecodeError/LookupError/cst.ParserSyntaxError append "CST parse error in
  {path.name}: {exc}" and return; run _StringAuditor under
  cst.MetadataWrapper(module, unsafe_skip_copy=True).visit and extend report.findings.
- scan_file(path: Path, config: ScanConfig) -> FileReport: read bytes ("OS read error: {exc}"
  on OSError); collect comments unless ignore_comments; collect strings unless
  (ignore_docstrings and ignore_bare_strings) are both set; sort findings by (lineno, col).
- scan_all(files: Sequence[Path], config: ScanConfig, workers: int, show_progress: bool,
  err_console: Console) -> dict[Path, FileReport]: serial loop when workers == 1 or a single
  file; otherwise multiprocessing.Pool with partial(scan_file, config=config) over
  imap_unordered while a rich Progress (SpinnerColumn, TextColumn, BarColumn,
  MofNCompleteColumn, console=err_console, transient=True, disable=not show_progress) advances
  per completed report; keyed by report.path.
- collect_python_files(inputs: Sequence[Path], skip_dirs: frozenset[str], exclude_globs:
  Sequence[str]) -> list[Path]: inputs default [Path()]; a file target needs suffix ".py"; a
  directory target is walked with _scandir_glob(target, "*.py", recursive=True); a path is
  excluded when any path part is in skip_dirs or it .match()es any exclude glob; returns a
  sorted set-union.
- parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace; _kind_badge(kind) ->
  rich Text with a 9-char left-justified label and style per kind (COMMENT "bold yellow",
  DOCSTRING "bold magenta", BARE_STRING "BARE STR" "bold red", SHEBANG/ENCODING "dim cyan",
  ALLOWED_COMMENT "ALLOWED" "dim green"); render_rich_reports(reports, console, show_special,
  quiet) -> None; emit_json(reports, show_special) -> None; main(argv: Sequence[str] | None =
  None) -> int; __main__ guard: raise SystemExit(main()).

CLI SURFACE (argparse; prog "pyaudit"; description "Audit Python files for unstripped comments,
docstrings, and bare strings.")
- Positional inputs: nargs "*", type Path, help "Files or directories to scan (defaults to
  current directory recursively).".
- -j/--workers: int, default DEFAULT_WORKERS, help "Number of parallel worker processes
  (default: 4).".
- -s/--skip-dir: append, default [], metavar DIR, "Additional directory name to skip
  (repeatable).".
- -n/--no-default-skips: store_true, "Do not skip default directories (.venv, __pycache__,
  .git, etc.).".
- -e/--exclude: append, default [], metavar GLOB, "Exclude paths matching glob pattern
  (repeatable).".
- -N/--no-comments: store_true, "Ignore regular comments."; -o/--no-docstrings: store_true,
  "Ignore module, class, and function docstrings."; -O/--no-module-docstrings: store_true,
  "Ignore top-level module docstrings only."; -b/--no-bare-strings: store_true, "Ignore
  standalone bare string expressions.".
- -a/--allow-directives: store_true, "Treat linter/type directives (# noqa, # type: ignore,
  # pragma, # fmt) as allowed."; -A/--allow-pattern: append, default [], metavar REGEX, "Regex
  pattern of comments to treat as allowed (repeatable).".
- -S/--show-special: store_true, "Display special/allowed comments (shebangs, encoding,
  directives) in output."; -q/--quiet: store_true, "Only print summary and errors (suppress
  per-file findings)."; -J/--json (dest json_output): store_true, "Emit machine-readable JSON
  output to stdout."; -c/--no-color: store_true, "Disable colored ANSI terminal output.".

OUTPUT CONTRACTS
- Rich mode (default): per dirty file (has errors, actionable findings, or --show-special with
  special findings) print a blank line, a " {path} " header styled bold white on blue, one
  "[bold red]ERROR:[...]" line per error, then a borderless headerless Table (padding (0,1),
  pad_edge False) with columns loc ("  L{lineno}:{col}", cyan, no wrap), kind badge, scope (dim
  italic), and repr(item.preview()). Summary via Panel.fit: when no actionable items and no
  errors, a green panel starting "[bold green]" + chr(10004) + " Clean" then "Checked {N}
  file(s); no leftover comments, docstrings, or bare strings found." (em dash chr(8212));
  otherwise a red "Audit Summary" panel with "[bold red]" + chr(10006) + " Found {total}
  item(s)", "{files_with_issues}/{total_files} file(s)" (em dash chr(8212)), bullet lines
  (chr(8226)) for Comments (yellow), Docstrings (magenta), Bare strings (red), plus Parse
  errors (bold red) when nonzero. Totals count actionable findings only. --quiet suppresses
  the per-file sections.
- JSON mode: stdout json.dumps(payload, indent=2) with keys files_checked, files_with_issues,
  total_issues (len of actionable findings), results -- only reports having errors or (when
  show_special) findings -- each {path: str, errors: [...], findings: [{line, col, kind
  (enum value), scope, text}]}. No files found: {"files_checked": 0, "files_with_issues": 0,
  "total_issues": 0, "results": []}.
- Empty file set (non-JSON): print "[yellow]No Python files found to inspect.[/yellow]" and
  return 0.

ORCHESTRATION (main)
- Configure loguru: logger.remove(); logger.add(sys.stderr, level="WARNING" when --quiet else
  "INFO", colorize=not no_color). Build Console(no_color=...) for stdout and
  Console(stderr=True, no_color=...) for progress/errors.
- Missing input paths: logger.error("Path does not exist: {}", p) per path, return 2.
- skip_dirs = DEFAULT_SKIP_DIRS unless --no-default-skips, unioned with --skip-dir values;
  allow_patterns = --allow-pattern values extended with DEFAULT_ALLOW_COMMENT_PATTERNS when
  --allow-directives; build ScanConfig from the -N/-o/-O/-b flags.
- workers = max(1, args.workers); logger.info("Scanning {} file(s) with {} worker(s)", ...).
  Progress shown only when neither --json nor --quiet. Reports are re-ordered to the collected
  file order; per-file errors logged at DEBUG.
- Return 1 when any report has actionable findings or errors, else 0.

EDGE CASES & ERROR HANDLING
- Unreadable/unparseable files never abort the run: read, tokenize, encoding, and CST parse
  failures become per-file error strings and still count toward exit 1.
- Shebangs, encoding cookies, and allowed directive comments are "special": counted and shown
  only with --show-special, never actionable.
- Docstring first-statements are identified positionally and never double-reported as bare
  strings (id-set bookkeeping).
- Non-string expression statements (numbers, names) are ignored.

NON-FUNCTIONAL
- Deterministic: files sorted, findings sorted by (lineno, col), reports rendered in input
  order (imap_unordered only fills a dict).
- Multiprocessing pool defaults to 4 workers; single worker or single file runs inline.
- Comment scanning operates on raw bytes (tokenize handles encoding itself); string scanning
  decodes with the detected encoding."""

from __future__ import annotations
import argparse
import ast
from dataclasses import dataclass, field
from enum import StrEnum
from fnmatch import translate
from functools import partial
import io
import json
import os
from pathlib import Path
import re
import sys
import tokenize
from typing import TYPE_CHECKING

import libcst as cst
from libcst.metadata import PositionProvider
from rich.console import Console
from rich.text import Text


if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence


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


DEFAULT_WORKERS: int = 4

DEFAULT_SKIP_DIRS: frozenset[str] = frozenset({
    "__pycache__",
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    ".tox",
    ".nox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "build",
    "dist",
    ".eggs",
    "node_modules",
    "site-packages",
})

DEFAULT_ALLOW_COMMENT_PATTERNS: tuple[str, ...] = (
    r"^#\s*type:\s*ignore",
    r"^#\s*noqa\b",
    r"^#\s*pragma:\s*no\s*cover",
    r"^#\s*pylint:",
    r"^#\s*pyright:",
    r"^#\s*fmt:\s*(off|on|skip)",
)


class FindingKind(StrEnum):
    """Enumerate the supported FindingKind values."""

    COMMENT = "comment"
    DOCSTRING = "docstring"
    BARE_STRING = "bare_string"
    SHEBANG = "shebang"
    ENCODING = "encoding"
    ALLOWED_COMMENT = "allowed_comment"


@dataclass(frozen=True, slots=True)
class Finding:
    """Store lineno, col, kind, text, scope."""

    lineno: int
    col: int
    kind: FindingKind
    text: str
    scope: str | None = None

    @property
    def is_special(self) -> bool:
        """Return whether special."""
        return self.kind in {FindingKind.SHEBANG, FindingKind.ENCODING, FindingKind.ALLOWED_COMMENT}

    def preview(self, max_len: int = 72) -> str:
        lines = self.text.strip().splitlines()
        first = lines[0] if lines else ""
        if len(first) > max_len:
            return first[: max_len - 1] + "…"
        if len(lines) > 1:
            return f"{first} (+{len(lines) - 1} lines)"
        return first


@dataclass(slots=True)
class FileReport:
    """Store path, findings, errors."""

    path: Path
    findings: list[Finding] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def actionable_findings(self) -> list[Finding]:
        """Return the actionable findings."""
        return [f for f in self.findings if not f.is_special]

    @property
    def special_findings(self) -> list[Finding]:
        """Return the special findings."""
        return [f for f in self.findings if f.is_special]


@dataclass(frozen=True, slots=True)
class ScanConfig:
    """Store ignore_comments, ignore_docstrings, ignore_bare_strings, ignore_module_docstrings, allow_patterns."""

    ignore_comments: bool = False
    ignore_docstrings: bool = False
    ignore_bare_strings: bool = False
    ignore_module_docstrings: bool = False
    allow_patterns: tuple[str, ...] = ()


def _classify_comment(text: str, lineno: int, compiled_patterns: tuple[re.Pattern[str], ...]) -> FindingKind:
    if lineno == 1 and text.startswith("#!"):
        return FindingKind.SHEBANG
    if lineno <= 2 and ("coding:" in text[:30] or "coding=" in text[:30] or "-*-" in text[:25]):
        return FindingKind.ENCODING
    if any(pattern.search(text) for pattern in compiled_patterns):
        return FindingKind.ALLOWED_COMMENT
    return FindingKind.COMMENT


def _collect_comments(raw: bytes, report: FileReport, config: ScanConfig) -> None:
    compiled_patterns = tuple(re.compile(p) for p in config.allow_patterns)
    try:
        for tok in tokenize.tokenize(io.BytesIO(raw).readline):
            if tok.type == tokenize.COMMENT:
                report.findings.append(
                    Finding(
                        lineno=tok.start[0],
                        col=tok.start[1],
                        kind=_classify_comment(tok.string, tok.start[0], compiled_patterns),
                        text=tok.string,
                    )
                )
    except (tokenize.TokenError, SyntaxError, UnicodeDecodeError) as exc:
        report.errors.append(f"Tokenize error: {exc}")


def _first_expr(body: cst.BaseSuite | Sequence[cst.BaseStatement]) -> cst.Expr | None:
    """Return the first statement of a suite if it is an expression statement."""
    if isinstance(body, cst.SimpleStatementSuite):
        small = body.body
        return small[0] if small and isinstance(small[0], cst.Expr) else None

    if isinstance(body, cst.IndentedBlock):
        statements = body.body
    elif isinstance(body, cst.BaseSuite):
        return None
    else:
        statements = body
    if not statements:
        return None
    first = statements[0]
    if isinstance(first, cst.SimpleStatementLine) and first.body and isinstance(first.body[0], cst.Expr):
        return first.body[0]
    return None


class _StringAuditor(cst.CSTVisitor):
    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, config: ScanConfig) -> None:
        super().__init__()
        self.config = config
        self.findings: list[Finding] = []
        self._docstring_ids: set[int] = set()

    @staticmethod
    def _string_value(expr: cst.BaseExpression) -> str | None:
        if not isinstance(expr, (cst.SimpleString, cst.ConcatenatedString)):
            return None
        try:
            # Wrap in parentheses so multi-line implicit concatenation parses.
            value = ast.literal_eval(f"({cst.Module([]).code_for_node(expr)})")
        except (ValueError, SyntaxError):
            return None
        return value if isinstance(value, str) else None

    def _handle_docstring(self, expr: cst.Expr | None, scope: str, is_module: bool = False) -> None:
        if expr is None:
            return
        text = self._string_value(expr.value)
        if text is None:
            return
        self._docstring_ids.add(id(expr))
        if self.config.ignore_docstrings or (is_module and self.config.ignore_module_docstrings):
            return
        pos = self.get_metadata(PositionProvider, expr)
        self.findings.append(
            Finding(lineno=pos.start.line, col=pos.start.column, kind=FindingKind.DOCSTRING, text=text, scope=scope)
        )

    def visit_Module(self, node: cst.Module) -> None:
        self._handle_docstring(_first_expr(node.body), "module <module>", is_module=True)

    def visit_ClassDef(self, node: cst.ClassDef) -> None:
        self._handle_docstring(_first_expr(node.body), f"class {node.name.value}")

    def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
        self._handle_docstring(_first_expr(node.body), f"def {node.name.value}")

    def visit_Expr(self, node: cst.Expr) -> bool:
        if id(node) in self._docstring_ids or self.config.ignore_bare_strings:
            return True
        text = self._string_value(node.value)
        if text is None:
            return True
        pos = self.get_metadata(PositionProvider, node)
        self.findings.append(
            Finding(lineno=pos.start.line, col=pos.start.column, kind=FindingKind.BARE_STRING, text=text)
        )
        return True


def _collect_strings(raw: bytes, path: Path, report: FileReport, config: ScanConfig) -> None:
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
        source = raw.decode(encoding)
        module = cst.parse_module(source)
    except (SyntaxError, UnicodeDecodeError, LookupError, cst.ParserSyntaxError) as exc:
        report.errors.append(f"CST parse error in {path.name}: {exc}")
        return

    auditor = _StringAuditor(config)
    cst.MetadataWrapper(module, unsafe_skip_copy=True).visit(auditor)
    report.findings.extend(auditor.findings)


def scan_file(path: Path, config: ScanConfig) -> FileReport:
    """Scan file."""
    report = FileReport(path=path)

    try:
        raw = path.read_bytes()
    except OSError as exc:
        report.errors.append(f"OS read error: {exc}")
        return report

    if not config.ignore_comments:
        _collect_comments(raw, report, config)

    if not (config.ignore_docstrings and config.ignore_bare_strings):
        _collect_strings(raw, path, report, config)

    report.findings.sort(key=lambda f: (f.lineno, f.col))
    return report


def scan_all(
    files: Sequence[Path], config: ScanConfig, workers: int, show_progress: bool, err_console: Console
) -> dict[Path, FileReport]:
    """Scan all."""

    import multiprocessing as mp

    from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn

    results: dict[Path, FileReport] = {}

    if workers == 1 or len(files) == 1:
        for file_path in files:
            results[file_path] = scan_file(file_path, config)
        return results

    worker = partial(scan_file, config=config)
    progress = Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        console=err_console,
        transient=True,
        disable=not show_progress,
    )
    with progress, mp.Pool(processes=workers) as pool:
        task = progress.add_task("Scanning Python files...", total=len(files))
        for report in pool.imap_unordered(worker, files):
            results[report.path] = report
            progress.advance(task)
    return results


def collect_python_files(inputs: Sequence[Path], skip_dirs: frozenset[str], exclude_globs: Sequence[str]) -> list[Path]:
    """Collect python files."""
    targets = list(inputs) if inputs else [Path()]
    collected: set[Path] = set()

    def is_excluded(candidate: Path) -> bool:
        if any(part in skip_dirs for part in candidate.parts):
            return True
        return any(candidate.match(pat) for pat in exclude_globs)

    for target in targets:
        if target.is_file():
            if target.suffix == ".py" and not is_excluded(target):
                collected.add(target)
        elif target.is_dir():
            collected.update(p for p in _scandir_glob(target, "*.py", recursive=True) if not is_excluded(p))

    return sorted(collected)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse args."""
    parser = argparse.ArgumentParser(
        prog="pyaudit", description="Audit Python files for unstripped comments, docstrings, and bare strings."
    )
    parser.add_argument(
        "inputs", nargs="*", type=Path, help="Files or directories to scan (defaults to current directory recursively)."
    )
    parser.add_argument(
        "-j",
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Number of parallel worker processes (default: {DEFAULT_WORKERS}).",
    )
    parser.add_argument(
        "-s",
        "--skip-dir",
        action="append",
        default=[],
        metavar="DIR",
        help="Additional directory name to skip (repeatable).",
    )
    parser.add_argument(
        "-n",
        "--no-default-skips",
        action="store_true",
        help="Do not skip default directories (.venv, __pycache__, .git, etc.).",
    )
    parser.add_argument(
        "-e",
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Exclude paths matching glob pattern (repeatable).",
    )
    parser.add_argument("-N", "--no-comments", action="store_true", help="Ignore regular comments.")
    parser.add_argument(
        "-o", "--no-docstrings", action="store_true", help="Ignore module, class, and function docstrings."
    )
    parser.add_argument(
        "-O", "--no-module-docstrings", action="store_true", help="Ignore top-level module docstrings only."
    )
    parser.add_argument(
        "-b", "--no-bare-strings", action="store_true", help="Ignore standalone bare string expressions."
    )
    parser.add_argument(
        "-a",
        "--allow-directives",
        action="store_true",
        help="Treat linter/type directives (# noqa, # type: ignore, # pragma, # fmt) as allowed.",
    )
    parser.add_argument(
        "-A",
        "--allow-pattern",
        action="append",
        default=[],
        metavar="REGEX",
        help="Regex pattern of comments to treat as allowed (repeatable).",
    )
    parser.add_argument(
        "-S",
        "--show-special",
        action="store_true",
        help="Display special/allowed comments (shebangs, encoding, directives) in output.",
    )
    parser.add_argument(
        "-q", "--quiet", action="store_true", help="Only print summary and errors (suppress per-file findings)."
    )
    parser.add_argument(
        "-J", "--json", dest="json_output", action="store_true", help="Emit machine-readable JSON output to stdout."
    )
    parser.add_argument("-c", "--no-color", action="store_true", help="Disable colored ANSI terminal output.")
    return parser.parse_args(argv)


def _kind_badge(kind: FindingKind) -> Text:
    styles: dict[FindingKind, tuple[str, str]] = {
        FindingKind.COMMENT: ("COMMENT", "bold yellow"),
        FindingKind.DOCSTRING: ("DOCSTRING", "bold magenta"),
        FindingKind.BARE_STRING: ("BARE STR", "bold red"),
        FindingKind.SHEBANG: ("SHEBANG", "dim cyan"),
        FindingKind.ENCODING: ("ENCODING", "dim cyan"),
        FindingKind.ALLOWED_COMMENT: ("ALLOWED", "dim green"),
    }
    label, style = styles[kind]
    return Text(f"{label:<9}", style=style)


def render_rich_reports(reports: Sequence[FileReport], console: Console, show_special: bool, quiet: bool) -> None:
    """Render rich reports."""
    from rich.panel import Panel
    from rich.table import Table

    dirty_reports = [r for r in reports if r.errors or r.actionable_findings or (show_special and r.special_findings)]

    if not quiet:
        for report in dirty_reports:
            console.print()
            console.print(Text(f" {report.path} ", style="bold white on blue"))
            for err in report.errors:
                console.print(f"  [bold red]ERROR:[/bold red] {err}")

            items = report.findings if show_special else report.actionable_findings
            if items:
                table = Table(show_header=False, box=None, padding=(0, 1), pad_edge=False)
                table.add_column("loc", style="cyan", no_wrap=True)
                table.add_column("kind", no_wrap=True)
                table.add_column("scope", style="dim italic", no_wrap=True)
                table.add_column("snippet", style="white")
                for item in items:
                    table.add_row(
                        f"  L{item.lineno}:{item.col}", _kind_badge(item.kind), item.scope or "", repr(item.preview())
                    )
                console.print(table)

    total_files = len(reports)
    files_with_issues = sum(1 for r in reports if r.actionable_findings or r.errors)
    total_comments = sum(1 for r in reports for f in r.actionable_findings if f.kind == FindingKind.COMMENT)
    total_docstrings = sum(1 for r in reports for f in r.actionable_findings if f.kind == FindingKind.DOCSTRING)
    total_bare = sum(1 for r in reports for f in r.actionable_findings if f.kind == FindingKind.BARE_STRING)
    total_errors = sum(len(r.errors) for r in reports)
    total_actionable = total_comments + total_docstrings + total_bare

    console.print()
    if total_actionable == 0 and total_errors == 0:
        console.print(
            Panel.fit(
                f"[bold green]✔ Clean[/bold green] — Checked [bold]{total_files}[/bold] file(s); "
                "no leftover comments, docstrings, or bare strings found.",
                border_style="green",
            )
        )
        return

    summary = (
        f"[bold red]✘ Found {total_actionable} item(s)[/bold red] across "
        f"[bold]{files_with_issues}/{total_files}[/bold] file(s)\n"
        f"  • Comments:     [yellow]{total_comments}[/yellow]\n"
        f"  • Docstrings:   [magenta]{total_docstrings}[/magenta]\n"
        f"  • Bare strings: [red]{total_bare}[/red]"
    )
    if total_errors:
        summary += f"\n  • Parse errors: [bold red]{total_errors}[/bold red]"
    console.print(Panel.fit(summary, title="Audit Summary", border_style="red"))


def emit_json(reports: Sequence[FileReport], show_special: bool) -> None:
    """Emit json."""
    payload = {
        "files_checked": len(reports),
        "files_with_issues": sum(1 for r in reports if r.actionable_findings or r.errors),
        "total_issues": sum(len(r.actionable_findings) for r in reports),
        "results": [
            {
                "path": str(r.path),
                "errors": r.errors,
                "findings": [
                    {"line": f.lineno, "col": f.col, "kind": f.kind.value, "scope": f.scope, "text": f.text}
                    for f in (r.findings if show_special else r.actionable_findings)
                ],
            }
            for r in reports
            if r.errors or (r.findings if show_special else r.actionable_findings)
        ],
    }
    print(json.dumps(payload, indent=2))


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command-line interface."""
    from loguru import logger

    args = parse_args(argv)

    logger.remove()
    logger.add(sys.stderr, level="WARNING" if args.quiet else "INFO", colorize=not args.no_color)

    console = Console(no_color=args.no_color)
    err_console = Console(stderr=True, no_color=args.no_color)

    missing = [p for p in args.inputs if not p.exists()]
    if missing:
        for p in missing:
            logger.error("Path does not exist: {}", p)
        return 2

    base_skips = frozenset() if args.no_default_skips else DEFAULT_SKIP_DIRS
    skip_dirs = base_skips | frozenset(args.skip_dir)

    allow_patterns = list(args.allow_pattern)
    if args.allow_directives:
        allow_patterns.extend(DEFAULT_ALLOW_COMMENT_PATTERNS)

    config = ScanConfig(
        ignore_comments=args.no_comments,
        ignore_docstrings=args.no_docstrings,
        ignore_bare_strings=args.no_bare_strings,
        ignore_module_docstrings=args.no_module_docstrings,
        allow_patterns=tuple(allow_patterns),
    )

    files = collect_python_files(args.inputs, skip_dirs=skip_dirs, exclude_globs=args.exclude)
    if not files:
        if args.json_output:
            emit_json([], show_special=args.show_special)
        else:
            console.print("[yellow]No Python files found to inspect.[/yellow]")
        return 0

    workers = max(1, args.workers)
    logger.info("Scanning {} file(s) with {} worker(s)", len(files), workers)

    results = scan_all(
        files,
        config=config,
        workers=workers,
        show_progress=not (args.json_output or args.quiet),
        err_console=err_console,
    )
    ordered_reports = [results[f] for f in files]

    for report in ordered_reports:
        for err in report.errors:
            logger.debug("{}: {}", report.path, err)

    if args.json_output:
        emit_json(ordered_reports, show_special=args.show_special)
    else:
        render_rich_reports(ordered_reports, console=console, show_special=args.show_special, quiet=args.quiet)

    has_issues = any(r.actionable_findings or r.errors for r in ordered_reports)
    return 1 if has_issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
