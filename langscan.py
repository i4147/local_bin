#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: langscan.py, a CLI that detects the natural language of text
files by running up to three detectors (gcld3, pycld2, langdetect) and voting on a consensus,
with multiprocessing and JSON aggregation.

PURPOSE & SCOPE
- Walk given files/directories, skip binary files and symlinks, read a text sample, run
  three language detectors, take a majority-vote consensus, print one line per analyzed
  file, print a summary, and optionally dump all records as sorted JSON.
- Hard third-party deps imported at module load: gcld3, langdetect (DetectorFactory,
  detect_langs), and the shared helper module "dh" providing is_binary(path) -> bool (True
  when the file's bytes look binary; a reference implementation reads the first chunk and
  treats a NUL byte as binary evidence). langdetect determinism: set
  DetectorFactory.seed = 0 at import time.
- pycld2 is OPTIONAL: import it lazily inside the detector; any import or detection failure
  makes that detector report None instead of crashing.
- Create one module-level gcld3.NNetLanguageIdentifier(min_num_bytes=0, max_num_bytes=1000)
  named GCLD3_DETECTOR.
- Shebang (first line above the docstring): the Termux env path
  /data/data/com.termux/files/usr/bin/env followed by "python". Start with
  `from __future__ import annotations`; collections.abc Iterable/Iterator imports live
  under `if TYPE_CHECKING:`.

CONSTANTS & STATE (exact)
- ENCODINGS: tuple[str, ...] = ("utf-8", "latin-1"); SAMPLE_CHARS: int = 5000;
  DEFAULT_MIN_LEN: int = 20; DETECTORS: tuple[str, ...] = ("gcld3", "pycld2",
  "langdetect"); CODE_ALIASES: dict[str, str] = {"iw": "he", "in": "id", "ji": "yi",
  "jw": "jv"}; Detection = tuple[str, float]; PRINT_LOCK and RESULTS_LOCK are
  threading.Lock(); RESULTS: list[dict[str, Any]] accumulates records.

PUBLIC INTERFACE (exact)
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  fast os.scandir-based drop-in for Path.glob()/rglob() with identical pattern semantics
  (*, ?, [...]; dotfiles matched; whole-component **; ** never enters symlinked
  directories). Absolute patterns raise NotImplementedError("Non-relative patterns are
  unsupported"); split on "/" dropping empty/"." parts; trailing "/" appends an empty
  part; recursive prepends "**"; a non-recursive empty pattern raises
  ValueError(f"Unacceptable pattern: {pattern!r}"); "**" only as a full component (else
  ValueError "Invalid pattern: '**' can only be an entire path component"); other parts
  matched with re.compile(fnmatch.translate(part)).match; depth-first walk; yield nothing
  when root is not a directory.
- def _is_text_file(path: Path) -> bool: not is_binary(path); OSError -> False.
- def iter_files(paths: Iterable[Path], stats: dict[str, int] | None=None) -> Iterator[Path]:
  yield readable non-binary regular files. Symlinks are skipped outright. A plain file is
  yielded when _is_text_file accepts it; a directory is walked with _scandir_glob(path,
  "*", recursive=True) keeping only non-symlink regular files. Rejected files increment
  stats["binary"] when stats is given. OSError while inspecting a path skips it silently.
- def read_text_lines(path: Path) -> Iterator[str]: stream lines (newline stripped via
  removesuffix("\n")) trying ENCODINGS in order with errors="strict"; on
  UnicodeDecodeError continue with the next encoding but skip the lines already yielded
  (a partially-valid UTF-8 file continues in Latin-1 from the failure point); any other
  exception ends iteration.
- def read_sample(path: Path, limit: int=SAMPLE_CHARS) -> str: pull lines until the
  accumulated size (len(line) + 1 each) reaches limit; close the generator in finally;
  return "\n".join(parts)[:limit].
- def detect_gcld3(text: str) -> Detection | None: blank text -> None; GCLD3_DETECTOR
  .FindLanguage(text) inside try/except Exception -> None; language "" or "und" -> None;
  else (language, float(probability)).
- def _sanitize(text: str) -> str: keep only printable characters plus newline and tab.
- def _cld2_details(text: str) -> tuple[Any, ...] | None: import pycld2; call
  cld2.detect(text, bestEffort=True) and return the third element (details tuple);
  pycld2.error -> None.
- def detect_pycld2(text: str) -> Detection | None: blank -> None; get details; when None
  (invalid input), sanitize the text and retry once (giving up when the sanitized text is
  unchanged or blank); unpack (name, code, percent, score) from details[0]; code "un" ->
  None; any exception -> None; return (code, percent / 100.0).
- def detect_langdetect(text: str) -> Detection | None: detect_langs(text) inside
  try/except Exception -> None; no candidates -> None; else (top.lang, float(top.prob)).
- def normalize_code(code: str) -> str: lowercase, "_" -> "-", take the part before the
  first "-", then apply CODE_ALIASES.
- def pick_consensus(detections: dict[str, Detection | None]) -> str | None: bucket the
  non-None detections by normalized code; winner = max over codes of (vote count, highest
  confidence in that bucket); None when nobody voted.
- def build_record(path: Path, text: str) -> dict[str, Any]: run all three detectors into
  a dict keyed by DETECTORS; the record is {"path": str(path)} plus, per detector, None or
  {"language": code, "confidence": round(conf, 4)}, plus "consensus" from
  pick_consensus.
- def record_result(record: dict[str, Any]) -> None: append to RESULTS under RESULTS_LOCK.
- def safe_print(message: str, *, err: bool=False) -> None: print with flush=True to
  stderr (err) or stdout, under PRINT_LOCK.
- def analyze_file(path: Path, min_len: int) -> dict[str, Any]: never raises. Read
  read_sample(path).strip(); empty -> {"status": "empty", "path": ...}; shorter than
  min_len -> {"status": "short", "path": ...}; otherwise {"status": "analyzed", "path":
  ..., "record": build_record(path, text)}; any exception -> {"status": "error", "path":
  ..., "error": f"{type(exc).__name__}: {exc}"}.
- def _worker(task: tuple[Path, int]) -> dict[str, Any]: analyze_file(*task) (pool entry
  point).
- def handle_result(result: dict[str, Any], stats: dict[str, int], *, quiet: bool) -> None:
  stats[status] += 1; analyzed records go to record_result and, unless quiet, print
  f"{record['path']}: {record['consensus'] or 'unknown'}"; errors print
  f"error: {result['path']}: {result['error']}" to stderr.
- def write_output(path: Path, results: list[dict[str, Any]]) -> None: mkdir parents;
  write json.dumps(results, indent=2, ensure_ascii=False) plus a trailing newline as
  UTF-8.
- def parse_args(argv: list[str] | None) -> argparse.Namespace; def run_pool(tasks:
  list[tuple[Path, int]], jobs: int, stats: dict[str, int], *, quiet: bool) -> None; def
  main(argv: list[str] | None=None) -> int.

CLI SURFACE
- argparse description "Detect the natural language of text files." Positional paths
  (nargs="*", type=Path, help "files or directories (default: current directory)");
  -j/--jobs (type=int, default multiprocessing.cpu_count(), help "worker processes; 1
  runs sequentially (default: CPU count)"); -o/--output (type=Path, help "write
  aggregated results as JSON"); -m/--min-len (type=int, default DEFAULT_MIN_LEN, help
  f"minimum characters of text to analyze (default: {DEFAULT_MIN_LEN})"); -q/--quiet
  (store_true, help "suppress per-file console lines"). parser.error for "--jobs must be
  >= 1" and "--min-len must be >= 0".
- main(): inputs default to [Path()]; stats starts as {"binary": 0, "analyzed": 0,
  "empty": 0, "short": 0, "error": 0}; collect files; tasks pair each file with
  args.min_len; jobs = min(args.jobs, len(tasks)) when tasks exist else 1; jobs == 1
  processes sequentially in-process, otherwise run_pool. KeyboardInterrupt prints
  "interrupted" to stderr and returns 130.
- run_pool: chunksize = max(1, min(16, len(tasks) // (jobs * 4)));
  multiprocessing.Pool(processes=jobs) with pool.imap_unordered(_worker, tasks,
  chunksize) feeding handle_result; on BaseException terminate the pool and re-raise,
  else close; always join.
- With -o: sort RESULTS by record["path"] under RESULTS_LOCK, then write_output; OSError
  prints f"error: cannot write {args.output}: {exc}" to stderr and returns 1.
- Summary (always, single line via safe_print):
  f"scanned: {len(files) + stats['binary']}  analyzed: {stats['analyzed']}  skipped:
  {skipped} (binary {stats['binary']}, short {stats['short']}, empty {stats['empty']})
  errors: {stats['error']}" with skipped = binary + short + empty (two spaces separate
  the fields).
- Exit codes: 0 success; 1 when no text files were found ("error: no text files found"
  to stderr) or the output write failed; 130 on interrupt. Guard:
  raise SystemExit(main()).

EDGE CASES & NON-FUNCTIONAL
- Binary files, symlinks, empty files and files shorter than --min-len are never analyzed
  but are counted in the summary.
- A file that is valid UTF-8 only in part still gets read (UTF-8 prefix, Latin-1
  continuation).
- gcld3 "und"/empty, pycld2 "un", and every detector exception degrade to None; the
  consensus may be None, printed as "unknown".
- pycld2 not installed simply disables that detector's vote.
- Determinism: langdetect seeded to 0; JSON output sorted by path; identical runs give
  identical output. Parallelism uses processes, safe on fork and spawn."""

from __future__ import annotations
import argparse
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import sys
import threading
from typing import TYPE_CHECKING, Any

from dh import is_binary
import gcld3
from langdetect import DetectorFactory, detect_langs


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator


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


DetectorFactory.seed = 0

ENCODINGS: tuple[str, ...] = ("utf-8", "latin-1")
SAMPLE_CHARS: int = 5000
DEFAULT_MIN_LEN: int = 20
DETECTORS: tuple[str, ...] = ("gcld3", "pycld2", "langdetect")
CODE_ALIASES: dict[str, str] = {"iw": "he", "in": "id", "ji": "yi", "jw": "jv"}

Detection = tuple[str, float]

PRINT_LOCK: threading.Lock = threading.Lock()
RESULTS_LOCK: threading.Lock = threading.Lock()
RESULTS: list[dict[str, Any]] = []
GCLD3_DETECTOR = gcld3.NNetLanguageIdentifier(min_num_bytes=0, max_num_bytes=1000)

# --------------------------------------------------------------------------- #
# File discovery and reading
# --------------------------------------------------------------------------- #


def _is_text_file(path: Path) -> bool:
    try:
        return not is_binary(path)
    except OSError:
        return False


def iter_files(paths: Iterable[Path], stats: dict[str, int] | None = None) -> Iterator[Path]:
    """Yield non-binary regular files; binary files are counted in ``stats['binary']``."""

    def accept(candidate: Path) -> bool:
        if _is_text_file(candidate):
            return True
        if stats is not None:
            stats["binary"] = stats.get("binary", 0) + 1
        return False

    for raw in paths:
        path = raw.expanduser()
        try:
            if path.is_symlink():
                continue
            if path.is_file():
                if accept(path):
                    yield path
            elif path.is_dir():
                for entry in _scandir_glob(path, "*", recursive=True):
                    if entry.is_symlink() or not entry.is_file():
                        continue
                    if accept(entry):
                        yield entry
        except OSError:
            continue


def read_text_lines(path: Path) -> Iterator[str]:
    """Stream lines as UTF-8, falling back to Latin-1; fail quietly on other errors."""
    yielded = 0
    for encoding in ENCODINGS:
        skip = yielded  # lines already produced by an earlier encoding attempt
        try:
            with path.open(encoding=encoding, errors="strict") as handle:
                for index, line in enumerate(handle):
                    if index < skip:
                        continue
                    yielded += 1
                    yield line.removesuffix("\n")
            return
        except UnicodeDecodeError:
            continue
        except Exception:
            return


def read_sample(path: Path, limit: int = SAMPLE_CHARS) -> str:
    lines = read_text_lines(path)
    parts: list[str] = []
    size = 0
    try:
        for line in lines:
            parts.append(line)
            size += len(line) + 1
            if size >= limit:
                break
    finally:
        lines.close()
    return "\n".join(parts)[:limit]


# --------------------------------------------------------------------------- #
# Detectors (each returns (code, confidence) or None, never raises)
# --------------------------------------------------------------------------- #


def detect_gcld3(text: str) -> Detection | None:
    if not text.strip():
        return None
    try:
        result = GCLD3_DETECTOR.FindLanguage(text)
    except Exception:
        return None
    if not result.language or result.language == "und":
        return None
    return result.language, float(result.probability)


def _sanitize(text: str) -> str:
    return "".join(ch for ch in text if ch.isprintable() or ch in "\n\t")


def _cld2_details(text: str) -> tuple[Any, ...] | None:
    import pycld2 as cld2

    try:
        _, _, details = cld2.detect(text, bestEffort=True)
    except cld2.error:
        return None
    return details


def detect_pycld2(text: str) -> Detection | None:
    if not text.strip():
        return None
    try:
        details = _cld2_details(text)
        if details is None:  # invalid input: sanitize and retry once
            cleaned = _sanitize(text)
            if cleaned == text or not cleaned.strip():
                return None
            details = _cld2_details(cleaned)
        if not details:
            return None
        _name, code, percent, _score = details[0]
    except Exception:
        return None
    if code == "un":
        return None
    return code, percent / 100.0


def detect_langdetect(text: str) -> Detection | None:
    try:
        candidates = detect_langs(text)
    except Exception:
        return None
    if not candidates:
        return None
    top = candidates[0]
    return top.lang, float(top.prob)


# --------------------------------------------------------------------------- #
# Aggregation
# --------------------------------------------------------------------------- #


def normalize_code(code: str) -> str:
    base = code.lower().replace("_", "-").split("-", maxsplit=1)[0]
    return CODE_ALIASES.get(base, base)


def pick_consensus(detections: dict[str, Detection | None]) -> str | None:
    """Majority vote across detectors; ties go to the highest reported confidence."""
    votes: dict[str, list[float]] = {}
    for found in detections.values():
        if found is not None:
            votes.setdefault(normalize_code(found[0]), []).append(found[1])
    if not votes:
        return None
    return max(votes, key=lambda code: (len(votes[code]), max(votes[code])))


def build_record(path: Path, text: str) -> dict[str, Any]:
    detections: dict[str, Detection | None] = {
        "gcld3": detect_gcld3(text),
        "pycld2": detect_pycld2(text),
        "langdetect": detect_langdetect(text),
    }
    record: dict[str, Any] = {"path": str(path)}
    for name in DETECTORS:
        found = detections[name]
        record[name] = None if found is None else {"language": found[0], "confidence": round(found[1], 4)}
    record["consensus"] = pick_consensus(detections)
    return record


def record_result(record: dict[str, Any]) -> None:
    with RESULTS_LOCK:
        RESULTS.append(record)


# --------------------------------------------------------------------------- #
# Per-file processing and output
# --------------------------------------------------------------------------- #


def safe_print(message: str, *, err: bool = False) -> None:
    with PRINT_LOCK:
        print(message, file=sys.stderr if err else sys.stdout, flush=True)


def analyze_file(path: Path, min_len: int) -> dict[str, Any]:
    """Return {'status': analyzed|empty|short|error, ...}; never raises."""
    try:
        text = read_sample(path).strip()
        if not text:
            return {"status": "empty", "path": str(path)}
        if len(text) < min_len:
            return {"status": "short", "path": str(path)}
        return {"status": "analyzed", "path": str(path), "record": build_record(path, text)}
    except Exception as exc:
        return {"status": "error", "path": str(path), "error": f"{type(exc).__name__}: {exc}"}


def _worker(task: tuple[Path, int]) -> dict[str, Any]:
    return analyze_file(*task)


def handle_result(result: dict[str, Any], stats: dict[str, int], *, quiet: bool) -> None:
    status = result["status"]
    stats[status] += 1
    if status == "analyzed":
        record = result["record"]
        record_result(record)
        if not quiet:
            safe_print(f"{record['path']}: {record['consensus'] or 'unknown'}")
    elif status == "error":
        safe_print(f"error: {result['path']}: {result['error']}", err=True)


def write_output(path: Path, results: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(results, indent=2, ensure_ascii=False)
    path.write_text(payload + "\n", encoding="utf-8")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    import multiprocessing

    parser = argparse.ArgumentParser(description="Detect the natural language of text files.")
    parser.add_argument("paths", nargs="*", type=Path, help="files or directories (default: current directory)")
    parser.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=multiprocessing.cpu_count(),
        help="worker processes; 1 runs sequentially (default: CPU count)",
    )
    parser.add_argument("-o", "--output", type=Path, help="write aggregated results as JSON")
    parser.add_argument(
        "-m",
        "--min-len",
        type=int,
        default=DEFAULT_MIN_LEN,
        help=f"minimum characters of text to analyze (default: {DEFAULT_MIN_LEN})",
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="suppress per-file console lines")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be >= 1")
    if args.min_len < 0:
        parser.error("--min-len must be >= 0")
    return args


def run_pool(tasks: list[tuple[Path, int]], jobs: int, stats: dict[str, int], *, quiet: bool) -> None:
    import multiprocessing

    chunksize = max(1, min(16, len(tasks) // (jobs * 4)))
    pool = multiprocessing.Pool(processes=jobs)
    try:
        for result in pool.imap_unordered(_worker, tasks, chunksize):
            handle_result(result, stats, quiet=quiet)
    except BaseException:
        pool.terminate()
        raise
    else:
        pool.close()
    finally:
        pool.join()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    inputs: list[Path] = args.paths or [Path()]
    stats: dict[str, int] = {"binary": 0, "analyzed": 0, "empty": 0, "short": 0, "error": 0}

    files = list(iter_files(inputs, stats))
    tasks = [(path, args.min_len) for path in files]
    jobs = min(args.jobs, len(tasks)) if tasks else 1

    try:
        if jobs == 1:
            for task in tasks:
                handle_result(_worker(task), stats, quiet=args.quiet)
        else:
            run_pool(tasks, jobs, stats, quiet=args.quiet)
    except KeyboardInterrupt:
        safe_print("interrupted", err=True)
        return 130

    if args.output is not None:
        try:
            with RESULTS_LOCK:
                ordered = sorted(RESULTS, key=lambda record: record["path"])
            write_output(args.output, ordered)
        except OSError as exc:
            safe_print(f"error: cannot write {args.output}: {exc}", err=True)
            return 1

    skipped = stats["binary"] + stats["short"] + stats["empty"]
    safe_print(
        f"scanned: {len(files) + stats['binary']}  analyzed: {stats['analyzed']}  "
        f"skipped: {skipped} (binary {stats['binary']}, short {stats['short']}, empty {stats['empty']})  "
        f"errors: {stats['error']}"
    )
    if not files:
        safe_print("error: no text files found", err=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
