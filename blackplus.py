#!/data/data/com.termux/files/usr/bin/env python
"""
black-plus: Black formatter (line-length 120, py311) with adoption
features.

Uses Black's public API: black.format_str(src, mode=black.Mode(...))

and layers on: --ratchet GIT_REF only format lines changed since
GIT_REF --interactive / -i show diff and prompt before writing
--explain heuristic classification of Black's changes --no-cache
disable .black-plus-cache.json --check / --diff / --quiet / --verbose

Config typo hints are printed for pyproject.toml [tool.black] keys.

"""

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
