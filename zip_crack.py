#!/data/data/com.termux/files/usr/bin/env python


r"""PROMPT: zip_crack.py, a multiprocessing wordlist brute-forcer
for password-protected ZIP files with progress reporting.

PURPOSE & SCOPE
- Single-file Termux/Linux CLI (first line is the env-python shebang pointing at
  /data/data/com.termux/files/usr/bin/env). Given one or more .zip files (or a directory
  walked recursively) and a wordlist, it tries every wordlist password against the first
  archive member, spread over a process pool, and reports the found password or failure.
- Third-party dep: loguru, used only for a module-level logger reconfiguration on
  import: logger.remove() then logger.add(sys.stderr, level=os.environ.get(
  "LOGURU_LEVEL", "INFO"), format="<green>{time:HH:mm:ss}</green> | <level>{level:
  <8}</level> | <level>{message}</level>"); all user-facing output uses print.
- zipfile, zlib and multiprocessing are imported lazily inside the functions that use
  them; zlib is also a module-level import for the worker exception tuple.

SHARED GLOB HELPER
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  drop-in replacement for Path.glob()/Path.rglob() that walks the tree with os.scandir
  (entries classified from directory data, no extra stat() calls); pathlib pattern
  semantics: *, ?, [...] and whole-component ** wildcards; dotfiles are matched; **
  never descends into symlinked directories; recursive=True prepends a ** component
  (rglob behavior); raises NotImplementedError if the pattern starts with "/", ValueError
  for an empty non-recursive pattern or for ** embedded in a larger component; ".." parts
  are traversed literally, never pattern-matched; yields nothing when root is not a
  directory; de-duplicates (keeping first occurrence) when two ** components occur.

PUBLIC INTERFACE
- Constants: DEFAULT_BATCH_SIZE: Final[int] = 2000; DEFAULT_UPDATE_INTERVAL:
  Final[float] = 5.0.
- @dataclass CrackResult with success: bool = False; password: str | None = None;
  tested_count: int = 0; start_time: float = field(default_factory=time.time);
  end_time: float | None = None; property elapsed -> float returns (end_time or
  time.time()) - start_time; property pps -> float returns tested_count / elapsed when
  elapsed > 0 else 0.0.
- format_duration(seconds: float) -> str: divmod int seconds by 3600 then 60; format
  f"{hours}h {minutes}m {secs}s" when hours > 0, f"{minutes}m {secs}s" when minutes >
  0, else f"{secs}s".
- check_password_batch(zip_path: Path, passwords: list[str]) -> tuple[str | None, int]:
  open a single zipfile.ZipFile and, for each password (counting every attempt), try to
  open the FIRST archive member (zf.filelist[0].filename) with pwd=pwd.encode() and
  read one byte; success returns (pwd, attempts-so-far); a wrong password raises
  RuntimeError, zipfile.BadZipFile or zlib.error and is skipped; any other exception
  aborts the whole batch silently; returns (None, attempts) when nothing matched.
- get_wordlist_batches(path: Path, batch_size: int) -> Generator[list[str], None,
  None]: stream the wordlist (utf-8, errors="ignore"), yielding lists of up to
  batch_size stripped, non-empty lines; stops at the first empty batch.
- count_lines(path: Path) -> int: count lines by iterating the file opened in binary
  mode.
- brute_force_zip(zip_path: Path, wordlist_path: Path, num_processes: int | None =
  None, batch_size: int = DEFAULT_BATCH_SIZE, update_interval: float =
  DEFAULT_UPDATE_INTERVAL) -> CrackResult: when the zip or the wordlist does not exist
  print the corresponding error line and return a default CrackResult(); open the zip
  and print a warning when no member has flag bit 0 set (not password protected), or
  return a default CrackResult() on zipfile.BadZipFile; num_processes = num_processes
  or multiprocessing.cpu_count(); print the counting/total/start banner lines; then run
  a multiprocessing.Pool(processes=num_processes) feeding
  pool.starmap(check_password_batch, ((zip_path, batch) for batch in
  get_wordlist_batches(...))) -- accumulate tested counts; on a found password set
  success/password/end_time, pool.terminate() and break; otherwise at most once per
  update_interval seconds print a carriage-return progress line (no trailing newline)
  f"Progress: {progress:6.2f}% | Tested: {tested:10,} | Speed: {pps:8.1f} p/s |
  Elapsed: {duration}" where progress is tested/total*40 (a 0-40 scale) when total > 0
  else 0; KeyboardInterrupt and any other Exception print their messages and set
  end_time; the finally block sets end_time when still unset; afterwards print the
  result block (success or failure line, total time, total tested, average speed,
  separator of 40 dashes); return the CrackResult.
- build_parser() -> argparse.ArgumentParser: description "Optimized Zip Brute-Forcer
  for Python 3.11+"; positional zip_file (nargs="*", type=Path, help "Path(s) to the
  protected zip file(s); directories are scanned recursively (default: current
  directory)"); -w/--wordlist (type=Path, default=Path("wordlist.txt"), help "Path to
  the password wordlist"); -p/--processes (type=int, default None, help "Number of
  parallel processes (default: CPU count)"); -b/--batch-size (type=int, default
  DEFAULT_BATCH_SIZE, help "Passwords per worker batch"); -i/--interval (type=float,
  default DEFAULT_UPDATE_INTERVAL, help "Status update interval in seconds").
- collect_zip_files(paths: list[Path]) -> list[Path]: directory -> sorted
  _scandir_glob(path, "*.zip", recursive=True); file -> itself; missing path prints
  f"warning: path not found: {path}" to stderr; de-duplicate by resolved path keeping
  first-seen order.
- main(argv: list[str] | None = None) -> int: parse; inputs default to [Path()]; no
  zips found -> print "No zip files found." and return 1; run brute_force_zip per zip
  with the CLI options; a failed or exception-raising crack sets exit code 1; process
  all files; return the exit code.

EXACT OUTPUT STRINGS (emoji via chr() code points)
- Error lines: chr(0x274C) + " Error: Zip file not found: {zip_path}", chr(0x274C) +
  " Error: Wordlist not found: {wordlist_path}", chr(0x274C) + " Error: Invalid zip
  file.", and "\n\n" + chr(0x274C) + " Unexpected error: {e}".
- Warning lines: chr(0x26A0) + chr(0xFE0F) + two spaces + "Warning: Zip file does not
  appear to be password protected." and "\n\n" + chr(0x26A0) + chr(0xFE0F) + two
  spaces + "Interrupted by user.".
- Banner: chr(0x1F50D) + " Counting passwords in {name}..." then chr(0x1F4CA) + "
  Total passwords to test: {n:,}" then chr(0x1F680) + " Starting attack with {n}
  processes..." then a line of 40 "=" characters.
- Result block: "\n" + 40 "="; chr(0x2705) + " SUCCESS! Password found: {password}"
  or chr(0x274C) + " FAILED. Password not found in wordlist."; chr(0x23F1) +
  chr(0xFE0F) + two spaces + "Total time: {duration}"; chr(0x1F522) + " Total tested:
  {n:,}"; chr(0x26A1) + " Average speed: {pps:.1f} passwords/second"; 40 dashes.

ENTRY POINT
- Standard guard: if __name__ == "__main__": raise SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Work distribution: the wordlist is streamed lazily into batches of batch_size
  passwords; each (zip_path, batch) tuple is one pool task, so memory stays bounded by
  one batch and the zip is re-opened per batch.
- Password test = decrypt-then-read-one-byte of the first member via zipfile; correct
  passwords are detected by successful decryption rather than CRC (zlib errors mark
  wrong passwords).
- On success the pool is terminated immediately so remaining batches never run.

EDGE CASES & ERROR HANDLING
- Missing zip, missing wordlist and invalid zip each print their error line and return
  an unsuccessful CrackResult without crashing the batch loop in main().
- KeyboardInterrupt mid-attack is caught: the run ends with the interrupted message and
  a normal result summary; main still reports failure via exit code 1 unless a password
  was found first.
- Blank wordlist lines are skipped; the wordlist is read with errors="ignore"; an empty
  or single-entry archive is handled by the generic exception path (batch returns
  None).
- Progress percentage is capped at the 0-40 scale by construction (40-column bar
  fraction).

NON-FUNCTIONAL
- Bounded memory (one batch in flight per worker, generator-fed); progress updates at
  most every update_interval seconds using end="\r" overwriting; deterministic word
  order; exit code 0 only when every zip was cracked."""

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
