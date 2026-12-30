#!/data/data/com.termux/files/usr/bin/env python

from __future__ import annotations
import argparse
from collections import Counter
from dataclasses import dataclass
from fnmatch import translate
from itertools import combinations
import os
from pathlib import Path
import re
from typing import TYPE_CHECKING, Callable

import networkx as nx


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


# --------------------------------------------------
# Configuration
# --------------------------------------------------

DEFAULT_SENTENCES = 3
DEFAULT_TOLERANCE = 0.05
DEFAULT_ENCODING = "utf-8"

Tokenizer = Callable[[str], list[str]]


# --------------------------------------------------
# Tokenization
# --------------------------------------------------


def default_tokenizer(text: str) -> list[str]:
    """Extract normalized words from text."""
    return re.findall(r"\b\w+\b", text.casefold())


# --------------------------------------------------
# Sentence representation
# --------------------------------------------------


@dataclass(eq=False, slots=True)
class Sentence:
    index: int
    text: str
    bow: Counter[str]

    def __str__(self) -> str:
        return self.text

    def __hash__(self) -> int:
        return hash(self.index)


# --------------------------------------------------
# Text processing
# --------------------------------------------------


def parse_text_into_sentences(text: str, tokenizer: Tokenizer = default_tokenizer) -> list[Sentence]:
    """Split text into unique sentences and tokenize them."""

    candidates = re.split(r"(?<=[.!?])\s+|\n+", text)

    sentences = []
    seen = set()

    for candidate in candidates:
        sentence_text = candidate.strip()

        if not sentence_text:
            continue

        # Normalize whitespace for duplicate detection.
        normalized = " ".join(sentence_text.casefold().split())

        if normalized in seen:
            continue

        tokens = tokenizer(sentence_text)

        if len(tokens) < 2:
            continue

        seen.add(normalized)

        sentences.append(Sentence(index=len(sentences), text=sentence_text, bow=Counter(tokens)))

    return sentences


# --------------------------------------------------
# Similarity calculation
# --------------------------------------------------


def multiset_jaccard_index(counter1: Counter[str], counter2: Counter[str]) -> float:
    """
    Calculate multiset Jaccard similarity.

    J(A, B) = sum(min(A, B)) / sum(max(A, B))
    """

    intersection = sum(min(counter1[token], counter2[token]) for token in counter1.keys() & counter2.keys())

    union = sum(counter1.values()) + sum(counter2.values()) - intersection

    return intersection / union if union else 0.0


# --------------------------------------------------
# Graph construction
# --------------------------------------------------


def build_sentence_graph(sentences: list[Sentence], tolerance: float = DEFAULT_TOLERANCE) -> nx.Graph:
    """Build a weighted sentence similarity graph."""

    graph = nx.Graph()
    graph.add_nodes_from(sentences)

    for sentence1, sentence2 in combinations(sentences, 2):
        similarity = multiset_jaccard_index(sentence1.bow, sentence2.bow)

        if similarity > tolerance:
            graph.add_edge(sentence1, sentence2, weight=similarity)

    return graph


# --------------------------------------------------
# TextRank summarizer
# --------------------------------------------------


class TextRank:
    def __init__(self, tokenizer: Tokenizer = default_tokenizer, tolerance: float = DEFAULT_TOLERANCE) -> None:

        if not 0 <= tolerance <= 1:
            msg = "Tolerance must be between 0 and 1."
            raise ValueError(msg)

        self.tokenizer = tokenizer
        self.tolerance = tolerance

    def summarize(self, text: str, num_sentences: int = DEFAULT_SENTENCES, verbose: bool = True) -> str | list[str]:
        """Generate an extractive summary."""

        if num_sentences < 0:
            msg = "num_sentences cannot be negative."
            raise ValueError(msg)

        if num_sentences == 0:
            return "" if verbose else []

        sentences = parse_text_into_sentences(text, self.tokenizer)

        if not sentences:
            return "" if verbose else []

        graph = build_sentence_graph(sentences, tolerance=self.tolerance)

        scores = nx.pagerank(graph, weight="weight")

        # Select the highest-ranking sentences.
        ranked_sentences = sorted(sentences, key=lambda sentence: (-scores[sentence], sentence.index))

        selected = ranked_sentences[:num_sentences]

        # Restore the original document order.
        selected.sort(key=lambda sentence: sentence.index)

        summary = [sentence.text for sentence in selected]

        return "\n".join(summary) if verbose else summary


# --------------------------------------------------
# File summarization
# --------------------------------------------------


def summarize_file(
    input_path: str | Path,
    output_path: str | Path | None = None,
    num_sentences: int = DEFAULT_SENTENCES,
    tolerance: float = DEFAULT_TOLERANCE,
    encoding: str = DEFAULT_ENCODING,
) -> Path:
    """
    Read a text file, summarize it, and save the result.

    If output_path is omitted, the summary is saved next
    to the input file using the .summary.txt suffix.
    """

    source = Path(input_path)

    if not source.is_file():
        msg = f"Input file not found: {source}"
        raise FileNotFoundError(msg)

    if output_path is None:
        destination = source.with_name(f"{source.stem}.summary.txt")
    else:
        destination = Path(output_path)

    text = source.read_text(encoding=encoding)

    summarizer = TextRank(tolerance=tolerance)

    summary = summarizer.summarize(text, num_sentences=num_sentences)

    # Create output directories if necessary.
    destination.parent.mkdir(parents=True, exist_ok=True)

    destination.write_text(summary, encoding=encoding)

    return destination


# --------------------------------------------------
# Command-line interface
# --------------------------------------------------


def main() -> None:

    parser = argparse.ArgumentParser(description="Summarize text files using TextRank.")

    parser.add_argument(
        "inputs",
        nargs="*",
        type=Path,
        metavar="INPUT",
        help="Input text file(s) or director(y/ies) of *.txt (default: current directory, recursive).",
    )

    parser.add_argument("-o", "--output", type=Path, default=None, help="Output summary file.")

    parser.add_argument(
        "-n", "--sentences", type=int, default=DEFAULT_SENTENCES, help="Number of sentences in the summary."
    )

    parser.add_argument(
        "-t", "--tolerance", type=float, default=DEFAULT_TOLERANCE, help="Minimum sentence similarity threshold."
    )

    parser.add_argument("--encoding", default=DEFAULT_ENCODING, help="Input and output file encoding.")

    args = parser.parse_args()

    inputs: list[Path] = []
    for raw in args.inputs:
        if raw.is_dir():
            inputs.extend(sorted(p for p in _scandir_glob(raw, "*.txt", recursive=True) if p.is_file()))
        else:
            inputs.append(raw)
    if not inputs:
        inputs = sorted(p for p in _scandir_glob(Path.cwd(), "*.txt", recursive=True) if p.is_file())
        if not inputs:
            parser.error("no input files given and no *.txt files found in the current directory")
    if args.output is not None and len(inputs) > 1:
        parser.error("-o/--output cannot be used with multiple inputs")

    try:
        for source in inputs:
            output = summarize_file(
                input_path=source,
                output_path=args.output,
                num_sentences=args.sentences,
                tolerance=args.tolerance,
                encoding=args.encoding,
            )

            print(f"Summary successfully saved to: {output}")

    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
