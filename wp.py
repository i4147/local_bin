#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: wp.py packs directories into wheels and removes them.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ CLI that runs "wheel pack" over selected
  directories (explicit list, or every top-level directory of "."), verifies the
  produced wheels, then removes (or trashes) only the directories that packed
  successfully, with dry-run, resume state, logging, and a JSON report.
- Shebang "#!/data/data/com.termux/files/usr/bin/env python" (Linux/Termux).
- Stdlib: argparse, dataclasses (asdict, dataclass), fnmatch, glob, json, os,
  pathlib.Path, shutil, sys, time, typing Optional, zipfile imported lazily;
  "from __future__ import annotations".
- Helper dependency: from dh import fsz, gsz, runcmd (personal helper module, not part
  of this file). Contracts used here: runcmd(cmd: list[str]) runs the command capturing
  output and returns (exit_code: int, stdout: str, stderr: str); fsz(size: int)
  formats a byte count as a compact human-readable string (e.g. "1.5G"); gsz(path)
  returns the recursive byte size of a directory (int). If the dh package is
  unavailable, inline helpers with these semantics are acceptable.

PUBLIC INTERFACE (exact)
- _SIZE_SUFFIXES: dict[str, int] = {"tb": 1024**4, "gb": 1024**3, "mb": 1024**2,
  "kb": 1024, "t": 1024**4, "g": 1024**3, "m": 1024**2, "k": 1024, "b": 1}.
- def parse_size(text: str) -> int: argparse type; strip+lowercase; try each suffix in
  dict order (matching only when more characters precede the suffix) computing
  int(float(prefix) * multiplier); fall back to a plain int; any failure raises
  argparse.ArgumentTypeError(f"invalid size: {text!r}").
- def is_hidden(name: str) -> bool: name starts with ".".
- def matches_filters(name: str, include: list[str], exclude: list[str]) -> bool:
  False when include is non-empty and no fnmatch pattern matches; False when any
  exclude pattern matches (fnmatch, not fnmatchcase).
- def snapshot_wheels(dest: str) -> set[str]: set(glob.glob(dest/*.whl)).
- def verify_wheel(path: str) -> Optional[str]: open with zipfile.ZipFile and run
  testzip(); a corrupt member returns f"corrupt member in wheel: {name}";
  OSError/zipfile.BadZipFile returns f"invalid wheel: {exc}"; valid wheels return None.
- def move_to_trash(path: str, trash_dir: str) -> str: makedirs(trash_dir); target the
  basename inside trash_dir; on collision append ".1", ".2", ...; shutil.move; return
  the final path.
- def build_pack_cmd(directory: str, args: argparse.Namespace) -> list[str]: ["wheel",
  "pack", directory], plus ["-d", args.dest] when set, ["--build-number", str(n)] when
  not None, then every extra --wheel-arg in order.
- def load_state(path: str) -> set[str]: JSON object's "completed" list as a set;
  OSError/ValueError return an empty set.
- def save_state(path: str, completed: set[str]) -> None: write {"completed":
  sorted(completed)} with indent=2; OSError prints "warning: cannot write state file
  {path}: {exc}" to stderr.
- @dataclass DirResult: directory: str; success: bool; skipped: bool = False; reason:
  str = ""; wheel: Optional[str] = None; size: Optional[int] = None; duration: float
  = 0.0; removed: bool = False.
- def process_dir(directory: str, size: int, args: argparse.Namespace, state:
  set[str]) -> DirResult: builds one wheel, never removes the directory (removal is a
  separate pass in main). Order: state-file resume (directory already in state ->
  skipped=True, success=True, reason "already completed (state file)"); --skip-existing
  (a dest/{basename}-*.whl glob hit -> skipped, success, reason "wheel already exists:
  {name}"); --dry-run (success, reason "dry-run", wheel "(would create *.whl in
  {dest})", dest defaults to "."). Real runs: snapshot wheels in dest before; unless
  --quiet print "packing {directory} ({fsz(size)})" to stderr; run the built command
  via runcmd; --verbose prints stdout as-is; stderr from the command is always printed
  to stderr; non-zero exit -> reason f"wheel pack failed (exit {code})" with success
  False. New wheels = sorted(snapshot after minus before); res.wheel = the last
  (lexicographically greatest) new wheel. Unless --no-verify: no new wheel -> reason
  "no wheel produced"; each new wheel must pass verify_wheel (its message becomes the
  reason on failure). Success sets reason "kept (--keep)" with -k else "built" and
  records duration (time.monotonic).
- def main() -> int: CLI wiring and two-phase processing below. Entry guard:
  raise SystemExit(main()).

CLI SURFACE (argparse, description="Pack and remove directories with `wheel pack`.",
formatter_class=argparse.RawDescriptionHelpFormatter)
- Selection: -a/--all ("process every top-level directory in '.' one by one");
  positional "dirs" nargs="*" metavar="DIR" help "directories to pack (relative to
  '.')"; -s/--skip-hidden ("in -a mode, skip dotfiles/dot-dirs"); -e/--exclude and
  -i/--include (action="append", default=[], metavar="GLOB", help "... dirs matching
  GLOB (repeatable; -a mode)" with "exclude"/"only include"); -m/--min-size and
  -M/--max-size (type=parse_size, default=None, metavar="SIZE", help "skip dirs
  smaller than SIZE (e.g. 100M; -a mode)" / "skip dirs larger than SIZE (-a mode)");
  -S/--skip-symlinks ("skip top-level symlinks (-a mode)").
- Sorting: -o/--sort choices ["size", "name", "mtime"] default "name" (help text is
  exactly "sort key for -a mode (default: size)"); -r/--reverse ("reverse default
  order (default: size desc, name asc, mtime desc)").
- Behavior: -n/--dry-run ("show what would happen; do nothing"); -k/--keep ("pack but
  do not remove directories"); -N/--no-verify ("skip verifying the produced wheel");
  -t/--trash (nargs="?", const=os.path.expanduser("~/.local/share/Trash/files"),
  default=None, metavar="DIR", help "move dirs to DIR instead of deleting (default:
  XDG trash)"); -f/--fail-fast ("stop at first failure"); -A/--max-delete (type=int,
  default=None, metavar="N", help "refuse to remove more than N dirs in one run");
  -K/--skip-existing ("skip dirs whose wheel already exists in dest"); -T/--state-file
  (default=None, metavar="FILE", help "resume-able state file (JSON)"); -d/--dest
  (default=None, metavar="DIR", help "pass -d DIR to `wheel pack`"); -b/--build-number
  (type=int, default=None, metavar="N", help "pass --build-number N to `wheel pack`");
  -w/--wheel-arg (action="append", default=[], metavar="ARG", help "extra arg passed
  to `wheel pack` (repeatable)").
- Output: -v/--verbose ("show wheel pack stdout"); -q/--quiet ("only print errors");
  -l/--log (default=None, metavar="FILE", help "append per-dir log lines to FILE");
  -R/--report (default=None, metavar="FILE", help "write JSON summary report to FILE").

MAIN FLOW
- Validation: -a with explicit dirs -> parser.error("-a/--all cannot be combined with
  explicit directories"); neither -a nor dirs -> behave as -a (process every top-level
  directory of ".").
- -a candidate collection: list "." entries, keep directories (Path.is_dir), optionally
  drop symlinks (-S), hidden names (-s), and non-matching include/exclude filters.
  Empty -> "no candidate directories found" to stderr, exit 1. Compute (name, gsz,
  mtime) per candidate (mtime 0.0 on OSError); apply --min-size (>=) and --max-size
  (<=) filters; empty -> "no candidate directories after size filters", exit 1.
  Default sort directions: size desc, name asc, mtime desc; -r flips the chosen key's
  direction (XOR). Unless --quiet print "processing order (sort={key}, {asc|desc}):
  {name (fsz), ...}" to stderr. Explicit-dirs mode uses the arguments as-is with
  sizes from gsz.
- Safety: without --dry-run, when --max-delete is set and more dirs are selected,
  print "refusing: {n} directories selected, exceeds --max-delete {N}" to stderr and
  exit 1.
- Phase 1 (build): per directory, print "[{i}/{n}]" to stderr (unless --quiet, with
  end=" " and flush), run process_dir, then report "{dir}: skipped ({reason})" /
  "{dir}: ok ({reason})" (quiet-suppressed) or "{dir}: FAILED ({reason})" (always);
  append a log line "{ISO timestamp}\t{skip|ok|fail}\t{dir}\t{size or 0}\t{reason}"
  (tab-separated, timestamp time.strftime("%Y-%m-%dT%H:%M:%S"), flushed) when --log;
  --fail-fast stops after a failure ("stopping build due to --fail-fast").
- Phase 2 (remove): only when neither --keep nor --dry-run. For each result that
  succeeded and was not skipped and still exists: move to the --trash dir (reason
  "moved to {final}") or shutil.rmtree (reason "removed"); removed=True; on OSError
  mark success=False, reason f"removal failed: {exc}", increment failures, print
  "{dir}: REMOVAL FAILED ({exc})" to stderr; add the removal time to duration; print
  "  {dir}: {reason}" unless quiet; write an ok/fail log line; on success record the
  directory in the state file (save immediately); --fail-fast stops ("stopping removal
  due to --fail-fast"). With --keep or --dry-run (and a state file), successful
  non-skipped builds are still recorded in the state.
- KeyboardInterrupt anywhere in the phases prints "\ninterrupted" to stderr and marks
  the run interrupted; the log file handle is closed in finally.
- Summary (unless --quiet, stderr): "summary: {total} processed, {succeeded} ok,
  {skipped} skipped, {failures} failed, {removed} removed ({fsz(bytes_freed)} freed)"
  where succeeded counts success and not skipped and bytes_freed sums sizes of removed
  dirs.
- --report FILE: json.dump({"summary": {"total", "succeeded", "skipped", "failed",
  "removed", "bytes_freed", "interrupted"}, "results": [asdict(r) ...]}, indent=2);
  OSError -> "warning: cannot write report {path}: {exc}".
- Exit codes: 130 when interrupted; 1 when any failure; else 0.

EDGE CASES & ERROR HANDLING
- No inputs at all defaults to -a over "."; -a plus explicit dirs is a parser error
  (exit 2).
- Directories whose build fails are never removed and never enter the state file.
- Skipped dirs (state resume / existing wheel) count as success for summary purposes
  but are never removed.
- Trash collisions get numeric suffixes; trash dir is created as needed.
- Unwritable state/report/log files produce warnings, not failures.
- Invalid --min-size/--max-size values are argparse type errors.

NON-FUNCTIONAL
- Two-phase design: every directory is built before any removal, so a mid-run failure
  never removes an unpacked directory. Dry-run touches nothing. State file is saved
  incrementally after each successful removal, enabling resume.
- All human output goes to stderr; only "wheel pack" stdout (with --verbose) goes to
  stdout. Deterministic processing order per the sort options."""

from __future__ import annotations
import argparse
from dataclasses import asdict, dataclass
import fnmatch
import glob
import json
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Optional

from dh import fsz, gsz, runcmd


_SIZE_SUFFIXES: dict[str, int] = {
    "tb": 1024**4,
    "gb": 1024**3,
    "mb": 1024**2,
    "kb": 1024,
    "t": 1024**4,
    "g": 1024**3,
    "m": 1024**2,
    "k": 1024,
    "b": 1,
}


def parse_size(text: str) -> int:
    """Parse a human-readable size ('1.5G', '200MB', '1024') into bytes."""

    s = text.strip().lower()
    if not s:
        msg = f"invalid size: {text!r}"
        raise argparse.ArgumentTypeError(msg)
    for suffix, mult in _SIZE_SUFFIXES.items():
        if s.endswith(suffix) and len(s) > len(suffix):
            try:
                return int(float(s[: -len(suffix)]) * mult)
            except ValueError:
                msg = f"invalid size: {text!r}"
                raise argparse.ArgumentTypeError(msg)
    try:
        return int(s)
    except ValueError:
        msg = f"invalid size: {text!r}"
        raise argparse.ArgumentTypeError(msg)


def is_hidden(name: str) -> bool:
    return name.startswith(".")


def matches_filters(name: str, include: list[str], exclude: list[str]) -> bool:

    if include and not any(fnmatch.fnmatch(name, pat) for pat in include):
        return False
    return not any(fnmatch.fnmatch(name, pat) for pat in exclude)


def snapshot_wheels(dest: str) -> set[str]:

    return set(glob.glob(os.path.join(dest, "*.whl")))


def verify_wheel(path: str) -> Optional[str]:
    """Return an error string if *path* is not a valid wheel, else None."""

    import zipfile

    try:
        with zipfile.ZipFile(path) as zf:
            bad = zf.testzip()
            if bad is not None:
                return f"corrupt member in wheel: {bad}"
    except (OSError, zipfile.BadZipFile) as exc:
        return f"invalid wheel: {exc}"
    return None


def move_to_trash(path: str, trash_dir: str) -> str:
    """Move *path* into *trash_dir*, avoiding collisions. Return final path."""

    os.makedirs(trash_dir, exist_ok=True)
    base = os.path.basename(os.path.abspath(path))
    target = os.path.join(trash_dir, base)
    n = 1
    while Path(target).exists():
        target = os.path.join(trash_dir, f"{base}.{n}")
        n += 1
    shutil.move(path, target)
    return target


def build_pack_cmd(directory: str, args: argparse.Namespace) -> list[str]:
    cmd = ["wheel", "pack", directory]
    if args.dest:
        cmd += ["-d", args.dest]
    if args.build_number is not None:
        cmd += ["--build-number", str(args.build_number)]
    cmd += list(args.wheel_arg)
    return cmd


def load_state(path: str) -> set[str]:

    try:
        with open(path, "r", encoding="utf-8") as f:
            return set(json.load(f).get("completed", []))
    except (OSError, ValueError):
        return set()


def save_state(path: str, completed: set[str]) -> None:

    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"completed": sorted(completed)}, f, indent=2)
    except OSError as exc:
        print(f"warning: cannot write state file {path}: {exc}", file=sys.stderr)


@dataclass
class DirResult:
    directory: str
    success: bool
    skipped: bool = False
    reason: str = ""
    wheel: Optional[str] = None
    size: Optional[int] = None
    duration: float = 0.0
    removed: bool = False


def process_dir(directory: str, size: int, args: argparse.Namespace, state: set[str]) -> DirResult:
    """Build a wheel for *directory*. Does NOT remove the directory.

    Removal is handled in a separate pass (see main) so that in multi-dir
    modes (including `-a`) every directory is built first, and only the ones
    that built successfully get removed at the end.  Directories that fail
    to build are left untouched and simply skipped.
    """

    t0 = time.monotonic()
    res = DirResult(directory=directory, size=size, success=False)

    # state-file resume
    if directory in state:
        res.skipped = True
        res.success = True
        res.reason = "already completed (state file)"
        return res

    base = os.path.basename(os.path.abspath(directory))
    dest = args.dest or "."

    # skip-existing
    if args.skip_existing:
        existing = glob.glob(os.path.join(dest, f"{base}-*.whl"))
        if existing:
            res.skipped = True
            res.success = True
            res.reason = f"wheel already exists: {os.path.basename(existing[0])}"
            return res

    # dry-run short-circuit
    if args.dry_run:
        res.success = True
        res.reason = "dry-run"
        res.wheel = f"(would create *.whl in {dest})"
        return res

    before = snapshot_wheels(dest)

    if not args.quiet:
        print(f"packing {directory} ({fsz(size)})", file=sys.stderr)

    result, txt, err = runcmd(build_pack_cmd(directory, args))

    if txt and args.verbose:
        print(txt, end="")
    if err:
        print(err, end="", file=sys.stderr)

    if result != 0:
        res.reason = f"wheel pack failed (exit {result})"
        return res

    # identify produced wheel(s)
    new = sorted(snapshot_wheels(dest) - before)
    if new:
        res.wheel = new[-1]

    # verify
    if not args.no_verify:
        if not new:
            res.reason = "no wheel produced"
            return res
        for whl in new:
            err_msg = verify_wheel(whl)
            if err_msg:
                res.reason = err_msg
                return res

    # build succeeded; removal deferred to the second pass
    res.success = True
    res.reason = "kept (--keep)" if args.keep else "built"
    res.duration = time.monotonic() - t0
    return res


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main() -> int:

    parser = argparse.ArgumentParser(
        description="Pack and remove directories with `wheel pack`.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # ---- selection ----
    parser.add_argument("-a", "--all", action="store_true", help="process every top-level directory in '.' one by one")
    parser.add_argument("dirs", nargs="*", metavar="DIR", help="directories to pack (relative to '.')")
    parser.add_argument("-s", "--skip-hidden", action="store_true", help="in -a mode, skip dotfiles/dot-dirs")
    parser.add_argument(
        "-e",
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="exclude dirs matching GLOB (repeatable; -a mode)",
    )
    parser.add_argument(
        "-i",
        "--include",
        action="append",
        default=[],
        metavar="GLOB",
        help="only include dirs matching GLOB (repeatable; -a mode)",
    )
    parser.add_argument(
        "-m",
        "--min-size",
        type=parse_size,
        default=None,
        metavar="SIZE",
        help="skip dirs smaller than SIZE (e.g. 100M; -a mode)",
    )
    parser.add_argument(
        "-M", "--max-size", type=parse_size, default=None, metavar="SIZE", help="skip dirs larger than SIZE (-a mode)"
    )
    parser.add_argument("-S", "--skip-symlinks", action="store_true", help="skip top-level symlinks (-a mode)")

    # ---- sorting ----
    parser.add_argument(
        "-o", "--sort", choices=["size", "name", "mtime"], default="name", help="sort key for -a mode (default: size)"
    )
    parser.add_argument(
        "-r", "--reverse", action="store_true", help="reverse default order (default: size desc, name asc, mtime desc)"
    )

    # ---- behavior ----
    parser.add_argument("-n", "--dry-run", action="store_true", help="show what would happen; do nothing")
    parser.add_argument("-k", "--keep", action="store_true", help="pack but do not remove directories")
    parser.add_argument("-N", "--no-verify", action="store_true", help="skip verifying the produced wheel")
    parser.add_argument(
        "-t",
        "--trash",
        nargs="?",
        const=os.path.expanduser("~/.local/share/Trash/files"),
        default=None,
        metavar="DIR",
        help="move dirs to DIR instead of deleting (default: XDG trash)",
    )
    parser.add_argument("-f", "--fail-fast", action="store_true", help="stop at first failure")
    parser.add_argument(
        "-A", "--max-delete", type=int, default=None, metavar="N", help="refuse to remove more than N dirs in one run"
    )
    parser.add_argument(
        "-K", "--skip-existing", action="store_true", help="skip dirs whose wheel already exists in dest"
    )
    parser.add_argument("-T", "--state-file", default=None, metavar="FILE", help="resume-able state file (JSON)")
    parser.add_argument("-d", "--dest", default=None, metavar="DIR", help="pass -d DIR to `wheel pack`")
    parser.add_argument(
        "-b", "--build-number", type=int, default=None, metavar="N", help="pass --build-number N to `wheel pack`"
    )
    parser.add_argument(
        "-w",
        "--wheel-arg",
        action="append",
        default=[],
        metavar="ARG",
        help="extra arg passed to `wheel pack` (repeatable)",
    )

    # ---- output ----
    parser.add_argument("-v", "--verbose", action="store_true", help="show wheel pack stdout")
    parser.add_argument("-q", "--quiet", action="store_true", help="only print errors")
    parser.add_argument("-l", "--log", default=None, metavar="FILE", help="append per-dir log lines to FILE")
    parser.add_argument("-R", "--report", default=None, metavar="FILE", help="write JSON summary report to FILE")

    args = parser.parse_args()

    # ---- mutual exclusion / basic sanity ----
    if args.all and args.dirs:
        parser.error("-a/--all cannot be combined with explicit directories")
    if not args.all and not args.dirs:
        # no inputs given: process every top-level directory in '.' (same as -a)
        args.all = True

    # ---- build candidate list ----
    if args.all:
        entries: list[str] = []
        for name in os.listdir("."):
            full = os.path.join(".", name)
            if not Path(full).is_dir():
                continue
            if args.skip_symlinks and Path(full).is_symlink():
                continue
            if args.skip_hidden and is_hidden(name):
                continue
            if not matches_filters(name, args.include, args.exclude):
                continue
            entries.append(name)

        if not entries:
            print("no candidate directories found", file=sys.stderr)
            return 1

        # compute size and mtime once per dir
        sized: list[tuple[str, int, float]] = []
        for name in entries:
            try:
                mtime = os.stat(name).st_mtime
            except OSError:
                mtime = 0.0
            sized.append((name, gsz(name), mtime))

        if args.min_size is not None:
            sized = [t for t in sized if t[1] >= args.min_size]
        if args.max_size is not None:
            sized = [t for t in sized if t[1] <= args.max_size]

        if not sized:
            print("no candidate directories after size filters", file=sys.stderr)
            return 1

        default_reverse = {"size": True, "name": False, "mtime": True}
        reverse = default_reverse[args.sort] != args.reverse

        if args.sort == "size":
            sized.sort(key=lambda t: t[1], reverse=reverse)
        elif args.sort == "name":
            sized.sort(key=lambda t: t[0], reverse=reverse)
        else:  # mtime
            sized.sort(key=lambda t: t[2], reverse=reverse)

        dirs = [name for name, _sz, _mt in sized]
        sizes = {name: size for name, size, _mt in sized}

        if not args.quiet:
            order = ", ".join(f"{n} ({fsz(sizes[n])})" for n in dirs)
            direction = "desc" if reverse else "asc"
            print(f"processing order (sort={args.sort}, {direction}): {order}", file=sys.stderr)
    else:
        dirs = list(args.dirs)
        sizes = {d: gsz(d) for d in dirs}

    # ---- safety: max-delete ----
    if not args.dry_run and args.max_delete is not None and len(dirs) > args.max_delete:
        print(f"refusing: {len(dirs)} directories selected, exceeds --max-delete {args.max_delete}", file=sys.stderr)
        return 1

    # ---- state ----
    state = load_state(args.state_file) if args.state_file else set()

    # ---- log file ----
    log_fh = None
    if args.log:
        try:
            log_fh = open(args.log, "a", encoding="utf-8")
        except OSError as exc:
            print(f"warning: cannot open log {args.log}: {exc}", file=sys.stderr)

    results: list[DirResult] = []
    failures = 0
    interrupted = False

    try:
        # =================================================================
        # Phase 1: build every selected directory
        # =================================================================
        for i, directory in enumerate(dirs, 1):
            if not args.quiet:
                print(f"[{i}/{len(dirs)}]", file=sys.stderr, end=" ", flush=True)

            res = process_dir(directory, sizes.get(directory, 0), args, state)
            results.append(res)

            if res.skipped:
                if not args.quiet:
                    print(f"{directory}: skipped ({res.reason})", file=sys.stderr)
            elif res.success:
                if not args.quiet:
                    print(f"{directory}: ok ({res.reason})", file=sys.stderr)
            else:
                failures += 1
                print(f"{directory}: FAILED ({res.reason})", file=sys.stderr)

            if log_fh is not None:
                status = "skip" if res.skipped else ("ok" if res.success else "fail")
                log_fh.write(
                    f"{time.strftime('%Y-%m-%dT%H:%M:%S')}\t{status}\t{directory}\t{res.size or 0}\t{res.reason}\n"
                )
                log_fh.flush()

            if not res.success and args.fail_fast:
                print("stopping build due to --fail-fast", file=sys.stderr)
                break

        # =================================================================
        # Phase 2: remove directories whose build succeeded
        # =================================================================
        if not args.keep and not args.dry_run:
            for res in results:
                # only touch dirs that built cleanly in phase 1
                if not res.success or res.skipped:
                    continue
                if not Path(res.directory).exists():
                    continue

                t0 = time.monotonic()
                try:
                    if args.trash:
                        final = move_to_trash(res.directory, args.trash)
                        res.reason = f"moved to {final}"
                    else:
                        shutil.rmtree(res.directory)
                        res.reason = "removed"
                    res.removed = True
                except OSError as exc:
                    res.success = False
                    res.reason = f"removal failed: {exc}"
                    failures += 1
                    print(f"{res.directory}: REMOVAL FAILED ({exc})", file=sys.stderr)
                res.duration += time.monotonic() - t0

                if res.removed and not args.quiet:
                    print(f"  {res.directory}: {res.reason}", file=sys.stderr)

                if log_fh is not None:
                    status = "ok" if res.success else "fail"
                    log_fh.write(
                        f"{time.strftime('%Y-%m-%dT%H:%M:%S')}\t{status}\t"
                        f"{res.directory}\t{res.size or 0}\t{res.reason}\n"
                    )
                    log_fh.flush()

                if res.success and args.state_file:
                    state.add(res.directory)
                    save_state(args.state_file, state)

                if not res.success and args.fail_fast:
                    print("stopping removal due to --fail-fast", file=sys.stderr)
                    break
        # --keep or --dry-run: record successful builds in state as before
        elif args.state_file:
            for res in results:
                if res.success and not res.skipped:
                    state.add(res.directory)
                    save_state(args.state_file, state)
    except KeyboardInterrupt:
        interrupted = True
        print("\ninterrupted", file=sys.stderr)
    finally:
        if log_fh is not None:
            log_fh.close()

    # ---- summary ----
    total = len(results)
    skipped = sum(1 for r in results if r.skipped)
    succeeded = sum(1 for r in results if r.success and not r.skipped)
    removed = sum(1 for r in results if r.removed)
    bytes_freed = sum(r.size or 0 for r in results if r.removed)

    if not args.quiet:
        print(
            f"summary: {total} processed, {succeeded} ok, {skipped} skipped, "
            f"{failures} failed, {removed} removed ({fsz(bytes_freed)} freed)",
            file=sys.stderr,
        )

    # ---- report ----
    if args.report:
        try:
            with open(args.report, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "summary": {
                            "total": total,
                            "succeeded": succeeded,
                            "skipped": skipped,
                            "failed": failures,
                            "removed": removed,
                            "bytes_freed": bytes_freed,
                            "interrupted": interrupted,
                        },
                        "results": [asdict(r) for r in results],
                    },
                    f,
                    indent=2,
                )
        except OSError as exc:
            print(f"warning: cannot write report {args.report}: {exc}", file=sys.stderr)

    if interrupted:
        return 130
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
