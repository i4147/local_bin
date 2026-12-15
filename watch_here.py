#!/data/data/com.termux/files/usr/bin/env python
"""
Recursive file watcher: copy changed/created files to ~/tmp/tgz
while preserving relative directory structure.

Uses watchfiles if available, otherwise falls back to watchdog.
"""

from __future__ import annotations

import argparse
import logging
import shutil
import signal
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Set

# ---------------------------------------------------------------------------
# Optional backends
# ---------------------------------------------------------------------------

HAS_WATCHFILES: bool = False
HAS_WATCHDOG: bool = False

try:
    from watchfiles import Change, watch

    HAS_WATCHFILES = True
except ImportError:
    pass

try:
    from watchdog.events import FileSystemEvent, FileSystemEventHandler
    from watchdog.observers import Observer

    HAS_WATCHDOG = True
except ImportError:
    pass

if not HAS_WATCHFILES and not HAS_WATCHDOG:
    print(
        "Error: neither 'watchfiles' nor 'watchdog' is installed.\n"
        "  pip install watchfiles          # preferred\n"
        "  pip install watchdog            # fallback",
        file=sys.stderr,
    )
    sys.exit(1)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def expand_dest(path: str) -> Path:
    return Path(path).expanduser().resolve()


def should_ignore(path: Path, ignore_patterns: Iterable[str], dest: Path) -> bool:
    try:
        if path.resolve().is_relative_to(dest):
            return True
    except (OSError, ValueError):
        pass

    name = path.name
    for pat in ignore_patterns:
        if path.match(pat) or name == pat:
            return True
    return False


def copy_file(
    src: Path,
    watch_root: Path,
    dest_root: Path,
    flatten: bool,
    dry_run: bool,
) -> None:
    if not src.is_file():
        return

    if flatten:
        target = dest_root / src.name
    else:
        # Preserve relative path from the watched root
        try:
            rel = src.relative_to(watch_root)
        except ValueError:
            rel = src.name
        target = dest_root / rel

    target.parent.mkdir(parents=True, exist_ok=True)

    if dry_run:
        logging.info("[dry-run] would copy %s → %s", src, target)
        return

    try:
        shutil.copy2(src, target)
        logging.info("copied %s → %s", src, target)
    except OSError as e:
        logging.error("failed to copy %s: %s", src, e)


# ---------------------------------------------------------------------------
# watchfiles backend
# ---------------------------------------------------------------------------


def run_watchfiles(
    watch_path: Path,
    dest: Path,
    ignore: list[str],
    flatten: bool,
    dry_run: bool,
    debounce_ms: int,
) -> None:
    logging.info("Using watchfiles backend (debounce=%d ms)", debounce_ms)

    for changes in watch(
        watch_path,
        recursive=True,
        debounce=debounce_ms,
        step=50,
        raise_interrupt=False,
    ):
        seen: Set[str] = set()
        for change, path_str in changes:
            if change not in (Change.added, Change.modified):
                continue

            path = Path(path_str)
            if should_ignore(path, ignore, dest):
                continue
            if str(path) in seen:
                continue
            seen.add(str(path))

            copy_file(path, watch_path, dest, flatten, dry_run)


# ---------------------------------------------------------------------------
# watchdog backend
# ---------------------------------------------------------------------------


class CopyHandler(FileSystemEventHandler):
    def __init__(
        self,
        watch_root: Path,
        dest: Path,
        ignore: list[str],
        flatten: bool,
        dry_run: bool,
        debounce: float,
    ) -> None:
        super().__init__()
        self.watch_root = watch_root
        self.dest = dest
        self.ignore = ignore
        self.flatten = flatten
        self.dry_run = dry_run
        self.debounce = debounce
        self._last: dict[str, float] = {}

    def _handle(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        path = Path(event.src_path)
        if should_ignore(path, self.ignore, self.dest):
            return

        now = time.monotonic()
        key = str(path)
        if now - self._last.get(key, 0.0) < self.debounce:
            return
        self._last[key] = now

        time.sleep(0.05)  # let the writer finish
        copy_file(path, self.watch_root, self.dest, self.flatten, self.dry_run)

    def on_created(self, event: FileSystemEvent) -> None:
        self._handle(event)

    def on_modified(self, event: FileSystemEvent) -> None:
        self._handle(event)


def run_watchdog(
    watch_path: Path,
    dest: Path,
    ignore: list[str],
    flatten: bool,
    dry_run: bool,
    debounce_ms: int,
) -> None:
    logging.info("Using watchdog backend (debounce=%d ms)", debounce_ms)
    handler = CopyHandler(watch_path, dest, ignore, flatten, dry_run, debounce_ms / 1000.0)
    observer = Observer()
    observer.schedule(handler, str(watch_path), recursive=True)
    observer.start()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        observer.stop()
        observer.join()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Watch a directory recursively and copy changed files, preserving relative directory structure.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("-p", "--path", default=".", help="Directory to watch")
    p.add_argument(
        "-d",
        "--dest",
        default="~/tmp/tgz",
        help="Destination directory for copies",
    )
    p.add_argument(
        "--flatten",
        action="store_true",
        help="Copy only the basename (no directory structure)",
    )
    p.add_argument(
        "--ignore",
        action="append",
        default=[],
        metavar="PATTERN",
        help="Extra ignore patterns (can be repeated)",
    )
    p.add_argument(
        "--debounce",
        type=int,
        default=300,
        metavar="MS",
        help="Debounce window in milliseconds",
    )
    p.add_argument("--dry-run", action="store_true", help="Only log what would be copied")
    p.add_argument("-v", "--verbose", action="store_true", help="Debug logging")
    p.add_argument(
        "--prefer-watchdog",
        action="store_true",
        help="Force watchdog even if watchfiles is available",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s  %(levelname)-7s  %(message)s",
        datefmt="%H:%M:%S",
    )

    watch_path = Path(args.path).resolve()
    if not watch_path.is_dir():
        logging.error("Watch path is not a directory: %s", watch_path)
        sys.exit(1)

    dest = expand_dest(args.dest)
    dest.mkdir(parents=True, exist_ok=True)

    default_ignore = [
        ".git",
        ".git/*",
        "__pycache__",
        "*.pyc",
        "*.pyo",
        ".DS_Store",
        "*.swp",
        "*.swo",
        "*~",
        ".idea",
        ".vscode",
        "node_modules",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        "*.tmp",
        "*.temp",
    ]
    ignore = default_ignore + args.ignore

    logging.info("Watching : %s", watch_path)
    logging.info("Copying to: %s", dest)
    logging.info("Structure : %s", "flattened" if args.flatten else "preserved")
    if args.dry_run:
        logging.info("Dry-run mode")

    def _stop(signum: int, frame: Any) -> None:
        logging.info("Stopping…")
        sys.exit(0)

    signal.signal(signal.SIGINT, _stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _stop)

    use_watchfiles = HAS_WATCHFILES and not args.prefer_watchdog

    if use_watchfiles:
        run_watchfiles(watch_path, dest, ignore, args.flatten, args.dry_run, args.debounce)
    else:
        if not HAS_WATCHDOG:
            logging.error("watchdog is not installed")
            sys.exit(1)
        run_watchdog(watch_path, dest, ignore, args.flatten, args.dry_run, args.debounce)


if __name__ == "__main__":
    raise SystemExit(main())
