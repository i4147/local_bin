#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: blackplus.py - Black wrapper with ratchet and cache extras.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ formatter front-end around Black's public API
  (black.format_str(src, mode=Mode(...))). All actual formatting is delegated to Black; this
  module adds: --ratchet GIT_REF (format only lines changed since a ref), --interactive,
  --explain, a .black-plus-cache.json cache, --check/--diff/--quiet/--verbose, and warnings
  for unknown [tool.black] keys in pyproject.toml.
- Shebang "#!/data/data/com.termux/files/usr/bin/env python" (Linux/Termux).
- Stdlib: argparse, contextlib, dataclasses (dataclass, field), difflib, fnmatch.translate,
  hashlib, json, os, pathlib.Path, re, sys, typing (Iterator, Optional, Sequence);
  tomllib and subprocess imported lazily inside the functions that use them.
- Third-party: black. At import time (after the helper _scandir_glob below is defined), try
  "import black" and "from black import Mode, TargetVersion"; on ImportError print
  "error: requires Black (pip install black)" to stderr and sys.exit(2).
- The module docstring is used nowhere programmatically; argparse uses its own strings.

PUBLIC INTERFACE (exact)
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  drop-in replacement for Path.glob()/Path.rglob() with identical pattern semantics (*, ?,
  [...], whole-component **; dotfiles matched; ** does not descend into symlinked
  directories) but implemented with os.scandir so entries are classified from directory
  data without extra stat() calls. recursive=True mirrors root.rglob(pattern) (prepends a
  ** component), otherwise mirrors root.glob(pattern). Pattern rules: leading "/" raises
  NotImplementedError("Non-relative patterns are unsupported"); empty pattern with
  recursive=False raises ValueError(f"Unacceptable pattern: {pattern!r}"); "**" appearing
  inside a non-whole component raises ValueError("Invalid pattern: '**' can only be an
  entire path component"). Non-dir root yields nothing. Matching uses
  re.compile(fnmatch.translate(part)).match per component; "" component (trailing slash)
  matches the directory itself; ".." components are traversed.
- @dataclass PlusConfig: line_length: int = 120; target_versions: set = field(
  default_factory=set); string_normalization: bool = True; preview: bool = False;
  ratchet: Optional[str] = None; interactive: bool = False; explain: bool = False.
  __post_init__(): when target_versions is empty, look up TargetVersion.PY311; if the
  installed Black lacks it print "warning: this Black build has no TargetVersion.PY311;
  target versions ignored" to stderr and keep the empty set, else use {PY311}.
  black_mode() -> black.Mode(line_length=..., target_versions=..., string_normalization=...,
  preview=...). mode_hash() -> sha256 hexdigest (first 16 chars) of json.dumps(sort_keys=True)
  of {"black_version": black.__version__, "line_length", "target_versions": sorted version
  .name strings, "string_normalization", "preview"}.
- CACHE_VERSION = 1.
- class FormatCache: __init__(self, path: Path, mode_hash: str) -> None -- load existing JSON
  file if it parses and its "version" equals CACHE_VERSION, taking its "entries" dict;
  JSONDecodeError/OSError leave the cache empty. is_clean(self, file: Path, content_hash:
  str) -> bool -- entry lookup by str(file.resolve()); True iff entry exists, its "mode_hash"
  equals the current mode_hash and its "output_hash" equals content_hash. mark_clean(self,
  file: Path, output_hash: str) -> None -- store {"mode_hash", "output_hash"} keyed by
  resolved path string. save(self) -> None -- write_text(json.dumps({"version":
  CACHE_VERSION, "entries": ...}, indent=2, sort_keys=True)), suppressing OSError.
- def ratchet_ranges(file: Path, git_ref: str) -> Optional[list[tuple[int, int]]] -- run
  ["git", "diff", "--unified=0", git_ref, "--", str(file)] with capture_output=True,
  text=True, timeout=10, check=False; return None on SubprocessError/FileNotFoundError or
  non-zero exit; otherwise parse hunk headers matching the regex
  ^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@ and collect 0-indexed half-open ranges
  (start_1 - 1, start_1 - 1 + count) where count defaults to 1 when the group is absent;
  count 0 (pure deletion) adds nothing.
- def _overlaps(ranges: Sequence[tuple[int, int]], start: int, end: int) -> bool -- any
  [s, e) intersects [start, end): s < end and e > start.
- def apply_ratchet(original: str, formatted: str, ranges: list[tuple[int, int]]) -> str --
  split both texts with splitlines(keepends=True); diff via
  difflib.SequenceMatcher(None, orig_lines, fmt_lines, autojunk=False); walk get_opcodes()
  skipping "equal"; for replace/delete hunks (i2 > i1) apply iff the original-side range
  [i1, i2) overlaps a ratchet range; for pure insertions apply iff [i1 - 1, i1 + 1)
  overlaps (insertion touches the neighboring lines); when a hunk applies, emit
  orig_lines[pos:i1] then fmt_lines[j1:j2] and set pos = i2; finally append
  orig_lines[pos:]. Conservative: hunks that join/split across a boundary are applied
  whole (never miss a change).
- def unified_diff(original: str, formatted: str, filename: str) -> str --
  "".join(difflib.unified_diff(..., fromfile=f"a/{filename}", tofile=f"b/{filename}"))
  over keepends lines.
- def _classify(orig_slice: list[str], fmt_slice: list[str]) -> list[str] -- heuristic
  reasons: more fmt lines -> "split ({n}{arrow}{m} lines)"; fewer -> "joined ({n}{arrow}{m}
  lines)" (arrow is chr(0x2192)); single quotes in original plus more double quotes in
  formatted -> "quotes {arrow} double"; tab in original -> "tabs {arrow} spaces"; two or
  more spaces in original while formatted (newlines stripped) has no "  +non-space" ->
  "multiple spaces {arrow} single"; any original line ending " \n" -> "trailing whitespace
  removed"; empty original but non-empty formatted -> "blank line(s) inserted"; non-empty
  original but empty formatted -> "blank line(s) removed"; any formatted line (lstripped)
  starting with "def " or "class " -> "def/class blank-line normalization"; if still empty,
  ["reformatted"].
- def explain_diff(original: str, formatted: str) -> str -- same SequenceMatcher walk; per
  non-equal opcode emit "lines {i1 + 1}-{i2}: {reasons joined by ', '}" then "  - {line}"
  for each original line and "  + {line}" for each formatted line (rstrip()ed); join with
  "\n".
- BLACK_CONFIG_KEYS: set[str] with exactly: line-length, target-version,
  skip-string-normalization, skip-magic-trailing-comma, preview, unstable,
  enable-unstable-feature, exclude, extend-exclude, force-exclude, include, extend-include,
  required-version, workers, color, diff, check, quiet, verbose, fast, safe, jupyter,
  python-cell-magics, pyi, ipynb.
- def validate_config(path: Path) -> None -- if the file is absent, return; parse with
  tomllib (binary open); any exception prints "warning: could not parse {path}: {e}" to
  stderr and returns; for every key in data["tool"]["black"] not in BLACK_CONFIG_KEYS,
  compute difflib.get_close_matches(key, BLACK_CONFIG_KEYS, n=1, cutoff=0.55) and print
  "warning: unknown [tool.black] key {key!r}{hint}" to stderr where hint is " {em dash}
  did you mean {match!r}?" when a match exists (em dash is chr(0x2014)) else empty.
- @dataclass FileResult: path: Path; changed: bool = False; errored: bool = False;
  skipped_clean: bool = False; error_message: str = "".
- def format_file(path: Path, config: PlusConfig, cache: Optional[FormatCache], *,
  check_only: bool, diff_only: bool) -> FileResult -- see pipeline below.
- def iter_files(paths: Sequence[Path]) -> Iterator[Path] -- for each path: files pass iff
  p.is_file() and suffix == ".py"; directories yield sorted(_scandir_glob(p, "*.py",
  recursive=True)) minus any path containing a component in skip_dirs = {".git",
  "__pycache__", ".venv", "venv", "node_modules"} (set intersection on f.parts).
- def build_parser() -> argparse.ArgumentParser and def main(argv: Optional[Sequence[str]]
  = None) -> int -- see CLI section.

FUNCTIONAL REQUIREMENTS (format_file pipeline)
- Read the file as UTF-8; OSError/UnicodeDecodeError -> errored=True, error_message=str(e).
- content_hash = sha256 of the original text encoded UTF-8. If a cache is present and
  is_clean(path, content_hash), return skipped_clean=True (no formatting work).
- Format with black.format_str(original, mode=config.black_mode()); black.InvalidInput ->
  errored with "cannot parse: {e}"; any other Exception -> errored with
  "{ExceptionTypeName}: {e}".
- When config.ratchet is set, compute ratchet_ranges(path, ratchet); if it returns ranges
  (not None), replace formatted with apply_ratchet(original, formatted, ranges). Git
  failures silently skip the ratchet (full format).
- If formatted == original: when a cache exists and not diff_only, mark_clean(path,
  content_hash); return unchanged result.
- changed=True. If config.explain: print "=== {path} ===", then explain_diff(...), then a
  blank line, all to stderr. If diff_only: print the unified diff to stdout and return.
  If config.interactive: print the unified diff to stdout, then input("Apply changes to
  {path}? [y/N] ") (strip+lower; EOFError counts as "n"); any answer other than "y"/"yes"
  resets changed=False and returns without writing.
- Unless check_only: write_text(formatted, encoding="utf-8") and, with a cache,
  mark_clean(path, sha256(formatted.encode()).hexdigest()).

CLI SURFACE (build_parser)
- prog="black-plus", description="Black (line-length 120, py311) + adoption features."
- positional "paths" nargs="*" default=["."] help "Files or directories (default: current
  directory)".
- --check store_true, help "Exit 1 if changes are needed; do not write".
- --diff store_true, help "Print unified diff to stdout; do not write".
- --interactive / -i store_true, help "Show diff and prompt before writing each file".
- --ratchet metavar="GIT_REF" default=None, help "Only format lines changed since GIT_REF
  (e.g. main)".
- --explain store_true, help "Print heuristic per-hunk reasons to stderr".
- --no-cache store_true, help "Disable .black-plus-cache.json".
- --config type=Path default=Path("pyproject.toml"), help "pyproject.toml to validate".
- --quiet / -q store_true; --verbose / -v store_true (no help text).
- --version action="version" version=f"black-plus (black {black.__version__})".

MAIN FLOW & EXIT CODES
- parse args (argv optional); validate_config(args.config); build PlusConfig(ratchet=...,
  interactive=..., explain=...); unless --quiet print "black-plus: -l 120 -t py311 (black
  {black.__version__})" to stderr; cache = None when --no-cache else
  FormatCache(Path(".black-plus-cache.json"), config.mode_hash()).
- files = list(iter_files([Path(p) for p in args.paths])); when empty print "No Python
  files found." to stderr and return 0.
- Per file call format_file(f, config, cache, check_only=args.check, diff_only=args.diff).
  errored -> print "error: {f}: {res.error_message}" to stderr. skipped_clean -> count it;
  with --verbose print "clean (cached): {f}" to stderr. changed -> with --check and not
  --diff print "would reformat: {f}" to stdout; elif not --quiet and not --diff print
  "reformatted: {f}" to stderr. else (unchanged, not cached) -> with --verbose print
  "clean: {f}" to stderr.
- After the loop: cache.save() when a cache exists; with --verbose print "summary: {n}
  files, {cached_clean} cached clean, {changes or no changes}" to stderr (the last token
  is "changes" when any file changed else "no changes").
- Exit codes: 123 if any file errored; 1 if --check and any file needs changes; else 0.
  Entry guard: sys.exit(main()).

EDGE CASES & ERROR HANDLING
- Black not installed: import-time message + exit 2 (before any CLI parsing).
- Black without TargetVersion.PY311: warning to stderr, empty target set.
- Unreadable/undecodable files: per-file error, continue, final exit 123.
- Unparseable Python (black.InvalidInput): "cannot parse: ..." per-file error, exit 123.
- Broken cache file: ignored silently (empty cache).
- Cache writes are best-effort (OSError suppressed); cache file is plain JSON, written at
  the end of the run only.
- Ratchet: git failures or a ref with no diff degrade to full-file formatting; deletions
  only are treated as nothing to format.
- Interactive prompt declined or EOF: file left untouched, reported as unchanged.
- Empty path list default "." walk skips VCS/venv/cache directories; sorted deterministic
  order.

NON-FUNCTIONAL
- Files are only written after formatting succeeds and (when interactive) confirmation;
  --check and --diff never write source files. The cache is keyed by resolved path plus a
  mode hash covering Black version, line length, target versions, string normalization and
  preview, so stale entries for other modes never skip work.
- Cache hit requires the file content hash to equal the previously formatted output hash.
- Determinism: file iteration sorted; diff output from difflib is deterministic."""

from __future__ import annotations
import argparse
import contextlib
from dataclasses import dataclass, field
import difflib
from fnmatch import translate
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Iterator, Optional, Sequence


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


try:
    import black
    from black import Mode, TargetVersion
except ImportError:
    print("error: requires Black (pip install black)", file=sys.stderr)
    sys.exit(2)


# =============================================================================
# Configuration
# =============================================================================


@dataclass
class PlusConfig:
    line_length: int = 120
    target_versions: set = field(default_factory=set)
    string_normalization: bool = True
    preview: bool = False
    ratchet: Optional[str] = None
    interactive: bool = False
    explain: bool = False

    def __post_init__(self) -> None:
        if not self.target_versions:
            py311 = getattr(TargetVersion, "PY311", None)
            if py311 is None:
                print("warning: this Black build has no TargetVersion.PY311; target versions ignored", file=sys.stderr)
                self.target_versions = set()
            else:
                self.target_versions = {py311}

    def black_mode(self) -> Mode:
        return Mode(
            line_length=self.line_length,
            target_versions=self.target_versions,
            string_normalization=self.string_normalization,
            preview=self.preview,
        )

    def mode_hash(self) -> str:
        """Stable hash of everything that affects Black's output."""
        payload = {
            "black_version": black.__version__,
            "line_length": self.line_length,
            "target_versions": sorted(v.name for v in self.target_versions),
            "string_normalization": self.string_normalization,
            "preview": self.preview,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


# =============================================================================
# Cache: keyed by (path → output_hash, mode_hash)
# =============================================================================

CACHE_VERSION = 1


class FormatCache:
    """Skip files whose current content equals the last known Black output
    for the same Black version + mode."""

    def __init__(self, path: Path, mode_hash: str) -> None:
        self.path = path
        self.mode_hash = mode_hash
        self.data: dict[str, dict] = {}
        if path.exists():
            try:
                loaded = json.loads(path.read_text())
                if loaded.get("version") == CACHE_VERSION:
                    self.data = loaded.get("entries", {})
            except (json.JSONDecodeError, OSError):
                pass

    def is_clean(self, file: Path, content_hash: str) -> bool:
        entry = self.data.get(str(file.resolve()))
        if not entry:
            return False
        return entry.get("mode_hash") == self.mode_hash and entry.get("output_hash") == content_hash

    def mark_clean(self, file: Path, output_hash: str) -> None:
        self.data[str(file.resolve())] = {"mode_hash": self.mode_hash, "output_hash": output_hash}

    def save(self) -> None:
        with contextlib.suppress(OSError):
            self.path.write_text(json.dumps({"version": CACHE_VERSION, "entries": self.data}, indent=2, sort_keys=True))


# =============================================================================
# Ratchet: format only lines changed since a git ref
# =============================================================================


def ratchet_ranges(file: Path, git_ref: str) -> Optional[list[tuple[int, int]]]:
    """Return 0-indexed, half-open [start, end) ranges of lines *added* in
    `file` relative to `git_ref`. Returns None if git fails."""
    import subprocess

    try:
        result = subprocess.run(
            ["git", "diff", "--unified=0", git_ref, "--", str(file)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (subprocess.SubprocessError, FileNotFoundError):
        return None
    if result.returncode != 0:
        return None
    ranges: list[tuple[int, int]] = []
    for line in result.stdout.splitlines():
        m = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
        if not m:
            continue
        start_1 = int(m.group(1))
        count = int(m.group(2)) if m.group(2) else 1
        if count > 0:
            ranges.append((start_1 - 1, start_1 - 1 + count))
        # count == 0 → pure deletion, nothing to format
    return ranges


def _overlaps(ranges: Sequence[tuple[int, int]], start: int, end: int) -> bool:
    """True if any [s, e) in ranges intersects [start, end)."""
    return any(s < end and e > start for s, e in ranges)


def apply_ratchet(original: str, formatted: str, ranges: list[tuple[int, int]]) -> str:
    """Splice Black's output into original only where it overlaps ratchet ranges.

    Trade-off: if Black joins/splits lines across a ratchet boundary, the whole
    hunk is applied (conservative *apply*, never *miss a change*).
    """
    orig_lines = original.splitlines(keepends=True)
    fmt_lines = formatted.splitlines(keepends=True)

    sm = difflib.SequenceMatcher(None, orig_lines, fmt_lines, autojunk=False)
    out: list[str] = []
    pos = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if i2 > i1:
            applies = _overlaps(ranges, i1, i2)
        else:
            # Pure insertion at i1: touches line i1-1 or i1
            applies = _overlaps(ranges, i1 - 1, i1 + 1)
        if applies:
            out.extend(orig_lines[pos:i1])
            out.extend(fmt_lines[j1:j2])
            pos = i2
    out.extend(orig_lines[pos:])
    return "".join(out)


# =============================================================================
# Diff + heuristic explain
# =============================================================================


def unified_diff(original: str, formatted: str, filename: str) -> str:
    return "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            formatted.splitlines(keepends=True),
            fromfile=f"a/{filename}",
            tofile=f"b/{filename}",
        )
    )


def _classify(orig_slice: list[str], fmt_slice: list[str]) -> list[str]:
    reasons: list[str] = []
    if len(fmt_slice) > len(orig_slice):
        reasons.append(f"split ({len(orig_slice)}→{len(fmt_slice)} lines)")
    elif len(fmt_slice) < len(orig_slice):
        reasons.append(f"joined ({len(orig_slice)}→{len(fmt_slice)} lines)")
    o, f = "".join(orig_slice), "".join(fmt_slice)
    if "'" in o and '"' in f and o.count('"') < f.count('"'):
        reasons.append("quotes → double")
    if "\t" in o:
        reasons.append("tabs → spaces")
    if re.search(r"  +", o) and not re.search(r"  +\S", f.replace("\n", "")):
        reasons.append("multiple spaces → single")
    if any(l.endswith(" \n") for l in orig_slice):
        reasons.append("trailing whitespace removed")
    if not orig_slice and fmt_slice:
        reasons.append("blank line(s) inserted")
    if orig_slice and not fmt_slice:
        reasons.append("blank line(s) removed")
    if any(l.lstrip().startswith(("def ", "class ")) for l in fmt_slice):
        reasons.append("def/class blank-line normalization")
    if not reasons:
        reasons.append("reformatted")
    return reasons


def explain_diff(original: str, formatted: str) -> str:
    """Heuristic per-hunk explanation of Black's changes.

    (Black doesn't expose per-line decisions, so this is a best-effort
    classifier built from the diff hunks themselves.)"""
    orig_lines = original.splitlines(keepends=True)
    fmt_lines = formatted.splitlines(keepends=True)
    sm = difflib.SequenceMatcher(None, orig_lines, fmt_lines, autojunk=False)
    out: list[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        reasons = _classify(orig_lines[i1:i2], fmt_lines[j1:j2])
        out.append(f"lines {i1 + 1}-{i2}: {', '.join(reasons)}")
        for l in orig_lines[i1:i2]:
            out.append(f"  - {l.rstrip()}")
        for l in fmt_lines[j1:j2]:
            out.append(f"  + {l.rstrip()}")
    return "\n".join(out)


# =============================================================================
# Config typo validation
# =============================================================================

# Keys Black accepts in [tool.black] (from black.parse_pyproject_toml)
BLACK_CONFIG_KEYS: set[str] = {
    "line-length",
    "target-version",
    "skip-string-normalization",
    "skip-magic-trailing-comma",
    "preview",
    "unstable",
    "enable-unstable-feature",
    "exclude",
    "extend-exclude",
    "force-exclude",
    "include",
    "extend-include",
    "required-version",
    "workers",
    "color",
    "diff",
    "check",
    "quiet",
    "verbose",
    "fast",
    "safe",
    "jupyter",
    "python-cell-magics",
    "pyi",
    "ipynb",
}


def validate_config(path: Path) -> None:
    """Warn about likely typos in pyproject.toml [tool.black]."""
    import tomllib

    if not path.exists():
        return
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except Exception as e:  # pragma: no cover
        print(f"warning: could not parse {path}: {e}", file=sys.stderr)
        return
    section = data.get("tool", {}).get("black", {})
    for key in section:
        if key not in BLACK_CONFIG_KEYS:
            matches = difflib.get_close_matches(key, BLACK_CONFIG_KEYS, n=1, cutoff=0.55)
            hint = f" — did you mean {matches[0]!r}?" if matches else ""
            print(f"warning: unknown [tool.black] key {key!r}{hint}", file=sys.stderr)


# =============================================================================
# Per-file processing
# =============================================================================


@dataclass
class FileResult:
    path: Path
    changed: bool = False
    errored: bool = False
    skipped_clean: bool = False
    error_message: str = ""


def format_file(
    path: Path, config: PlusConfig, cache: Optional[FormatCache], *, check_only: bool, diff_only: bool
) -> FileResult:
    res = FileResult(path=path)

    try:
        original = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        res.errored = True
        res.error_message = str(e)
        return res

    content_hash = hashlib.sha256(original.encode()).hexdigest()

    if cache is not None and cache.is_clean(path, content_hash):
        res.skipped_clean = True
        return res

    # --- Black, via its public API ---
    try:
        formatted = black.format_str(original, mode=config.black_mode())
    except black.InvalidInput as e:
        res.errored = True
        res.error_message = f"cannot parse: {e}"
        return res
    except Exception as e:
        res.errored = True
        res.error_message = f"{type(e).__name__}: {e}"
        return res

    # --- Ratchet filter ---
    if config.ratchet:
        ranges = ratchet_ranges(path, config.ratchet)
        if ranges is not None:
            formatted = apply_ratchet(original, formatted, ranges)

    if formatted == original:
        if cache is not None and not diff_only:
            cache.mark_clean(path, content_hash)
        return res

    res.changed = True

    if config.explain:
        print(f"=== {path} ===", file=sys.stderr)
        print(explain_diff(original, formatted), file=sys.stderr)
        print(file=sys.stderr)

    if diff_only:
        print(unified_diff(original, formatted, str(path)))
        return res

    if config.interactive:
        print(unified_diff(original, formatted, str(path)))
        try:
            answer = input(f"Apply changes to {path}? [y/N] ").strip().lower()
        except EOFError:
            answer = "n"
        if answer not in ("y", "yes"):
            res.changed = False
            return res

    if not check_only:
        path.write_text(formatted, encoding="utf-8")
        if cache is not None:
            cache.mark_clean(path, hashlib.sha256(formatted.encode()).hexdigest())

    return res


def iter_files(paths: Sequence[Path]) -> Iterator[Path]:
    skip_dirs = {".git", "__pycache__", ".venv", "venv", "node_modules"}
    for p in paths:
        if p.is_file() and p.suffix == ".py":
            yield p
        elif p.is_dir():
            for f in sorted(_scandir_glob(p, "*.py", recursive=True)):
                if set(f.parts) & skip_dirs:
                    continue
                yield f


# =============================================================================
# CLI
# =============================================================================


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="black-plus", description="Black (line-length 120, py311) + adoption features.")
    p.add_argument("paths", nargs="*", default=["."], help="Files or directories (default: current directory)")
    p.add_argument("--check", action="store_true", help="Exit 1 if changes are needed; do not write")
    p.add_argument("--diff", action="store_true", help="Print unified diff to stdout; do not write")
    p.add_argument("--interactive", "-i", action="store_true", help="Show diff and prompt before writing each file")
    p.add_argument(
        "--ratchet", metavar="GIT_REF", default=None, help="Only format lines changed since GIT_REF (e.g. main)"
    )
    p.add_argument("--explain", action="store_true", help="Print heuristic per-hunk reasons to stderr")
    p.add_argument("--no-cache", action="store_true", help="Disable .black-plus-cache.json")
    p.add_argument("--config", type=Path, default=Path("pyproject.toml"), help="pyproject.toml to validate")
    p.add_argument("--quiet", "-q", action="store_true")
    p.add_argument("--verbose", "-v", action="store_true")
    p.add_argument("--version", action="version", version=f"black-plus (black {black.__version__})")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    validate_config(args.config)

    config = PlusConfig(ratchet=args.ratchet, interactive=args.interactive, explain=args.explain)

    if not args.quiet:
        print(f"black-plus: -l 120 -t py311 (black {black.__version__})", file=sys.stderr)

    cache = None if args.no_cache else FormatCache(Path(".black-plus-cache.json"), config.mode_hash())

    files = list(iter_files([Path(p) for p in args.paths]))
    if not files:
        print("No Python files found.", file=sys.stderr)
        return 0

    any_changed = False
    any_errored = False
    cached_clean = 0

    for f in files:
        res = format_file(f, config, cache, check_only=args.check, diff_only=args.diff)

        if res.errored:
            any_errored = True
            print(f"error: {f}: {res.error_message}", file=sys.stderr)
            continue

        if res.skipped_clean:
            cached_clean += 1
            if args.verbose:
                print(f"clean (cached): {f}", file=sys.stderr)
            continue

        if res.changed:
            any_changed = True
            if args.check and not args.diff:
                print(f"would reformat: {f}")
            elif not args.quiet and not args.diff:
                print(f"reformatted: {f}", file=sys.stderr)
        elif args.verbose:
            print(f"clean: {f}", file=sys.stderr)

    if cache is not None:
        cache.save()

    if args.verbose:
        print(
            f"summary: {len(files)} files, {cached_clean} cached clean, {'changes' if any_changed else 'no changes'}",
            file=sys.stderr,
        )

    if any_errored:
        return 123
    if args.check and any_changed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
