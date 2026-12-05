#!/data/data/com.termux/files/usr/bin/env python
import argparse
import ast
import codecs
import errno
import gc
import io
import multiprocessing as mp
import os
import re
import signal
import stat
import sys
import tempfile
import textwrap
import time
import token
import tokenize
import warnings
from collections.abc import Iterator, Sequence
from difflib import unified_diff
from typing import NamedTuple

try:
    import libcst as cst
    from libcst.metadata import MetadataWrapper, PositionProvider
except ImportError as exc:
    raise SystemExit(f"Missing dependency '{exc.name}'. Install: python -m pip install libcst") from exc
SKIP_DIRS = frozenset({"__pycache__"})
SUFFIXES: tuple[str, str] = (".py", ".pyi")
COOKIE = re.compile(r"^#.*?coding[:=][ \t]*[-\w.]+", re.ASCII)
KEEP = re.compile(
    r"^#\s*(?:editor |fmt\s*:|(?:end)?region\b|%%|</?editor-fold\b)",
    re.IGNORECASE,
)
PHYSICAL_LINE = re.compile(rb"[^\r\n]*(?:\r\n?|\n|\Z)")
_STARTS = frozenset(getattr(token, n) for n in ("FSTRING_START", "TSTRING_START") if hasattr(token, n))
_ENDS = frozenset(getattr(token, n) for n in ("FSTRING_END", "TSTRING_END") if hasattr(token, n))
# ---------------------------------------------------------------------------
# Commented-out-code detection (always preserved)
# ---------------------------------------------------------------------------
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
)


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
    for token_ in tokenize.generate_tokens(io.StringIO(source).readline):
        if token_.type != tokenize.COMMENT:
            continue
        row, col = token_.start
        text = _comment_text(token_.string)
        if token_.line[:col].strip():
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


# ---------------------------------------------------------------------------
# LibCST transformers
# ---------------------------------------------------------------------------
class _CommentStripper(cst.CSTTransformer):
    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, *, strip_all: bool, protected: frozenset[int]) -> None:
        super().__init__()
        self._strip_all = strip_all
        self._protected = protected

    def _removable(self, comment: cst.Comment, *, own_line: bool) -> bool:
        position = self.get_metadata(PositionProvider, comment, None)
        if position is None:
            return False
        line = position.start.line
        if line in self._protected:
            return False
        if self._strip_all:
            return True
        text = comment.value
        if line == 1 and text.startswith("#!"):
            return False
        if own_line and line <= 2 and COOKIE.match(text):
            return False
        if KEEP.match(text):
            return False
        return True

    def leave_EmptyLine(
        self, original_node: cst.EmptyLine, updated_node: cst.EmptyLine
    ) -> cst.EmptyLine | cst.RemovalSentinel:
        comment = original_node.comment
        if comment is None:
            return updated_node
        if self._removable(comment, own_line=True):
            return cst.RemoveFromParent()
        return updated_node

    def leave_TrailingWhitespace(
        self,
        original_node: cst.TrailingWhitespace,
        updated_node: cst.TrailingWhitespace,
    ) -> cst.TrailingWhitespace:
        comment = original_node.comment
        if comment is not None and self._removable(comment, own_line=False):
            return updated_node.with_changes(comment=None, whitespace=cst.SimpleWhitespace(""))
        return updated_node


class _StringStripper(cst.CSTTransformer):
    """Remove string-expression statements (docstrings and bare strings)."""

    @staticmethod
    def _is_string_expr(small: cst.BaseSmallStatement) -> bool:
        if not isinstance(small, cst.Expr):
            return False
        if not isinstance(small.value, (cst.SimpleString, cst.ConcatenatedString)):
            return False
        return isinstance(small.value.evaluated_value, str)

    @classmethod
    def _filter_smalls(cls, smalls: Sequence[cst.BaseSmallStatement]) -> tuple[list[cst.BaseSmallStatement], bool]:
        out: list[cst.BaseSmallStatement] = []
        changed = False
        for small in smalls:
            if cls._is_string_expr(small):
                changed = True
                continue
            out.append(small)
        if changed and out:
            out[-1] = out[-1].with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
        return out, changed

    @classmethod
    def _filter_body(cls, body: Sequence[cst.BaseStatement]) -> tuple[list[cst.BaseStatement], list[cst.EmptyLine]]:
        out: list[cst.BaseStatement] = []
        pending: list[cst.EmptyLine] = []
        for stmt in body:
            if isinstance(stmt, cst.SimpleStatementLine):
                smalls, changed = cls._filter_smalls(stmt.body)
                if changed:
                    if not smalls:
                        pending.extend(stmt.leading_lines)
                        continue
                    stmt = stmt.with_changes(body=smalls)
                if pending:
                    stmt = stmt.with_changes(leading_lines=[*pending, *stmt.leading_lines])
                    pending = []
                out.append(stmt)
            else:
                if pending:
                    stmt = stmt.with_changes(leading_lines=[*pending, *stmt.leading_lines])
                    pending = []
                out.append(stmt)
        return out, pending

    def leave_IndentedBlock(
        self, original_node: cst.IndentedBlock, updated_node: cst.IndentedBlock
    ) -> cst.IndentedBlock:
        body, pending = self._filter_body(updated_node.body)
        if not body:
            body = [cst.SimpleStatementLine(body=[cst.Pass()], leading_lines=pending)]
            pending = []
        return updated_node.with_changes(body=body, footer=[*pending, *updated_node.footer])

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        body, pending = self._filter_body(updated_node.body)
        return updated_node.with_changes(body=body, footer=[*pending, *updated_node.footer])

    def leave_SimpleStatementSuite(
        self,
        original_node: cst.SimpleStatementSuite,
        updated_node: cst.SimpleStatementSuite,
    ) -> cst.SimpleStatementSuite:
        smalls, changed = self._filter_smalls(updated_node.body)
        if not changed:
            return updated_node
        return updated_node.with_changes(body=smalls or [cst.Pass()])


# ---------------------------------------------------------------------------
# Blank-line removal (line based, but only after LibCST transform)
# ---------------------------------------------------------------------------
_COOKIE_RE_BYTES = re.compile(rb"coding[:=]\s*[-\w.]+")


def remove_blank_lines(source: str) -> str:
    """Remove blank lines outside strings and line continuations."""
    protected: set[int] = set()
    for token_ in tokenize.generate_tokens(io.StringIO(source).readline):
        if token_.start[0] != token_.end[0]:
            protected.update(range(token_.start[0], token_.end[0] + 1))
    lines = io.StringIO(source).readlines()
    for row, line in enumerate(lines, 1):
        if line.rstrip("\r\n").endswith("\\"):
            protected.add(row + 1)
        if row <= 2 and _COOKIE_RE_BYTES.search(line.encode("utf-8")):
            protected.update(range(1, row + 1))
    result = "".join(line for row, line in enumerate(lines, 1) if row in protected or line.strip(" \t\f\r\n"))
    before = ast.dump(ast.parse(source), include_attributes=False)
    after = ast.dump(ast.parse(result), include_attributes=False)
    if before != after:
        msg = "Blank-line removal would change the AST; not written"
        raise ValueError(msg)
    return result


def strip_source(source: str, options: argparse.Namespace) -> str:
    """Strip comments, string statements, and blank lines using LibCST."""
    ast.parse(source)
    module = cst.parse_module(source)
    if not options.preserve:
        try:
            protected = scan_commented_code(source, own_line=True)
        except Exception:
            protected = frozenset()
        comment_stripper = _CommentStripper(strip_all=options.strip_all, protected=protected)
        module = MetadataWrapper(module, unsafe_skip_copy=True).visit(comment_stripper)
    module = module.visit(_StringStripper())
    result = module.code
    result = remove_blank_lines(result)
    ast.parse(result)
    return result


# ---------------------------------------------------------------------------
# File processing / discovery
# ---------------------------------------------------------------------------
def default_workers() -> int:
    try:
        cpus = len(os.sched_getaffinity(0))
    except AttributeError:
        cpus = os.cpu_count() or 4
    return max(1, min(8, cpus))


def display(path: str) -> str:
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in os.path.basename(path))


class Target(NamedTuple):
    path: str
    size: int


def has_python_shebang(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            if f.read(2) != b"#!":
                return False
            return b"python" in f.readline(254).lower()
    except OSError:
        return False


def discover(roots: Sequence[str]) -> list[Target]:
    found: dict[str, int] = {}
    seen: set[str] = set()
    stack: list[str] = []
    for path in roots:
        if os.path.isdir(path):
            stack.append(path)
        elif os.path.isfile(path) and (path.lower().endswith(SUFFIXES) or not os.path.splitext(path)[1]):
            found[path] = os.path.getsize(path)
        else:
            raise ValueError(f"Not a Python source file or directory: {display(path)}")
    while stack:
        directory = stack.pop()
        if directory in seen:
            continue
        seen.add(directory)
        try:
            with os.scandir(directory) as entries:
                for e in entries:
                    name = e.name
                    if e.is_dir(follow_symlinks=False):
                        if name[0] != "." and name not in SKIP_DIRS:
                            stack.append(e.path)
                        continue
                    dot = name.rfind(".")
                    if dot > 0 and not name.lower().endswith(SUFFIXES):
                        continue
                    if e.is_file(follow_symlinks=False) and (dot > 0 or has_python_shebang(e.path)):
                        found[e.path] = e.stat(follow_symlinks=False).st_size
        except OSError as exc:
            print(
                f"skipped directory {display(directory)}: {exc.strerror}",
                file=sys.stderr,
            )
    return [Target(p, found[p]) for p in sorted(found)]


# ---------------------------------------------------------------------------
# Validation / atomic replacement
# ---------------------------------------------------------------------------
class InvalidPython(ValueError):
    pass


def parse(code: str | bytes, name: str, stage: str) -> ast.Module:
    try:
        tree = compile(code, name, "exec", ast.PyCF_ONLY_AST, dont_inherit=True)
        compile(tree, name, "exec", dont_inherit=True, optimize=0)
    except SyntaxError as exc:
        where = f" at line {exc.lineno}" if exc.lineno else ""
        raise InvalidPython(f"Invalid {stage}{where}: {exc.msg}") from exc
    except (ValueError, LookupError, OverflowError, RecursionError, MemoryError) as exc:
        raise InvalidPython(f"Cannot validate {stage}: {type(exc).__name__}: {exc}") from exc
    return tree


def encoding(data: bytes) -> str:
    lines = (m.group() for m in PHYSICAL_LINE.finditer(data))
    return tokenize.detect_encoding(lambda: next(lines, b""))[0]


def signature(s: os.stat_result) -> tuple[int, ...]:
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def replace_file(path: str, data: bytes, before: os.stat_result) -> None:
    if before.st_nlink > 1:
        raise OSError("Refusing to break hard links; edit this file separately")
    if not os.access(path, os.W_OK):
        raise PermissionError("File is not writable")
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".pystrip-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            os.chmod(tmp, stat.S_IMODE(before.st_mode))
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.ENOTSUP):
                raise
        if signature(os.lstat(path)) != signature(before):
            raise OSError("File changed during processing; refusing to overwrite it")
        os.replace(tmp, path)
        tmp = ""
    finally:
        if tmp:
            os.unlink(tmp)


# ---------------------------------------------------------------------------
# Diff / result / worker
# ---------------------------------------------------------------------------
class Result(NamedTuple):
    index: int
    changed: bool = False
    removed: int = 0
    diff: str = ""
    error: str = ""


TARGETS: list[Target] = []
OPTIONS = argparse.Namespace()
COLOR_OUT = COLOR_ERR = False


def patch(before: str, after: str, name: str) -> str:
    old, new = (io.StringIO(s, newline="").readlines() for s in (before, after))
    out: list[str] = []
    for i, line in enumerate(unified_diff(old, new, fromfile=name, tofile=name)):
        body = line.rstrip("\r\n")
        color = "1" if i < 2 else {"@": "1;36", "+": "32", "-": "31"}.get(body[:1], "")
        out.append(paint(body, color, COLOR_OUT) + "\n")
        if body == line:
            out.append("\\ No newline at end of file\n")
    return "".join(out)


def process(index: int) -> Result:
    path = TARGETS[index].path
    try:
        with open(path, "rb") as f:
            before = os.fstat(f.fileno())
            raw = f.read()
        if not raw:
            return Result(index)
        name = display(path)
        enc = encoding(raw)
        source = raw.decode(enc)
        parse(raw, name, "input")
        new = strip_source(source, OPTIONS)
        if new == source:
            return Result(index)
        if OPTIONS.strip_all:
            enc = "utf-8-sig" if raw.startswith(codecs.BOM_UTF8) else "utf-8"
        data = new.encode(enc)
        if data.decode(encoding(data)) != new:
            raise ValueError("Rewrite would change the meaning of the encoding declaration")
        parse(data, name, "rewritten output")
        diff = patch(source, new, name) if OPTIONS.diff else ""
        if not OPTIONS.dry_run:
            replace_file(path, data, before)
        return Result(index, True, len(raw) - len(data), diff)
    except InvalidPython as exc:
        return Result(index, error=str(exc))
    except Exception as exc:
        message = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        return Result(index, error=f"{type(exc).__name__}: {message}")


def paint(text: str, code: str, enabled: bool) -> str:
    return f"\x1b[{code}m{text}\x1b[0m" if enabled and code else text


def say(text: str, code: str = "") -> None:
    sys.stderr.write(paint(text, code, COLOR_ERR) + "\n")


def row(done: int, total: int, result: Result, width: int) -> None:
    digits = len(str(total))
    counter = f"[{done:>{digits}}/{total}]"
    value = f"{result.removed:,}"
    room = max(8, width - len(counter) - 13)
    name = display(TARGETS[result.index].path)
    if len(name) > room:
        name = name[: room - 1] + "…"
    say(
        f"{paint(counter, '2', COLOR_ERR)} {name:<{room}} "
        f"{paint(f'{value:>10}', '32' if result.removed else '2', COLOR_ERR)}"
    )


def results(workers: int) -> Iterator[Result]:
    total = len(TARGETS)
    count = min(total, workers)
    if total < 4 or count < 2 or "fork" not in mp.get_all_start_methods():
        yield from map(process, range(total))
        return
    order = sorted(range(total), key=lambda i: TARGETS[i].size, reverse=True)
    chunk = max(1, min(16, total // (count * 8)))
    sys.stdout.flush()
    sys.stderr.flush()
    gc.freeze()
    with mp.get_context("fork").Pool(count, signal.signal, (signal.SIGINT, signal.SIG_IGN)) as pool:
        yield from pool.imap_unordered(process, order, chunksize=chunk)
        pool.close()
        pool.join()


def run(roots: Sequence[str]) -> int:
    started = time.perf_counter()
    TARGETS[:] = discover(roots)
    total = len(TARGETS)
    if not total:
        say("No Python files found.", "33")
        return 0
    size = sum(t.size for t in TARGETS)
    say(
        f"Marked {total:,} targets ({size:,} bytes) in {time.perf_counter() - started:.2f}s",
        "1",
    )
    changed = saved = 0
    failures: list[Result] = []
    try:
        width = os.get_terminal_size(sys.stderr.fileno()).columns
    except OSError:
        width = 80
    for done, result in enumerate(results(OPTIONS.workers), 1):
        row(done, total, result, width)
        if result.error:
            failures.append(result)
            continue
        changed += result.changed
        saved += result.removed
        if result.diff:
            sys.stdout.write(result.diff)
            sys.stdout.flush()
    if failures:
        say(f"\n{len(failures)} not written:", "1;31")
        for result in sorted(failures):
            say(
                f"  {os.path.relpath(TARGETS[result.index].path)!r}: {result.error}",
                "31",
            )
    verb = "Would free" if OPTIONS.dry_run else "Freed"
    summary = (
        f"{verb} {saved:,} net bytes ({saved / size if size else 0:.1%}) across "
        f"{changed:,}/{total:,} files, {len(failures)} failed, "
        f"{time.perf_counter() - started:.2f}s."
    )
    if OPTIONS.dry_run:
        summary += "  [dry run: nothing written]"
    say(summary, "1")
    return int(bool(failures))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def positive_int(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return n


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Remove comments, docstrings, bare strings and blank lines using LibCST. "
            "Commented-out code is always preserved."
        )
    )
    parser.add_argument(
        "paths",
        nargs="*",
        metavar="PATH",
        help="Python files or directories; default: .",
    )
    parser.add_argument(
        "-a",
        "--all",
        dest="strip_all",
        action="store_true",
        help=("Also strip protected comments, shebangs, and coding cookies; commented-out code is always preserved."),
    )
    parser.add_argument(
        "--preserve",
        action="store_true",
        help="Preserve comments (commented-out code is always preserved).",
    )
    parser.add_argument("-d", "--diff", action="store_true", help="Print a unified diff.")
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Validate without writing; combine with -d to preview.",
    )
    workers = default_workers()
    parser.add_argument(
        "-j",
        "--workers",
        type=positive_int,
        default=workers,
        help=f"Worker processes (default: {workers}).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    global OPTIONS, COLOR_OUT, COLOR_ERR
    OPTIONS = build_parser().parse_args(argv)
    plain = "NO_COLOR" in os.environ
    COLOR_OUT = not plain and sys.stdout.isatty()
    COLOR_ERR = not plain and sys.stderr.isatty()
    warnings.simplefilter("ignore", SyntaxWarning)
    try:
        return run(sorted({os.path.realpath(p, strict=True) for p in OPTIONS.paths or ["."]}))
    except KeyboardInterrupt:
        say("Interrupted.", "1;33")
        return 130
    except (OSError, ValueError) as exc:
        say(str(exc), "1;31")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
