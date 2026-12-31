#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: apply_patch.py - apply git-style .patch files, no git needed.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ CLI (shebang '#!/data/data/com.termux/files/usr/bin/env
  python', 'from __future__ import annotations') that parses git-style unified-diff patch
  files itself (no git repo, git apply, or patch binary) and applies them to plain source
  files, writing results into an output directory.
- Defaults: patch files and sources live in the current directory; results go to ./output
  (mirroring the paths used inside the patches); sections whose source file does not exist
  are skipped, not created.
- Third-party imports: 'from loguru import logger' (at import time call logger.remove() then
  logger.add(sys.stderr, level=os.environ.get('LOGURU_LEVEL', 'INFO'), format '<green>
  {time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>'); all
  run-time messages actually go through print, the logger is only configured. Also 'from dh
  import atomic_write' where dh is a sibling helper module (not part of this file) exposing
  atomic_write(path: Path, data: bytes) -> None that writes bytes durably via a temp file and
  os.replace.
- Stdlib: argparse, dataclasses (dataclass, field), fnmatch.translate, os, pathlib (Path,
  PurePosixPath), re, shutil, stat, sys; collections.abc Iterable/Iterator/Sequence only
  under TYPE_CHECKING. Constants ENCODING = 'utf-8', ERRORS = 'surrogateescape'.

CLI SURFACE (build_parser(); description 'Apply .patch files to the corresponding source
files, writing the patched results into an output directory.', formatter_class
argparse.RawDescriptionHelpFormatter, epilog 'By default: patches and sources are in the
current directory, results go to ./output, and sections for missing files are skipped.')
- patch_files: positional, nargs='*', metavar PATCH - optional explicit patch file(s); by
  default all *.patch/*.diff in the patch directory are used.
- -p/--patches: action='append', metavar GLOB - glob(s) for patch files (default: *.patch and
  *.diff); repeatable.
- -P/--patch-dir default '.' (metavar DIR); -s/--source-dir default '.'; -o/--output-dir
  default 'output'.
- -l/--layout: choices ('auto', 'flat', 'by-patch'), default 'auto' - flat: output/<path>;
  by-patch: output/<patch>/<path>; auto: flat plus per-patch copies for paths appearing in
  more than one patch.
- -n/--new-files: choices ('skip', 'create'), default 'skip' - what to do with
  '--- /dev/null' sections.
- -m/--max-offset: type=int, default 0, metavar N - max line offset when locating a hunk
  (0 = search whole file).
- -i/--ignore-whitespace: store_true - match hunk context ignoring surrounding whitespace.
- -c/--clean: store_true - empty the output directory before writing.
- -d/--dry-run: store_true - check patches without writing anything.
- -S/--strict: store_true - exit 1 if any section could not be applied.
- -v/--verbose: store_true - print every file section. -q/--quiet: suppress the summary.
- main(argv: Sequence[str] | None = None) -> int: expand directory-valued positional
  patch_files via a recursive scan keeping files with suffix .patch/.diff (lowercase); set
  args.explicit_patches to the positional names (including expanded ones) whose suffix is
  .patch or .diff (others are dropped silently); default args.patches to ['*.patch',
  '*.diff'] when unset; delegate to run(args). __main__ guard: raise SystemExit(main()).

DATA MODEL
- @dataclass Line: text: str; eol: str = '\n' - one physical line with its own ending.
- @dataclass HunkLine: tag: str (' ' context, '-' removal, '+' addition); text: str;
  no_newline: bool = False.
- @dataclass Hunk: old_start: int; old_count: int; new_start: int; new_count: int; lines:
  list[HunkLine] = field(default_factory=list); heading: str = ''. Property anchor: 0-based
  expected index in the old file, old_start - 1 when old_count > 0 else old_start (a pure
  insertion goes after the named line). Property old_lines: lines with tag in ' -'.
- @dataclass FileDiff: old_path: str | None = None; new_path: str | None = None; hunks:
  list[Hunk] = field(default_factory=list); binary: bool = False; header: list[str] =
  field(default_factory=list); paths_set: bool = False. Properties: is_new (old_path None and
  new_path set), is_deleted (new_path None and old_path set), target (new_path else
  old_path).
- PatchError(Exception): a hunk did not match the source file (also raised for unsupported
  hunk headers).
- @dataclass Stats: patches, applied, missing, skipped, failed, written, per_patch_copies -
  all int, default 0.
- read_text(path) decodes bytes with UTF-8/surrogateescape; write_text(path, text) creates
  parent dirs then atomic_write(path, text.encode(ENCODING, ERRORS)).

LINE & EOL HANDLING
- split_lines(text): split on '\n'; the final empty part (trailing newline) is dropped;
  every line gets eol '\n' except a last line without newline which gets ''; a part ending
  '\r' before its '\n' is stored with text minus '\r' and eol '\r\n'. Empty text -> [].
- render(lines): ''.join(text + eol).
- dominant_eol(lines, fallback='\n'): the most frequent non-empty eol, else fallback.
- split_patch_lines(text): logical lines plus the patch's own EOL; CRLF is detected when
  more than half the lines end '\r', in which case every '\r' suffix is stripped and the
  EOL is '\r\n', else '\n'.

PATH HANDLING
- unquote_path(value): git C-style quoted paths; without surrounding double quotes return
  as-is; inside quotes decode backslash escapes via a table (n, t, r, b, f, v, a, backslash,
  double quote), octal escapes of up to 3 digits masked to one byte, any other escaped char
  emitted verbatim; bytes assembled then decoded UTF-8/surrogateescape.
- clean_path(path): '/dev/null', 'dev/null' and '' -> None, else unchanged.
- normalise_paths(old, new): take the tab-free, stripped, unquoted operands; strip the
  conventional 'a/' and 'b/' prefixes when both carry them, when only old has 'a/' and new
  is '/dev/null', or when old is '/dev/null' and new has 'b/'; otherwise return unchanged.
- safe_relative(path): reject empty, paths starting '/' or backslash; convert backslashes to
  '/'; reject when any PurePosixPath component is '..' or the first component looks like a
  Windows drive letter (letter + colon); else return the normalised path.

PATCH PARSING (parse_patch(text) -> tuple[list[FileDiff], str])
- Line-driven state machine over split_patch_lines output. 'diff --git ' starts a new
  FileDiff (the line recorded in header); when the line also matches the diff --git regex
  (literal 'diff --git', then two operands each a double-quoted string or a non-space run,
  optional trailing whitespace) set old_path/new_path via normalise_paths + clean_path.
- '--- ' immediately followed by '+++ ' starts (or restarts when the current section already
  has paths or hunks) a FileDiff and sets its paths, marking paths_set. Lines starting
  '@@ ' (or '@@@ ') parse a hunk via read_hunk. Lines starting with any HEADER_MARKERS
  prefix ('index ', 'old mode ', 'new mode ', 'new file mode ', 'deleted file mode ',
  'similarity index ', 'dissimilarity index ', 'rename from ', 'rename to ', 'copy from ',
  'copy to ', 'Binary files ', 'GIT binary patch', 'literal ', 'delta ') are appended to the
  current header; 'Binary files ' and 'GIT binary patch' also set binary=True. All other
  lines are ignored. Sections whose target is None are dropped; return (diffs, patch EOL).
- read_hunk(lines, index) -> (Hunk, next_index): the header must match '@@ -N[,M] +K[,L] @@'
  plus optional heading (missing counts default to 1); consume body lines until old_seen and
  new_seen reach the declared counts; a body line starting backslash sets no_newline on the
  last collected HunkLine and is consumed (also trailing ones); 'diff --git ' stops the hunk;
  an empty body line counts as context ' ' with empty text; otherwise the first char is the
  tag when it is one of space/'+'/'-', else the whole line is context; stop early when a
  count is exceeded. Unsupported headers raise PatchError('unsupported hunk header: {line!r}').

HUNK MATCHING & APPLICATION
- comparison_text(text, ignore_whitespace): drop a trailing '\r'; strip() when
  ignore_whitespace, else unchanged.
- find_match(source, hunk, hint, min_pos, ignore_whitespace, max_offset) -> int | None: with
  no old lines return the hint clamped into [min_pos, len(source)]; candidate positions run
  up to len(source) - len(old_lines); test the clamped hint first, then scan outward one
  line at a time (low then high) up to max_offset lines, or the whole file when max_offset
  is 0; a candidate matches when every old hunk line equals the corresponding source line
  under comparison_text; None when nothing matches.
- apply_hunks(source, hunks, *, default_eol='\n', ignore_whitespace=False, max_offset=0) ->
  list[Line]: walk the source once, hunks in order; hint is hunk.anchor adjusted by the
  accumulated offset; on no match raise PatchError('hunk #{n} (@@ -{old_start},{old_count}
  +{new_start},{new_count} @@) does not match the source file'); copy untouched source up to
  the match; context lines are copied from the source (verbatim EOLs), '-' lines skip one
  source line, '+' lines append Line(text, eol) where eol is default_eol, '\r\n' when the
  text ends '\r' (stripped), or '' when no_newline is set; running past the end of the
  source raises PatchError('hunk #{n} runs past the end of the source file'); the offset
  updates to match - anchor each hunk; the tail of the source is appended at the end.

DISCOVERY & OUTPUT LAYOUT
- _scandir_glob(root, pattern, *, recursive=False): drop-in for Path.glob/rglob backed by
  os.scandir: fnmatch.translate per '/'-separated component (dotfiles matched), '**' only as
  a whole component, symlinked directories never descended, absolute patterns raise
  NotImplementedError, empty non-recursive patterns raise ValueError.
- discover_patches(patch_dir, patterns): bare patterns (no '/' or backslash) are matched
  recursively, path-like patterns non-recursively; only files kept; result sorted by name.
- output_paths(output_dir, patch, target, layout, collision) -> list[Path]: 'flat'/'auto'
  add output_dir/target; 'by-patch' or ('auto' and collision) add
  output_dir/patch.stem/target; deduplicated in order.
- Collision detection: a target touched (non-deleted sections) by more than one patch.

RUN PIPELINE (run(args) -> int)
- Resolve patch/source dirs; a missing dir prints 'error: patch directory does not exist:
  {dir}' or 'error: source directory does not exist: {dir}' to stderr and returns 2.
- Explicit patches (positional args, saved by main as args.explicit_patches): absolute paths
  pass through, relative existing files stay relative to the CWD, anything else resolves
  under patch_dir; only existing files survive, sorted by name; otherwise discover via the
  -p globs. No patches: 'error: patch file(s) not found: {names}' (explicit case) or 'error:
  no patch files matching {globs} in {dir}' to stderr, return 2.
- Parse each patch (read errors or PatchError -> 'error: cannot parse {name}: {exc}',
  return 2). --clean with an existing output dir (and not --dry-run) removes it (rmtree or
  unlink); the output dir is created unless --dry-run.
- Per patch (verbose header '[{patch.name}] {n} file section(s)') and per section:
  - unsafe/None target: skipped++, verbose '  skip  {target!r}: unsafe or missing path'.
  - deleted section: skipped++; unless dry-run unlink every output path (missing_ok);
    verbose '  drop  {target}: deleted by patch'.
  - binary section: skipped++; verbose '  skip  {target}: binary patches are not supported'.
  - new-file section with --new-files skip: missing++; verbose '  skip  {target}: source
    file does not exist (new file)'; with create: start from empty source, mode 0o644.
  - modified file: source is source_dir/(old_path or target); missing -> missing++ with
    verbose '  skip  {target}: source file does not exist'; read failure -> failed++ and
    '  FAIL  {target}: cannot read source ({exc})' on stderr; mode is the source's
    stat.S_IMODE.
  - zero hunks: result is a copy of the source lines; otherwise apply_hunks with
    default_eol = dominant_eol(source_lines, patch_eol), ignore_whitespace and max_offset
    from the args; PatchError -> failed++ and '  FAIL  [{patch.name}] {target}: {exc}' on
    stderr, continue.
  - applied++ (verbose '  ok    {target} ({n} hunk(s))'); dry-run stops here. Write every
    output path with write_text + os.chmod(mode), counting written; write failures -> failed++
    and '  FAIL  {out}: cannot write ({exc})' on stderr. When a per-patch copy was written,
    per_patch_copies++.
- Summary (unless --quiet): 'Patches: {p} | applied: {a} file(s) ({w} written to {outdir}) |
  skipped missing: {m} | skipped other: {s} | failed: {f}'; when per-patch copies exist also
  'Note: {n} result(s) also saved per patch under {outdir}/<patch-name>/ (several patches
  touch the same path); the flat copy holds the last successfully applied patch.'
- Exit: 1 when stats.failed and --strict, else 0. (Exit 2 is reserved for the usage/IO
  errors above.)

EDGE CASES & ERROR HANDLING
- Unreadable/malformed patches abort the whole run (exit 2); a hunk that fails to match
  fails only its section (exit 1 only with --strict).
- Text is decoded UTF-8 with surrogateescape throughout; per-line EOLs (\n, \r\n, missing
  final newline) are preserved; patch files themselves may be CRLF.
- Quoted paths with spaces/escapes, '/dev/null' new/deleted sections, mode-only and binary
  headers, mail-style junk lines and multi-file plain unified diffs are all handled.
- Output never overwrites the source tree; the output dir can be wiped with --clean.

NON-FUNCTIONAL
- Atomic result writes via dh.atomic_write; source permissions are replicated with chmod.
- Matching cost is O(lines) per candidate position with an outward-from-hint search so
  well-formed patches apply in near-linear time; --max-offset bounds the fuzz window.
- Whole files are held in memory (fine for source-sized files); no concurrency."""

from __future__ import annotations
import argparse
from dataclasses import dataclass, field
from fnmatch import translate
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
from typing import TYPE_CHECKING

from dh import atomic_write
from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence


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


@dataclass
class Line:
    """One physical line of a file, with its own line ending preserved."""

    text: str
    eol: str = "\n"


@dataclass
class HunkLine:
    """One line of a hunk body: ' ' context, '-' removal, '+' addition."""

    tag: str
    text: str
    no_newline: bool = False


@dataclass
class Hunk:
    """Store old_start, old_count, new_start, new_count, lines and related state."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: list[HunkLine] = field(default_factory=list)
    heading: str = ""

    @property
    def anchor(self) -> int:
        """0-based index at which this hunk is expected in the old file.

        A hunk with no old lines is a pure insertion and is placed *after* the
        line named by ``old_start`` (git emits ``@@ -41,0 +42,3 @@``).
        """
        return self.old_start - 1 if self.old_count else self.old_start

    @property
    def old_lines(self) -> list[HunkLine]:
        """Return the old lines."""
        return [line for line in self.lines if line.tag in " -"]


@dataclass
class FileDiff:
    """One ``diff --git`` (or plain unified diff) section."""

    old_path: str | None = None
    new_path: str | None = None
    hunks: list[Hunk] = field(default_factory=list)
    binary: bool = False
    header: list[str] = field(default_factory=list)
    paths_set: bool = False

    @property
    def is_new(self) -> bool:
        """Return whether new."""
        return self.old_path is None and self.new_path is not None

    @property
    def is_deleted(self) -> bool:
        """Return whether deleted."""
        return self.new_path is None and self.old_path is not None

    @property
    def target(self) -> str | None:
        """Return the target."""
        return self.new_path if self.new_path is not None else self.old_path


class PatchError(Exception):
    """A hunk did not match the source file."""


ENCODING: str = "utf-8"
ERRORS: str = "surrogateescape"


def read_text(path: Path) -> str:
    """Read text."""
    return path.read_bytes().decode(ENCODING, ERRORS)


def write_text(path: Path, text: str) -> None:
    """Write text."""
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, text.encode(ENCODING, ERRORS))


def split_lines(text: str) -> list[Line]:
    """Split file text into lines, keeping each line's own EOL marker."""
    if not text:
        return []
    parts = text.split("\n")
    eols = ["\n"] * (len(parts) - 1) + [""]
    if parts[-1] == "":
        parts.pop()
        eols.pop()
    result: list[Line] = []
    for content, eol in zip(parts, eols):
        if eol == "\n" and content.endswith("\r"):
            content, eol = content[:-1], "\r\n"
        result.append(Line(content, eol))
    return result


def render(lines: Iterable[Line]) -> str:
    return "".join(line.text + line.eol for line in lines)


def dominant_eol(lines: Sequence[Line], fallback: str = "\n") -> str:
    counts: dict[str, int] = {}
    for line in lines:
        if line.eol:
            counts[line.eol] = counts.get(line.eol, 0) + 1
    if not counts:
        return fallback
    return max(counts, key=lambda eol: counts[eol])


HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
DIFF_GIT_RE = re.compile(r'^diff --git (?P<old>"[^"]*"|\S+) (?P<new>"[^"]*"|\S+)\s*$')
HEADER_MARKERS: tuple[str, ...] = (
    "index ",
    "old mode ",
    "new mode ",
    "new file mode ",
    "deleted file mode ",
    "similarity index ",
    "dissimilarity index ",
    "rename from ",
    "rename to ",
    "copy from ",
    "copy to ",
    "Binary files ",
    "GIT binary patch",
    "literal ",
    "delta ",
)
_ESCAPES: dict[str, str] = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "b": "\b",
    "f": "\f",
    "v": "\v",
    "a": "\a",
    "\\": "\\",
    '"': '"',
}


def unquote_path(value: str) -> str:
    """Unquote a git C-style quoted path (``"a/my\\ file.py"``)."""
    if len(value) < 2 or not (value.startswith('"') and value.endswith('"')):
        return value
    body = value[1:-1]
    out = bytearray()
    i = 0
    while i < len(body):
        char = body[i]
        if char == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt in _ESCAPES:
                out.extend(_ESCAPES[nxt].encode(ENCODING))
                i += 2
            elif nxt in "01234567":
                j = i + 1
                digits = ""
                while j < len(body) and len(digits) < 3 and body[j] in "01234567":
                    digits += body[j]
                    j += 1
                out.append(int(digits, 8) & 0xFF)
                i = j
            else:
                out.extend(nxt.encode(ENCODING, ERRORS))
                i += 2
        else:
            out.extend(char.encode(ENCODING, ERRORS))
            i += 1
    return out.decode(ENCODING, ERRORS)


def clean_path(path: str) -> str | None:
    """Turn an (already unquoted) ``---``/``+++`` operand into a path."""
    if path in ("/dev/null", "dev/null", ""):
        return None
    return path


def normalise_paths(old: str, new: str) -> tuple[str, str]:
    """Strip the conventional ``a/`` and ``b/`` prefixes of git diffs."""
    old = unquote_path(old.split("\t", 1)[0].strip())
    new = unquote_path(new.split("\t", 1)[0].strip())
    if old.startswith("a/") and new.startswith("b/"):
        return old[2:], new[2:]
    if old.startswith("a/") and new == "/dev/null":
        return old[2:], new
    if old == "/dev/null" and new.startswith("b/"):
        return old, new[2:]
    return old, new


def safe_relative(path: str) -> str | None:
    """Reject absolute paths and paths that would escape the output dir."""
    if not path or path.startswith(("/", "\\")):
        return None
    normalised = path.replace("\\", "/")
    parts = PurePosixPath(normalised).parts
    if ".." in parts or re.match(r"^[A-Za-z]:", parts[0] if parts else ""):
        return None
    return normalised


def split_patch_lines(text: str) -> tuple[list[str], str]:
    """Split patch text into logical lines; return them plus the patch's EOL."""
    raw = text.split("\n")
    if raw and raw[-1] == "":
        raw.pop()
    crlf = bool(raw) and sum(1 for line in raw if line.endswith("\r")) > len(raw) // 2
    if crlf:
        raw = [line.removesuffix("\r") for line in raw]
        eol = "\r\n"
    else:
        eol = "\n"
    return raw, eol


def read_hunk(lines: list[str], index: int) -> tuple[Hunk, int]:
    """Parse a hunk, consuming exactly as many body lines as its header says."""
    match = HUNK_RE.match(lines[index])
    if match is None:
        msg = f"unsupported hunk header: {lines[index]!r}"
        raise PatchError(msg)
    hunk = Hunk(
        old_start=int(match.group(1)),
        old_count=int(match.group(2) or 1),
        new_start=int(match.group(3)),
        new_count=int(match.group(4) or 1),
        heading=match.group(5).strip(),
    )
    i = index + 1
    old_seen = new_seen = 0
    while i < len(lines) and (old_seen < hunk.old_count or new_seen < hunk.new_count):
        raw = lines[i]
        if raw.startswith("\\"):
            if hunk.lines:
                hunk.lines[-1].no_newline = True
            i += 1
            continue
        if raw.startswith("diff --git "):
            break
        if raw == "":
            tag, content = " ", ""
        else:
            tag, content = raw[0], raw[1:]
            if tag not in " +-":
                tag, content = " ", raw
        if tag in " -":
            old_seen += 1
        if tag in " +":
            new_seen += 1
        if old_seen > hunk.old_count or new_seen > hunk.new_count:
            break
        hunk.lines.append(HunkLine(tag, content))
        i += 1
    while i < len(lines) and lines[i].startswith("\\"):
        if hunk.lines:
            hunk.lines[-1].no_newline = True
        i += 1
    return hunk, i


def parse_patch(text: str) -> tuple[list[FileDiff], str]:
    """Parse every file section of one patch file.

    Supports both ``diff --git`` style patches and plain multi-file unified
    diffs, mail headers, quoted paths, binary markers and "/dev/null" sections.
    """
    lines, patch_eol = split_patch_lines(text)
    diffs: list[FileDiff] = []
    current: FileDiff | None = None
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("diff --git "):
            current = FileDiff(header=[line])
            diffs.append(current)
            header_match = DIFF_GIT_RE.match(line)
            if header_match:
                old_raw, new_raw = normalise_paths(header_match.group("old"), header_match.group("new"))
                current.old_path = clean_path(old_raw)
                current.new_path = clean_path(new_raw)
            i += 1
            continue
        if line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            old_raw, new_raw = normalise_paths(line[4:].strip(), lines[i + 1][4:].strip())
            if current is None or current.paths_set or current.hunks:
                current = FileDiff()
                diffs.append(current)
            current.old_path = clean_path(old_raw)
            current.new_path = clean_path(new_raw)
            current.paths_set = True
            i += 2
            continue
        if line.startswith(("@@ ", "@@@ ")):
            if current is None:
                current = FileDiff()
                diffs.append(current)
            hunk, i = read_hunk(lines, i)
            current.hunks.append(hunk)
            continue
        if line.startswith(HEADER_MARKERS):
            if current is None:
                current = FileDiff()
                diffs.append(current)
            current.header.append(line)
            if line.startswith(("Binary files ", "GIT binary patch")):
                current.binary = True
            i += 1
            continue
        i += 1
    return [d for d in diffs if d.target is not None], patch_eol


def comparison_text(text: str, ignore_whitespace: bool) -> str:
    text = text.removesuffix("\r")
    return text.strip() if ignore_whitespace else text


def find_match(
    source: Sequence[Line], hunk: Hunk, hint: int, min_pos: int, ignore_whitespace: bool, max_offset: int
) -> int | None:
    """Find where a hunk applies, allowing line-number offsets like git does."""
    old_lines = hunk.old_lines
    if not old_lines:
        return min(max(hint, min_pos), len(source))
    limit = len(source) - len(old_lines)
    if limit < min_pos:
        return None

    def matches(pos: int) -> bool:
        if pos < min_pos or pos > limit:
            return False
        for offset, patch_line in enumerate(old_lines):
            expected = comparison_text(patch_line.text, ignore_whitespace)
            actual = comparison_text(source[pos + offset].text, ignore_whitespace)
            if expected != actual:
                return False
        return True

    hint = min(max(hint, min_pos), limit)
    if matches(hint):
        return hint
    bound = max_offset if max_offset > 0 else len(source)
    for distance in range(1, bound + 1):
        low, high = hint - distance, hint + distance
        if low < min_pos and high > limit:
            break
        if low >= min_pos and matches(low):
            return low
        if high <= limit and matches(high):
            return high
    return None


def apply_hunks(
    source: Sequence[Line],
    hunks: Sequence[Hunk],
    *,
    default_eol: str = "\n",
    ignore_whitespace: bool = False,
    max_offset: int = 0,
) -> list[Line]:
    """Apply all hunks of one file diff to ``source`` and return the new lines."""
    result: list[Line] = []
    pos = 0
    offset = 0
    for number, hunk in enumerate(hunks, 1):
        hint = hunk.anchor + offset
        match = find_match(source, hunk, hint, pos, ignore_whitespace, max_offset)
        if match is None:
            msg = (
                f"hunk #{number} (@@ -{hunk.old_start},{hunk.old_count} "
                f"+{hunk.new_start},{hunk.new_count} @@) does not match the source file"
            )
            raise PatchError(msg)
        result.extend(source[pos:match])
        pos = match
        for patch_line in hunk.lines:
            if patch_line.tag == " ":
                if pos >= len(source):
                    msg = f"hunk #{number} runs past the end of the source file"
                    raise PatchError(msg)
                result.append(source[pos])
                pos += 1
            elif patch_line.tag == "-":
                if pos >= len(source):
                    msg = f"hunk #{number} runs past the end of the source file"
                    raise PatchError(msg)
                pos += 1
            elif patch_line.tag == "+":
                text, eol = patch_line.text, default_eol
                if text.endswith("\r"):
                    text, eol = text[:-1], "\r\n"
                if patch_line.no_newline:
                    eol = ""
                result.append(Line(text, eol))
        offset = match - hunk.anchor
    result.extend(source[pos:])
    return result


@dataclass
class Stats:
    """Store patches, applied, missing, skipped, failed and related state."""

    patches: int = 0
    applied: int = 0
    missing: int = 0
    skipped: int = 0
    failed: int = 0
    written: int = 0
    per_patch_copies: int = 0


def discover_patches(patch_dir: Path, patterns: Sequence[str]) -> list[Path]:
    """Discover patches (bare patterns match recursively)."""
    found: set[Path] = set()
    for pattern in patterns:
        matches = (
            _scandir_glob(patch_dir, pattern, recursive=True)
            if "/" not in pattern and "\\" not in pattern
            else _scandir_glob(patch_dir, pattern)
        )
        for path in matches:
            if path.is_file():
                found.add(path)
    return sorted(found, key=lambda p: p.name)


def output_paths(output_dir: Path, patch: Path, target: str, layout: str, collision: bool) -> list[Path]:
    """Where to write one result, given the chosen output layout."""
    paths: list[Path] = []
    if layout != "by-patch":
        paths.append(output_dir / target)
    if layout == "by-patch" or (layout == "auto" and collision):
        paths.append(output_dir / patch.stem / target)
    unique: list[Path] = []
    for path in paths:
        if path not in unique:
            unique.append(path)
    return unique


def run(args: argparse.Namespace) -> int:
    patch_dir = Path(args.patch_dir).resolve()
    source_dir = Path(args.source_dir).resolve()
    output_dir = Path(args.output_dir)
    if not patch_dir.is_dir():
        print(f"error: patch directory does not exist: {patch_dir}", file=sys.stderr)
        return 2
    if not source_dir.is_dir():
        print(f"error: source directory does not exist: {source_dir}", file=sys.stderr)
        return 2
    explicit = [
        (path if path.is_absolute() else (path if path.is_file() else patch_dir / path)).resolve()
        for path in (Path(name) for name in getattr(args, "explicit_patches", []))
    ]
    patches = (
        sorted({p for p in explicit if p.is_file()}, key=lambda p: p.name)
        if explicit
        else discover_patches(patch_dir, args.patches)
    )
    if not patches:
        if explicit:
            print(f"error: patch file(s) not found: {', '.join(map(str, explicit))}", file=sys.stderr)
        else:
            print(f"error: no patch files matching {', '.join(args.patches)} in {patch_dir}", file=sys.stderr)
        return 2
    parsed: list[tuple[Path, list[FileDiff], str]] = []
    for patch in patches:
        try:
            diffs, patch_eol = parse_patch(read_text(patch))
        except (OSError, PatchError) as exc:
            print(f"error: cannot parse {patch.name}: {exc}", file=sys.stderr)
            return 2
        parsed.append((patch, diffs, patch_eol))
    counts: dict[str, set[str]] = {}
    for patch, diffs, _ in parsed:
        for diff in diffs:
            if diff.target and not diff.is_deleted:
                counts.setdefault(diff.target, set()).add(patch.name)
    collisions = {name for name, owners in counts.items() if len(owners) > 1}
    if args.clean and output_dir.exists() and not args.dry_run:
        if output_dir.is_dir():
            shutil.rmtree(output_dir)
        else:
            output_dir.unlink()
    if not args.dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)
    stats = Stats(patches=len(parsed))
    for patch, diffs, patch_eol in parsed:
        if args.verbose:
            print(f"[{patch.name}] {len(diffs)} file section(s)")
        for diff in diffs:
            target = diff.target
            if target is None or safe_relative(target) is None:
                stats.skipped += 1
                if args.verbose:
                    print(f"  skip  {target!r}: unsafe or missing path")
                continue
            if diff.is_deleted:
                stats.skipped += 1
                if not args.dry_run:
                    for out in output_paths(output_dir, patch, target, args.layout, target in collisions):
                        out.unlink(missing_ok=True)
                if args.verbose:
                    print(f"  drop  {target}: deleted by patch")
                continue
            if diff.binary:
                stats.skipped += 1
                if args.verbose:
                    print(f"  skip  {target}: binary patches are not supported")
                continue
            source_path = None
            mode = 0o644
            if diff.is_new:
                if args.new_files == "skip":
                    stats.missing += 1
                    if args.verbose:
                        print(f"  skip  {target}: source file does not exist (new file)")
                    continue
                source_lines: list[Line] = []
            else:
                source_path = source_dir / (diff.old_path or target)
                if not source_path.is_file():
                    stats.missing += 1
                    if args.verbose:
                        print(f"  skip  {target}: source file does not exist")
                    continue
                try:
                    source_lines = split_lines(read_text(source_path))
                    mode = stat.S_IMODE(source_path.stat().st_mode)
                except OSError as exc:
                    stats.failed += 1
                    print(f"  FAIL  {target}: cannot read source ({exc})", file=sys.stderr)
                    continue
            if not diff.hunks:
                result = list(source_lines)
            else:
                try:
                    result = apply_hunks(
                        source_lines,
                        diff.hunks,
                        default_eol=dominant_eol(source_lines, patch_eol),
                        ignore_whitespace=args.ignore_whitespace,
                        max_offset=args.max_offset,
                    )
                except PatchError as exc:
                    stats.failed += 1
                    print(f"  FAIL  [{patch.name}] {target}: {exc}", file=sys.stderr)
                    continue
            stats.applied += 1
            if args.verbose:
                print(f"  ok    {target} ({len(diff.hunks)} hunk(s))")
            if args.dry_run:
                continue
            collision = target in collisions
            per_patch = args.layout == "by-patch" or (args.layout == "auto" and collision)
            wrote_here = False
            for out in output_paths(output_dir, patch, target, args.layout, collision):
                try:
                    write_text(out, render(result))
                    os.chmod(out, mode)
                    stats.written += 1
                    wrote_here = True
                except OSError as exc:
                    stats.failed += 1
                    print(f"  FAIL  {out}: cannot write ({exc})", file=sys.stderr)
            if per_patch and wrote_here:
                stats.per_patch_copies += 1
    if not args.quiet:
        print(
            f"Patches: {stats.patches} | applied: {stats.applied} file(s) "
            f"({stats.written} written to {output_dir}) | "
            f"skipped missing: {stats.missing} | skipped other: {stats.skipped} | "
            f"failed: {stats.failed}"
        )
        if stats.per_patch_copies:
            print(
                f"Note: {stats.per_patch_copies} result(s) also saved per patch under "
                f"{output_dir}/<patch-name>/ (several patches touch the same path); "
                f"the flat copy holds the last successfully applied patch."
            )
    if stats.failed and args.strict:
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build parser."""
    parser = argparse.ArgumentParser(
        description="Apply .patch files to the corresponding source files, "
        "writing the patched results into an output directory.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="By default: patches and sources are in the current directory, "
        "results go to ./output, and sections for missing files are skipped.",
    )
    parser.add_argument(
        "patch_files",
        nargs="*",
        metavar="PATCH",
        help="optional explicit patch file(s); by default all *.patch/*.diff in the patch directory are used",
    )
    parser.add_argument(
        "-p",
        "--patches",
        action="append",
        metavar="GLOB",
        help="glob(s) for patch files (default: *.patch and *.diff); repeatable",
    )
    parser.add_argument(
        "-P", "--patch-dir", default=".", metavar="DIR", help="directory holding patch files (default: .)"
    )
    parser.add_argument(
        "-s", "--source-dir", default=".", metavar="DIR", help="directory holding the source files (default: .)"
    )
    parser.add_argument(
        "-o", "--output-dir", default="output", metavar="DIR", help="directory for the results (default: output)"
    )
    parser.add_argument(
        "-l",
        "--layout",
        choices=("auto", "flat", "by-patch"),
        default="auto",
        help="flat: output/<path>; by-patch: output/<patch>/<path>; "
        "auto: flat, plus per-patch copies for paths appearing "
        "in more than one patch (default)",
    )
    parser.add_argument(
        "-n",
        "--new-files",
        choices=("skip", "create"),
        default="skip",
        help="what to do with '--- /dev/null' sections: skip them (default) or create the file from the patch",
    )
    parser.add_argument(
        "-m",
        "--max-offset",
        type=int,
        default=0,
        metavar="N",
        help="max line offset when locating a hunk (0 = search whole file)",
    )
    parser.add_argument(
        "-i", "--ignore-whitespace", action="store_true", help="match hunk context ignoring surrounding whitespace"
    )
    parser.add_argument("-c", "--clean", action="store_true", help="empty the output directory before writing")
    parser.add_argument("-d", "--dry-run", action="store_true", help="check patches without writing anything")
    parser.add_argument(
        "-S", "--strict", action="store_true", help="exit with status 1 if any section could not be applied"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="print every file section")
    parser.add_argument("-q", "--quiet", action="store_true", help="suppress the summary")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command-line interface."""
    parser = build_parser()
    args = parser.parse_args(argv)
    patch_exts = {".patch", ".diff"}
    patch_names: list[str] = []
    for name in args.patch_files:
        path = Path(name)
        if path.is_dir():
            patch_names.extend(
                str(p)
                for p in sorted(_scandir_glob(path, "*", recursive=True))
                if p.is_file() and p.suffix.lower() in patch_exts
            )
        else:
            patch_names.append(name)
    args.explicit_patches = [name for name in patch_names if Path(name).suffix.lower() in patch_exts]
    if not args.patches:
        args.patches = ["*.patch", "*.diff"]
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
