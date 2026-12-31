#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: myannot.py, a Typer CLI that walks target
files and rewrites them in parallel with a code annotator, with Rich progress
reporting and Loguru logging.

PURPOSE & SCOPE
- Termux/Linux script with shebang '#!/data/data/com.termux/files/usr/bin/env
  python'. Batch-runs the Annotator (class from the external shared module
  codeutils, used as Annotator(silent=True).run(code) -> str) over files
  matched by a glob, in a process pool by default.
- Deps: typer, rich, loguru; shared modules codeutils (Annotator) and dh
  (atomic_write(path, text)).

FUNCTIONAL REQUIREMENTS
- CLI: a Typer app holding a single command 'run' (invoked directly without a
  subcommand word), configured with add_completion=False, no_args_is_help=True
  and help 'A parallel file-processing CLI built with Typer, Loguru, and
  Rich.'.
- Command 'run' parameters (Annotated typer): targets argument
  (Optional[list[Path]], default None, help 'Target file(s) or dir(s)
  (default: current directory, recursive).'); '--pattern/-p' (str, default
  '*'); '--workers/-w' (int | None, min=1, default None); '--in-flight/-b'
  (int | None, min=1, default None); '--threads' (flag, default False);
  '--verbose/-v' (flag, default False). Docstring: 'Walk target files and
  process them in parallel.'
- Flow: default targets to [Path()]; logger.info 'Scanning <targets> with
  pattern '<pattern>''; chain walk_files(target, pattern=pattern) over all
  targets into parallel_runner(func=process_file, ...); count yielded
  results; logger.success 'Completed processing <n> file(s).'.
- process_file(path: Path) -> Path: read utf-8; new = Annotator(silent=
  True).run(code); if changed, dh.atomic_write(path, new_code) and print
  '<name> updated.', else print '<name> no change'; return path (the prints
  happen inside worker processes).
- setup_logging: loguru logger.remove(), then logger.add with a sink lambda
  that prints into the rich stderr console (msg, end=''), level DEBUG when
  verbose else INFO, colorize=True.

PUBLIC INTERFACE
- T = TypeVar(name='T'); console = Console(stderr=True); app = typer.Typer
  as configured above.
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: shared glob helper, specified under ARCHITECTURE.
- setup_logging(verbose: bool = False) -> None.
- walk_files(root: Path, pattern: str = '*.py', recursive: bool = True) ->
  Iterator[Path]: a file root yields itself unchanged; otherwise yield every
  is_file() hit of _scandir_glob(root, pattern, recursive=True) (or the
  non-recursive call when recursive=False).
- parallel_runner(func: Callable[[Path], T], files: Iterable[Path],
  max_workers: int | None = None, use_threads: bool = False, max_in_flight:
  int | None = None) -> Iterator[T]: generator; workers = max_workers or
  os.cpu_count() or 4; buffer_limit = max(1, max_in_flight if given else
  workers * 2); executor = ThreadPoolExecutor when use_threads else
  ProcessPoolExecutor(max_workers=workers); submit up to buffer_limit tasks,
  then loop on concurrent.futures.wait(..., return_when=FIRST_COMPLETED):
  pop each done future, advance the progress bar, submit the next pending
  file if any, then yield future.result(); a result exception is logged with
  logger.exception('Failed processing <path>: <exc>') and swallowed; the
  progress total is refreshed as submissions grow; KeyboardInterrupt logs a
  warning 'Interrupt received (Ctrl+C). Cancelling pending tasks...',
  cancels futures, shuts the executor down (wait=False, cancel_futures=True)
  and raises typer.Exit(code=130); finally executor.shutdown(wait=True).
- process_file(path: Path) -> Path (above); run(...) -> None (the command).
- __main__ guard: app().

ARCHITECTURE & ALGORITHMS
- Bounded in-flight scheduling: at most buffer_limit tasks submitted at once,
  giving backpressure over huge trees; results yield in completion order.
- Rich Progress on the stderr console with columns SpinnerColumn,
  TextColumn(text_format='[bold blue]{task.description}'), BarColumn,
  MofNCompleteColumn, TaskProgressColumn, TimeElapsedColumn; task description
  'Processing files', total initially None.
- _scandir_glob reproduces Path.glob()/Path.rglob() semantics exactly ('*',
  '?', '[...]', whole-component '**'; dotfiles matched; '**' never descends
  into symlinked directories) but walks with os.scandir so entries are
  classified without extra stat() calls; OSError per entry or directory is
  swallowed; a non-directory root yields nothing. Validation: leading '/' ->
  NotImplementedError('Non-relative patterns are unsupported'); empty
  pattern in non-recursive mode -> ValueError(f'Unacceptable pattern:
  {pattern!r}'); '**' inside a larger component -> ValueError("Invalid
  pattern: '**' can only be an entire path component"). Split on '/' dropping
  empty and '.' parts; trailing '/' appends an empty part; recursive=True
  prepends '**'; matchers are re.compile(translate(part)).match cached per
  distinct component (excluding '', '**', '..'; '..' recurses into
  directory/'..'); iter_dirs() yields a directory then its subdirectories
  depth-first (children from os.scandir with is_dir(follow_symlinks=False));
  select() descends one component at a time, matching directories only when
  components remain, deduping double-'**' results via a seen set.

EDGE CASES & ERROR HANDLING
- A file whose processing raises is logged and skipped; the run continues.
- Unchanged files are not written; writes are atomic (dh.atomic_write).
- Ctrl+C cancels pending tasks and exits with code 130.

NON-FUNCTIONAL
- Process-based parallelism by default; --threads switches to threads;
  --workers caps pool size; --in-flight caps queued submissions. All progress
  and logging goes to stderr."""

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
