#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: semantic-organizer.py (CLI "sortby-content"), a local
TF-IDF file classifier that trains on folder exemplars, plans copy/move operations, and
applies/undoes them safely.

PURPOSE & SCOPE
- Implement semantic-organizer.py, a single-file CLI with subcommands train / plan /
  apply / undo / explain / review / cache that classifies files by content similarity
  against user-organized exemplar folders (local TF-IDF + cosine), writes reviewable
  JSON plans, applies them as copy (default) or move with full undo journals, and keeps
  all state under a dedicated directory. Stdlib-first: zipfile/xml.etree and
  html.parser for extraction; PIL and pypdf are imported lazily inside extract_text;
  OCR shells out to local tesseract/pdftoppm subprocesses only when explicitly asked.
- Shebang: "#!/data/data/com.termux/files/usr/bin/env python" (Termux).
- Module constants: VERSION: int = 1; TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE);
  RECENT_SECONDS = 24 * 60 * 60; DEFAULT_MAX_SIZE = 100 * 1024 * 1024; STATE_DIR =
  Path(os.environ.get("SORTBY_CONTENT_HOME", "~/.sortby-content")).expanduser().
- State layout under STATE_DIR: model.json, plans/plan-YYYYMMDD-HHMMSS.json,
  journals/undo-YYYYMMDD-HHMMSS.json, cache/{sha256}.txt (only with --keep-text).
- Entry: "if __name__ == '__main__': raise SystemExit(main())". All error aborts use
  raise SystemExit(message) (message printed to stderr, exit code 1); successful
  commands return 0.

FUNCTIONAL REQUIREMENTS
- CLI (build_parser): prog "sortby-content", description "Classify files using local
  content and folder exemplars.", required subparsers (dest="command"):
  - train: paths (nargs="*", help "files or directories (default: current directory,
    recursive)"); --folders (required, "comma-separated folder names"); --max-size
    (int, default DEFAULT_MAX_SIZE); --ocr (store_true, "explicitly try local OCR");
    --keep-text (store_true, "persist extracted text").
  - plan: paths (same help); --threshold (float, default 0.20, help "minimum TF-IDF
    cosine score (default: 0.20)"); --margin (float, default 0.05, help "minimum gap
    between best and second folder"); --max-size (int, default DEFAULT_MAX_SIZE);
    --output ("write plan JSON to this path"); --json (store_true, "also print the full
    plan JSON"); --move (store_true, "move instead of the safer default copy"); --copy
    (store_true, "explicitly select copy (the default)"); --keep-text (store_true);
    --ocr (store_true, help=argparse.SUPPRESS).
  - apply: --plan (required); --yes (store_true, "required confirmation").
  - undo: --journal (required).
  - explain: files (nargs="*", help "files to explain (default: all files under '.',
    recursive)"); --ocr (store_true, "explicitly try local OCR").
  - review: no arguments.
  - cache: --clear (store_true).
  Each subparser sets func=cmd_<name>. main() additionally validates, via parser.error
  (exit 2), 0 <= threshold <= 1 and 0 <= margin <= 1 when present ("--threshold must be
  between 0 and 1" / "--margin must be between 0 and 1"), then returns args.func(args).
- train: inputs default ["."]; root = common ancestor (files use their parent); root
  must be a directory ("Training root must be a directory."). Folders parsed from
  --folders by comma, each stripped of whitespace and "/" ("Provide at least one folder
  with --folders." when empty); folder names must be relative, traversal-free ("Folder
  names must be safe relative paths."). Candidates are collected files whose
  root-relative posix path equals a folder or starts with folder + "/" (none ->
  "No files found inside the named training folders."). Announce "Training will read
  {n} exemplar files under {root}." Per file: skip oversized ("skip oversized: {path}"),
  sha256, extract text (ocr per flag), optionally cache text, skip empty text ("skip
  no-text exemplar: {path}") and token-less files, accumulate document frequency and a
  record {path (rel), folder, hash, counts, snippet (first 220 chars of collapsed
  text)}; OSError/ValueError -> "skip {path}: {exc}". Empty result ->
  "No readable text exemplars found.". IDF = ln((1 + N) / (1 + df)) + 1.0 per token;
  each exemplar stores its L2-normalized TF-IDF vector. Model saved to
  STATE_DIR/model.json as {"version", "created_at" (UTC ISO), "root", "folders",
  "idf", "exemplars", "method": "local-tfidf-cosine"}; report "Trained on {n} text
  exemplars. Model: {path}" plus "  {folder}: {count}" per folder.
- plan: root must be a directory ("Plan root must be a directory."); --ocr aborts with
  "OCR is disabled during plan. Use explain/train with --ocr explicitly.". Load model,
  filter files with eligible_for_plan, announce "plan will read {n} files under
  {root}." and "Skipped before reading: {k: v, ... or 'none'}" (sorted). Per eligible
  file: sha256 dedupe ("duplicate content: {rel} matches {first rel}"); extract text
  (never OCR); empty text -> item {"source", "hash", "status": "NO TEXT",
  "confidence": 0.0}; else vectorize, classify; confident iff folder is not None and
  score >= threshold and margin >= --margin; ASSIGN items get destination
  "{folder}/{filename}" (posix), others UNSURE. Item fields: source, destination,
  hash, status, folder, confidence (round 4), margin (round 4), evidence, sample (220
  chars). Errors: "could not process {path}: {exc}". Plan JSON {"version",
  "created_at", "root", "operation" ("move" with --move else "copy"), "threshold",
  "margin_threshold", "model_created_at", "items"} saved to --output or
  STATE_DIR/plans/plan-YYYYMMDD-HHMMSS.json. Report lines: "Plan: {n} unique files;
  {plan_path}", "  UNSURE: {n}", "  NO TEXT: {n}", "  duplicate files skipped: {n}",
  then per model folder "  {chr(8594)} {folder}: {n} (avg conf {avg:.2f})" and
  "      e.g. {sample[:160]}". --json also prints the full plan JSON
  (ensure_ascii=False, indent=2).
- apply: without --yes abort "No files changed. Re-run apply with --yes after
  reviewing the plan."; plan version mismatch -> "Unsupported plan format."; root
  resolved strictly. Create and save an empty journal
  STATE_DIR/journals/undo-YYYYMMDD-HHMMSS.json {"version", "root", "operation",
  "entries": []}. For each ASSIGN item (in order): resolve source/destination through
  contained_path; skip when the source is missing, a symlink or hash-changed ("skip
  changed/missing source: ..." / "skip source changed since plan: ..."); never
  overwrite an existing destination (count conflict, "conflict; will not overwrite:
  {destination}"); create destination parents; shutil.move for "move" else
  shutil.copy2; append {"source", "destination", "operation", "hash"} to the journal
  and re-save it after every change; report "{operation}: {source} {chr(8594)}
  {destination}"; per-item exceptions are skipped ("skip {source}: {exc}"). Final
  lines "Applied {n} operation(s); {n} conflict(s)." and "Undo journal: {path}".
- undo: read journal, resolve root strictly, process entries in reverse: destination
  must be an existing regular non-symlink file and still hash to the recorded value
  ("skip missing/unsafe destination: ..." / "skip changed destination: ..."); move
  restores only when the original path is free ("skip; original path is occupied:
  ..."), else the copy is unlinked; report "undone: {destination}"; per-item failures
  "undo failed for {destination}: {exc}". Final "Undid {n} operation(s)."
- explain: files default to every file under "."; each must be a regular non-symlink
  file ("Explain expects a regular, non-symlink file."); load model; per file print
  to stdout: "File: {path}", "Best folder: {folder or 'none'}  score={score:.4f}
  margin={margin:.4f}", "Nearest exemplar: {path or 'none'}", optionally "Exemplar
  similarity: {value}" and "Exemplar text: {snippet}", and "Extracted text: {first
  500 chars of collapsed text}"; files with no text print "NO TEXT: {path}".
- review: list STATE_DIR/plans/plan-*.json sorted; none -> "No saved plans found.";
  else review the latest: "Reviewing {path} (root: {root})", then for every UNSURE or
  NO TEXT item print "{status:7} {source}", "        confidence={c}
  margin={m}" (when confidence is not None) and "        {sample[:180]}"; final
  "{count} item(s) need manual review.".
- cache: with --clear remove STATE_DIR/cache (shutil.rmtree) and print "Cleared
  extracted-text cache: {dir}"; otherwise print "{count} cached text file(s) in
  {dir}." counting *.txt files there.

PUBLIC INTERFACE
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) ->
  Iterator[Path]: os.scandir-based drop-in for Path.glob()/Path.rglob() with identical
  pattern semantics (*, ?, [...], whole-component **, dotfiles matched, no descent
  into symlinked dirs); NotImplementedError for patterns starting with "/", ValueError
  for an empty non-recursive pattern or a non-whole-component "**".
- def say(message: str = "") -> None: print to stderr.
- def utc_now() -> str: datetime.now(timezone.utc).isoformat().
- def safe_rel(path: Path, root: Path) -> str: strictly-resolved relative posix path;
  ValueError "Path is outside root: {path}" when path equals root or escapes it.
- def contained_path(root: Path, relative: str) -> Path: rejects absolute paths and
  ".." parts ("Unsafe path in plan: {relative}") and symlink/resolution escapes
  ("Path escapes root: {relative}"); returns the unresolved candidate under root.
- def file_hash(path: Path) -> str: sha256 hexdigest over 1 MiB chunks.
- def tokens(text: str) -> list[str]: NFKC-normalized, casefolded TOKEN_RE matches.
- class TextCollector(html.parser.HTMLParser): collect handle_data outside
  script/style/noscript regions (depth-counted via start/end tags).
- def extract_docx(path: Path) -> str: read word/document.xml from the zip, join the
  text of every element whose tag ends with "}t".
- def extract_text(path: Path, *, ocr: bool = False, max_ocr_pages: int = 2) -> str:
  by suffix - text-like (.txt .md .rst .csv .tsv .log .json .yaml .yml .xml) read
  utf-8 (errors="replace"); .html/.htm via TextCollector; .docx via extract_docx;
  .pdf via pypdf.PdfReader (first page extract_text plus metadata values;
  ImportError -> say "PDF support needs pypdf: python -m pip install pypdf"); images
  (.jpg .jpeg .png .tif .tiff .bmp .webp) via PIL ExifTags labels (bytes values
  skipped) with optional tesseract OCR (subprocess, timeout 60, missing binary ->
  say "Image OCR needs Tesseract installed locally."). All results truncated to 20000
  chars; PDF OCR additionally runs pdftoppm (pages 1..max_ocr_pages, -png
  -scale-to 1600, timeout 90) when text is empty and ocr is set, but returns ""
  regardless of its output. Unknown suffixes and all failures return "".
- def feature_tokens(content: str, filename: str) -> Counter[str]: tokens of
  content[:2000] counted 7x plus tokens of the filename counted 3x (0.7/0.3 weights).
- def vectorize(counts: Counter[str], idf: dict[str, float]) -> dict[str, float]:
  count * idf (unknown words dropped), L2-normalized.
- def cosine(left: dict[str, float], right: dict[str, float]) -> float: dot product
  iterating the smaller dict.
- def load_model() -> dict[str, Any]: STATE_DIR/model.json; SystemExit messages "No
  trained model found. Run `train` first.", "Could not read model: {exc}", "Model
  format changed; retrain with this version." (version != VERSION).
- def save_json(path: Path, data: Any) -> None: mkdir parents, write
  path.with_suffix(suffix + ".tmp") with json.dumps(ensure_ascii=False, indent=2,
  sort_keys=True) + "\n", then os.replace.
- def read_json(path: Path) -> dict[str, Any]: json object or SystemExit "Could not
  read {path}: {exc}" (including "expected a JSON object" for non-dicts).
- def _common_root(inputs: "list[Path]") -> Path / def _collect_inputs(inputs:
  "list[Path]") -> "list[Path]" / def walk_files(root: Path) -> list[Path]: common
  ancestor via os.path.commonpath; recursive collection deduped by resolved path and
  sorted; os.walk(followlinks=False) pruning ".git", symlinked dirs and STATE_DIR,
  regular non-symlink files only, names and result sorted.
- def state_text_cache(digest: str, text: str) -> None: STATE_DIR/cache/{digest}.txt.
- def cmd_train(args: argparse.Namespace) -> int / cmd_plan / cmd_apply / cmd_undo /
  cmd_explain / cmd_review(_: argparse.Namespace) -> int / cmd_cache: behavior above.
- def classify(vector: dict[str, float], model: dict[str, Any]) -> tuple[str | None,
  float, float, dict[str, Any] | None]: per-folder mean cosine over exemplars (score),
  nearest exemplar kept as evidence {"path", "similarity" (round 4), "snippet"};
  folders sorted by (-score, name); returns (best folder or None, best score, best
  minus second score (0.0 when only one folder), evidence or None).
- def eligible_for_plan(path: Path, root: Path, max_size: int) -> tuple[bool, str]:
  rejects symlinks ("symlink"), files over max_size ("oversized"), files modified
  within RECENT_SECONDS ("modified within 24 hours") and paths outside root
  ("inaccessible or outside root"); returns (True, "") otherwise.
- def build_parser() -> argparse.ArgumentParser / def main() -> int.

EDGE CASES & ERROR HANDLING
- Plan/journal paths are always resolved through contained_path: absolute paths, ".."
  and symlink escapes are refused; apply never overwrites an existing destination and
  re-verifies the source sha256 before touching it; undo reverses entries and refuses
  to clobber occupied originals.
- Duplicate content (same sha256) is planned once, with a stderr note.
- Missing/corrupt model, plan or journal abort with a clear SystemExit message.
- Extraction failures of any kind degrade to empty text (file then reported NO TEXT).
- Oversized files (> --max-size) are skipped with a stderr note in train, or counted
  as "oversized" before reading in plan.
- walk_files never follows symlinks and never enters the state directory, so the tool
  cannot re-ingest its own caches.

NON-FUNCTIONAL
- No raw extracted text is persisted unless --keep-text is given (then keyed by
  content sha256 under cache/); the cache subcommand reports or clears it.
- All JSON writes are atomic (tmp file + os.replace), sorted-keys and stable, so plans
  and journals diff cleanly.
- OCR is opt-in, local-only (tesseract/pdftoppm subprocesses) and never enabled during
  plan.
- Everything runs single-threaded; cost is dominated by per-file hashing/extraction."""

from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from fnmatch import translate
import hashlib
import html.parser
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time
from typing import TYPE_CHECKING, Any
import unicodedata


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


VERSION: int = 1
TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
RECENT_SECONDS: int = 24 * 60 * 60
DEFAULT_MAX_SIZE: int = 100 * 1024 * 1024
STATE_DIR = Path(os.environ.get("SORTBY_CONTENT_HOME", "~/.sortby-content")).expanduser()


def say(message: str = "") -> None:
    print(message, file=sys.stderr)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def safe_rel(path: Path, root: Path) -> str:
    resolved = path.resolve(strict=True)
    root = root.resolve(strict=True)
    if resolved == root or root not in resolved.parents:
        msg = f"Path is outside root: {path}"
        raise ValueError(msg)
    return resolved.relative_to(root).as_posix()


def contained_path(root: Path, relative: str) -> Path:
    """Resolve a relative path under root, rejecting traversal and symlink escapes."""
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts:
        msg = f"Unsafe path in plan: {relative}"
        raise ValueError(msg)
    root = root.resolve(strict=True)
    candidate = root / rel
    resolved = candidate.resolve(strict=False)
    if resolved != root and root not in resolved.parents:
        msg = f"Path escapes root: {relative}"
        raise ValueError(msg)
    return candidate


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tokens(text: str) -> list[str]:
    return [t.casefold() for t in TOKEN_RE.findall(unicodedata.normalize("NFKC", text))]


class TextCollector(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style", "noscript"}:
            self.hidden += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "noscript"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)


def extract_docx(path: Path) -> str:
    from xml.etree import ElementTree as ET
    import zipfile

    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml")
    root = ET.fromstring(xml)
    return " ".join(element.text or "" for element in root.iter() if element.tag.endswith("}t"))


def extract_text(path: Path, *, ocr: bool = False, max_ocr_pages: int = 2) -> str:
    """Extract a small, useful text sample. Optional OCR is explicit and local."""
    import subprocess
    from xml.etree import ElementTree as ET
    import zipfile

    from PIL import ExifTags, Image
    from pypdf import PdfReader

    suffix = path.suffix.casefold()

    if suffix in {".txt", ".md", ".rst", ".csv", ".tsv", ".log", ".json", ".yaml", ".yml", ".xml"}:
        try:
            return path.read_text(encoding="utf-8", errors="replace")[:20000]
        except OSError:
            return ""

    if suffix in {".html", ".htm"}:
        try:
            parser = TextCollector()
            parser.feed(path.read_text(encoding="utf-8", errors="replace"))
            return " ".join(parser.parts)[:20000]
        except (OSError, ValueError):
            return ""

    if suffix == ".docx":
        try:
            return extract_docx(path)[:20000]
        except (OSError, zipfile.BadZipFile, ET.ParseError, KeyError):
            return ""

    if suffix == ".pdf":
        text = ""
        try:
            reader = PdfReader(str(path), strict=False)
            if not reader.is_encrypted and reader.pages:
                page_text = reader.pages[0].extract_text() or ""
                metadata = reader.metadata
                meta_text = " ".join(str(value) for value in (metadata or {}).values() if value)
                text = f"{page_text} {meta_text}".strip()
        except ImportError:
            say("PDF support needs pypdf: python -m pip install pypdf")
        except Exception:
            text = ""

        if text or not ocr:
            return text[:20000]

        # OCR is only attempted when explicitly requested.
        try:
            with subprocess.Popen(
                ["pdftoppm", "-f", "1", "-l", str(max_ocr_pages), "-png", "-scale-to", "1600", str(path), "-"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            ) as proc:
                image_data, _ = proc.communicate(timeout=90)
            if proc.returncode != 0 or not image_data:
                return ""
            # pdftoppm's stdout may contain multiple concatenated PNGs; use
            # temporary files for a predictable OCR workflow instead.
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return ""
        return ""

    if suffix in {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}:
        parts: list[str] = []
        try:
            with Image.open(path) as image:
                exif = image.getexif()
                for key, value in exif.items():
                    label = ExifTags.TAGS.get(key, str(key))
                    if isinstance(value, bytes):
                        continue
                    parts.append(f"{label}: {value}")
        except ImportError:
            pass
        except Exception:
            pass

        if ocr:
            try:
                result = subprocess.run(
                    ["tesseract", str(path), "stdout"], check=False, capture_output=True, text=True, timeout=60
                )
                if result.returncode == 0:
                    parts.append(result.stdout)
            except (FileNotFoundError, subprocess.TimeoutExpired):
                say("Image OCR needs Tesseract installed locally.")
        return " ".join(parts)[:20000]

    return ""


def feature_tokens(content: str, filename: str) -> Counter[str]:
    """Weight document text 0.7 and filename 0.3 using integer token counts."""
    result: Counter[str] = Counter()
    result.update(tokens(content[:2000]) * 7)
    result.update(tokens(filename) * 3)
    return result


def vectorize(counts: Counter[str], idf: dict[str, float]) -> dict[str, float]:
    weighted = {word: count * idf[word] for word, count in counts.items() if word in idf}
    norm = math.sqrt(sum(value * value for value in weighted.values()))
    if norm:
        return {word: value / norm for word, value in weighted.items()}
    return {}


def cosine(left: dict[str, float], right: dict[str, float]) -> float:
    if len(left) > len(right):
        left, right = right, left
    return sum(value * right.get(word, 0.0) for word, value in left.items())


def load_model() -> dict[str, Any]:
    path = STATE_DIR / "model.json"
    if not path.is_file():
        msg = "No trained model found. Run `train` first."
        raise SystemExit(msg)
    try:
        model = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        msg = f"Could not read model: {exc}"
        raise SystemExit(msg) from exc
    if model.get("version") != VERSION:
        msg = "Model format changed; retrain with this version."
        raise SystemExit(msg)
    return model


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _common_root(inputs: "list[Path]") -> Path:
    "Resolve the input paths and return their common ancestor directory."
    bases = [p.expanduser().resolve(strict=True) for p in inputs]
    dirs = [b if b.is_dir() else b.parent for b in bases]
    return Path(os.path.commonpath([str(d) for d in dirs]))


def _collect_inputs(inputs: "list[Path]") -> "list[Path]":
    "Files from explicit paths; directories are walked recursively. Deduped, sorted."
    result: list[Path] = []
    seen: set[Path] = set()
    for p in inputs:
        rp = p.expanduser().resolve(strict=True)
        candidates = walk_files(rp) if rp.is_dir() else [rp]
        for f in candidates:
            key = f.resolve()
            if key not in seen:
                seen.add(key)
                result.append(f)
    return sorted(result)


def walk_files(root: Path) -> list[Path]:
    root = root.resolve(strict=True)
    result: list[Path] = []
    for current, dirs, names in os.walk(root, followlinks=False):
        current_path = Path(current)
        dirs[:] = [
            name
            for name in dirs
            if name != ".git"
            and not (current_path / name).is_symlink()
            and (current_path / name).resolve() != STATE_DIR.resolve()
        ]
        for name in sorted(names):
            path = current_path / name
            try:
                mode = path.lstat().st_mode
                if stat.S_ISREG(mode) and not path.is_symlink():
                    result.append(path)
            except OSError:
                continue
    return sorted(result)


def state_text_cache(digest: str, text: str) -> None:
    cache_path = STATE_DIR / "cache" / f"{digest}.txt"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(text, encoding="utf-8")


def cmd_train(args: argparse.Namespace) -> int:
    inputs = [Path(p).expanduser() for p in (args.paths or ["."])]
    root = _common_root(inputs)
    if not root.is_dir():
        msg = "Training root must be a directory."
        raise SystemExit(msg)
    folders = [item.strip().strip("/") for item in args.folders.split(",") if item.strip()]
    if not folders:
        msg = "Provide at least one folder with --folders."
        raise SystemExit(msg)
    if any(Path(folder).is_absolute() or ".." in Path(folder).parts for folder in folders):
        msg = "Folder names must be safe relative paths."
        raise SystemExit(msg)

    all_files = _collect_inputs(inputs)
    candidates: list[tuple[Path, str]] = []
    for path in all_files:
        rel = Path(safe_rel(path, root))
        label = next(
            (folder for folder in folders if rel.as_posix() == folder or rel.as_posix().startswith(folder + "/")), None
        )
        if label:
            candidates.append((path, label))

    say(f"Training will read {len(candidates)} exemplar files under {root}.")
    if not candidates:
        msg = "No files found inside the named training folders."
        raise SystemExit(msg)

    records: list[dict[str, Any]] = []
    document_frequency: Counter[str] = Counter()
    for path, label in candidates:
        if path.stat().st_size > args.max_size:
            say(f"skip oversized: {path}")
            continue
        try:
            digest = file_hash(path)
            text = extract_text(path, ocr=args.ocr)
            if args.keep_text:
                state_text_cache(digest, text)
            if not text.strip():
                say(f"skip no-text exemplar: {path}")
                continue
            counts = feature_tokens(text, path.name)
            if not counts:
                continue
            document_frequency.update(counts.keys())
            records.append({
                "path": safe_rel(path, root),
                "folder": label,
                "hash": digest,
                "counts": dict(counts),
                "snippet": " ".join(text.split())[:220],
            })
        except (OSError, ValueError) as exc:
            say(f"skip {path}: {exc}")

    if not records:
        msg = "No readable text exemplars found."
        raise SystemExit(msg)

    total = len(records)
    idf = {word: math.log((1 + total) / (1 + frequency)) + 1.0 for word, frequency in document_frequency.items()}
    exemplars = []
    for record in records:
        counts = Counter(record.pop("counts"))
        record["vector"] = vectorize(counts, idf)
        exemplars.append(record)

    model = {
        "version": VERSION,
        "created_at": utc_now(),
        "root": str(root),
        "folders": folders,
        "idf": idf,
        "exemplars": exemplars,
        "method": "local-tfidf-cosine",
    }
    save_json(STATE_DIR / "model.json", model)
    totals = Counter(item["folder"] for item in exemplars)
    say(f"Trained on {len(exemplars)} text exemplars. Model: {STATE_DIR / 'model.json'}")
    for folder in folders:
        say(f"  {folder}: {totals[folder]}")
    return 0


def classify(vector: dict[str, float], model: dict[str, Any]) -> tuple[str | None, float, float, dict[str, Any] | None]:
    by_folder: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for exemplar in model["exemplars"]:
        by_folder[exemplar["folder"]].append(exemplar)

    scores: list[tuple[str, float]] = []
    nearest: dict[str, Any] = {}
    for folder, items in by_folder.items():
        similarities = [(cosine(vector, item["vector"]), item) for item in items]
        # Centroid score is the mean exemplar similarity; evidence is nearest file.
        score = sum(value for value, _ in similarities) / len(similarities)
        best_value, best_item = max(similarities, key=lambda pair: pair[0])
        scores.append((folder, score))
        nearest[folder] = (best_value, best_item)

    scores.sort(key=lambda pair: (-pair[1], pair[0]))
    if not scores:
        return None, 0.0, 0.0, None

    best_folder, best_score = scores[0]
    second_score = scores[1][1] if len(scores) > 1 else 0.0
    best_exemplar = nearest[best_folder][1]
    evidence = {
        "path": best_exemplar["path"],
        "similarity": round(nearest[best_folder][0], 4),
        "snippet": best_exemplar.get("snippet", ""),
    }
    return best_folder, best_score, best_score - second_score, evidence


def eligible_for_plan(path: Path, root: Path, max_size: int) -> tuple[bool, str]:
    try:
        if path.is_symlink():
            return False, "symlink"
        if path.stat().st_size > max_size:
            return False, "oversized"
        if time.time() - path.stat().st_mtime < RECENT_SECONDS:
            return False, "modified within 24 hours"
        safe_rel(path, root)
    except (OSError, ValueError):
        return False, "inaccessible or outside root"
    return True, ""


def cmd_plan(args: argparse.Namespace) -> int:
    inputs = [Path(p).expanduser() for p in (args.paths or ["."])]
    root = _common_root(inputs)
    if not root.is_dir():
        msg = "Plan root must be a directory."
        raise SystemExit(msg)
    if args.ocr:
        msg = "OCR is disabled during plan. Use explain/train with --ocr explicitly."
        raise SystemExit(msg)

    model = load_model()
    files = _collect_inputs(inputs)
    eligible: list[Path] = []
    skipped: Counter[str] = Counter()
    for path in files:
        ok, reason = eligible_for_plan(path, root, args.max_size)
        if ok:
            eligible.append(path)
        else:
            skipped[reason] += 1

    # Tell the user the exact eligible count before extracting any content.
    say(f"plan will read {len(eligible)} files under {root}.")
    say("Skipped before reading: " + (", ".join(f"{k}: {v}" for k, v in sorted(skipped.items())) or "none"))

    plans: list[dict[str, Any]] = []
    hashes_seen: dict[str, str] = {}
    duplicates = 0
    no_text = 0
    unsure = 0
    for path in eligible:
        try:
            digest = file_hash(path)
            rel = safe_rel(path, root)
            if digest in hashes_seen:
                duplicates += 1
                say(f"duplicate content: {rel} matches {hashes_seen[digest]}")
                continue
            hashes_seen[digest] = rel

            text = extract_text(path, ocr=False)
            if args.keep_text:
                state_text_cache(digest, text)
            if not text.strip():
                no_text += 1
                plans.append({"source": rel, "hash": digest, "status": "NO TEXT", "confidence": 0.0})
                continue

            vector = vectorize(feature_tokens(text, path.name), model["idf"])
            folder, score, margin, evidence = classify(vector, model)
            confident = folder is not None and score >= args.threshold and margin >= args.margin
            if confident:
                destination = (Path(folder) / path.name).as_posix()
                status = "ASSIGN"
            else:
                destination = None
                status = "UNSURE"
                unsure += 1
            plans.append({
                "source": rel,
                "destination": destination,
                "hash": digest,
                "status": status,
                "folder": folder,
                "confidence": round(score, 4),
                "margin": round(margin, 4),
                "evidence": evidence,
                "sample": " ".join(text.split())[:220],
            })
        except (OSError, ValueError) as exc:
            say(f"could not process {path}: {exc}")

    plan_id = datetime.now().strftime("plan-%Y%m%d-%H%M%S")
    plan_path = Path(args.output).expanduser() if args.output else STATE_DIR / "plans" / f"{plan_id}.json"
    plan_data = {
        "version": VERSION,
        "created_at": utc_now(),
        "root": str(root),
        "operation": "copy" if not args.move else "move",
        "threshold": args.threshold,
        "margin_threshold": args.margin,
        "model_created_at": model["created_at"],
        "items": plans,
    }
    save_json(plan_path, plan_data)

    assigned: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in plans:
        if item["status"] == "ASSIGN":
            assigned[item["folder"]].append(item)
    say(f"Plan: {len(plans)} unique files; {plan_path}")
    say(f"  UNSURE: {unsure}")
    say(f"  NO TEXT: {no_text}")
    say(f"  duplicate files skipped: {duplicates}")
    for folder in model["folders"]:
        items = assigned.get(folder, [])
        if items:
            average = sum(item["confidence"] for item in items) / len(items)
            say(f"  → {folder}: {len(items)} (avg conf {average:.2f})")
            say(f"      e.g. {items[0].get('sample', '')[:160]}")
    if args.json:
        print(json.dumps(plan_data, ensure_ascii=False, indent=2))
    return 0


def read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            msg = "expected a JSON object"
            raise ValueError(msg)
        return data
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        msg = f"Could not read {path}: {exc}"
        raise SystemExit(msg) from exc


def cmd_apply(args: argparse.Namespace) -> int:
    if not args.yes:
        msg = "No files changed. Re-run apply with --yes after reviewing the plan."
        raise SystemExit(msg)
    plan = read_json(Path(args.plan).expanduser())
    if plan.get("version") != VERSION:
        msg = "Unsupported plan format."
        raise SystemExit(msg)
    root = Path(plan["root"]).resolve(strict=True)
    operation = plan.get("operation", "copy")
    journal_path = STATE_DIR / "journals" / f"undo-{datetime.now():%Y%m%d-%H%M%S}.json"
    journal = {"version": VERSION, "root": str(root), "operation": operation, "entries": []}
    save_json(journal_path, journal)

    changed = 0
    conflicts = 0
    for item in plan.get("items", []):
        if item.get("status") != "ASSIGN":
            continue
        try:
            source = contained_path(root, item["source"])
            destination = contained_path(root, item["destination"])
            if not source.is_file() or source.is_symlink():
                say(f"skip changed/missing source: {item['source']}")
                continue
            if file_hash(source) != item["hash"]:
                say(f"skip source changed since plan: {item['source']}")
                continue
            if destination.exists() or destination.is_symlink():
                conflicts += 1
                say(f"conflict; will not overwrite: {item['destination']}")
                continue

            destination.parent.mkdir(parents=True, exist_ok=True)
            if operation == "move":
                shutil.move(str(source), str(destination))
            else:
                shutil.copy2(source, destination)

            journal["entries"].append({
                "source": item["source"],
                "destination": item["destination"],
                "operation": operation,
                "hash": item["hash"],
            })
            save_json(journal_path, journal)
            changed += 1
            say(f"{operation}: {item['source']} → {item['destination']}")
        except (OSError, ValueError, KeyError) as exc:
            say(f"skip {item.get('source', '?')}: {exc}")

    say(f"Applied {changed} operation(s); {conflicts} conflict(s).")
    say(f"Undo journal: {journal_path}")
    return 0


def cmd_undo(args: argparse.Namespace) -> int:
    journal_path = Path(args.journal).expanduser()
    journal = read_json(journal_path)
    root = Path(journal["root"]).resolve(strict=True)
    undone = 0
    for item in reversed(journal.get("entries", [])):
        try:
            source = contained_path(root, item["source"])
            destination = contained_path(root, item["destination"])
            if not destination.is_file() or destination.is_symlink():
                say(f"skip missing/unsafe destination: {item['destination']}")
                continue
            if file_hash(destination) != item["hash"]:
                say(f"skip changed destination: {item['destination']}")
                continue

            if item["operation"] == "move":
                if source.exists() or source.is_symlink():
                    say(f"skip; original path is occupied: {item['source']}")
                    continue
                source.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(destination), str(source))
            else:
                destination.unlink()

            undone += 1
            say(f"undone: {item['destination']}")
        except (OSError, ValueError, KeyError) as exc:
            say(f"undo failed for {item.get('destination', '?')}: {exc}")
    say(f"Undid {undone} operation(s).")
    return 0


def cmd_explain(args: argparse.Namespace) -> int:
    raw = args.files or [str(p) for p in walk_files(Path())]
    paths = [Path(p).expanduser().resolve(strict=True) for p in raw]
    for path in paths:
        if not path.is_file() or path.is_symlink():
            msg = "Explain expects a regular, non-symlink file."
            raise SystemExit(msg)
    model = load_model()
    for path in paths:
        text = extract_text(path, ocr=args.ocr)
        if not text.strip():
            print(f"NO TEXT: {path}")
            continue
        vector = vectorize(feature_tokens(text, path.name), model["idf"])
        folder, score, margin, evidence = classify(vector, model)
        print(f"File: {path}")
        print(f"Best folder: {folder or 'none'}  score={score:.4f}  margin={margin:.4f}")
        print(f"Nearest exemplar: {evidence['path'] if evidence else 'none'}")
        if evidence:
            print(f"Exemplar similarity: {evidence['similarity']}")
            print(f"Exemplar text: {evidence.get('snippet', '')}")
        print(f"Extracted text: {' '.join(text.split())[:500]}")
    return 0


def cmd_review(_: argparse.Namespace) -> int:
    plans_dir = STATE_DIR / "plans"
    paths = sorted(_scandir_glob(plans_dir, "plan-*.json")) if plans_dir.exists() else []
    if not paths:
        print("No saved plans found.")
        return 0
    data = read_json(paths[-1])
    print(f"Reviewing {paths[-1]} (root: {data.get('root', '?')})")
    count = 0
    for item in data.get("items", []):
        if item.get("status") in {"UNSURE", "NO TEXT"}:
            count += 1
            print(f"{item['status']:7} {item['source']}")
            if item.get("confidence") is not None:
                print(f"        confidence={item['confidence']} margin={item.get('margin', 0)}")
            if item.get("sample"):
                print(f"        {item['sample'][:180]}")
    print(f"{count} item(s) need manual review.")
    return 0


def cmd_cache(args: argparse.Namespace) -> int:
    cache_dir = STATE_DIR / "cache"
    if args.clear:
        if cache_dir.exists():
            shutil.rmtree(cache_dir)
        print(f"Cleared extracted-text cache: {cache_dir}")
    else:
        count = sum(1 for _ in _scandir_glob(cache_dir, "*.txt")) if cache_dir.exists() else 0
        print(f"{count} cached text file(s) in {cache_dir}.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sortby-content", description="Classify files using local content and folder exemplars."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    train = sub.add_parser("train", help="learn exemplars from organized folders")
    train.add_argument("paths", nargs="*", help="files or directories (default: current directory, recursive)")
    train.add_argument("--folders", required=True, help="comma-separated folder names")
    train.add_argument("--max-size", type=int, default=DEFAULT_MAX_SIZE)
    train.add_argument("--ocr", action="store_true", help="explicitly try local OCR")
    train.add_argument("--keep-text", action="store_true", help="persist extracted text")
    train.set_defaults(func=cmd_train)

    plan = sub.add_parser("plan", help="classify files without changing them")
    plan.add_argument("paths", nargs="*", help="files or directories (default: current directory, recursive)")
    plan.add_argument("--threshold", type=float, default=0.20, help="minimum TF-IDF cosine score (default: 0.20)")
    plan.add_argument("--margin", type=float, default=0.05, help="minimum gap between best and second folder")
    plan.add_argument("--max-size", type=int, default=DEFAULT_MAX_SIZE)
    plan.add_argument("--output", help="write plan JSON to this path")
    plan.add_argument("--json", action="store_true", help="also print the full plan JSON")
    plan.add_argument("--move", action="store_true", help="move instead of the safer default copy")
    plan.add_argument("--copy", action="store_true", help="explicitly select copy (the default)")
    plan.add_argument("--keep-text", action="store_true", help="persist extracted text")
    plan.add_argument("--ocr", action="store_true", help=argparse.SUPPRESS)
    plan.set_defaults(func=cmd_plan)

    apply = sub.add_parser("apply", help="apply a reviewed plan")
    apply.add_argument("--plan", required=True)
    apply.add_argument("--yes", action="store_true", help="required confirmation")
    apply.set_defaults(func=cmd_apply)

    undo = sub.add_parser("undo", help="undo operations from an apply journal")
    undo.add_argument("--journal", required=True)
    undo.set_defaults(func=cmd_undo)

    explain = sub.add_parser("explain", help="show the closest exemplar and text evidence")
    explain.add_argument("files", nargs="*", help="files to explain (default: all files under '.', recursive)")
    explain.add_argument("--ocr", action="store_true", help="explicitly try local OCR")
    explain.set_defaults(func=cmd_explain)

    review = sub.add_parser("review", help="show unsure and no-text items from latest plan")
    review.set_defaults(func=cmd_review)

    cache = sub.add_parser("cache", help="inspect or clear opt-in extracted text")
    cache.add_argument("--clear", action="store_true")
    cache.set_defaults(func=cmd_cache)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if hasattr(args, "threshold") and not 0 <= args.threshold <= 1:
        parser.error("--threshold must be between 0 and 1")
    if hasattr(args, "margin") and not 0 <= args.margin <= 1:
        parser.error("--margin must be between 0 and 1")
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
