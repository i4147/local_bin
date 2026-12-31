#!/data/data/com.termux/files/usr/bin/env python


from __future__ import annotations
import argparse
from dataclasses import dataclass, field
from fnmatch import translate
from itertools import islice
import os
from pathlib import Path
import re
import sys
import time
from typing import TYPE_CHECKING, Final, Any
import zlib

from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Generator, Iterator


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


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

DEFAULT_BATCH_SIZE: Final[int] = 2000
DEFAULT_UPDATE_INTERVAL: Final[float] = 5.0


@dataclass
class CrackResult:
    success: bool = False
    password: str | None = None
    tested_count: int = 0
    start_time: float = field(default_factory=time.time)
    end_time: float | None = None

    @property
    def elapsed(self) -> float:

        end = self.end_time or time.time()
        return end - self.start_time

    @property
    def pps(self) -> float:
        return self.tested_count / self.elapsed if self.elapsed > 0 else 0.0


def format_duration(seconds: float) -> str:
    hours, remainder = divmod(int(seconds), 3600)
    minutes, secs = divmod(remainder, 60)
    if hours > 0:
        return f"{hours}h {minutes}m {secs}s"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def check_password_batch(zip_path: Path, passwords: list[str]) -> tuple[str | None, int]:

    import zipfile

    tested: int = 0
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for pwd in passwords:
                tested += 1
                try:
                    first_file = zf.filelist[0].filename
                    with zf.open(first_file, pwd=pwd.encode()) as f:
                        f.read(1)
                    return (pwd, tested)
                except (RuntimeError, zipfile.BadZipFile, zlib.error):
                    continue
    except Exception:
        pass
    return (None, tested)


def get_wordlist_batches(path: Path, batch_size: int) -> Generator[list[str], None, None]:

    with path.open("r", encoding="utf-8", errors="ignore") as f:
        while True:
            batch: list[Any] = [line.strip() for line in islice(f, batch_size) if line.strip()]
            if not batch:
                break
            yield batch


def count_lines(path: Path) -> int:
    count: int = 0
    with path.open("rb") as f:
        for _line in f:
            count += 1
    return count


def brute_force_zip(
    zip_path: Path,
    wordlist_path: Path,
    num_processes: int | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    update_interval: float = DEFAULT_UPDATE_INTERVAL,
) -> CrackResult:

    import multiprocessing
    import zipfile

    if not zip_path.exists():
        print(f"❌ Error: Zip file not found: {zip_path}")
        return CrackResult()
    if not wordlist_path.exists():
        print(f"❌ Error: Wordlist not found: {wordlist_path}")
        return CrackResult()
    try:
        with zipfile.ZipFile(zip_path) as zf:
            if not any(info.flag_bits & 1 for info in zf.infolist()):
                print("⚠️  Warning: Zip file does not appear to be password protected.")
    except zipfile.BadZipFile:
        print("❌ Error: Invalid zip file.")
        return CrackResult()
    num_processes = num_processes or multiprocessing.cpu_count()
    print(f"🔍 Counting passwords in {wordlist_path.name}...")
    total_passwords: int = count_lines(wordlist_path)
    print(f"📊 Total passwords to test: {total_passwords:,}")
    print(f"🚀 Starting attack with {num_processes} processes...")
    print(f"{'=' * 40}")
    result: CrackResult = CrackResult(start_time=time.time())
    last_update = result.start_time
    try:
        with multiprocessing.Pool(processes=num_processes) as pool:
            batches = get_wordlist_batches(wordlist_path, batch_size)
            worker_args = ((zip_path, batch) for batch in batches)
            for found_pwd, tested_in_batch in pool.starmap(check_password_batch, worker_args):
                result.tested_count += tested_in_batch
                current_time = time.time()
                if found_pwd:
                    result.success = True
                    result.password = found_pwd
                    result.end_time = current_time
                    pool.terminate()
                    break
                if current_time - last_update >= update_interval:
                    progress = result.tested_count / total_passwords * 40 if total_passwords > 0 else 0
                    elapsed = current_time - result.start_time
                    pps = result.tested_count / elapsed if elapsed > 0 else 0
                    print(
                        f"Progress: {progress:6.2f}% | Tested: {result.tested_count:10,} | Speed: {pps:8.1f} p/s | Elapsed: {format_duration(elapsed)}",
                        end="\r",
                    )
                    last_update = current_time
    except KeyboardInterrupt:
        print("\n\n⚠️  Interrupted by user.")
        result.end_time = time.time()
    except Exception as e:
        print(f"\n\n❌ Unexpected error: {e}")
        result.end_time = time.time()
    finally:
        if not result.end_time:
            result.end_time = time.time()
    print("\n" + "=" * 40)
    if result.success:
        print(f"✅ SUCCESS! Password found: {result.password}")
    else:
        print("❌ FAILED. Password not found in wordlist.")
    print(f"⏱️  Total time: {format_duration(result.elapsed)}")
    print(f"🔢 Total tested: {result.tested_count:,}")
    print(f"⚡ Average speed: {result.pps:.1f} passwords/second")
    print("-" * 40)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Optimized Zip Brute-Forcer for Python 3.11+")
    parser.add_argument(
        "zip_file",
        nargs="*",
        type=Path,
        help="Path(s) to the protected zip file(s); directories are scanned recursively (default: current directory)",
    )
    parser.add_argument(
        "-w", "--wordlist", type=Path, default=Path("wordlist.txt"), help="Path to the password wordlist"
    )
    parser.add_argument(
        "-p", "--processes", type=int, default=None, help="Number of parallel processes (default: CPU count)"
    )
    parser.add_argument("-b", "--batch-size", type=int, default=DEFAULT_BATCH_SIZE, help="Passwords per worker batch")
    parser.add_argument(
        "-i", "--interval", type=float, default=DEFAULT_UPDATE_INTERVAL, help="Status update interval in seconds"
    )
    return parser


def collect_zip_files(paths: list[Path]) -> list[Path]:
    """Collect zip files from the given paths (directories are walked recursively)."""
    out: list[Path] = []
    seen: set[Path] = set()
    for path in paths:
        if path.is_dir():
            candidates: list[Path] = sorted(_scandir_glob(path, "*.zip", recursive=True))
        elif path.is_file():
            candidates = [path]
        else:
            print(f"warning: path not found: {path}", file=sys.stderr)
            continue
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved not in seen:
                seen.add(resolved)
                out.append(candidate)
    return out


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    zip_files = collect_zip_files(list(args.zip_file) if args.zip_file else [Path()])
    if not zip_files:
        print("No zip files found.")
        return 1
    exit_code = 0
    for zip_path in zip_files:
        try:
            result: CrackResult = brute_force_zip(
                zip_path,
                args.wordlist,
                num_processes=args.processes,
                batch_size=args.batch_size,
                update_interval=args.interval,
            )
            if not result.success:
                exit_code = 1
        except Exception as e:
            print(f"Fatal error: {e}")
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
