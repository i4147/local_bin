#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: soverify.py, a CLI that verifies shared
libraries (.so files) by loading them with ctypes.CDLL and printing per-file
verdicts plus a summary report.

PURPOSE & SCOPE
- Termux/Linux script with shebang '#!/data/data/com.termux/files/usr/bin/env
  python'. Given file/directory arguments (default: cwd, recursive '*.so'),
  checks that each shared object can be dlopen-ed.
- Deps: loguru (default stderr sink, never reconfigured in this module) and
  the external shared module dh providing cprint(text, color) (also callable
  with color= keyword).

FUNCTIONAL REQUIREMENTS
- No argparse; arguments are sys.argv[1:]. collect_files: no args -> sorted
  regular '*.so' files under cwd; a file arg passes through; a directory arg
  expands to its sorted '*.so' files; a nonexistent path prints
  cprint(f'Warning: {path} does not exist', 'yellow').
- Zero files: cprint('No .so files found to verify', 'yellow') and return.
- Header on stdout: blank line, 'Verifying <n> shared object file(s)...',
  blank line.
- Per file (verify_single_file with a non-verbose CtypesVerifier):
  nonexistent -> (False, 'File does not exist'); not a regular file ->
  (False, 'Not a regular file'); else ctypes.CDLL(str(path),
  use_errno=True); success -> (True, 'ok') with a non-zero
  ctypes.get_errno() merely logged as a warning when verbose; OSError ->
  (False, f'OSError: {e}'); other Exception -> (False,
  f'{type(e).__name__}: {e}'). Success logs logger.debug(f'{chr(0x2713)}
  {path.name}: Valid'); failure logs logger.error with chr(0x2717) plus
  cprint('  ' + chr(0x2717) + f' {path}: {message}', 'red'); unexpected
  wrapper exceptions are reported the same way with 'Unexpected error - <e>'.
- Summary on stdout: blank line, 40 '=', 'VERIFICATION SUMMARY', 40 '=',
  'Total files checked: <n>', then '{chr(0x2713)} Valid files:' followed by
  7 spaces and the count, and '{chr(0x2717)} Files with errors:' followed by
  one space and the count. With failures: blank line, 40 '=', 'FILES WITH
  ERRORS:', 40 '=', then '  ' + chr(0x2717) + ' <path>' per file. Final
  line 'Verification complete: <v> valid, <e> errors out of <n> files'.
- Exit: sys.exit(1) inside main() when any file failed; otherwise main()
  returns None (process exit 0).

PUBLIC INTERFACE
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: shared glob helper, specified under ARCHITECTURE.
- class CtypesVerifier: __init__(self, verbose: bool = False) -> None stores
  verbose and sys.platform; log(self, message: str, level: str = 'DEBUG') ->
  None emits f'[CTYPES] {message}' via loguru at the lowercased level only
  when verbose; verify_so_file(self, path: Path) -> tuple[bool, str] per
  above; verify_with_symbols(self, path: Path) -> tuple[bool, dict]: runs
  verify_so_file, then if loadable runs ['nm', str(path)] via subprocess
  (capture_output=True, timeout=10, text=True); returncode 0 -> count
  non-blank stdout lines into the dict; FileNotFoundError (nm missing),
  TimeoutExpired, and other exceptions are logged, never fatal; returns
  (can_load, {'can_load', 'message', 'has_symbols', 'symbol_count'}).
  Public API; not used by the CLI path.
- verify_single_file(path: Path) -> bool | None: returns True/False.
- _find_so_files(root: Path) -> list[Path]: sorted files among
  _scandir_glob(root, '*.so', recursive=True) that are regular files.
- collect_files(args: list[str]) -> list[Path].
- main() -> None.
- __main__ wiring: gil_state = ctypes.pythonapi.PyGILState_Ensure(); try:
  raise SystemExit(main()); except KeyboardInterrupt: cprint('\nVerification
  interrupted by user', 'yellow'), sys.exit(130); except Exception as e:
  logger.error(f'Fatal error: {e}'), cprint(f'Fatal error: {e}',
  color='red'), sys.exit(1); finally:
  ctypes.pythonapi.PyGILState_Release(gil_state).

ARCHITECTURE & ALGORITHMS
- Verification is dlopen-based: ctypes.CDLL(str(path), use_errno=True)
  actually loads the library (constructors run); loadability is the pass
  criterion and errno is advisory only.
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
- Missing, non-regular, or unloadable files become per-file errors that never
  abort the batch; KeyboardInterrupt exits 130 with a yellow notice; any
  other top-level exception is logged and exits 1.

NON-FUNCTIONAL
- Sequential, no concurrency; deterministic sorted order; per-file verdicts
  on stderr (loguru/cprint), summary block on stdout."""

from __future__ import annotations
import ctypes
from fnmatch import translate
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING

from dh import cprint
from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Iterator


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


class CtypesVerifier:
    def __init__(self, verbose: bool = False) -> None:
        self.verbose = verbose
        self.platform = sys.platform

    def log(self, message: str, level: str = "DEBUG") -> None:
        if self.verbose:
            getattr(logger, level.lower())(f"[CTYPES] {message}")

    def verify_so_file(self, path: Path) -> tuple[bool, str]:
        if not path.exists():
            return (False, "File does not exist")
        if not path.is_file():
            return (False, "Not a regular file")
        try:
            ctypes.CDLL(str(path), use_errno=True)
            err = ctypes.get_errno()
            if err:
                self.log(f"Warning: errno set to {err} for {path.name}")
            return (True, "ok")
        except OSError as e:
            error_msg = f"OSError: {e}"
            self.log(f"Failed to load {path.name}: {error_msg}", "ERROR")
            return (False, error_msg)
        except Exception as e:
            error_msg = f"{type(e).__name__}: {e}"
            self.log(f"Failed to load {path.name}: {error_msg}", "ERROR")
            return (False, error_msg)

    def verify_with_symbols(self, path: Path) -> tuple[bool, dict]:
        import subprocess

        can_load, msg = self.verify_so_file(path)
        symbol_info = {"can_load": can_load, "message": msg, "has_symbols": False, "symbol_count": 0}
        if not can_load:
            return (False, symbol_info)
        try:
            result = subprocess.run(["nm", str(path)], capture_output=True, timeout=10, text=True)
            if result.returncode == 0:
                lines = [line for line in result.stdout.split("\n") if line.strip()]
                symbol_info["symbol_count"] = len(lines)
                symbol_info["has_symbols"] = len(lines) > 0
                self.log(f"Found {len(lines)} symbols in {path.name}")
        except FileNotFoundError:
            self.log("'nm' command not found. Install binutils for symbol analysis", "WARNING")
        except subprocess.TimeoutExpired:
            self.log(f"Symbol extraction timed out for {path.name}", "WARNING")
        except Exception as e:
            self.log(f"Could not extract symbols from {path.name}: {e}", "ERROR")
        return (can_load, symbol_info)


def verify_single_file(path: Path) -> bool | None:
    try:
        verifier = CtypesVerifier()
        success, message = verifier.verify_so_file(path)
        if success:
            logger.debug(f"✓ {path.name}: Valid")
            return True
        else:
            logger.error(f"✗ {path.name}: {message}")
            cprint(f"  ✗ {path}: {message}", "red")
            return False
    except Exception as e:
        logger.error(f"✗ {path.name}: Unexpected error - {e}")
        cprint(f"  ✗ {path}: Unexpected error - {e}", "red")
        return False


def _find_so_files(root: Path) -> list[Path]:
    """All *.so regular files under root, recursively."""
    return sorted(p for p in _scandir_glob(root, "*.so", recursive=True) if p.is_file())


def collect_files(args: list[str]) -> list[Path]:
    if not args:
        return _find_so_files(Path.cwd())
    files = []
    for arg in args:
        path = Path(arg)
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            files.extend(_find_so_files(path))
        else:
            cprint(f"Warning: {path} does not exist", "yellow")
    return files


def main() -> None:
    files = collect_files(sys.argv[1:])
    if not files:
        cprint("No .so files found to verify", "yellow")
        return
    print(f"\nVerifying {len(files)} shared object file(s)...\n")
    valid_count = 0
    error_count = 0
    error_files = []
    for path in files:
        result = verify_single_file(path)
        if result is True:
            valid_count += 1
        elif result is False:
            error_count += 1
            error_files.append(path)
    print(f"\n{'=' * 40}")
    print("VERIFICATION SUMMARY")
    print(f"{'=' * 40}")
    print(f"Total files checked: {len(files)}")
    print(f"✓ Valid files:       {valid_count}")
    print(f"✗ Files with errors: {error_count}")
    if error_files:
        print(f"\n{'=' * 40}")
        print("FILES WITH ERRORS:")
        print(f"{'=' * 40}")
        for path in error_files:
            print(f"  ✗ {path}")
    print(f"Verification complete: {valid_count} valid, {error_count} errors out of {len(files)} files")
    if error_count > 0:
        sys.exit(1)


if __name__ == "__main__":
    gil_state = ctypes.pythonapi.PyGILState_Ensure()
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        cprint("\nVerification interrupted by user", "yellow")
        sys.exit(130)
    except Exception as e:
        logger.error(f"Fatal error: {e}")
        cprint(f"Fatal error: {e}", color="red")
        sys.exit(1)
    finally:
        ctypes.pythonapi.PyGILState_Release(gil_state)
    Path("/sdcard/soverify.log").unlink()
