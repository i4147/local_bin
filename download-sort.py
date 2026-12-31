#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: download-sort.py, a rule-based file sorter CLI with journaling.

PURPOSE & SCOPE
- Single-file CLI "sortplan" for Linux and Termux/Android; shebang
  "#!/data/data/com.termux/files/usr/bin/env python".
- Organizes files under a root (default the current directory; Downloads-style usage) by
  TOML-configured rules into destination templates, with a two-phase workflow: "plan" builds a
  JSON plan (dry run), "apply" executes a plan with a write-ahead journal, "undo" reverses a
  journal, "dedupe" quarantines content duplicates, "explain" shows the rule decision for one
  file. State lives under {root}/.download-sort (APP_DIR).
- Stdlib plus lazily imported optional packages: python-magic (mime sniffing), PIL (EXIF),
  pypdf (PDF metadata). Their imports sit at the top of the using functions unguarded (see
  ARCHITECTURE), so absence surfaces as per-file planning errors, not crashes.

FUNCTIONAL REQUIREMENTS
- Subcommands (argparse, prog "sortplan", description = the module docstring, i.e. this spec
  text; subparsers required):
  - plan [root] [-c CONFIG] [-o OUTPUT] [-j] [-r] [-f]: scan, plan, print, save.
  - apply -p/--plan PLAN [-y/--yes]: execute without --yes prints "Would apply {n}
    operations. Re-run with --yes to proceed." and exits 2.
  - undo (-l/--last | -P/--plan-id ID) [-R/--root ~/Downloads] [-s/--state-dir DIR].
  - dedupe [-O/--root ~/Downloads] [-b/--by content] [-k/--keep oldest|newest|shallowest]
    [-e/--recursive] [-F/--follow-symlinks] [-Y/--yes]; without --yes prints "Dedupe moves
    duplicate files into a reversible quarantine. Re-run with --yes to proceed." and exits 2.
  - explain FILENAME [-C/--config CONFIG] [-t/--root ROOT].
- Exit codes: 0 success; 1 for any per-operation failure or for a caught OSError/ValueError/
  KeyError/JSONDecodeError at top level (stderr "sortplan: {exc}"); 2 for the --yes gates.
- plan: loads config, walks the root (optionally recursive; symlinked files only with -f;
  never descends symlinked directories), skips files younger than general.min_age_days (default
  1 day), the state dir and the plan file itself; skips count as "skipped".
- Duplicate detection (plan and dedupe): group by lstat size, hash (SHA-256, 1 MiB chunks)
  only groups of two or more; the keeper is the oldest by (mtime_ns, casefolded path) in plan
  mode and per --keep in dedupe (oldest/newest by (mtime_ns, casefold), shallowest by
  (path depth, casefold)); duplicates are journalled and moved into
  {state_dir}/duplicates/{plan_id}/ preserving root-relative paths.
- Rules: config key "rule" is a list of tables; each has a "dest" template and optional
  "name"; matching uses the "match" table with keys "glob" (str or list, fnmatchcase on the
  basename), "extension"/"extensions" (str or list, case-insensitive, leading dot optional),
  "filename" (regex searched against the basename; named groups become template captures),
  "mime" (str or list, exact match), "min_size"/"max_size" (inclusive, parsed as "10", "1.5MB"
  etc. with decimal KB/MB/GB/TB multipliers). Rules are evaluated in priority order (glob or
  extension first, then filename, then mime, then anything else), preserving config order
  within a tier; the first full match wins.
- Destination: rule["dest"].format_map(context) where context holds regex captures plus
  defaults: name = stem, ext = suffix without dot lowercased or "no-extension", mime = sniffed
  mime with "/" replaced by "-", year/month/day from the date context. The moved file keeps its
  original basename inside that directory. Unknown fields raise ValueError "Rule {name!r}
  uses unknown template field {exc}".
- Date context priority: regex captures containing both year and month -> "filename-regex";
  filename date patterns r"(?<!\d)(20\d{2})[-_. ]([01]\d)(?:[-_. ]([0-3]\d))?(?!\d)" and
  r"(?<!\d)(20\d{2})([01]\d)([0-3]\d)(?!\d)" -> "filename-date"; embedded metadata (PDF
  creation date or first-page 20YY[-/]MM[-/]DD text, JPEG/TIFF EXIF DateTimeOriginal/DateTime
  parsed as "%Y:%m:%d %H:%M:%S", OOXML docProps/core.xml dcterms:created) bounded by
  general.max_inspect_ms (default 200) -> "embedded-metadata"; else file mtime ->
  "mtime-fallback" ("unknown" values when stat fails).
- Plan output (non-JSON): lines "PLAN {id}", "WOULD MOVE ({n} files, {GB:.2f} GB)", per action
  "  {dst}  <-  {src}"-style "  {dst}  <- {src}  [{rule}; date: {date_source}]", then
  "DUPLICATES ({n} files, {GB:.2f} GB; reversible quarantine)" with "  {path} == {keep}  keep
  oldest", then "UNSORTED ({n}) {ARROW} leave in place" ({ARROW} = chr(8594)), optionally
  "SKIPPED ({n}) {EM} recent, inaccessible, or unreadable" ({EM} = chr(8212)), "Plan saved to
  {plan_path}", "Run: sortplan apply --plan {plan_path} --yes". -j prints the plan JSON
  (ensure_ascii=False, indent=2) instead.
- apply: for each action then each duplicate: refuse when the source is missing; refuse when
  size or (when present) mtime_ns differs from the plan ("source changed since the plan was
  created"); resolve name collisions per general.on_conflict (rename/skip/conflicts_dir, see
  ARCHITECTURE; "SKIP collision: {src}" for skip); append the move record to the journal
  BEFORE moving (write-ahead); move without overwriting; print "MOVED {src} -> {dst}".
  Summary "Apply finished: {n} moved, {n} failed. Journal: {journal}"; exit 1 on failures.
- undo: reads the JSONL journal (ignoring torn lines with "Warning: ignoring incomplete
  journal line"), processes records newest-first; skips non-"move" ops; idempotent
  ("ALREADY RESTORED {src}" when the original already matches the recorded sha256); refuses to
  overwrite a modified destination ("destination was modified; refusing to restore: {dst}") or
  an occupied original ("original path is occupied; refusing to overwrite: {src}"); restores
  mtime via os.utime; prints "RESTORED {src}"; summary "Undo finished: {n} restored, {n}
  failed."; exit 1 on failures. -l picks the newest journal-*.jsonl by mtime_ns.
- explain: prints "File: {path}", "Size: {size} bytes", "MIME: {mime}", then either "Result:
  no rule matched; file would be left in place." or "Matched rule: {name}", "Captures: {json}",
  "Date source: {source}", "Destination: {dir}/{name}"; any error prints "Could not explain
  file: {exc}" to stderr and exits 1.

PUBLIC INTERFACE
- Constants: APP_DIR = ".download-sort"; CHUNK_SIZE = 1024 * 1024.
- Functions (exact signatures):
  - utc_now() -> str: UTC ISO-8601 seconds with "+00:00" replaced by "Z".
  - expand_path(value: str | os.PathLike[str]) -> Path: expanduser + expandvars + absolute.
  - sha256_file(path: Path) -> str: chunked content hash; symlinks hash the link text
    (readlink, utf-8/surrogateescape) without following.
  - file_size(path: Path) -> int: lstat().st_size.
  - is_regular_file(path: Path) -> bool: stat.S_ISREG of lstat mode.
  - iter_files(root: Path, recursive: bool, include_symlinks: bool): deterministic
    casefold-sorted file iterator; symlinked files only when include_symlinks; symlinked
    directories never descended; OSError-safe per entry.
  - sniff_mime(path: Path) -> str: "import magic" at the top, then try magic.from_file(
    mime=True); on error or empty fall back to signature checks over the first 4096 bytes
    (%PDF- -> application/pdf, PNG signature -> image/png, \xff\xd8\xff -> image/jpeg,
    GIF87a/GIF89a -> image/gif, PK\x03\x04 -> application/zip, \x7fELF ->
    application/x-executable, "ustar" at offset 257 -> application/x-tar, "#!" ->
    text/x-script), then mimetypes.guess_type, else "application/octet-stream".
  - parse_size(value: Any) -> int | None: None passthrough; numbers cast; strings must
    fullmatch r"\s*(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB)?\s*" case-insensitively with decimal
    multipliers; else ValueError "Invalid size: {value!r}".
  - metadata_date(path: Path, max_inspect_ms: int) -> dt.datetime | None: bounded
    best-effort inspection ("from PIL import ExifTags, Image" and "from pypdf import
    PdfReader" imported unguarded at function top; all body exceptions swallowed -> None).
  - date_context(path: Path, captures: dict[str, str], max_inspect_ms: int) ->
    tuple[dict[str, str], str].
  - load_config(path: Path | None, root: Path) -> dict[str, Any]: tomllib; seeds
    general.root/on_conflict/min_age_days/max_inspect_ms defaults; validates on_conflict
    against {rename, skip, conflicts_dir} else ValueError "general.on_conflict must be
    rename, skip, or conflicts_dir".
  - rule_priority(rule: dict[str, Any]) -> int: 0 glob/extension(s), 1 filename, 2 mime,
    3 other.
  - evaluate_rule(path: Path, rules: list[dict[str, Any]], mime: str, size: int) ->
    tuple[dict[str, Any] | None, dict[str, str]].
  - target_for(path: Path, rule: dict[str, Any], captures: dict[str, str], max_inspect_ms:
    int) -> (Path, str): expanded destination directory + date source.
  - stat_signature(path: Path) -> dict[str, int]: {"size", "mtime_ns"} from lstat.
  - read_plan(plan_path: Path) -> dict[str, Any]; write_json_atomic(path: Path, data:
    dict[str, Any]) -> None (tmp file "{name}.tmp", json ensure_ascii=False indent=2 plus
    trailing newline, fsync, os.replace); append_journal(path: Path, record: dict[str, Any])
    -> None (compact JSON line, flush + fsync, parents created).
  - collision_destination(destination: Path, policy: str, root: Path) -> Path | None.
  - move_without_overwrite(source: Path, destination: Path) -> None: parents created;
    FileExistsError when the destination exists (or is a symlink); os.rename, falling back to
    shutil.move only on EXDEV with a final existence re-check.
  - build_plan(args: argparse.Namespace) -> int; apply_plan(plan_path: Path, yes: bool) ->
    int; undo_journal(journal_path: Path) -> int; find_last_journal(state_dir: Path) -> Path;
  dedupe_command(args: argparse.Namespace) -> int; explain_command(filename: str,
  config_path: Path | None, root_arg: Path | None) -> int; make_parser() ->
  argparse.ArgumentParser; main() -> int; guard "if __name__ == '__main__':
  raise SystemExit(main())".
- Plan JSON schema: {"version": 1, "id", "created_at", "root", "state_dir", "journal",
  "on_conflict", "recursive", "actions": [{"src", "dst", "rule", "captures", "mime", "size",
  "mtime_ns", "date_source", "sha256" (nullable)}], "duplicates": [{"path", "keep", "sha256",
  "size", "src", "dst"}], "unsorted": [str], "skipped": int}.
- Journal record schema (JSONL): {"ts", "op": "move", "src", "dst", "sha256", "size",
  "mtime_ns", "rule"}.

ARCHITECTURE & ALGORITHMS
- Plan ids: "{strftime %Y%m%d-%H%M%S}-{uuid4 hex[:8]}"; state files "plan-{id}.json",
  "journal-{id}.jsonl" under APP_DIR.
- build_plan pipeline: expand config root (config general.root overrides the CLI root;
  non-directory -> ValueError "Root is not a directory: {root}") -> iter_files with age
  filtering (lstat mtime within min_age_days window) -> size grouping -> selective hashing
  (only same-size groups) -> rule evaluation and template expansion (per-file exceptions
  become unsorted entries with stderr "Warning: could not plan {path}: {exc}") -> duplicate
  quarantine destinations -> atomic plan write -> human or JSON output. Exit 0.
- Collision resolution (collision_destination): compare casefolded names in the destination
  parent; free name wins; policy "skip" -> None; policy "conflicts_dir" tries
  {root}/_conflicts/{name} first; otherwise (policy "rename" or an occupied conflicts path)
  append " ({n})" before the suffix, incrementing n until free.
- Apply safety: write-ahead journaling (record appended before the move), source signature
  check, sha256 recorded from the plan or computed on the fly, no-overwrite moves, duplicate
  actions carry rule "duplicate-quarantine" when absent.
- Undo safety: reverse order, sha256 verification of the moved file before restore, refusal
  when either side changed or the original path is occupied, mtime restoration.
- iter_files ordering: casefold-sorted names; os.walk with followlinks=False and symlinked
  directories pruned from dirnames; per-entry OSError tolerated.
- All writes are atomic or append+fsync; the tool never deletes files (duplicates are
  quarantined, i.e. moved into the state dir, recoverable via undo).

EDGE CASES & ERROR HANDLING
- Files that cannot be stat/read/hash are counted as skipped (plan) or errors (dedupe/apply),
  never abort the run.
- Symlinked files are hashed by link text and only processed with --follow-symlinks.
- Hard-to-parse journals: torn trailing lines are ignored with a warning; unknown ops skipped.
- EXDEV cross-device moves fall back to shutil.move after a re-check.
- Root must be a directory (ValueError); missing journal/plan files raise FileNotFoundError,
  reported by main as "sortplan: {exc}" with exit 1.
- Empty state dir for undo -l: FileNotFoundError "No journals found in {state_dir}".

NON-FUNCTIONAL
- Determinism: sorted iteration everywhere; keepers chosen by stable (mtime_ns, casefold)
  keys; plans carry full signatures for later verification.
- Performance: hashing limited to same-size candidate groups; 1 MiB chunks; metadata
  inspection bounded by max_inspect_ms.
- Durability: fsync on every journal append and atomic JSON write; write-ahead ordering makes
  interrupted applies recoverable.
- Portability: pure stdlib core; optional python-magic/PIL/pypdf; Termux shebang; no
  platform-specific calls beyond os.rename/shutil.move fallback."""

from __future__ import annotations
import argparse
import contextlib
import datetime as dt
import fnmatch
from fnmatch import translate
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time
from typing import TYPE_CHECKING, Any
import uuid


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


APP_DIR: str = ".download-sort"
CHUNK_SIZE: int = 1024 * 1024


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def expand_path(value: str | os.PathLike[str]) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(os.fspath(value)))).absolute()


def sha256_file(path: Path) -> str:
    """Hash file contents; for symlinks, hash the link text without following it."""
    if path.is_symlink():
        return hashlib.sha256(os.readlink(path).encode("utf-8", "surrogateescape")).hexdigest()

    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def file_size(path: Path) -> int:
    return path.lstat().st_size


def is_regular_file(path: Path) -> bool:
    return stat.S_ISREG(path.lstat().st_mode)


def iter_files(root: Path, recursive: bool, include_symlinks: bool):
    """Yield files deterministically; never descend through symlinked directories."""
    if not recursive:
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            return
        for path in entries:
            try:
                if path.is_symlink():
                    if include_symlinks:
                        yield path
                elif is_regular_file(path):
                    yield path
            except OSError:
                continue
        return

    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted((name for name in dirnames if not (Path(directory) / name).is_symlink()), key=str.casefold)
        for name in sorted(filenames, key=str.casefold):
            path = Path(directory) / name
            try:
                if path.is_symlink():
                    if include_symlinks:
                        yield path
                elif is_regular_file(path):
                    yield path
            except OSError:
                continue


def sniff_mime(path: Path) -> str:
    """Use optional python-magic, then common signatures, then mimetypes."""
    import magic

    try:
        result = magic.from_file(str(path), mime=True)
        if result:
            return str(result)
    except Exception:
        pass

    try:
        with path.open("rb") as stream:
            head = stream.read(4096)
    except OSError:
        return "application/octet-stream"

    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head.startswith(b"PK\x03\x04"):
        return "application/zip"
    if head.startswith(b"\x7fELF"):
        return "application/x-executable"
    if len(head) > 262 and head[257:262] == b"ustar":
        return "application/x-tar"
    if head.startswith(b"#!"):
        return "text/x-script"
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def parse_size(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB)?\s*", str(value), re.IGNORECASE)
    if not match:
        msg = f"Invalid size: {value!r}"
        raise ValueError(msg)
    multiplier = {"B": 1, "KB": 1000, "MB": 1000**2, "GB": 1000**3, "TB": 1000**4}.get(
        (match.group(2) or "B").upper(), 1
    )
    return int(float(match.group(1)) * multiplier)


def metadata_date(path: Path, max_inspect_ms: int) -> dt.datetime | None:
    """Best-effort, bounded-input metadata inspection using optional libraries."""
    import zipfile

    from PIL import ExifTags, Image
    from pypdf import PdfReader

    deadline = time.monotonic() + max(0, max_inspect_ms) / 1000
    try:
        suffix = path.suffix.casefold()

        if suffix == ".pdf":
            try:
                reader = PdfReader(str(path), strict=False)
                info = reader.metadata
                raw = getattr(info, "creation_date", None) if info else None
                if raw:
                    return raw.replace(tzinfo=raw.tzinfo or dt.timezone.utc)
                if time.monotonic() > deadline:
                    return None
                if reader.pages:
                    text = reader.pages[0].extract_text() or ""
                    match = re.search(r"\b(20\d{2})[-/]([01]\d)[-/]([0-3]\d)\b", text)
                    if match:
                        return dt.datetime(*(int(x) for x in match.groups()), tzinfo=dt.timezone.utc)
            except Exception:
                pass

        elif suffix in {".jpg", ".jpeg", ".tif", ".tiff"}:
            try:
                with Image.open(path) as image:
                    exif = image.getexif()
                    tags = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
                    raw = tags.get("DateTimeOriginal") or tags.get("DateTime")
                    if raw:
                        return dt.datetime.strptime(str(raw), "%Y:%m:%d %H:%M:%S").replace(tzinfo=dt.timezone.utc)
            except Exception:
                pass

        elif suffix in {".docx", ".xlsx", ".pptx"}:
            try:
                with zipfile.ZipFile(path) as archive:
                    if time.monotonic() > deadline:
                        return None
                    data = archive.read("docProps/core.xml").decode("utf-8", "replace")
                    match = re.search(r"<dcterms:created[^>]*>(.*?)</dcterms:created>", data)
                    if match:
                        raw = match.group(1).replace("Z", "+00:00")
                        return dt.datetime.fromisoformat(raw).astimezone(dt.timezone.utc)
            except Exception:
                pass
    except Exception:
        pass
    return None


def date_context(path: Path, captures: dict[str, str], max_inspect_ms: int) -> tuple[dict[str, str], str]:
    context = {key: value for key, value in captures.items() if value is not None}
    year = context.get("year")
    month = context.get("month")

    if year and month:
        return context, "filename-regex"

    # Common date patterns in filenames.
    patterns = (
        re.compile(r"(?<!\d)(20\d{2})[-_. ]([01]\d)(?:[-_. ]([0-3]\d))?(?!\d)"),
        re.compile(r"(?<!\d)(20\d{2})([01]\d)([0-3]\d)(?!\d)"),
    )
    for pattern in patterns:
        match = pattern.search(path.name)
        if match:
            groups = match.groups()
            context.setdefault("year", groups[0])
            context.setdefault("month", groups[1])
            if len(groups) > 2 and groups[2]:
                context.setdefault("day", groups[2])
            return context, "filename-date"

    embedded = metadata_date(path, max_inspect_ms)
    if embedded:
        context.setdefault("year", f"{embedded.year:04d}")
        context.setdefault("month", f"{embedded.month:02d}")
        context.setdefault("day", f"{embedded.day:02d}")
        return context, "embedded-metadata"

    try:
        modified = dt.datetime.fromtimestamp(path.stat().st_mtime, tz=dt.timezone.utc)
        context.setdefault("year", f"{modified.year:04d}")
        context.setdefault("month", f"{modified.month:02d}")
        context.setdefault("day", f"{modified.day:02d}")
    except OSError:
        context.setdefault("year", "unknown")
        context.setdefault("month", "unknown")
        context.setdefault("day", "unknown")
    return context, "mtime-fallback"


def load_config(path: Path | None, root: Path) -> dict[str, Any]:
    import tomllib

    config: dict[str, Any] = {"general": {}, "rule": []}
    if path:
        with path.open("rb") as stream:
            config = tomllib.load(stream)

    general = config.setdefault("general", {})
    general.setdefault("root", str(root))
    general.setdefault("on_conflict", "rename")
    general.setdefault("min_age_days", 1)
    general.setdefault("max_inspect_ms", 200)

    if general["on_conflict"] not in {"rename", "skip", "conflicts_dir"}:
        msg = "general.on_conflict must be rename, skip, or conflicts_dir"
        raise ValueError(msg)
    return config


def rule_priority(rule: dict[str, Any]) -> int:
    match = rule.get("match", {})
    if any(key in match for key in ("glob", "extension", "extensions")):
        return 0
    if "filename" in match:
        return 1
    if "mime" in match:
        return 2
    return 3


def evaluate_rule(
    path: Path, rules: list[dict[str, Any]], mime: str, size: int
) -> tuple[dict[str, Any] | None, dict[str, str]]:
    indexed = sorted(enumerate(rules), key=lambda item: (rule_priority(item[1]), item[0]))

    for _, rule in indexed:
        match_spec = rule.get("match", {})
        captures: dict[str, str] = {}
        matched = True

        if "glob" in match_spec:
            patterns = match_spec["glob"]
            patterns = [patterns] if isinstance(patterns, str) else patterns
            matched = any(fnmatch.fnmatchcase(path.name, pattern) for pattern in patterns)

        extensions = match_spec.get("extension", match_spec.get("extensions"))
        if matched and extensions is not None:
            extensions = [extensions] if isinstance(extensions, str) else extensions
            matched = path.suffix.casefold() in {
                str(extension).casefold() if str(extension).startswith(".") else "." + str(extension).casefold()
                for extension in extensions
            }

        if matched and "filename" in match_spec:
            pattern = re.compile(str(match_spec["filename"]))
            found = pattern.search(path.name)
            matched = found is not None
            if found:
                captures = {key: value for key, value in found.groupdict().items() if value is not None}

        if matched and "mime" in match_spec:
            allowed = match_spec["mime"]
            allowed = [allowed] if isinstance(allowed, str) else allowed
            matched = mime in allowed

        minimum = parse_size(match_spec.get("min_size"))
        maximum = parse_size(match_spec.get("max_size"))
        if matched and minimum is not None:
            matched = size >= minimum
        if matched and maximum is not None:
            matched = size <= maximum

        if matched:
            return rule, captures

    return None, {}


def target_for(path: Path, rule: dict[str, Any], captures: dict[str, str], max_inspect_ms: int):
    values, date_source = date_context(path, captures, max_inspect_ms)
    values.setdefault("name", path.stem)
    values.setdefault("ext", path.suffix.lstrip(".").lower() or "no-extension")
    values.setdefault("mime", sniff_mime(path).replace("/", "-"))
    values.setdefault("year", "unknown")
    values.setdefault("month", "unknown")
    values.setdefault("day", "unknown")

    try:
        destination = str(rule["dest"]).format_map(values)
    except KeyError as exc:
        msg = f"Rule {rule.get('name', '<unnamed>')!r} uses unknown template field {exc}"
        raise ValueError(msg) from exc
    return expand_path(destination), date_source


def stat_signature(path: Path) -> dict[str, int]:
    info = path.lstat()
    return {"size": info.st_size, "mtime_ns": info.st_mtime_ns}


def read_plan(plan_path: Path) -> dict[str, Any]:
    with plan_path.open(encoding="utf-8") as stream:
        return json.load(stream)


def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def append_journal(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def collision_destination(destination: Path, policy: str, root: Path) -> Path | None:
    """Choose a free path, checking case-insensitive collisions in its parent."""
    if not destination.parent.exists():
        return destination
    try:
        existing = {entry.name.casefold() for entry in destination.parent.iterdir()}
    except OSError:
        existing = set()

    if destination.name.casefold() not in existing:
        return destination
    if policy == "skip":
        return None
    if policy == "conflicts_dir":
        destination = root / "_conflicts" / destination.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        existing = {entry.name.casefold() for entry in destination.parent.iterdir()}
        if destination.name.casefold() not in existing:
            return destination

    base, suffix = destination.stem, destination.suffix
    number = 1
    while True:
        candidate = destination.with_name(f"{base} ({number}){suffix}")
        if candidate.name.casefold() not in existing:
            return candidate
        number += 1


def move_without_overwrite(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    try:
        os.rename(source, destination)
    except OSError as exc:
        if exc.errno != __import__("errno").EXDEV:
            raise
        # shutil.move may overwrite, so re-check immediately before moving.
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination)
        shutil.move(str(source), str(destination))


def build_plan(args: argparse.Namespace) -> int:
    supplied_root = expand_path(args.root)
    config = load_config(expand_path(args.config) if args.config else None, supplied_root)
    general = config["general"]
    root = expand_path(general.get("root", supplied_root))
    if not root.is_dir():
        msg = f"Root is not a directory: {root}"
        raise ValueError(msg)

    state_dir = root / APP_DIR
    plan_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    plan_path = expand_path(args.output) if args.output else state_dir / f"plan-{plan_id}.json"
    journal_path = state_dir / f"journal-{plan_id}.jsonl"

    rules = config.get("rule", [])
    minimum_age = float(general.get("min_age_days", 1)) * 86400
    max_inspect_ms = int(general.get("max_inspect_ms", 200))
    now = time.time()
    files: list[Path] = []
    skipped = 0

    for path in iter_files(root, args.recursive, args.follow_symlinks):
        try:
            if path == plan_path or state_dir in path.parents:
                continue
            if now - path.lstat().st_mtime < minimum_age:
                skipped += 1
                continue
            files.append(path)
        except OSError:
            skipped += 1

    # Hash only same-size candidates; this avoids reading every large file just to find duplicates.
    size_groups: dict[int, list[Path]] = {}
    for path in files:
        try:
            size_groups.setdefault(file_size(path), []).append(path)
        except OSError:
            skipped += 1

    hashes: dict[Path, str] = {}
    duplicates: list[dict[str, Any]] = []
    duplicate_paths: set[Path] = set()
    for same_size in size_groups.values():
        if len(same_size) < 2:
            continue
        buckets: dict[str, list[Path]] = {}
        for path in same_size:
            try:
                digest = sha256_file(path)
                hashes[path] = digest
                buckets.setdefault(digest, []).append(path)
            except OSError:
                skipped += 1
        for digest, group in buckets.items():
            if len(group) < 2:
                continue
            keeper = min(group, key=lambda p: (p.stat().st_mtime_ns, str(p).casefold()))
            for duplicate in sorted((p for p in group if p != keeper), key=lambda p: str(p).casefold()):
                duplicate_paths.add(duplicate)
                duplicates.append({
                    "path": str(duplicate),
                    "keep": str(keeper),
                    "sha256": digest,
                    "size": file_size(duplicate),
                })

    actions = []
    unsorted = []
    for path in files:
        if path in duplicate_paths:
            continue
        try:
            size = file_size(path)
            mime = sniff_mime(path)
            rule, captures = evaluate_rule(path, rules, mime, size)
            if not rule:
                unsorted.append(str(path))
                continue

            destination_dir, date_source = target_for(path, rule, captures, max_inspect_ms)
            destination = destination_dir / path.name
            actions.append({
                "src": str(path),
                "dst": str(destination),
                "rule": str(rule.get("name", "unnamed")),
                "captures": captures,
                "mime": mime,
                "size": size,
                "mtime_ns": path.lstat().st_mtime_ns,
                "date_source": date_source,
                "sha256": hashes.get(path),
            })
        except Exception as exc:
            unsorted.append(str(path))
            print(f"Warning: could not plan {path!s}: {exc}", file=sys.stderr)

    quarantine = state_dir / "duplicates" / plan_id
    for item in duplicates:
        source = Path(item["path"])
        relative = source.relative_to(root) if source.is_relative_to(root) else Path(source.name)
        item["src"] = str(source)
        item["dst"] = str(quarantine / relative)

    plan = {
        "version": 1,
        "id": plan_id,
        "created_at": utc_now(),
        "root": str(root),
        "state_dir": str(state_dir),
        "journal": str(journal_path),
        "on_conflict": general["on_conflict"],
        "recursive": args.recursive,
        "actions": actions,
        "duplicates": duplicates,
        "unsorted": unsorted,
        "skipped": skipped,
    }
    write_json_atomic(plan_path, plan)

    total_bytes = sum(item["size"] for item in actions)
    duplicate_bytes = sum(item["size"] for item in duplicates)
    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        print(f"PLAN {plan_id}")
        print(f"WOULD MOVE ({len(actions)} files, {total_bytes / 1e9:.2f} GB)")
        for item in actions:
            print(f"  {item['dst']}  <- {item['src']}  [{item['rule']}; date: {item['date_source']}]")
        if duplicates:
            print(f"DUPLICATES ({len(duplicates)} files, {duplicate_bytes / 1e9:.2f} GB; reversible quarantine)")
            for item in duplicates:
                print(f"  {item['path']} == {item['keep']}  keep oldest")
        print(f"UNSORTED ({len(unsorted)}) → leave in place")
        if skipped:
            print(f"SKIPPED ({skipped}) — recent, inaccessible, or unreadable")
        print(f"Plan saved to {plan_path}")
        print(f"Run: sortplan apply --plan {plan_path} --yes")
    return 0


def apply_plan(plan_path: Path, yes: bool) -> int:
    plan = read_plan(plan_path)
    operations = list(plan["actions"]) + list(plan["duplicates"])
    if not yes:
        print(f"Would apply {len(operations)} operations. Re-run with --yes to proceed.")
        return 2

    journal = expand_path(plan["journal"])
    root = expand_path(plan["root"])
    policy = plan["on_conflict"]
    completed = 0
    failures = 0

    for action in operations:
        source = expand_path(action.get("src", action.get("path", "")))
        destination = expand_path(action.get("dst", ""))
        try:
            if not source.exists() and not source.is_symlink():
                raise FileNotFoundError(source)

            signature = stat_signature(source)
            if signature["size"] != int(action["size"]) or signature["mtime_ns"] != int(
                action["mtime_ns"] if "mtime_ns" in action else signature["mtime_ns"]
            ):
                msg = "source changed since the plan was created"
                raise RuntimeError(msg)

            digest = action.get("sha256") or sha256_file(source)
            destination = collision_destination(destination, policy, root)
            if destination is None:
                print(f"SKIP collision: {source}")
                continue

            record = {
                "ts": utc_now(),
                "op": "move",
                "src": str(source),
                "dst": str(destination),
                "sha256": digest,
                "size": signature["size"],
                "mtime_ns": signature["mtime_ns"],
                "rule": action.get("rule", "duplicate-quarantine"),
            }
            # Intent is durable before the move, making interrupted applies recoverable.
            append_journal(journal, record)
            move_without_overwrite(source, destination)
            completed += 1
            print(f"MOVED {source} -> {destination}")
        except Exception as exc:
            failures += 1
            print(f"ERROR {source}: {exc}", file=sys.stderr)

    print(f"Apply finished: {completed} moved, {failures} failed. Journal: {journal}")
    return 1 if failures else 0


def undo_journal(journal_path: Path) -> int:
    if not journal_path.is_file():
        msg = f"Journal not found: {journal_path}"
        raise FileNotFoundError(msg)

    records = []
    with journal_path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    print("Warning: ignoring incomplete journal line", file=sys.stderr)

    failures = 0
    restored = 0
    for record in reversed(records):
        if record.get("op") != "move":
            continue
        source = expand_path(record["src"])
        destination = expand_path(record["dst"])
        expected = record["sha256"]
        try:
            destination_exists = destination.exists() or destination.is_symlink()
            source_exists = source.exists() or source.is_symlink()

            if not destination_exists and source_exists:
                # Already restored: idempotent only if the original still matches.
                if sha256_file(source) == expected:
                    print(f"ALREADY RESTORED {source}")
                    continue
                msg = f"original path exists but content differs: {source}"
                raise RuntimeError(msg)

            if not destination_exists:
                msg = f"neither original nor moved file exists: {source}"
                raise FileNotFoundError(msg)

            if sha256_file(destination) != expected:
                msg = f"destination was modified; refusing to restore: {destination}"
                raise RuntimeError(msg)
            if source_exists:
                msg = f"original path is occupied; refusing to overwrite: {source}"
                raise FileExistsError(msg)

            source.parent.mkdir(parents=True, exist_ok=True)
            move_without_overwrite(destination, source)
            with contextlib.suppress(KeyError, OSError):
                os.utime(source, ns=(int(record["mtime_ns"]), int(record["mtime_ns"])))
            restored += 1
            print(f"RESTORED {source}")
        except Exception as exc:
            failures += 1
            print(f"ERROR undoing {destination}: {exc}", file=sys.stderr)

    print(f"Undo finished: {restored} restored, {failures} failed.")
    return 1 if failures else 0


def find_last_journal(state_dir: Path) -> Path:
    candidates = sorted(_scandir_glob(state_dir, "journal-*.jsonl"), key=lambda p: p.stat().st_mtime_ns)
    if not candidates:
        msg = f"No journals found in {state_dir}"
        raise FileNotFoundError(msg)
    return candidates[-1]


def dedupe_command(args: argparse.Namespace) -> int:
    root = expand_path(args.root)
    if not root.is_dir():
        msg = f"Root is not a directory: {root}"
        raise ValueError(msg)
    if not args.yes:
        print("Dedupe moves duplicate files into a reversible quarantine. Re-run with --yes to proceed.")
        return 2

    state_dir = root / APP_DIR
    plan_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    journal = state_dir / f"journal-{plan_id}.jsonl"
    groups: dict[int, list[Path]] = {}
    errors = 0

    for path in iter_files(root, args.recursive, args.follow_symlinks):
        if state_dir in path.parents:
            continue
        try:
            groups.setdefault(file_size(path), []).append(path)
        except OSError:
            errors += 1

    quarantine = state_dir / "duplicates" / plan_id
    moved = 0
    for group in groups.values():
        if len(group) < 2:
            continue
        buckets: dict[str, list[Path]] = {}
        for path in group:
            try:
                buckets.setdefault(sha256_file(path), []).append(path)
            except OSError:
                errors += 1
        for digest, matches in buckets.items():
            if len(matches) < 2:
                continue
            if args.keep == "oldest":
                keeper = min(matches, key=lambda p: (p.stat().st_mtime_ns, str(p).casefold()))
            elif args.keep == "newest":
                keeper = max(matches, key=lambda p: (p.stat().st_mtime_ns, str(p).casefold()))
            else:
                keeper = min(matches, key=lambda p: (len(p.parts), str(p).casefold()))
            for duplicate in matches:
                if duplicate == keeper:
                    continue
                relative = duplicate.relative_to(root)
                destination = quarantine / relative
                try:
                    info = duplicate.lstat()
                    append_journal(
                        journal,
                        {
                            "ts": utc_now(),
                            "op": "move",
                            "src": str(duplicate),
                            "dst": str(destination),
                            "sha256": digest,
                            "size": info.st_size,
                            "mtime_ns": info.st_mtime_ns,
                            "rule": f"dedupe-keep-{args.keep}",
                        },
                    )
                    move_without_overwrite(duplicate, destination)
                    moved += 1
                    print(f"QUARANTINED {duplicate} (kept {keeper})")
                except Exception as exc:
                    errors += 1
                    print(f"ERROR {duplicate}: {exc}", file=sys.stderr)

    print(f"Dedupe finished: {moved} duplicates quarantined, {errors} errors.")
    if moved:
        print(f"Undo with: sortplan undo --plan-id {plan_id} --root {root}")
    return 1 if errors else 0


def explain_command(filename: str, config_path: Path | None, root_arg: Path | None) -> int:
    path = expand_path(filename)
    root = expand_path(root_arg) if root_arg else path.parent
    config = load_config(config_path, root)
    rules = config.get("rule", [])
    try:
        size = file_size(path)
        mime = sniff_mime(path)
        rule, captures = evaluate_rule(path, rules, mime, size)
        print(f"File: {path}")
        print(f"Size: {size} bytes")
        print(f"MIME: {mime}")
        if not rule:
            print("Result: no rule matched; file would be left in place.")
            return 0
        destination, date_source = target_for(path, rule, captures, int(config["general"].get("max_inspect_ms", 200)))
        print(f"Matched rule: {rule.get('name', 'unnamed')}")
        print(f"Captures: {json.dumps(captures, ensure_ascii=False)}")
        print(f"Date source: {date_source}")
        print(f"Destination: {destination / path.name}")
    except Exception as exc:
        print(f"Could not explain file: {exc}", file=sys.stderr)
        return 1
    return 0


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sortplan", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan_parser = subparsers.add_parser("plan", help="create a dry-run plan")
    plan_parser.add_argument(
        "root", nargs="?", default=Path(), type=Path, help="directory to organize (default: current directory)"
    )
    plan_parser.add_argument("-c", "--config", type=Path)
    plan_parser.add_argument("-o", "--output", type=Path)
    plan_parser.add_argument("-j", "--json", action="store_true")
    plan_parser.add_argument("-r", "--recursive", action="store_true")
    plan_parser.add_argument("-f", "--follow-symlinks", action="store_true")
    plan_parser.set_defaults(func=build_plan)

    apply_parser = subparsers.add_parser("apply", help="apply a saved plan")
    apply_parser.add_argument("-p", "--plan", required=True, type=Path)
    apply_parser.add_argument("-y", "--yes", action="store_true")
    apply_parser.set_defaults(func=lambda a: apply_plan(expand_path(a.plan), a.yes))

    undo_parser = subparsers.add_parser("undo", help="undo a journal")
    selection = undo_parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("-l", "--last", action="store_true")
    selection.add_argument("-P", "--plan-id")
    undo_parser.add_argument("-R", "--root", type=Path, default=Path("~/Downloads"))
    undo_parser.add_argument("-s", "--state-dir", type=Path)
    undo_parser.set_defaults(
        func=lambda a: undo_journal(
            (expand_path(a.state_dir) if a.state_dir else expand_path(a.root) / APP_DIR)
            / (
                find_last_journal(expand_path(a.state_dir) if a.state_dir else expand_path(a.root) / APP_DIR).name
                if a.last
                else f"journal-{a.plan_id}.jsonl"
            )
        )
    )

    dedupe_parser = subparsers.add_parser("dedupe", help="quarantine duplicate files by content")
    dedupe_parser.add_argument("-O", "--root", type=Path, default=Path("~/Downloads"))
    dedupe_parser.add_argument("-b", "--by", choices=("content",), default="content")
    dedupe_parser.add_argument("-k", "--keep", choices=("oldest", "newest", "shallowest"), default="oldest")
    dedupe_parser.add_argument("-e", "--recursive", action="store_true")
    dedupe_parser.add_argument("-F", "--follow-symlinks", action="store_true")
    dedupe_parser.add_argument("-Y", "--yes", action="store_true")
    dedupe_parser.set_defaults(func=dedupe_command)

    explain_parser = subparsers.add_parser("explain", help="show why a rule matches")
    explain_parser.add_argument("filename")
    explain_parser.add_argument("-C", "--config", type=Path)
    explain_parser.add_argument("-t", "--root", type=Path)
    explain_parser.set_defaults(
        func=lambda a: explain_command(a.filename, expand_path(a.config) if a.config else None, a.root)
    )
    return parser


def main() -> int:
    parser = make_parser()
    args = parser.parse_args()
    try:
        return int(args.func(args))
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"sortplan: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
