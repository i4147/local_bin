#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: watch_here.py, a CLI that watches a
directory recursively and copies created or modified files into a
destination tree (default ~/tmp/tgz), using watchfiles when available with
watchdog as fallback.

PURPOSE & SCOPE
- Termux/Linux script with shebang '#!/data/data/com.termux/files/usr/bin/env
  python'. Long-running watcher; two optional backends probed at import in
  order watchfiles, watchdog. When neither imports, print to stderr exactly:
  Error: neither 'watchfiles' nor 'watchdog' is installed.
  followed by two indented lines '  pip install watchfiles          #
  preferred' and '  pip install watchdog            # fallback', then
  sys.exit(1) at import time.

FUNCTIONAL REQUIREMENTS
- CLI (argparse, description 'Watch a directory recursively and copy changed
  files, preserving relative directory structure.',
  formatter_class=argparse.ArgumentDefaultsHelpFormatter): '-p/--path'
  (default '.', help 'Directory to watch'); '-d/--dest' (default '~/tmp/tgz',
  help 'Destination directory for copies'); '--flatten' (store_true, help
  'Copy only the basename (no directory structure)'); '--ignore'
  (action='append', default=[], metavar='PATTERN', help 'Extra ignore
  patterns (can be repeated)'); '--debounce' (type=int, default=300,
  metavar='MS', help 'Debounce window in milliseconds'); '--dry-run'
  (store_true, help 'Only log what would be copied'); '-v/--verbose'
  (store_true, help 'Debug logging'); '--prefer-watchdog' (store_true, help
  'Force watchdog even if watchfiles is available').
- Logging: logging.basicConfig(level=DEBUG when verbose else INFO,
  format='%(asctime)s  %(levelname)-7s  %(message)s', datefmt='%H:%M:%S').
- The watch path is resolved; if not a directory, log
  'Watch path is not a directory: <p>' and exit 1. The destination is
  Path.expanduser().resolve() and mkdir(parents=True, exist_ok=True).
- Built-in ignore list: '.git', '.git/*', '__pycache__', '*.pyc', '*.pyo',
  '.DS_Store', '*.swp', '*.swo', '*~', '.idea', '.vscode', 'node_modules',
  '.mypy_cache', '.ruff_cache', '.pytest_cache', '*.tmp', '*.temp'; user
  '--ignore' patterns are appended.
- Startup logs: 'Watching : <path>', 'Copying to: <dest>', 'Structure :
  flattened|preserved', plus 'Dry-run mode' when active.
- Signal handlers on SIGINT and SIGTERM (when present): log 'Stopping' plus
  chr(0x2026) (ellipsis) and sys.exit(0).
- Backend choice: watchfiles unless '--prefer-watchdog' or unavailable;
  watchdog required but missing -> log 'watchdog is not installed', exit 1.
- Copy semantics (copy_file): non-files ignored; target = dest/basename with
  '--flatten', else dest/<path relative to the watch root> (basename when the
  path is outside the root); target.parent.mkdir(parents=True, exist_ok=True);
  dry-run only logs '[dry-run] would copy <src> <chr(0x2192)> <target>'
  (arrow), otherwise shutil.copy2 with 'copied <src> <chr(0x2192)> <target>';
  OSError is logged as 'failed to copy <src>: <e>'.
- watchfiles backend: watch(watch_path, recursive=True, debounce=debounce_ms,
  step=50, raise_interrupt=False); per batch keep only Change.added and
  Change.modified, skip ignored paths, dedupe by str(path) within the batch.
- watchdog backend: CopyHandler with on_created/on_modified both calling
  _handle: skip directory events; skip ignored; per-path debounce with
  time.monotonic() (skip when now - last < debounce seconds); sleep 0.05 to
  let the writer finish; then copy_file. Observer scheduled recursively on
  the watch path; serve loop sleeps 1 s until KeyboardInterrupt, then
  observer.stop() and observer.join().

PUBLIC INTERFACE
- HAS_WATCHFILES: bool and HAS_WATCHDOG: bool, set by the import probes.
- expand_dest(path: str) -> Path: Path(path).expanduser().resolve().
- should_ignore(path: Path, ignore_patterns: Iterable[str], dest: Path) ->
  bool: paths resolving inside dest are always ignored (OSError/ValueError
  tolerated); otherwise ignored when Path.match(pat) hits or name == pat for
  any pattern.
- copy_file(src: Path, watch_root: Path, dest_root: Path, flatten: bool,
  dry_run: bool) -> None.
- run_watchfiles(watch_path: Path, dest: Path, ignore: list[str], flatten:
  bool, dry_run: bool, debounce_ms: int) -> None.
- run_watchdog(watch_path: Path, dest: Path, ignore: list[str], flatten:
  bool, dry_run: bool, debounce_ms: int) -> None.
- class CopyHandler(FileSystemEventHandler): __init__(self, watch_root: Path,
  dest: Path, ignore: list[str], flatten: bool, dry_run: bool, debounce:
  float) -> None keeps a per-path last-seen dict; _handle(self, event:
  FileSystemEvent) -> None; on_created/on_modified delegate to _handle.
- parse_args() -> argparse.Namespace; main() -> None; __main__ guard:
  raise SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Two interchangeable backends behind the same six-parameter signature;
  watchfiles debounces natively (debounce ms, step 50 ms), watchdog emulates
  it with a per-path timestamp map; both funnel into copy_file.
- All diagnostics go through the stdlib logging module.

EDGE CASES & ERROR HANDLING
- A destination inside the watched tree never causes recursive copying
  (should_ignore resolves against dest).
- Copy failures are logged and never crash the watcher; directory events are
  ignored; files outside the watch root fall back to basename targets.
- SIGINT/SIGTERM exit cleanly with code 0; missing backends abort at import.

NON-FUNCTIONAL
- Metadata-preserving copies (shutil.copy2); dry-run performs no writes;
  in-batch and per-path dedupe keep repeated saves cheap."""

from __future__ import annotations
import argparse
from pathlib import Path
import shutil
import signal
import sys
import time
from typing import Any, Iterable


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
    return any(path.match(pat) or name == pat for pat in ignore_patterns)


def copy_file(src: Path, watch_root: Path, dest_root: Path, flatten: bool, dry_run: bool) -> None:
    import logging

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
    watch_path: Path, dest: Path, ignore: list[str], flatten: bool, dry_run: bool, debounce_ms: int
) -> None:
    import logging

    logging.info("Using watchfiles backend (debounce=%d ms)", debounce_ms)

    for changes in watch(watch_path, recursive=True, debounce=debounce_ms, step=50, raise_interrupt=False):
        seen: set[str] = set()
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
        self, watch_root: Path, dest: Path, ignore: list[str], flatten: bool, dry_run: bool, debounce: float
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
    watch_path: Path, dest: Path, ignore: list[str], flatten: bool, dry_run: bool, debounce_ms: int
) -> None:
    import logging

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
    p.add_argument("-d", "--dest", default="~/tmp/tgz", help="Destination directory for copies")
    p.add_argument("--flatten", action="store_true", help="Copy only the basename (no directory structure)")
    p.add_argument(
        "--ignore", action="append", default=[], metavar="PATTERN", help="Extra ignore patterns (can be repeated)"
    )
    p.add_argument("--debounce", type=int, default=300, metavar="MS", help="Debounce window in milliseconds")
    p.add_argument("--dry-run", action="store_true", help="Only log what would be copied")
    p.add_argument("-v", "--verbose", action="store_true", help="Debug logging")
    p.add_argument("--prefer-watchdog", action="store_true", help="Force watchdog even if watchfiles is available")
    return p.parse_args()


def main() -> None:
    import logging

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
