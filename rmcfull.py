#!/data/data/com.termux/files/usr/bin/env python
"""Strip comments and docstrings from Python files (libcst backend, Termux-friendly).

Default (no mode flag): strip inline (trailing) comments only.

  -i  strip inline comments
  -c  strip ALL comments, except the shebang and editor markers (# region, # %%, # <editor-fold>)
  -d  strip function/class docstrings (module docstring is kept)
  -a  strip everything: all comments (even shebang/editor markers) and all docstrings
  -b  remove blank lines

Commented-out code is ALWAYS preserved, in every mode (including -a).
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import gc
import io
import multiprocessing as mp
import os
import re
import shutil
import signal
import stat
import sys
import tempfile
import textwrap
import tokenize
import warnings
from collections.abc import Iterable, Iterator, Sequence
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from importlib import import_module
from importlib.util import find_spec
from multiprocessing.context import BaseContext
from pathlib import Path
from time import perf_counter
from typing import cast, Protocol, TYPE_CHECKING, TypeGuard

try:
    import libcst as cst
    from libcst.metadata import MetadataWrapper, PositionProvider
    from loguru import logger
except ImportError as exc:
    raise SystemExit(f"Missing dependency '{exc.name}'. Install: python -m pip install libcst loguru") from exc

if TYPE_CHECKING:
    from rich.progress import Progress, TaskID

DEFAULT_MAX_SIZE_KIB: int = 2048

SKIP_DIRS: frozenset[str] = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".bzr",
    ".venv",
    "venv",
    "env",
    ".env",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".cache",
    ".tox",
    ".nox",
    ".ipynb_checkpoints",
    "build",
    "dist",
    "out",
    "target",
    ".eggs",
    "site-packages",
    ".idea",
    ".vscode",
    "htmlcov",
    "coverage",
    ".cargo",
    ".rustup",
    ".npm",
    ".gradle",
})  # fmt: skip

_EDITOR_RE = re.compile(r"#\s*(?:(?:end)?region\b|%%|</?editor-fold\b)", re.IGNORECASE)
_PY_INTERPRETER_RE = re.compile(r"(?:python|pypy)(?:[23](?:\.\d+)*)?")
_HEADER_RE = re.compile(r"(?:(?:async\s+)?(?:def|for|with)|if|elif|else|while|try|except|finally|class|match|case)\b")
_HEADER_WRAPPERS: tuple[tuple[str, str], ...] = (
    ("", "\n    pass\n"),
    ("if 1:\n    pass\n", "\n    pass\n"),
    ("try:\n    pass\n", "\n    pass\n"),
    ("match x:\n    ", "\n        pass\n"),
)
_CODE_STMTS: tuple[type[ast.stmt], ...] = (
    ast.Assign,
    ast.AugAssign,
    ast.Import,
    ast.ImportFrom,
    ast.Return,
    ast.Raise,
    ast.Assert,
    ast.Delete,
    ast.Global,
    ast.Nonlocal,
    ast.Pass,
    ast.Break,
    ast.Continue,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Try,
    ast.With,
    ast.AsyncWith,
    ast.Match,
)  # fmt: skip


@dataclass(frozen=True)
class Options:
    inline: bool = True
    comments: bool = False
    docstrings: bool = False
    blank_lines: bool = False
    strip_all: bool = False
    dryrun: bool = False
    backup: bool = False
    diff: bool = False
    fsync: bool = True
    max_size: int = 0


@dataclass
class StripResult:
    path: Path
    name: str
    saved: int = 0
    modified: bool = False
    error: str | None = None
    skipped: str | None = None
    elapsed: float = 0.0
    diff: str = ""
    backup: Path | None = None


def display_path(path: Path) -> str:
    try:
        return os.path.relpath(path)
    except ValueError:
        return str(path)


# --------------------------------------------------------------------------- commented-out code detection


def _parse(code: str) -> ast.Module | None:
    try:
        return ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def _is_code_stmt(node: ast.stmt) -> bool:
    if isinstance(node, ast.AnnAssign):
        return node.value is not None
    if isinstance(node, ast.Expr):
        return isinstance(node.value, (ast.Call, ast.Await, ast.Yield, ast.YieldFrom))
    return isinstance(node, _CODE_STMTS)


def _is_code(code: str, *, single: bool = False) -> bool:
    if not code.strip():
        return False
    tree = _parse(code)
    if tree is not None:
        return any(_is_code_stmt(node) for node in tree.body)
    if single and code.rstrip().endswith(":") and _HEADER_RE.match(code):
        return any(_parse(prefix + code + suffix) is not None for prefix, suffix in _HEADER_WRAPPERS)
    return False


def _comment_text(value: str) -> str:
    text = value[1:]
    return text[1:] if text.startswith(" ") else text


def _protected_rows(block: list[tuple[int, str]]) -> Iterator[int]:
    if len(block) == 1:
        row, text = block[0]
        if _is_code(text.strip(), single=True):
            yield row
        return
    if _is_code(textwrap.dedent("\n".join(text for _, text in block))):
        for row, _ in block:
            yield row
        return
    for row, text in block:
        if _is_code(text.strip(), single=True):
            yield row


def scan_commented_code(source: str, *, own_line: bool) -> frozenset[int]:
    """Return 1-based rows of comments that look like commented-out code."""
    protected: set[int] = set()
    block: list[tuple[int, str]] = []
    block_col = 0
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type != tokenize.COMMENT:
            continue
        row, col = token.start
        text = _comment_text(token.string)
        if token.line[:col].strip():
            if _is_code(text.strip(), single=True):
                protected.add(row)
            continue
        if not own_line:
            continue
        if block and (block[-1][0] != row - 1 or col != block_col):
            protected.update(_protected_rows(block))
            block = []
        block_col = col
        block.append((row, text))
    if block:
        protected.update(_protected_rows(block))
    return frozenset(protected)


# --------------------------------------------------------------------------- libcst transformers


class _Stripper(cst.CSTTransformer):
    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(
        self,
        *,
        inline: bool,
        own_line: bool,
        blank_lines: bool,
        strip_all: bool,
        protected: frozenset[int],
    ) -> None:
        super().__init__()
        self._inline = inline
        self._own_line = own_line
        self._blank_lines = blank_lines
        self._strip_all = strip_all
        self._protected = protected

    def _removable(self, comment: cst.Comment, *, own_line: bool) -> bool:
        if not (self._own_line if own_line else self._inline):
            return False
        position = self.get_metadata(PositionProvider, comment, None)
        if position is None:
            return False
        line = position.start.line
        if line in self._protected:
            return False
        if self._strip_all:
            return True
        text = comment.value
        return not ((line == 1 and text.startswith("#!")) or _EDITOR_RE.match(text))

    def leave_EmptyLine(self, original_node: cst.EmptyLine,
                        updated_node: cst.EmptyLine) -> cst.EmptyLine | cst.RemovalSentinel:
        comment = original_node.comment
        if comment is None:
            return cst.RemoveFromParent() if self._blank_lines else updated_node
        if self._removable(comment, own_line=True):
            return cst.RemoveFromParent()
        return updated_node

    def leave_TrailingWhitespace(self, original_node: cst.TrailingWhitespace,
                                 updated_node: cst.TrailingWhitespace) -> cst.TrailingWhitespace:
        comment = original_node.comment
        if comment is not None and self._removable(comment, own_line=False):
            return updated_node.with_changes(comment=None, whitespace=cst.SimpleWhitespace(""))
        return updated_node


def _is_docstring(node: cst.CSTNode) -> TypeGuard[cst.Expr]:
    return (isinstance(node, cst.Expr) and isinstance(node.value, (cst.SimpleString, cst.ConcatenatedString)) and
            isinstance(node.value.evaluated_value, str))


def _is_docstring_line(node: cst.CSTNode) -> bool:
    return isinstance(node, cst.SimpleStatementLine) and bool(node.body) and _is_docstring(node.body[0])


class _DocstringStripper(cst.CSTTransformer):

    def __init__(self, *, strip_module: bool) -> None:
        super().__init__()
        self._strip_module = strip_module

    @staticmethod
    def _strip_suite(suite: cst.BaseSuite) -> cst.BaseSuite:
        if isinstance(suite, cst.SimpleStatementSuite):
            if not suite.body:
                return suite
            head = suite.body[0]
            if not _is_docstring(head):
                return suite
            return suite.with_changes(body=[cst.Pass(semicolon=head.semicolon), *suite.body[1:]])
        if not isinstance(suite, cst.IndentedBlock) or not suite.body:
            return suite
        first = suite.body[0]
        if not isinstance(first, cst.SimpleStatementLine) or not first.body:
            return suite
        head = first.body[0]
        if not _is_docstring(head):
            return suite
        rest = suite.body[1:]
        if len(first.body) == 1 and rest and first.trailing_whitespace.comment is None:
            following = rest[0]
            if isinstance(following,
                          (cst.SimpleStatementLine, cst.BaseCompoundStatement)) and not _is_docstring_line(following):
                moved = following.with_changes(leading_lines=(*first.leading_lines, *following.leading_lines))
                return suite.with_changes(body=[moved, *rest[1:]])
        replacement = first.with_changes(body=[cst.Pass(semicolon=head.semicolon), *first.body[1:]])
        return suite.with_changes(body=[replacement, *rest])

    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.FunctionDef:
        return updated_node.with_changes(body=self._strip_suite(updated_node.body))

    def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef) -> cst.ClassDef:
        return updated_node.with_changes(body=self._strip_suite(updated_node.body))

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        if not self._strip_module or not updated_node.body:
            return updated_node
        first = updated_node.body[0]
        if not isinstance(first, cst.SimpleStatementLine) or not first.body:
            return updated_node
        head = first.body[0]
        if not _is_docstring(head):
            return updated_node
        small = first.body[1:]
        rest = updated_node.body[1:]
        if small:
            kept = [cst.Pass(semicolon=head.semicolon), *small] if _is_docstring(small[0]) else list(small)
            return updated_node.with_changes(body=[first.with_changes(body=kept), *rest])
        if not rest:
            return updated_node.with_changes(body=[], footer=(*first.leading_lines, *updated_node.footer))
        following = rest[0]
        if _is_docstring_line(following):
            return updated_node.with_changes(body=[first.with_changes(body=[cst.Pass()]), *rest])
        moved = following.with_changes(leading_lines=(*first.leading_lines, *following.leading_lines))
        return updated_node.with_changes(body=[moved, *rest[1:]])


def strip_source(source: str, options: Options) -> str:
    ast.parse(source)
    module = cst.parse_module(source)
    if options.inline or options.comments or options.blank_lines:
        protected: frozenset[int] = frozenset()
        if options.inline or options.comments:
            protected = scan_commented_code(source, own_line=options.comments)
        stripper = _Stripper(
            inline=options.inline or options.comments,
            own_line=options.comments,
            blank_lines=options.blank_lines,
            strip_all=options.strip_all,
            protected=protected,
        )
        module = MetadataWrapper(module, unsafe_skip_copy=True).visit(stripper)
    if options.docstrings:
        module = module.visit(_DocstringStripper(strip_module=options.strip_all))
    result = module.code
    ast.parse(result)
    return result


# --------------------------------------------------------------------------- file I/O


def make_diff(before: str, after: str, name: str) -> str:
    import difflib

    output: list[str] = []
    for line in difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{name}",
            tofile=f"b/{name}",
    ):
        output.append(line)
        if not line.endswith("\n"):
            output.append("\n\\ No newline at end of file\n")
    return "".join(output)


def _copy_mode(source: Path, target: Path) -> None:
    with suppress(OSError):  # shared storage (/sdcard) rejects chmod
        target.chmod(stat.S_IMODE(source.stat().st_mode))


def encode_source(text: str, encoding: str) -> bytes:
    data = text.encode(encoding)
    if tokenize.detect_encoding(io.BytesIO(data).readline)[0] == encoding:
        return data
    return text.encode("utf-8")  # encoding cookie was stripped


def create_backup(path: Path, original: bytes, *, fsync: bool) -> Path:
    backup = path.with_name(path.name + ".bak")
    with backup.open("xb") as stream:
        try:
            stream.write(original)
            if fsync:
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            backup.unlink(missing_ok=True)
            raise
    _copy_mode(path, backup)
    return backup


def atomic_write(path: Path, data: bytes, original: bytes, *, backup: bool, fsync: bool) -> Path | None:
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            if fsync:
                stream.flush()
                os.fsync(stream.fileno())
        _copy_mode(path, temp)
        if path.is_symlink() or path.read_bytes() != original:
            msg = "File changed while processing; not replaced"
            raise RuntimeError(msg)
        backup_path = create_backup(path, original, fsync=fsync) if backup else None
        temp.replace(path)
        return backup_path
    finally:
        temp.unlink(missing_ok=True)


def strip_file(path: Path, options: Options) -> StripResult:
    started = perf_counter()
    result = StripResult(path, display_path(path))
    try:
        if path.is_symlink():
            msg = "Refusing to replace a symbolic link"
            raise ValueError(msg)
        original = path.read_bytes()
        if options.max_size and len(original) > options.max_size:
            result.skipped = f"larger than {options.max_size // 1024} KiB (see --max-size)"
        else:
            encoding, _ = tokenize.detect_encoding(io.BytesIO(original).readline)
            source = original.decode(encoding)
            stripped = strip_source(source, options)
            if stripped != source:
                data = encode_source(stripped, encoding)
                result.saved = len(original) - len(data)
                result.modified = True
                if options.diff:
                    result.diff = make_diff(source, stripped, result.name)
                if not options.dryrun:
                    result.backup = atomic_write(path, data, original, backup=options.backup, fsync=options.fsync)
    except Exception as exc:
        result.error = f"{type(exc).__name__}: {exc}"
        result.saved = 0
        result.modified = False
    result.elapsed = perf_counter() - started
    return result


# --------------------------------------------------------------------------- file discovery


class WalkFiles(Protocol):

    def __call__(self, root: str | Path, /) -> list[Path]:
        ...


def is_skip_name(name: str) -> bool:
    return name in SKIP_DIRS or name.endswith(".egg-info")


def is_python_file(path: Path) -> bool:
    import shlex

    suffix = path.suffix
    if suffix:
        return suffix.lower() == ".py"
    try:
        with path.open("rb") as stream:
            first_line = stream.readline(4096).decode("utf-8", errors="replace")
    except OSError as exc:
        logger.warning("{}: cannot inspect shebang: {}", display_path(path), exc)
        return False
    if not first_line.startswith("#!"):
        return False
    try:
        words = shlex.split(first_line[2:].strip())
    except ValueError:
        return False
    if not words:
        return False
    interpreter = Path(words[0]).name
    if interpreter == "env":
        candidates: list[str] = []
        for word in words[1:]:
            candidates.extend(shlex.split(word))
        interpreter = Path(next((word for word in candidates if not word.startswith("-") and "=" not in word), "")).name
    return _PY_INTERPRETER_RE.fullmatch(interpreter) is not None


def _scan_dir(root: Path) -> Iterator[Path]:
    stack = [str(root)]
    while stack:
        directory = stack.pop()
        try:
            with os.scandir(directory) as iterator:
                entries = list(iterator)
        except OSError as exc:
            logger.warning("{}: cannot read directory: {}", display_path(Path(directory)), exc)
            continue
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if not is_skip_name(entry.name):
                        stack.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            path = Path(entry.path)
            if is_python_file(path):
                yield path


def _accept_candidate(path: Path, root: Path) -> bool:
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    if any(is_skip_name(part) for part in relative.parts[:-1]):
        return False
    current = path
    while current != root:
        if current.is_symlink():
            return False
        current = current.parent
    return path.is_file()


def iter_python_files(root: Path, *, use_fastwalk: bool = False) -> Iterator[Path]:
    root = root.expanduser().resolve()
    if not root.exists():
        msg = f"Input does not exist: {root}"
        raise FileNotFoundError(msg)
    if root.is_file():
        if is_python_file(root):
            yield root
        return
    if not root.is_dir():
        msg = f"Input is not a regular file or directory: {root}"
        raise ValueError(msg)
    if use_fastwalk:
        walk_files = cast("WalkFiles", import_module("fastwalk").walk_files)
        for candidate in walk_files(root):
            path = candidate if candidate.is_absolute() else root / candidate
            if _accept_candidate(path, root) and is_python_file(path):
                yield path
        return
    yield from _scan_dir(root)


def iter_input_files(inputs: Iterable[Path], *, use_fastwalk: bool = False) -> Iterator[Path]:
    seen: set[Path] = set()
    for input_path in inputs:
        for path in iter_python_files(input_path, use_fastwalk=use_fastwalk):
            if path not in seen:
                seen.add(path)
                yield path


def _excluded(name: str, patterns: Sequence[str]) -> bool:
    base = os.path.basename(name)
    return any(fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(base, pattern) for pattern in patterns)


# --------------------------------------------------------------------------- execution (multiprocessing imap_unordered)

_worker_options: Options | None = None


def _init_worker(options: Options, ignore_sigint: bool = False) -> None:
    global _worker_options
    _worker_options = options
    warnings.simplefilter("ignore", SyntaxWarning)
    gc.set_threshold(200_000, 20, 20)  # CST trees are allocation-heavy; collect rarely
    if ignore_sigint:
        signal.signal(signal.SIGINT, signal.SIG_IGN)


def process_file(path: Path) -> StripResult:
    options = _worker_options
    if options is None:
        msg = "Worker is not initialised"
        raise RuntimeError(msg)
    return strip_file(path, options)


def _mp_context() -> BaseContext:
    # fork shares the already-imported libcst with workers (copy-on-write): cheap start-up on phones
    return mp.get_context("fork" if "fork" in mp.get_all_start_methods() else None)


def default_workers() -> int:
    affinity = getattr(os, "sched_getaffinity", None)
    count = len(affinity(0)) if callable(affinity) else (os.cpu_count() or 1)
    return max(1, min(4, count))


def run_tasks(paths: Sequence[Path], options: Options, workers: int) -> Iterator[StripResult]:
    if workers > 1 and len(paths) > 1:
        gc.collect()
        gc.freeze()
        try:
            pool = _mp_context().Pool(workers, initializer=_init_worker, initargs=(options, True))
        except (OSError, ImportError, NotImplementedError) as exc:
            logger.warning("multiprocessing unavailable ({}); running sequentially", exc)
        else:
            chunk = max(1, min(16, len(paths) // (workers * 4)))
            with pool:
                yield from pool.imap_unordered(process_file, paths, chunk)
            return
    _init_worker(options)
    yield from map(process_file, paths)


# --------------------------------------------------------------------------- CLI


def colorize_diff(diff: str, *, enabled: bool) -> str:
    if not enabled:
        return diff
    output: list[str] = []
    for line in diff.splitlines(keepends=True):
        if line.startswith(("---", "+++")):
            code = "1"
        elif line.startswith("+"):
            code = "32"
        elif line.startswith("-"):
            code = "31"
        elif line.startswith("@@"):
            code = "36"
        else:
            output.append(line)
            continue
        output.append(f"\033[{code}m{line}\033[0m")
    return "".join(output)


def _rich_print(progress: Progress, text: str, *, end: str = "\n") -> None:
    from rich.text import Text

    progress.console.print(Text.from_ansi(text), end=end)


def _make_progress(color_mode: str) -> Progress:
    from rich.console import Console
    from rich.progress import BarColumn, Progress, TaskProgressColumn, TextColumn, TimeElapsedColumn

    force_terminal = True if color_mode == "always" else False if color_mode == "never" else None
    console = Console(stderr=True, force_terminal=force_terminal, no_color=color_mode == "never")
    return Progress(
        TextColumn("{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TextColumn("{task.completed:.0f}/{task.total:.0f}"),
        TimeElapsedColumn(),
        console=console,
        auto_refresh=False,  # no refresh thread: we fork worker processes
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add = parser.add_argument
    add("inputs", nargs="*", type=Path, metavar="PATH", help="Files/directories (default: current directory)")
    add("-i", "--inline", action="store_true", help="Strip inline (trailing) comments (default when no mode flag)")
    add("-c", "--comments", action="store_true", help="Strip all comments except shebang and editor markers")
    add("-d", "--docstrings", action="store_true", help="Strip function/class docstrings; keep module docstring")
    add("-a", "--all", action="store_true", help="Strip all comments and docstrings, even preserved ones")
    add(
        "-b",
        "--blank-lines",
        "--remove-blank-lines",
        dest="blank_lines",
        action="store_true",
        help="Remove blank lines",
    )
    add("-j", "--workers", type=int, default=default_workers(), help="Worker processes (default: %(default)s)")
    add("--exclude", action="append", default=[], metavar="GLOB", help="Skip paths matching GLOB (repeatable)")
    add(
        "--max-size",
        type=int,
        default=DEFAULT_MAX_SIZE_KIB,
        metavar="KIB",
        help="Skip files larger than KIB; 0 = no limit (default: %(default)s)",
    )  # noqa: E501
    add("--diff", action="store_true", help="Show unified diffs (combine with --dry-run to preview)")
    add("--backup", action="store_true", help="Save originals as NAME.bak; never overwrite existing backups")
    add("--dryrun", "--dry-run", dest="dryrun", action="store_true", help="Preview without writing files or backups")
    add("--check", action="store_true", help="Dry run; exit 1 if any file would change")
    add(
        "--fsync",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="fsync writes (use --no-fsync on slow /sdcard)",
    )  # noqa: E501
    add("-q", "--quiet", action="store_true", help="Only print errors and the summary")
    add("-t", "--time", action=argparse.BooleanOptionalAction, default=True, help="Show per-file processing time")
    add("--rich", action="store_true", help="Rich progress bar instead of per-file byte reports")
    add("--color", choices=("auto", "always", "never"), default="auto", help="Color output (default: %(default)s)")
    add("--fastwalk", action="store_true", help="Use your optional Rust fastwalk walker instead of os.scandir")
    add("--log-file", type=Path, help="Also append DEBUG-level logs to this file")
    add(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="INFO",
        help="Console log level (default: %(default)s)",
    )  # noqa: E501
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    warnings.simplefilter("ignore", SyntaxWarning)
    parser = build_parser()
    args = parser.parse_intermixed_args(argv)
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    if args.rich and find_spec("rich") is None:
        parser.error("install dependencies: python -m pip install rich")

    explicit = args.inline or args.comments or args.docstrings or args.all or args.blank_lines
    comments = bool(args.comments or args.all)
    options = Options(
        inline=bool(args.inline or comments or not explicit),
        comments=comments,
        docstrings=bool(args.docstrings or args.all),
        blank_lines=bool(args.blank_lines),
        strip_all=bool(args.all),
        dryrun=bool(args.dryrun or args.check),
        backup=bool(args.backup),
        diff=bool(args.diff),
        fsync=bool(args.fsync),
        max_size=max(0, args.max_size) * 1024,
    )

    use_color = args.color == "always" or (args.color == "auto" and sys.stdout.isatty() and
                                           "NO_COLOR" not in os.environ)
    progress = _make_progress(args.color) if args.rich else None

    logger.remove()
    log_format = "<level>{level: <7}</level> | {message}"
    if progress is not None:
        sink_progress = progress
        logger.add(
            lambda message: _rich_print(sink_progress,
                                        str(message).rstrip()),
            level=args.log_level,
            format=log_format,
            colorize=False,
        )
    else:
        logger.add(
            sys.stderr,
            level=args.log_level,
            format=log_format,
            colorize=args.color == "always" or
            (args.color == "auto" and sys.stderr.isatty() and "NO_COLOR" not in os.environ),
        )
    if args.log_file is not None:
        logger.add(
            args.log_file,
            level="DEBUG",
            encoding="utf-8",
            format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level} | {message}",
        )

    started = perf_counter()
    try:
        inputs: list[Path] = args.inputs or [Path.cwd()]
        paths = sorted(iter_input_files(inputs, use_fastwalk=args.fastwalk))
    except (ImportError, AttributeError) as exc:
        logger.error("Cannot load your fastwalk.walk_files API: {}", exc)
        return 1
    except Exception as exc:
        logger.error("File discovery failed: {}", exc)
        return 1
    if args.exclude:
        paths = [path for path in paths if not _excluded(display_path(path), args.exclude)]

    logger.info(
        "Found {} Python files; workers={}, dryrun={}, inline={}, comments={}, docstrings={}, blank_lines={}",
        len(paths),
        args.workers,
        options.dryrun,
        options.inline,
        options.comments,
        options.docstrings,
        options.blank_lines,
    )
    if args.all:
        logger.warning(
            "--all also removes shebangs, encoding comments and editor markers (commented-out code is kept).")

    def green(number: int) -> str:
        text = f"{number:,}"
        return f"\033[32m{text}\033[0m" if use_color else text

    def emit(text: str, *, end: str = "\n") -> None:
        if progress is not None:
            _rich_print(progress, text, end=end)
        else:
            print(text, end=end, flush=True)

    columns = shutil.get_terminal_size((80, 24)).columns
    width = min(max((len(display_path(path)) for path in paths), default=0), max(20, columns - 24))
    total = errors = changed = skipped = 0
    with ExitStack() as stack:
        task_id: TaskID | None = None
        if progress is not None:
            stack.enter_context(progress)
            task_id = progress.add_task("Processing", total=len(paths))
        try:
            for result in run_tasks(paths, options, args.workers):
                if result.error:
                    errors += 1
                    logger.error("{}: {}", result.name, result.error)
                elif result.skipped:
                    skipped += 1
                    logger.warning("{}: skipped, {}", result.name, result.skipped)
                else:
                    total += result.saved
                    changed += result.modified
                    logger.debug(
                        "{}: modified={}, bytes_reduced={}, seconds={:.6f}, backup={}",
                        result.name,
                        result.modified,
                        result.saved,
                        result.elapsed,
                        result.backup.name if result.backup else None,
                    )
                    if result.diff:
                        emit(colorize_diff(result.diff, enabled=use_color), end="")
                    if not args.quiet:
                        timing = f"  {result.elapsed:.4f}s" if args.time else ""
                        if progress is None:
                            emit(f"{result.name:<{width}}  {green(result.saved)}{timing}")
                        elif args.time:
                            emit(f"{result.name}{timing}")
                if progress is not None and task_id is not None:
                    progress.update(task_id, advance=1, description=result.name)
                    progress.refresh()
        except KeyboardInterrupt:
            logger.error("Interrupted")
            return 130
        except Exception as exc:
            errors += 1
            logger.error("Execution backend failed: {}", exc)

    label = ("Potential source bytes reduced"
             if options.dryrun else "Total source bytes reduced" if options.backup else "Total space freed")
    print(f"\n{label}: {green(total)} bytes")
    if options.dryrun:
        print(f"Dry run: {changed} file(s) would change; no source files or backups written.")
    if skipped:
        print(f"Skipped {skipped} oversized file(s).")
    if options.backup and not options.dryrun:
        print("Backup copies consume additional space; byte totals count source files only.")
    if args.time:
        print(f"Total elapsed: {perf_counter() - started:.4f}s")
    logger.info(
        "Finished: {} changed, {} errors, {} source bytes reduced, {:.4f}s",
        changed,
        errors,
        total,
        perf_counter() - started,
    )
    if errors:
        return 1
    return 1 if args.check and changed else 0


if __name__ == "__main__":
    mp.freeze_support()
    raise SystemExit(main())
