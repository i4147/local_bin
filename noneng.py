#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: noneng.py, a non-English line detector with a live display.

PURPOSE & SCOPE
- Implement noneng.py, a single-file Python 3.11+ CLI that scans text files for lines written
  in languages other than English using a pluggable language-detection backend, shows
  findings live in a Rich table while scanning, and saves a JSON report.
- Dependencies: loguru + rich (required), the selected language-detection backend (optional;
  install hints on failure), and a shared helper module "dh" (deployed next to this script)
  providing SKIP_DIRS and atomic_write(path, text, encoding=...); import as
  "from dh import SKIP_DIRS, atomic_write".
- Module-level loguru setup: logger.remove(); logger.add(sys.stderr,
  level=os.environ.get("LOGURU_LEVEL", "INFO"), format="<green>{time:HH:mm:ss}</green> |
  <level>{level: <8}</level> | <level>{message}</level>").
- Backend = Literal["langdetect", "lingua", "pycld2", "gcld3", "py3langid", "langid"];
  LIVE_FINDING_LIMIT: int = 15 (rows kept in the live table).

DATA MODEL
- @dataclass(frozen=True, slots=True) Detection: language: str, confidence: float | None.
- @dataclass(frozen=True, slots=True) Finding: file: str, line: int, language: str,
  confidence: float | None, text: str.

DETECTOR (class LanguageDetector)
- __init__(self, backend: Backend) -> None eagerly imports langdetect (DetectorFactory,
  detect_langs), langid, lingua (LanguageDetectorBuilder) and py3langid at the top of the
  method; pycld2 and gcld3 are imported lazily via importlib.import_module. Any ImportError
  raises RuntimeError with the backend's install hint: langdetect -> "Install the default
  backend with: python -m pip install langdetect"; lingua -> "Install this backend with:
  python -m pip install lingua-language-detector"; pycld2 -> "Install this backend with:
  python -m pip install pycld2"; gcld3 -> "Install this backend with: python -m pip install
  gcld3"; py3langid -> "Install this backend with: python -m pip install py3langid"; langid
  -> "Install this additional backend with: python -m pip install langid".
- Detector objects per backend: langdetect sets DetectorFactory.seed = 0 and uses
  detect_langs; lingua uses LanguageDetectorBuilder.from_all_languages().build(); pycld2
  keeps the module; gcld3 keeps gcld3.NNetLanguageIdentifier(min_num_bytes=0,
  max_num_bytes=1000); py3langid and langid keep their modules.
- _result(language: str, confidence: float | None) -> Detection | None (staticmethod):
  normalize with strip().lower(); None for the unknown markers "", "un", "xx", "und",
  "unknown"; else Detection(code, confidence).
- detect(self, text: str) -> Detection | None dispatches per backend, never raising (any
  Exception -> None): langdetect -> first of detect_langs(text) with float(prob); lingua ->
  first of compute_language_confidence_values(text) with iso_code_639_1 name lowercased (or
  iso_code_639_3 name when absent) and float(value); pycld2 -> detect(text, bestEffort=
  True), first detail tuple (name, code, percent, score) with confidence percent/100;
  gcld3 -> FindLanguage(text) with result.language and float(result.probability);
  py3langid and langid -> classify(text) with confidence None.

FILE DISCOVERY & READING
- iter_text_files(roots: list[Path], report_path: Path) -> tuple[list[Path], list[str]]:
  skip symlinks everywhere; a file root is used directly; a directory root is os.walk'd with
  followlinks=False, directories pruned to names not in SKIP_DIRS (sorted), filenames
  sorted; anything else records the error f"Input not found or not a regular file/directory:
  {root.name or '.'}". Each candidate is resolve(strict=True); OSError records
  f"Cannot access {candidate.name}: {exc}"; the resolved report file itself is excluded from
  the set; dedupe by resolved path keeping the first candidate; return files sorted by
  as_posix().casefold() plus the error list.
- read_text_lines(path: Path) -> list[str] | None: read_bytes (OSError -> None); a NUL
  byte -> None (binary); decode "utf-8-sig", falling back to "cp1252", else None; when the
  fraction of control characters (ord < 32 excluding "\n\r\t\f\b") exceeds 0.01 -> None;
  return text.splitlines().
- _display_path(path: Path, working_directory: Path, roots: list[Path]) -> str: choose the
  most specific containing root (most path parts) among directory roots that contain the
  resolved path; when that root is the working directory return the relative posix path,
  else Path(root.name) / relative; with no containing root, try relative to the working
  directory, else Path(path.parent.name) / path.name, as posix.
- _has_enough_letters(text: str, minimum: int) -> bool: sum(char.isalpha() for char in
  text) >= minimum.

LIVE DISPLAY & SCANNING
- _live_view(scanned: int, total: int, findings: list[Finding]) -> rich Group: heading
  Text(f"Scanned {scanned}/{total} files " + chr(0xB7) + f" {len(findings)} non-English
  lines found", style="bold"); a Table(show_header=True, header_style="bold cyan",
  expand=True, box=None, padding=(0, 1)) with columns "Location" (no_wrap, overflow
  "ellipsis", max_width=32), "Language" (no_wrap, width=10), "Found line" (ratio=1,
  overflow="ellipsis"); the last LIVE_FINDING_LIMIT findings as rows
  f"{finding.file}:{finding.line}", language (suffixed f" {confidence:.2f}" when set) and
  Text(finding.text, no_wrap=True); with no findings the group is the heading plus
  Text("Waiting for non-English lines" + chr(0x2026), style="dim").
- scan_files(files, detector, confidence_threshold: float, minimum_letters: int, console:
  Console, working_directory: Path, roots: list[Path]) -> tuple[list[Finding], int, int,
  int]: run inside rich.live.Live(initial view, console=console, refresh_per_second=12);
  per file: unreadable files count and refresh; per line (1-based): count scanned lines,
  skip lines below the letter minimum, detect, skip None or "en" results, skip when
  confidence is set but below the threshold, else append a Finding (display path, line
  number, language, confidence, raw line) and force live.update(..., refresh=True); refresh
  after every file. Return (findings, scanned_lines, unreadable, len(files)).
- save_report(report_path, backend, findings, files_scanned, lines_scanned,
  unreadable_files) -> None: payload keys "generated_at" (datetime.now(UTC).isoformat()),
  "backend", "files_scanned", "lines_scanned", "unreadable_or_binary_files",
  "non_english_lines" (len(findings)) and "findings" (asdict per finding); mkdir parents;
  atomic_write(report_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
  encoding="utf-8").

CLI SURFACE (exact argparse; description "Detect non-English lines under the given paths and
save a JSON report.")
- positional paths: nargs="*", type=Path, help "Files/directories to scan; defaults to the
  current directory recursively."
- -b/--backend: type=str.lower, choices=("langdetect", "lingua", "pycld2", "gcld3",
  "py3langid", "langid"), default="langdetect", help "Language detector: langdetect, lingua,
  pycld2, gcld3, py3langid, or langid."
- -o/--report: type=Path, default=Path("noneng-report.json"), help "JSON report destination."
- -m/--min-confidence: type=_confidence_float, default=0.80, help "Minimum backend
  confidence when available."
- -M/--min-letters: type=_positive_int, default=4, help "Ignore lines with fewer alphabetic
  characters."
- Argument types: _confidence_float(value: str) -> float requires 0.0 <= v <= 1.0 else
  argparse.ArgumentTypeError("must be between 0.0 and 1.0"); _positive_int(value: str) ->
  int requires v >= 1 else ArgumentTypeError("must be >= 1").

MAIN FLOW (main(argv: list[str] | None = None) -> int)
- Parse args; construct LanguageDetector(backend); RuntimeError -> print the message on a
  stderr Console with style "red" and return 2.
- working_directory = Path.cwd().resolve(); roots = args.paths or [working_directory];
  report_path = args.report when absolute else working_directory / args.report.
- iter_text_files; each traversal error is printed on the stderr Console as yellow Text.
- scan_files with a stdout Console; then console.print() (blank line); save_report,
  OSError -> stderr Console f"Could not save JSON report: {exc}" style "red", return 1.
- Final line on stdout: f"Found {len(findings)} non-English lines in {file_count} files;
  report saved to {report_path.name}." Return 0.
- Entry point: "if __name__ == '__main__': raise SystemExit(main())".

EDGE CASES & NON-FUNCTIONAL
- Symlinks are never followed or scanned; the report file itself is never scanned; binary,
  NUL-containing, and control-heavy files are counted as unreadable and skipped; UTF-8 BOM
  tolerated; cp1252 fallback; short/numeric lines skipped before classification; detection
  failures on individual lines are swallowed (treated as not-a-finding); case-insensitive
  backend selection via str.lower; findings render live at up to 12 refreshes per second
  with a hard cap of 15 visible rows."""

from __future__ import annotations
import argparse
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sys
from typing import Any, Literal, cast

from dh import SKIP_DIRS, atomic_write
from loguru import logger
from rich.console import Console, Group


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

Backend = Literal["langdetect", "lingua", "pycld2", "gcld3", "py3langid", "langid"]

LIVE_FINDING_LIMIT: int = 15


@dataclass(frozen=True, slots=True)
class Detection:
    """Store a backend's language code and optional calibrated confidence."""

    language: str
    confidence: float | None


@dataclass(frozen=True, slots=True)
class Finding:
    """Represent one non-English source line in the JSON report."""

    file: str
    line: int
    language: str
    confidence: float | None
    text: str


class LanguageDetector:
    """Load one optional language-identification backend and expose a common API."""

    def __init__(self, backend: Backend) -> None:
        """Initialize the selected backend, raising an install hint if absent."""
        import importlib

        from langdetect import DetectorFactory, detect_langs
        import langid
        from lingua import LanguageDetectorBuilder
        import py3langid

        self.backend = backend
        self._detector: Any
        if backend == "langdetect":
            try:
                pass
            except ImportError as exc:
                msg = "Install the default backend with: python -m pip install langdetect"
                raise RuntimeError(msg) from exc
            DetectorFactory.seed = 0
            self._detector = detect_langs
        elif backend == "lingua":
            try:
                pass
            except ImportError as exc:
                msg = "Install this backend with: python -m pip install lingua-language-detector"
                raise RuntimeError(msg) from exc
            self._detector = LanguageDetectorBuilder.from_all_languages().build()
        elif backend == "pycld2":
            try:
                pycld2 = importlib.import_module("pycld2")
            except ImportError as exc:
                msg = "Install this backend with: python -m pip install pycld2"
                raise RuntimeError(msg) from exc
            self._detector = pycld2
        elif backend == "gcld3":
            try:
                gcld3 = importlib.import_module("gcld3")
            except ImportError as exc:
                msg = "Install this backend with: python -m pip install gcld3"
                raise RuntimeError(msg) from exc
            self._detector = gcld3.NNetLanguageIdentifier(min_num_bytes=0, max_num_bytes=1000)
        elif backend == "py3langid":
            try:
                pass
            except ImportError as exc:
                msg = "Install this backend with: python -m pip install py3langid"
                raise RuntimeError(msg) from exc
            self._detector = py3langid
        else:
            try:
                pass
            except ImportError as exc:
                msg = "Install this additional backend with: python -m pip install langid"
                raise RuntimeError(msg) from exc
            self._detector = langid

    @staticmethod
    def _result(language: str, confidence: float | None) -> Detection | None:
        """Normalize a language label and discard the backend's unknown marker."""
        code = language.strip().lower()
        if code in {"", "un", "xx", "und", "unknown"}:
            return None
        return Detection(code, confidence)

    def detect(self, text: str) -> Detection | None:
        """Classify text and return its language code and confidence if available."""
        try:
            if self.backend == "langdetect":
                candidates = self._detector(text)
                if not candidates:
                    return None
                result = candidates[0]
                return self._result(result.lang, float(result.prob))
            if self.backend == "lingua":
                values = self._detector.compute_language_confidence_values(text)
                if not values:
                    return None
                result = values[0]
                code = result.language.iso_code_639_1
                language = code.name.lower() if code is not None else result.language.iso_code_639_3.name.lower()
                return self._result(language, float(result.value))
            if self.backend == "pycld2":
                _reliable, _bytes_found, details = self._detector.detect(text, bestEffort=True)
                if not details:
                    return None
                _name, code, percent, _score = details[0]
                return self._result(str(code), float(percent) / 100.0)
            if self.backend == "gcld3":
                result = self._detector.FindLanguage(text)
                if not result.language:
                    return None
                return self._result(result.language, float(result.probability))
            if self.backend == "py3langid":
                language, _score = self._detector.classify(text)
                return self._result(str(language), None)
            language, _score = self._detector.classify(text)
            return self._result(str(language), None)
        except Exception:
            # Optional classifiers can reject short or malformed snippets; keep scanning.
            return None


def iter_text_files(roots: list[Path], report_path: Path) -> tuple[list[Path], list[str]]:
    """Find unique regular files beneath roots and collect traversal errors."""
    found: dict[Path, Path] = {}
    errors: list[str] = []
    report_resolved = report_path.resolve()
    for root in roots:
        if root.is_file() and not root.is_symlink():
            candidates = [root]
        elif root.is_dir() and not root.is_symlink():
            candidates = []
            for current, directories, filenames in os.walk(root, followlinks=False):
                directories[:] = sorted(name for name in directories if name not in SKIP_DIRS)
                for filename in sorted(filenames):
                    candidate = Path(current) / filename
                    if not candidate.is_symlink():
                        candidates.append(candidate)
        else:
            errors.append(f"Input not found or not a regular file/directory: {root.name or '.'}")
            continue
        for candidate in candidates:
            try:
                resolved = candidate.resolve(strict=True)
            except OSError as exc:
                errors.append(f"Cannot access {candidate.name}: {exc}")
                continue
            if resolved != report_resolved:
                found.setdefault(resolved, candidate)
    return sorted(found.values(), key=lambda path: path.as_posix().casefold()), errors


def read_text_lines(path: Path) -> list[str] | None:
    """Read UTF-8 or Windows-1252 text, rejecting obvious binary files."""
    try:
        payload = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in payload:
        return None
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = payload.decode("cp1252")
        except UnicodeDecodeError:
            return None
    if text:
        controls = sum(ord(char) < 32 and char not in "\n\r\t\f\b" for char in text)
        if controls / len(text) > 0.01:
            return None
    return text.splitlines()


def _display_path(path: Path, working_directory: Path, roots: list[Path]) -> str:
    """Return a concise path relative to the most-specific supplied scan root."""
    resolved = path.resolve()
    containing_roots = [root.resolve() for root in roots if root.is_dir() and resolved.is_relative_to(root.resolve())]
    if containing_roots:
        root = max(containing_roots, key=lambda candidate: len(candidate.parts))
        relative = resolved.relative_to(root)
        if root != working_directory:
            return (Path(root.name) / relative).as_posix()
        return relative.as_posix()
    try:
        return resolved.relative_to(working_directory).as_posix()
    except ValueError:
        return (Path(path.parent.name) / path.name).as_posix()


def _has_enough_letters(text: str, minimum: int) -> bool:
    """Skip blank, numeric, and too-short lines that classifiers cannot judge well."""
    return sum(char.isalpha() for char in text) >= minimum


def _live_view(scanned: int, total: int, findings: list[Finding]) -> Group:
    """Build the refreshable progress text and recent-findings table."""
    from rich.table import Table
    from rich.text import Text

    heading = Text(f"Scanned {scanned}/{total} files · {len(findings)} non-English lines found", style="bold")
    table = Table(show_header=True, header_style="bold cyan", expand=True, box=None, padding=(0, 1))
    table.add_column("Location", no_wrap=True, overflow="ellipsis", max_width=32)
    table.add_column("Language", no_wrap=True, width=10)
    table.add_column("Found line", ratio=1, overflow="ellipsis")
    for finding in findings[-LIVE_FINDING_LIMIT:]:
        language = finding.language
        if finding.confidence is not None:
            language = f"{language} {finding.confidence:.2f}"
        table.add_row(f"{finding.file}:{finding.line}", language, Text(finding.text, no_wrap=True))
    if not findings:
        return Group(heading, Text("Waiting for non-English lines…", style="dim"))
    return Group(heading, table)


def scan_files(
    files: list[Path],
    detector: LanguageDetector,
    confidence_threshold: float,
    minimum_letters: int,
    console: Console,
    working_directory: Path,
    roots: list[Path],
) -> tuple[list[Finding], int, int, int]:
    """Scan files and update Rich Live immediately whenever a finding appears."""
    from rich.live import Live

    findings: list[Finding] = []
    scanned_lines = 0
    unreadable = 0
    with Live(_live_view(0, len(files), findings), console=console, refresh_per_second=12) as live:
        for file_index, path in enumerate(files, start=1):
            lines = read_text_lines(path)
            if lines is None:
                unreadable += 1
                live.update(_live_view(file_index, len(files), findings))
                continue
            display = _display_path(path, working_directory, roots)
            for line_number, line in enumerate(lines, start=1):
                scanned_lines += 1
                if not _has_enough_letters(line, minimum_letters):
                    continue
                result = detector.detect(line)
                if result is None or result.language == "en":
                    continue
                if result.confidence is not None and result.confidence < confidence_threshold:
                    continue
                findings.append(
                    Finding(
                        file=display,
                        line=line_number,
                        language=result.language,
                        confidence=result.confidence,
                        text=line,
                    )
                )
                # Force a refresh on each match so findings appear as soon as found.
                live.update(_live_view(file_index, len(files), findings), refresh=True)
            live.update(_live_view(file_index, len(files), findings))
    return findings, scanned_lines, unreadable, len(files)


def save_report(
    report_path: Path,
    backend: Backend,
    findings: list[Finding],
    files_scanned: int,
    lines_scanned: int,
    unreadable_files: int,
) -> None:
    """Write a UTF-8 JSON report with metadata and all findings."""
    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "backend": backend,
        "files_scanned": files_scanned,
        "lines_scanned": lines_scanned,
        "unreadable_or_binary_files": unreadable_files,
        "non_english_lines": len(findings),
        "findings": [asdict(finding) for finding in findings],
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(report_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _confidence_float(value: str) -> float:
    num = float(value)
    if not 0.0 <= num <= 1.0:
        msg = "must be between 0.0 and 1.0"
        raise argparse.ArgumentTypeError(msg)
    return num


def _positive_int(value: str) -> int:
    num = int(value)
    if num < 1:
        msg = "must be >= 1"
        raise argparse.ArgumentTypeError(msg)
    return num


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(
        description="Detect non-English lines under the given paths and save a JSON report."
    )
    parser.add_argument(
        "paths", nargs="*", type=Path, help="Files/directories to scan; defaults to the current directory recursively."
    )
    parser.add_argument(
        "-b",
        "--backend",
        type=str.lower,
        choices=("langdetect", "lingua", "pycld2", "gcld3", "py3langid", "langid"),
        default="langdetect",
        help="Language detector: langdetect, lingua, pycld2, gcld3, py3langid, or langid.",
    )
    parser.add_argument(
        "-o", "--report", type=Path, default=Path("noneng-report.json"), help="JSON report destination."
    )
    parser.add_argument(
        "-m",
        "--min-confidence",
        type=_confidence_float,
        default=0.80,
        help="Minimum backend confidence when available.",
    )
    parser.add_argument(
        "-M", "--min-letters", type=_positive_int, default=4, help="Ignore lines with fewer alphabetic characters."
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Detect non-English lines under the given paths and save a JSON report."""
    from rich.text import Text

    args = build_parser().parse_args(argv)
    paths: list[Path] = args.paths
    backend: Backend = cast("Backend", args.backend)
    report: Path = args.report
    min_confidence: float = args.min_confidence
    min_letters: int = args.min_letters
    err_console = Console(stderr=True)
    try:
        detector = LanguageDetector(backend)
    except RuntimeError as exc:
        err_console.print(str(exc), style="red")
        return 2

    working_directory = Path.cwd().resolve()
    roots = paths or [working_directory]
    report_path = report if report.is_absolute() else working_directory / report
    files, errors = iter_text_files(roots, report_path)
    console = Console()
    for error in errors:
        err_console.print(Text(error, style="yellow"))

    findings, line_count, unreadable, file_count = scan_files(
        files, detector, min_confidence, min_letters, console, working_directory, roots
    )
    console.print()
    try:
        save_report(report_path, backend, findings, file_count, line_count, unreadable)
    except OSError as exc:
        err_console.print(f"Could not save JSON report: {exc}", style="red")
        return 1

    console.print(f"Found {len(findings)} non-English lines in {file_count} files; report saved to {report_path.name}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
