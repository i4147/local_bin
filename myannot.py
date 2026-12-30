#!/data/data/com.termux/files/usr/bin/env python
"""
A parallel file-processing CLI built with Typer, Loguru, and Rich.

Created on: 2026-12-14

"""

from __future__ import annotations
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, ThreadPoolExecutor, wait
from fnmatch import translate
from itertools import chain, islice
import os
from pathlib import Path
import re
from typing import TYPE_CHECKING, Annotated, Optional, TypeVar

from codeutils import Annotator
from dh import atomic_write
from rich.console import Console
import typer


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator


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


T = TypeVar(name="T")
console = Console(stderr=True)

app = typer.Typer(
    help="A parallel file-processing CLI built with Typer, Loguru, and Rich.",
    add_completion=False,
    no_args_is_help=True,
)


def setup_logging(verbose: bool = False) -> None:
    from loguru import logger

    logger.remove()
    level: Literal["DEBUG", "INFO"] = "DEBUG" if verbose else "INFO"
    logger.add(sink=lambda msg: console.print(msg, end=""), level=level, colorize=True)


def walk_files(root: Path, pattern: str = "*.py", recursive: bool = True) -> Iterator[Path]:
    if root.is_file():
        yield root
        return
    walker: Generator[Path, None, None] = (
        _scandir_glob(root, pattern, recursive=True) if recursive else _scandir_glob(root, pattern)
    )
    for path in walker:
        if path.is_file():
            yield path


def parallel_runner(
    func: Callable[[Path], T],
    files: Iterable[Path],
    max_workers: int | None = None,
    use_threads: bool = False,
    max_in_flight: int | None = None,
) -> Iterator[T]:
    from loguru import logger
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        Progress,
        SpinnerColumn,
        TaskProgressColumn,
        TextColumn,
        TimeElapsedColumn,
    )

    workers: int = max_workers or os.cpu_count() or 4
    buffer_limit: int = max(1, max_in_flight if max_in_flight is not None else workers * 2)
    executor_cls = ThreadPoolExecutor if use_threads else ProcessPoolExecutor
    file_iter: Iterator[Path] = iter(files)

    progress = Progress(
        SpinnerColumn(),
        TextColumn(text_format="[bold blue]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TaskProgressColumn(),
        TimeElapsedColumn(),
        console=console,
    )

    executor: ThreadPoolExecutor | ProcessPoolExecutor = executor_cls(max_workers=workers)
    in_flight: dict[Future[T], Path] = {}

    try:
        with progress:
            task_id: TaskID = progress.add_task("Processing files", total=None)
            submitted = 0

            for path in islice(file_iter, buffer_limit):
                in_flight[executor.submit(func, path)] = path
                submitted += 1

            while in_flight:
                done, _ = wait(fs=in_flight.keys(), return_when=FIRST_COMPLETED)
                for future in done:
                    path: Path = in_flight.pop(future)
                    progress.advance(task_id)
                    next_file: Path | None = next(file_iter, None)
                    if next_file is not None:
                        in_flight[executor.submit(func, next_file)] = next_file
                        submitted += 1
                    try:
                        yield future.result()
                    except Exception as exc:
                        logger.exception(f"Failed processing {path}: {exc}")
                if len(in_flight) < buffer_limit:
                    progress.update(task_id, total=submitted)

    except KeyboardInterrupt:
        logger.warning("Interrupt received (Ctrl+C). Cancelling pending tasks...")
        for future in in_flight:
            future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)
        raise typer.Exit(code=130)
    finally:
        executor.shutdown(wait=True)


def process_file(path: Path) -> Path:
    from loguru import logger

    logger.debug(f"Processing {path}")
    code: str = path.read_text(encoding="utf-8")
    new_code = Annotator(silent=True).run(code)
    if new_code != code:
        atomic_write(path, new_code)
        print(f"{path.name} updated.")
    else:
        print(f"{path.name} no change")
    return path


@app.command()
def run(
    targets: Annotated[
        Optional[list[Path]], typer.Argument(help="Target file(s) or dir(s) (default: current directory, recursive).")
    ] = None,
    pattern: Annotated[str, typer.Option("--pattern", "-p")] = "*",
    workers: Annotated[int | None, typer.Option("--workers", "-w", min=1)] = None,
    in_flight: Annotated[int | None, typer.Option("--in-flight", "-b", min=1)] = None,
    threads: Annotated[bool, typer.Option("--threads")] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    """Walk target files and process them in parallel."""
    from loguru import logger

    setup_logging(verbose)
    if not targets:
        targets = [Path()]
    logger.info(f"Scanning {targets} with pattern '{pattern}'")
    results: Iterator[Path] = parallel_runner(
        func=process_file,
        files=chain.from_iterable(walk_files(root=target, pattern=pattern) for target in targets),
        max_workers=workers,
        use_threads=threads,
        max_in_flight=in_flight,
    )
    n = 0
    for _ in results:
        n += 1
    logger.success(f"Completed processing {n} file(s).")


if __name__ == "__main__":
    app()
