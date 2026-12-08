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
import time
import tokenize
import warnings
from collections.abc import Iterator, Sequence
from difflib import unified_diff
from typing import NamedTuple

from codeutils import LIBCSTStripper


SKIP_DIRS = frozenset({"__pycache__"})
SUFFIXES: tuple[str, str] = (".py", ".pyi")
PHYSICAL_LINE = re.compile(rb"[^\r\n]*(?:\r\n?|\n|\Z)")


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
            print(f"skipped directory {display(directory)}: {exc.strerror}", file=sys.stderr)
    return [Target(p, found[p]) for p in sorted(found)]


def is_string(node: ast.AST) -> bool:
    return type(node) is ast.Expr and type(node.value) is ast.Constant and type(node.value.value) is str


def normalize(tree: ast.Module) -> None:
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):
            children = getattr(node, field, None)
            if not children:
                continue
            stack.extend(children)
            if field in ("handlers", "cases"):
                continue
            if any(is_string(c) for c in children):
                kept = [c for c in children if not is_string(c)]
                if not kept:
                    kept = [ast.Pass()]
                setattr(node, field, kept)


def rewrite(source: str, tree: ast.Module, strip_all: bool) -> str:
    return LIBCSTStripper().strip(source)


def same_ast(a: object, b: object) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, ast.AST):
        return all(same_ast(getattr(a, f, None), getattr(b, f, None)) for f in a._fields)
    if isinstance(a, list):
        return len(a) == len(b) and all(map(same_ast, a, b))
    return a == b


def encoding(data: bytes) -> str:
    lines = (m.group() for m in PHYSICAL_LINE.finditer(data))
    return tokenize.detect_encoding(lambda: next(lines, b""))[0]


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


class Result(NamedTuple):
    index: int
    changed: bool = False
    removed: int = 0
    diff: str = ""
    error: str = ""


TARGETS: list[Target] = []
OPTIONS = argparse.Namespace()
COLOR_OUT = COLOR_ERR = False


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
        tree = parse(source.removeprefix("\ufeff"), name, "input")
        new = rewrite(source, tree, OPTIONS.strip_all)
        if new == source:
            return Result(index)
        if OPTIONS.strip_all:
            enc = "utf-8-sig" if raw.startswith(codecs.BOM_UTF8) else "utf-8"
        data = new.encode(enc)
        if data.decode(encoding(data)) != new:
            raise ValueError("Rewrite would change the meaning of the encoding declaration")
        normalize(tree)
        if not same_ast(tree, parse(data, name, "rewritten output")):
            raise ValueError("Rewrite would change the code")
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
    say(f"Marked {total:,} targets ({size:,} bytes) in {time.perf_counter() - started:.2f}s", "1")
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
            say(f"  {os.path.relpath(TARGETS[result.index].path)!r}: {result.error}", "31")
    verb = "Would free" if OPTIONS.dry_run else "Freed"
    summary = (
        f"{verb} {saved:,} net bytes ({saved / size if size else 0:.1%}) across "
        f"{changed:,}/{total:,} files, {len(failures)} failed, {time.perf_counter() - started:.2f}s."
    )
    if OPTIONS.dry_run:
        summary += "  [dry run: nothing written]"
    say(summary, "1")
    return int(bool(failures))


def positive_int(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return n


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Remove comments, docstrings, bare strings and blank lines.")
    parser.add_argument("paths", nargs="*", metavar="PATH", help="Python files or directories; default: .")
    parser.add_argument(
        "-a",
        "--all",
        dest="strip_all",
        action="store_true",
        help="Also strip protected comments, shebangs, and coding cookies.",
    )
    parser.add_argument("-d", "--diff", action="store_true", help="Print a unified diff.")
    parser.add_argument(
        "-n", "--dry-run", action="store_true", help="Validate without writing; combine with -d to preview."
    )
    workers = default_workers()
    parser.add_argument(
        "-j", "--workers", type=positive_int, default=workers, help=f"Worker processes (default: {workers})."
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
