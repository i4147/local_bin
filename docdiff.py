#!/data/data/com.termux/files/usr/bin/env python

"""
Compare Markdown documents at the instruction level.

Examples:
    doc-diff old.md new.md doc-diff --ref v1.4 --ref v1.5 docs/
    --format json doc-diff --ref v1.4 docs/ --breaking-only doc-diff
    --check-code --cli acme old.md new.md

"""

from __future__ import annotations
import argparse
from dataclasses import asdict, dataclass, field
import difflib
from fnmatch import translate
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any, Iterable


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


try:
    from markdown_it import MarkdownIt
except ImportError:
    print("doc-diff requires markdown-it-py. Install it with: python -m pip install markdown-it-py", file=sys.stderr)
    raise SystemExit(2)


@dataclass
class CodeBlock:
    language: str
    content: str
    section: tuple[str, ...]
    position: int
    step_id: int | None = None


@dataclass
class Image:
    src: str
    alt: str
    digest: str
    section: tuple[str, ...]
    position: int


@dataclass
class Step:
    id: int
    text: str = ""
    section: tuple[str, ...] = ()
    position: int = 0
    parent_id: int | None = None
    children: list[int] = field(default_factory=list)
    inline_code: list[str] = field(default_factory=list)
    code_blocks: list[CodeBlock] = field(default_factory=list)


@dataclass
class Document:
    steps: list[Step] = field(default_factory=list)
    code_blocks: list[CodeBlock] = field(default_factory=list)
    images: list[Image] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    step_tables: list[str] = field(default_factory=list)


@dataclass
class Change:
    kind: str
    title: str
    section: str = ""
    before: str | None = None
    after: str | None = None
    impact: list[str] = field(default_factory=list)
    severity: str = "informational"
    score: float | None = None
    details: dict[str, Any] = field(default_factory=dict)


def inline_text(token: Any) -> tuple[str, list[str], list[tuple[str, str]]]:
    """Get readable text, inline code spans, and image (src, alt) pairs."""
    pieces: list[str] = []
    code_spans: list[str] = []
    images: list[tuple[str, str]] = []

    for child in token.children or []:
        if child.type in ("text", "code_inline"):
            pieces.append(child.content)
            if child.type == "code_inline":
                code_spans.append(child.content)
        elif child.type in ("softbreak", "hardbreak"):
            pieces.append(" ")
        elif child.type == "image":
            alt = "".join(sub.content for sub in (child.children or []) if sub.type in ("text", "code_inline"))
            src = str(child.attrGet("src") or "")
            images.append((src, alt))
            pieces.append(alt)
        elif child.type == "html_inline":
            pieces.append(child.content)

    return " ".join("".join(pieces).split()), code_spans, images


def flatten_steps(doc: Document) -> list[Step]:
    """Return steps in source order, including nested steps."""
    return sorted(doc.steps, key=lambda step: step.position)


def parse_markdown(text: str) -> Document:

    md = MarkdownIt("commonmark", {"html": True})
    tokens = md.parse(text)
    doc = Document()

    headings: list[tuple[int, str]] = []
    active_steps: list[Step] = []
    table_rows: list[list[str]] = []
    current_row: list[str] | None = None
    in_cell = False
    in_table = False
    in_blockquote = False
    blockquote_text: list[str] = []
    sequence = 0

    def section_path() -> tuple[str, ...]:
        return tuple(title for _, title in headings)

    def add_step_table(rows: list[list[str]]) -> None:
        if len(rows) < 2:
            return

        header = [cell.strip().lower() for cell in rows[0]]
        is_step_table = any(re.search(r"\b(step|action|instruction|task)\b", cell) for cell in header)
        if not is_step_table:
            return

        doc.step_tables.append(" | ".join(" ".join(row) for row in rows))
        for row in rows[1:]:
            cells = [cell.strip() for cell in row]
            if not any(cells):
                continue
            sequence_nonlocal[0] += 1
            step = Step(
                id=sequence_nonlocal[0],
                text=" — ".join(cell for cell in cells if cell),
                section=section_path(),
                position=sequence_nonlocal[0],
            )
            doc.steps.append(step)

    # Mutable holder lets the nested table helper advance the shared position.
    sequence_nonlocal = [0]

    for index, token in enumerate(tokens):
        if token.type == "heading_open":
            level = int(token.tag[1:]) if token.tag.startswith("h") else 1
            inline = tokens[index + 1] if index + 1 < len(tokens) else None
            title = inline_text(inline)[0] if inline and inline.type == "inline" else ""
            headings[:] = [(n, name) for n, name in headings if n < level]
            headings.append((level, title))
            continue

        if token.type == "list_item_open":
            sequence_nonlocal[0] += 1
            parent = active_steps[-1] if active_steps else None
            step = Step(
                id=sequence_nonlocal[0],
                section=section_path(),
                position=sequence_nonlocal[0],
                parent_id=parent.id if parent else None,
            )
            if parent:
                parent.children.append(step.id)
            doc.steps.append(step)
            active_steps.append(step)
            continue

        if token.type == "list_item_close":
            if active_steps:
                active_steps.pop()
            continue

        if token.type == "table_open":
            in_table = True
            table_rows = []
            continue
        if token.type == "table_close":
            add_step_table(table_rows)
            in_table = False
            table_rows = []
            current_row = None
            in_cell = False
            continue
        if in_table and token.type == "tr_open":
            current_row = []
            table_rows.append(current_row)
            continue
        if in_table and token.type in ("th_open", "td_open"):
            in_cell = True
            if current_row is not None:
                current_row.append("")
            continue
        if in_table and token.type in ("th_close", "td_close"):
            in_cell = False
            continue
        if token.type == "blockquote_open":
            in_blockquote = True
            blockquote_text = []
            continue
        if token.type == "blockquote_close":
            if blockquote_text:
                note = " ".join(" ".join(blockquote_text).split())
                if re.match(r"(?i)^(note|tip|warning|important|caution)\b", note):
                    doc.notes.append(note)
            in_blockquote = False
            blockquote_text = []
            continue

        if token.type == "inline":
            readable, code_spans, found_images = inline_text(token)
            if in_table and in_cell and current_row is not None:
                current_row[-1] += readable
                continue
            if active_steps:
                step = active_steps[-1]
                step.text = " ".join(part for part in (step.text, readable) if part)
                step.inline_code.extend(code_spans)
            if in_blockquote:
                blockquote_text.append(readable)

            for src, alt in found_images:
                digest = hashlib.sha256(src.encode("utf-8")).hexdigest()
                doc.images.append(Image(src, alt, digest, section_path(), sequence_nonlocal[0]))
            continue

        if token.type in ("fence", "code_block"):
            block = CodeBlock(
                language=(token.info or "").strip().split(maxsplit=1)[0].lower(),
                content=token.content.rstrip(),
                section=section_path(),
                position=sequence_nonlocal[0],
                step_id=active_steps[-1].id if active_steps else None,
            )
            if active_steps:
                active_steps[-1].code_blocks.append(block)
            else:
                doc.code_blocks.append(block)

    return doc


def normalize(text: str, ignored_words: Iterable[str] = ()) -> str:
    ignored = {word.casefold() for word in ignored_words}
    words = re.findall(r"\w+", text.casefold(), flags=re.UNICODE)
    words = [word for word in words if word not in ignored]
    return " ".join(words)


def similarity(a: str, b: str, ignored_words: Iterable[str] = ()) -> float:

    left = normalize(a, ignored_words)
    right = normalize(b, ignored_words)
    if not left and not right:
        return 1.0

    # Token-set comparison is useful when a sentence has been rearranged.
    left_set = " ".join(sorted(set(left.split())))
    right_set = " ".join(sorted(set(right.split())))
    token_score = difflib.SequenceMatcher(None, left_set, right_set).ratio()
    sequence_score = difflib.SequenceMatcher(None, left, right).ratio()
    return max(token_score, sequence_score)


def heading_similarity(a: tuple[str, ...], b: tuple[str, ...]) -> float:
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    return similarity(" / ".join(a), " / ".join(b))


def match_steps(
    old_steps: list[Step], new_steps: list[Step], threshold: float, ignored_words: Iterable[str]
) -> tuple[list[tuple[Step, Step, float]], list[Step], list[Step]]:
    """Match exact text first, then fuzzy text, then short positional steps."""
    unmatched_old = set(range(len(old_steps)))
    unmatched_new = set(range(len(new_steps)))
    pairs: list[tuple[Step, Step, float]] = []

    def pair(old_i: int, new_i: int, score: float) -> None:
        pairs.append((old_steps[old_i], new_steps[new_i], score))
        unmatched_old.discard(old_i)
        unmatched_new.discard(new_i)

    # Exact text; prefer a candidate in a similar section and nearby position.
    for old_i, old in enumerate(old_steps):
        key = normalize(old.text, ignored_words)
        if not key:
            continue
        candidates = [new_i for new_i in unmatched_new if normalize(new_steps[new_i].text, ignored_words) == key]
        if candidates:
            chosen = min(
                candidates,
                key=lambda i: (
                    -heading_similarity(old.section, new_steps[i].section),
                    abs(old.position - new_steps[i].position),
                ),
            )
            pair(old_i, chosen, 1.0)

    # Greedy best-first fuzzy matching.
    candidates: list[tuple[float, int, int]] = []
    for old_i in unmatched_old:
        for new_i in unmatched_new:
            score = similarity(old_steps[old_i].text, new_steps[new_i].text, ignored_words)
            if score >= threshold:
                candidates.append((score, old_i, new_i))
    for score, old_i, new_i in sorted(candidates, reverse=True):
        if old_i in unmatched_old and new_i in unmatched_new:
            pair(old_i, new_i, score)

    # Short labels such as "Click Save" are only paired positionally within
    # a section, where fuzzy matching alone is too ambiguous.
    for old_i in list(unmatched_old):
        old = old_steps[old_i]
        if len(normalize(old.text, ignored_words).split()) > 4:
            continue
        candidates = [
            i
            for i in unmatched_new
            if new_steps[i].section == old.section and abs(new_steps[i].position - old.position) <= 1
        ]
        if candidates:
            new_i = min(candidates, key=lambda i: abs(new_steps[i].position - old.position))
            pair(old_i, new_i, similarity(old.text, new_steps[new_i].text, ignored_words))

    return (
        sorted(pairs, key=lambda pair_item: pair_item[0].position),
        [old_steps[i] for i in sorted(unmatched_old)],
        [new_steps[i] for i in sorted(unmatched_new)],
    )


ACTION_VERBS: set[str] = {
    "add",
    "allow",
    "click",
    "configure",
    "create",
    "delete",
    "disable",
    "enable",
    "enter",
    "install",
    "open",
    "remove",
    "restart",
    "run",
    "select",
    "set",
    "start",
    "stop",
    "update",
    "verify",
    "visit",
}
PREREQUISITE_RE = re.compile(r"\b(before|first|prerequisite|requires?|must have|only after)\b", re.IGNORECASE)


def first_action(text: str) -> str | None:
    words = normalize(text).split()
    return next((word for word in words[:6] if word in ACTION_VERBS), None)


def classify_pair(old: Step, new: Step, score: float) -> Change | None:
    impacts: list[str] = []
    old_action, new_action = first_action(old.text), first_action(new.text)
    if old_action != new_action and (old_action or new_action):
        impacts.append("instruction_verb")

    if old.inline_code != new.inline_code:
        impacts.append("menu_or_path")

    old_commands = [block.content for block in old.code_blocks]
    new_commands = [block.content for block in new.code_blocks]
    if old_commands != new_commands:
        impacts.append("command")

    if bool(PREREQUISITE_RE.search(old.text)) != bool(PREREQUISITE_RE.search(new.text)):
        impacts.append("prerequisite")

    if normalize(old.text) != normalize(new.text) and not impacts:
        impacts.append("cosmetic")

    section_changed = old.section != new.section
    renamed_heading = heading_similarity(old.section, new.section) >= 0.75
    if section_changed and not renamed_heading:
        return Change(
            kind="MOVED",
            title=old.text or new.text,
            section=" / ".join(new.section),
            before=old.text,
            after=new.text,
            impact=["moved"],
            severity="informational",
            score=score,
            details={"from_section": " / ".join(old.section), "to_section": " / ".join(new.section)},
        )

    if not impacts:
        return None

    severity = "breaking" if any(item != "cosmetic" for item in impacts) else "cosmetic"
    return Change(
        kind="STEP CHANGED",
        title=new.text or old.text,
        section=" / ".join(new.section or old.section),
        before=old.text,
        after=new.text,
        impact=impacts,
        severity=severity,
        score=score,
    )


def compare_documents(
    old_doc: Document, new_doc: Document, threshold: float = 0.75, ignored_words: Iterable[str] = ()
) -> list[Change]:
    old_steps = flatten_steps(old_doc)
    new_steps = flatten_steps(new_doc)
    pairs, removed, added = match_steps(old_steps, new_steps, threshold, ignored_words)
    changes: list[Change] = []

    for old, new, score in pairs:
        change = classify_pair(old, new, score)
        if change:
            changes.append(change)

    for step in removed:
        changes.append(
            Change(
                kind="STEP REMOVED",
                title=step.text,
                section=" / ".join(step.section),
                before=step.text,
                impact=["instruction_removed"],
                severity="breaking",
            )
        )
    for step in added:
        changes.append(
            Change(
                kind="STEP ADDED",
                title=step.text,
                section=" / ".join(step.section),
                after=step.text,
                impact=["instruction_added"],
                severity="breaking",
            )
        )

    # Report standalone code blocks (blocks belonging to steps are compared
    # as part of their matched step).
    old_code = old_doc.code_blocks
    new_code = new_doc.code_blocks
    for index in range(max(len(old_code), len(new_code))):
        before = old_code[index] if index < len(old_code) else None
        after = new_code[index] if index < len(new_code) else None
        if before and after and before.content == after.content and before.language == after.language:
            continue
        changes.append(
            Change(
                kind="CODE CHANGED",
                title=(after or before).language or "code block",
                section=" / ".join((after or before).section),
                before=before.content if before else None,
                after=after.content if after else None,
                impact=["command"],
                severity="breaking",
            )
        )

    # Pair images by order. Hashes intentionally describe the source string:
    # without fetching external assets, doc-diff cannot hash image bytes.
    for index in range(max(len(old_doc.images), len(new_doc.images))):
        before = old_doc.images[index] if index < len(old_doc.images) else None
        after = new_doc.images[index] if index < len(new_doc.images) else None
        if before and after and before.digest == after.digest:
            continue
        changes.append(
            Change(
                kind="IMAGE CHANGED",
                title=(after or before).alt or (after or before).src,
                section=" / ".join((after or before).section),
                before=before.src if before else None,
                after=after.src if after else None,
                impact=["visual_instruction"],
                severity="breaking",
                details={"review_manually": True},
            )
        )

    return changes


def word_diff(before: str | None, after: str | None) -> str:

    if before is None:
        return f"+ {after}"
    if after is None:
        return f"- {before}"
    words = difflib.SequenceMatcher(None, before.split(), after.split(), autojunk=False)
    output: list[str] = []
    for tag, i1, i2, j1, j2 in words.get_opcodes():
        old = " ".join(before.split()[i1:i2])
        new = " ".join(after.split()[j1:j2])
        if tag == "equal":
            output.append(old)
        elif tag == "delete":
            output.append(f"[-{old}-]")
        elif tag == "insert":
            output.append(f"[+{new}+]")
        else:
            output.append(f"[-{old}-][+{new}+]")
    return " ".join(output)


def render_text(changes: list[Change], old_doc: Document, new_doc: Document) -> str:
    relevant = [change for change in changes if change.severity != "cosmetic"]
    if not relevant:
        return f"No instruction-level changes. {len(old_doc.code_blocks)} standalone code block(s) unchanged."

    lines = [f"{len(relevant)} instruction-level change(s):"]
    groups: dict[str, list[Change]] = {}
    for change in relevant:
        groups.setdefault(change.section or "(document)", []).append(change)

    for section, section_changes in groups.items():
        lines.append(f"\n{section}:")
        for change in section_changes:
            lines.append(f"  {change.kind}  {change.title!r}")
            if change.kind == "MOVED":
                lines.append(
                    f"    from {change.details.get('from_section') or '(document)'}"
                    f" to {change.details.get('to_section') or '(document)'}"
                )
            elif change.before is not None and change.after is not None:
                lines.append(f"    {word_diff(change.before, change.after)}")
            elif change.before is not None:
                lines.append(f"    before: {change.before}")
            elif change.after is not None:
                lines.append(f"    after: {change.after}")
            if change.kind == "IMAGE CHANGED":
                lines.append("    Review manually; image contents are not compared.")
    return "\n".join(lines)


def render_markdown(changes: list[Change]) -> str:
    relevant = [change for change in changes if change.severity != "cosmetic"]
    if not relevant:
        return "No instruction-level changes."

    lines = ["# Instruction-level changes", ""]
    for change in relevant:
        lines.append(f"## {change.kind}: {change.title}")
        if change.section:
            lines.append(f"**Section:** {change.section}")
        if change.before is not None:
            lines.extend(["", "**Before:**", "", "```text", change.before, "```"])
        if change.after is not None:
            lines.extend(["", "**After:**", "", "```text", change.after, "```"])
        if change.kind == "MOVED":
            lines.append(
                f"\nMoved from **{change.details.get('from_section') or '(document)'}** "
                f"to **{change.details.get('to_section') or '(document)'}**."
            )
        if change.kind == "IMAGE CHANGED":
            lines.append("\nReview the image manually.")
        lines.append("")
    return "\n".join(lines)


def git(*args: str) -> str:

    import subprocess

    result = subprocess.run(["git", *args], check=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return result.stdout


def git_files(ref: str, path: str) -> list[str]:
    output = git("ls-tree", "-r", "--name-only", ref, "--", path)
    return [line for line in output.splitlines() if line]


def git_file(ref: str, path: str) -> str:
    return git("show", f"{ref}:{path}")


def read_working_file(path: str) -> str:

    return Path(path).read_text(encoding="utf-8")


def compare_file_pair(
    old_text: str, new_text: str, threshold: float, ignored_words: Iterable[str]
) -> tuple[list[Change], Document, Document]:
    old_doc = parse_markdown(old_text)
    new_doc = parse_markdown(new_text)
    return (compare_documents(old_doc, new_doc, threshold, ignored_words), old_doc, new_doc)


def check_cli_commands(changes: list[Change], cli: str) -> list[dict[str, str]]:
    """Best-effort check of changed shell commands against CLI help output."""

    import subprocess

    try:
        result = subprocess.run(
            [cli, "--help"], check=False, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [{"command": cli, "status": f"could not read CLI help: {exc}"}]

    help_text = result.stdout
    known = set(re.findall(r"(?m)^\s{2,}([a-zA-Z][\w-]*)\s{2,}", help_text))
    findings: list[dict[str, str]] = []

    for change in changes:
        if change.kind != "CODE CHANGED" or not change.after:
            continue
        language = change.title.lower()
        if language not in {"bash", "sh", "shell", "zsh", "console"}:
            continue
        for line in change.after.splitlines():
            line = re.sub(r"^\s*\$?\s*", "", line)
            if not line or line.startswith("#"):
                continue
            words = line.split()
            if words and words[0] == cli and len(words) > 1:
                command = words[1]
                if known and command not in known:
                    findings.append({"command": f"{cli} {command}", "status": "not found in top-level --help output"})
    return findings


def _pair_markdown_dirs(old_root: Path, new_root: Path) -> list:
    """Pair *.md files from two directories by relative path; a missing side becomes empty text."""

    def collect(root: Path) -> dict:
        return {
            p.relative_to(root).as_posix(): p
            for p in sorted(_scandir_glob(root, "*.md", recursive=True))
            if p.is_file()
        }

    old_files, new_files = collect(old_root), collect(new_root)
    pairs = []
    for name in sorted(set(old_files) | set(new_files)):
        old_text = old_files[name].read_text(encoding="utf-8") if name in old_files else ""
        new_text = new_files[name].read_text(encoding="utf-8") if name in new_files else ""
        pairs.append((name, old_text, new_text))
    return pairs


def main(argv: list[str] | None = None) -> int:

    import subprocess

    parser = argparse.ArgumentParser(
        prog="doc-diff", description="Compare Markdown instructions, not just Markdown lines."
    )
    parser.add_argument("paths", nargs="+", help="Two Markdown files/directories, or a path with --ref")
    parser.add_argument("-r", "--ref", action="append", default=[], help="Git ref; specify twice to compare refs")
    parser.add_argument("-f", "--format", choices=("text", "json", "markdown"), default="text")
    parser.add_argument("-b", "--breaking-only", action="store_true")
    parser.add_argument("-s", "--similarity", type=float, default=0.75)
    parser.add_argument("-i", "--ignore-words", nargs="*", default=[])
    parser.add_argument("-c", "--check-code", action="store_true")
    parser.add_argument("-C", "--cli", help="CLI executable to check with --check-code")
    args = parser.parse_args(argv)

    if not 0 <= args.similarity <= 1:
        parser.error("--similarity must be between 0 and 1")

    try:
        if len(args.ref) == 2:
            if len(args.paths) != 1:
                parser.error("with two --ref values, provide one file or directory path")
            old_ref, new_ref = args.ref
            target = args.paths[0]
            is_dir = target.endswith("/") or Path(target).is_dir()
            if is_dir:
                files = sorted(set(git_files(old_ref, target)) | set(git_files(new_ref, target)))
                pairs = [
                    (
                        name,
                        git_file(old_ref, name) if name in git_files(old_ref, target) else "",
                        git_file(new_ref, name) if name in git_files(new_ref, target) else "",
                    )
                    for name in files
                ]
            else:
                pairs = [(target, git_file(old_ref, target), git_file(new_ref, target))]
        elif len(args.ref) == 1:
            if len(args.paths) != 1:
                parser.error("with one --ref value, provide one file or directory path")
            ref = args.ref[0]
            target = args.paths[0]
            is_dir = target.endswith("/") or Path(target).is_dir()
            if is_dir:
                files = git_files(ref, target)
                pairs = [
                    (name, git_file(ref, name), read_working_file(name) if Path(name).exists() else "")
                    for name in files
                ]
            else:
                pairs = [(target, git_file(ref, target), read_working_file(target) if Path(target).exists() else "")]
        else:
            if len(args.paths) != 2:
                parser.error("provide OLD and NEW files, or use --ref")
            old_path, new_path = Path(args.paths[0]), Path(args.paths[1])
            if old_path.is_dir() and new_path.is_dir():
                pairs = _pair_markdown_dirs(old_path, new_path)
            else:
                pairs = [(args.paths[0], read_working_file(args.paths[0]), read_working_file(args.paths[1]))]

        all_changes: list[dict[str, Any]] = []
        text_outputs: list[str] = []
        check_findings: list[dict[str, str]] = []

        for name, old_text, new_text in pairs:
            changes, old_doc, new_doc = compare_file_pair(old_text, new_text, args.similarity, args.ignore_words)
            if args.breaking_only:
                changes = [change for change in changes if change.severity == "breaking"]

            if args.format == "json":
                all_changes.extend({"file": name, **asdict(change)} for change in changes)
            elif args.format == "markdown":
                rendered = render_markdown(changes)
                text_outputs.append(f"<!-- {name} -->\n{rendered}")
            else:
                text_outputs.append(f"{name}:\n{render_text(changes, old_doc, new_doc)}")

            if args.check_code:
                if not args.cli:
                    parser.error("--check-code requires --cli EXECUTABLE")
                check_findings.extend(check_cli_commands(changes, args.cli))

        if args.format == "json":
            result: dict[str, Any] = {"similarity_threshold": args.similarity, "changes": all_changes}
            if args.check_code:
                result["code_check"] = check_findings
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print("\n\n".join(text_outputs))
            if args.check_code and check_findings:
                print("\nCLI command checks:")
                for finding in check_findings:
                    print(f"  {finding['command']}: {finding['status']}")

        return 1 if args.breaking_only and any(item.get("severity") == "breaking" for item in all_changes) else 0

    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"doc-diff: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
