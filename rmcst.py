#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import argparse
import io
import multiprocessing as mp
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import libcst as cst
from dh import atomic_write, MAX_WORKERS, SKIP_DIRS

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

DEFAULT_CHUNKSIZE: int = 4


class InlineCommentRemover(cst.CSTTransformer):
    """Remove trailing inline comments while preserving standalone comments."""

    def __init__(self) -> None:
        super().__init__()
        self.comments_removed: int = 0

    def leave_TrailingWhitespace(
        self,
        original_node: cst.TrailingWhitespace,
        updated_node: cst.TrailingWhitespace,
    ) -> cst.TrailingWhitespace:
        if updated_node.comment is None:
            return updated_node
        self.comments_removed += 1
        return updated_node.with_changes(
            whitespace=cst.SimpleWhitespace(""),
            comment=None,
        )


def _detect_encoding(source_bytes: bytes) -> str:
    """Detect Python source encoding using libcst's byte-order-mark / coding-cookie handling."""
    dummy_module = cst.parse_module(b"")
    _ = dummy_module
    # libcst.parse_module accepts bytes directly and handles UTF-8 / PEP 263 encodings.
    # For re-encoding on atomic_write, inspect a leading coding declaration via libcst.
    for line in io.BytesIO(source_bytes).read(256).splitlines()[:2]:
        try:
            text = line.decode("ascii", errors="ignore")
        except UnicodeError:
            continue
        if "coding:" in text or "coding=" in text:
            for marker in ("coding:", "coding="):
                if marker in text:
                    enc = text.split(marker, 1)[1].strip().split()[0].strip("\"'")
                    if enc:
                        return enc
    return "utf-8"


def process_file(
    task: tuple[Path, bool, bool],
) -> tuple[Path, int, str | None]:
    """Process a single Python file and optionally write changes back to disk."""
    path, dry_run, check_only = task
    try:
        source_bytes = path.read_bytes()
    except OSError as exc:
        return path, 0, f"read error: {exc}"

    try:
        module = cst.parse_module(source_bytes)
    except cst.ParserSyntaxError as exc:
        return path, 0, f"libcst parse error: {exc}"
    except Exception as exc:
        return path, 0, f"parse error: {type(exc).__name__}: {exc}"

    transformer = InlineCommentRemover()
    try:
        new_module = module.visit(transformer)
    except Exception as exc:
        return path, 0, f"transform error: {type(exc).__name__}: {exc}"

    if transformer.comments_removed == 0:
        return path, 0, None

    new_source = new_module.code
    try:
        cst.parse_module(new_source)
    except cst.ParserSyntaxError as exc:
        return path, 0, f"post-transform validation failed: {exc}"

    if dry_run or check_only:
        return path, transformer.comments_removed, None

    encoding = _detect_encoding(source_bytes)
    try:
        encoded = new_source.encode(encoding)
    except LookupError:
        encoded = new_source.encode("utf-8")
    except UnicodeEncodeError as exc:
        return path, 0, f"encode error ({encoding}): {exc}"

    try:
        atomic_write(path, encoded)
    except OSError as exc:
        return path, 0, f"write error: {exc}"

    return path, transformer.comments_removed, None


def iter_python_files(roots: Iterable[Path]) -> Iterator[Path]:
    """Yield unique `.py` files under `roots`, skipping `SKIP_DIRS`."""
    seen: set[Path] = set()

    def _on_error(exc: OSError) -> None:
        print(f"warning: {exc}", file=sys.stderr)

    for root in roots:
        try:
            if root.is_file():
                if root.suffix == ".py":
                    key = root.resolve()
                    if key not in seen:
                        seen.add(key)
                        yield root
            elif root.is_dir():
                for dirpath, dirnames, filenames in root.walk(on_error=_on_error):
                    dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
                    for name in filenames:
                        if not name.endswith(".py"):
                            continue
                        candidate = dirpath / name
                        try:
                            key = candidate.resolve()
                        except OSError:
                            continue
                        if key in seen:
                            continue
                        seen.add(key)
                        yield candidate
            else:
                print(f"warning: skipping non-existent path: {root}", file=sys.stderr)
        except OSError as exc:
            print(f"warning: cannot access {root}: {exc}", file=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog="strip_inline_comments",
        description=(
            "Remove inline (trailing) comments from Python files using libcst. Standalone comments are preserved."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        metavar="PATH",
        help="Files or directories to process. Defaults to the current directory, walked recursively.",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Report inline comments that would be removed without modifying files.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit with status 1 if any inline comments are found, without modifying files.",
    )
    parser.add_argument(
        "-j",
        "--workers",
        type=int,
        default=MAX_WORKERS,
        help=f"Number of worker processes (default: {MAX_WORKERS}).",
    )
    parser.add_argument(
        "--chunksize",
        type=int,
        default=DEFAULT_CHUNKSIZE,
        help=f"Task chunk size passed to worker pool (default: {DEFAULT_CHUNKSIZE}).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the inline comment removal CLI."""
    args = build_parser().parse_args(argv)
    roots: list[Path] = args.paths or [Path.cwd()]
    workers = max(1, args.workers)
    chunksize = max(1, args.chunksize)
    dry_run = bool(args.dry_run)
    check_only = bool(args.check)

    tasks = [(path, dry_run, check_only) for path in iter_python_files(roots)]

    total_files = 0
    changed_files = 0
    total_removed = 0
    error_count = 0

    if workers == 1:
        results = map(process_file, tasks)
        for path, removed, error in results:
            total_files += 1
            if error is not None:
                error_count += 1
                print(f"ERROR  {path}: {error}", file=sys.stderr)
            elif removed > 0:
                changed_files += 1
                total_removed += removed
                verb = "would remove" if (dry_run or check_only) else "removed"
                print(f"{path}: {verb} {removed} inline comment(s)")
    else:
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=workers) as pool:
            results = pool.imap_unordered(
                process_file,
                tasks,
                chunksize=chunksize,
            )
            for path, removed, error in results:
                total_files += 1
                if error is not None:
                    error_count += 1
                    print(f"ERROR  {path}: {error}", file=sys.stderr)
                elif removed > 0:
                    changed_files += 1
                    total_removed += removed
                    verb = "would remove" if (dry_run or check_only) else "removed"
                    print(f"{path}: {verb} {removed} inline comment(s)")

    if total_files == 0:
        print("No Python files found.", file=sys.stderr)
        return 1

    action_label = "would be removed" if (dry_run or check_only) else "removed"
    summary = (
        f"\nProcessed {total_files} file(s): "
        f"{changed_files} {'would change' if (dry_run or check_only) else 'changed'}, "
        f"{total_removed} inline comment(s) {action_label}, "
        f"{error_count} error(s)."
    )
    print(summary, file=sys.stderr if error_count else sys.stdout)
    if error_count:
        return 2
    if check_only and total_removed > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
