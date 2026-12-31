#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: fuzzycmp.py, a fuzzy text comparison library and CLI
offering 18 similarity metrics (edit distances, Jaro/Jaro-Winkler, set/token metrics,
phonetic codes, MinHash, SimHash), fuzzy line alignment, whole-file comparison with diff
reports, fuzzy grep, and phonetic-code display.

PURPOSE & SCOPE
- Single-file executable, shebang "#!/data/data/com.termux/files/usr/bin/env python",
  Python 3.11+, Linux and Termux/Android. Version string "fuzzycmp 1.0.0".
- Stdlib only except loguru, imported and configured at module load (logger.remove();
  logger.add(sys.stderr, level=os.environ.get("LOGURU_LEVEL", "INFO"), format
  "<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}
  </level>") but never used for logging.
- Define __all__ exporting exactly: DEFAULT_METRICS, Cosine, DamerauLevenshtein, Dice,
  DiffOp, EditDistanceMetric, FileComparator, FileComparison, FuzzyComparator, Hamming,
  Jaccard, Jaro, JaroWinkler, LCSSimilarity, Levenshtein, MetaphoneMetric, MinHash,
  NGram, NYSIISMetric, PartialRatio, SimHash, SimilarityMetric, SoundexMetric, TokenSet,
  TokenSort, align_lines, build_parser, default_tokenize, main, metaphone, normalize_text,
  nysiis, soundex.

TEXT UTILITIES
- Regexes: _WS_RE = \s+ ; _PUNCT_RE = [^\w\s] with re.UNICODE ; _WORD_RE = \w+ with
  re.UNICODE.
- default_tokenize(text) -> list[str]: _WORD_RE.findall(text.lower()).
- normalize_text(text, *, lowercase=True, strip_punct=True, collapse_ws=True,
  strip=True) -> str: optionally lowercase, replace punctuation with spaces, collapse
  whitespace runs to single spaces, strip ends.
- ngrams(text, n) -> list[str]: ValueError("n must be >= 1") when n <= 0; a text
  shorter than n yields [text] (or [] when empty); otherwise the sliding-window
  substrings of length n.

METRIC FRAMEWORK
- SimilarityMetric(ABC) with class attribute name = "metric": abstract
  similarity(a: str, b: str) -> float; distance(a, b) = 1.0 - similarity; __call__
  invokes similarity; __repr__ returns f"{type(self).__name__}()".
- EditDistanceMetric(SimilarityMetric): abstract edit_distance(a, b) -> int;
  similarity(a, b) = 1.0 when a == b, 1.0 when both empty, otherwise
  1.0 - edit_distance(a, b) / max(len(a), len(b)).
- Levenshtein (name "levenshtein"): classic two-row DP; swap so a is the shorter.
- DamerauLevenshtein (name "damerau"): full (la+1)x(lb+1) matrix DP with substitution
  cost 0/1; additionally, when i > 1 and j > 1 and a[i-1] == b[j-2] and a[i-2] ==
  b[j-1], consider d[i-2][j-2] + cost (the adjacent-transposition case adds the
  substitution cost exactly as written).
- Hamming (name "hamming", __init__(strict: bool = False)): strict=True raises
  ValueError("Hamming distance requires equal-length strings") on unequal lengths;
  distance = mismatches over the common prefix + abs(len(a) - len(b)).
- Jaro (name "jaro"): matching window = max(la, lb)//2 - 1 (floored at 0); greedy
  flagged matches; transpositions counted then halved; similarity =
  (m/la + m/lb + (m - t)/m) / 3.0; identical strings -> 1.0; either empty -> 0.0; no
  matches -> 0.0.
- JaroWinkler(Jaro) (name "jaro_winkler", __init__(prefix_scale: float = 0.1,
  max_prefix: int = 4)): when the Jaro score is <= 0.7 return it unchanged, else
  j + common_prefix * prefix_scale * (1.0 - j) with the prefix capped at max_prefix;
  repr shows both parameters.
- Jaccard / Dice (names "jaccard" / "dice", __init__(tokenizer = default_tokenize)):
  token sets; both empty -> 1.0; Jaccard = |A&B| / |A|B| (0.0 on empty union); Dice =
  2|A&B| / (|A| + |B|) with one empty side -> 0.0.
- Cosine (name "cosine", __init__(tokenizer = default_tokenize, idf: dict[str, float]
  | None = None)): vectors are token counts, each multiplied by idf.get(token, 1.0)
  when an idf dict was given; cosine of the angle; both empty -> 1.0; one empty ->
  0.0; zero norm -> 0.0.
- LCSSimilarity (name "lcs"): lcs_length via two-row DP (swap so a is longer);
  similarity = lcs_length / max(len(a), len(b)) (1.0 when both empty or equal).
- NGram (name "ngram", __init__(n: int = 2), ValueError when n < 1): Counter-based
  ngram overlap, 2 * shared / (total_a + total_b); both empty -> 1.0; one empty ->
  0.0; repr shows n.

PHONETIC ENCODERS
- _SOUNDEX_CODES maps B F P V -> 1; C G J K Q S X Z -> 2; D T -> 3; L -> 4; M N -> 5;
  R -> 6. soundex(name): keep only uppercase alphabetic chars; empty -> ""; keep the
  first letter; skip H and W; append a code only when it differs from the previous
  code (letters without a code reset the previous code to ""); pad with "0" and
  truncate to 4 characters.
- nysiis(name): strip to A-Z; empty -> ""; replace the first matching prefix among
  MAC->MCC, KN->NN, K->C, PH->FF, PF->FF, SCH->SSS; replace the first matching suffix
  among EE->Y, IE->Y, DT->D, RT->D, RD->D, NT->D, ND->D; a leading EV becomes AF;
  the first character becomes "A" when it is a vowel; then walk the rest collapsing
  EV->AF, "KN"->NN (two-char slice comparisons as written), mapping vowels->A, Q->G,
  Z->S, M->N, K->C and dropping consecutive duplicates; finally trailing "AY" -> "Y",
  drop one trailing "A", and halve a trailing doubled letter.
- metaphone(word, max_length=4): keep only A-Z; empty -> ""; drop the first letter of
  leading AE/GN/KN/PN/WR; leading X becomes S; leading WH becomes W. Main loop (stops
  at max_length output chars): vowels emit "A" only at position 0; B silent only as a
  word-final after M; C -> X before H, S before E/I/Y, else K; D -> J before G
  followed by E/I/Y (skip 2), else T; F -> F; G -> K before H (silent when the
  previous char is a vowel, skip 1), J before E/I/Y, else K; H kept only when between
  a vowel and a non-vowel; J -> J; K silent after C; L/M/N pass through; P -> F
  before H else P; Q -> K; R -> R; S -> X before H, S before C+E/I/Y (skip 1), else
  S; T -> "0" (digit zero) before H, X before I followed by A/O, else T; V -> F; W
  only before vowels; X -> KS; Y only before vowels; Z -> S. Adjacent duplicate
  output characters collapse to one after each step.
- _PhoneticMetric(SimilarityMetric) with class attribute encoder (a staticmethod,
  identity by default): __init__(code_metric: SimilarityMetric | None = None) defaults
  to JaroWinkler(); code(text) applies the encoder; similarity: both codes empty ->
  1.0, one empty -> 0.0, else code_metric.similarity of the codes. Subclasses
  SoundexMetric / NYSIISMetric / MetaphoneMetric (names "soundex" / "nysiis" /
  "metaphone") set encoder = staticmethod(soundex / nysiis / metaphone).

LOCALITY-SENSITIVE METRICS
- _MERSENNE_61 = 2**61 - 1. _stable_hash(data: str, seed: int = 0) -> int:
  hashlib.blake2b(data.encode("utf-8"), digest_size=8, key=seed.to_bytes(8, "big"))
  interpreted big-endian.
- MinHash (name "minhash", __init__(num_perm: int = 128, shingle_size: int = 3,
  seed: int = 42, tokenizer: Callable[[str], list[str]] | None = None),
  ValueError when num_perm < 1): permuter coefficients _a (num_perm draws from
  randrange(1, p)) and _b (draws from randrange(0, p)) from random.Random(seed);
  shingles are joined token windows (tokens from the tokenizer, or single characters
  when None; fewer tokens than the window yields the whole token string as one
  shingle); signature per shingle hash h: min((a*h + b) % p); an empty shingle set
  yields [0] * num_perm; similarity = the fraction of equal signature positions;
  repr shows num_perm and shingle_size.
- SimHash (name "simhash", __init__(bits: int = 64, tokenizer = default_tokenize,
  weights: dict[str, float] | None = None)): fingerprint = per-bit sum over tokens of
  count * weights.get(token, 1.0) added with +w when bit i of _stable_hash(token) is
  set else -w, bit set when the sum > 0 (empty token list -> 0); similarity = 1.0
  when both fingerprints are 0, else 1.0 - (fa ^ fb).bit_count() / bits.

TOKEN-WRAPPER METRICS
- TokenSort (name "token_sort", __init__(base: SimilarityMetric | None = None,
  tokenizer = default_tokenize), base defaults to Levenshtein): compare " ".join(
  sorted(tokens)) of each side; both empty -> 1.0.
- TokenSet (name "token_set", same constructor): with S = sorted intersection, SA =
  sorted (intersection | a-only), SB = sorted (intersection | b-only), return the max
  of base(S, SA), base(S, SB), base(SA, SB); both empty -> 1.0; one empty -> 0.0.
- PartialRatio (name "partial", __init__(base = None) defaulting to Levenshtein):
  slide the shorter string across every window of the longer one and return the best
  base similarity (early exit at 1.0); either side empty -> 0.0.
- DEFAULT_METRICS: dict[str, Callable[..., SimilarityMetric]] mapping the 18 names
  "levenshtein", "damerau", "hamming", "jaro", "jaro_winkler", "jaccard", "dice",
  "cosine", "lcs", "ngram", "soundex", "nysiis", "metaphone", "minhash", "simhash",
  "token_sort", "token_set", "partial" to their classes.

COMPARATOR FACADES
- FuzzyComparator(__init__(metric: str | SimilarityMetric = "jaro_winkler", *,
  normalize: bool = False, **metric_kwargs: object)): static _resolve passes metric
  instances through, looks names up in DEFAULT_METRICS (unknown -> KeyError with
  "Unknown metric {metric!r}. Available: {sorted(DEFAULT_METRICS)}") and constructs
  with the kwargs; _prep applies normalize_text when normalize is set; similarity /
  distance delegate through _prep; compare_all(a, b, metrics: Sequence[str] | None =
  None, **overrides) scores every metric (or the given names, each constructed with
  overrides.get(name, {})); best_match(query, candidates) -> (best | None, score)
  tracking the strict maximum with an initial -1.0 and returning max(score, 0.0);
  matches_above(query, candidates, threshold: float = 0.8) returns (candidate, score)
  pairs with score >= threshold sorted by score descending; rank returns all pairs
  sorted descending; __call__ = similarity; __repr__ shows the metric repr and
  normalize flag.
- align_lines(lines_a: Sequence[str], lines_b: Sequence[str], metric:
  SimilarityMetric, threshold: float = 0.6, window: int = 200) -> list[DiffOp]:
  greedy two-pointer alignment; the pair score is 1.0 for identical lines else
  metric.similarity; a pair at or above threshold emits "equal" (identical lines) or
  "replace" and advances both cursors; otherwise search ahead up to window lines for
  the first line in a matching the current b line (emit that many "delete" ops) or
  the first line in b matching the current a line (emit "insert" ops, chosen when its
  displacement is smaller); no lookahead match emits "replace" and advances both;
  leftover lines become trailing delete/insert ops.
- DiffOp dataclass (tag: str, line_a: str | None, line_b: str | None, index_a: int,
  index_b: int, score: float = 0.0): __str__ markers "equal" -> two spaces, "replace"
  -> "~ ", "delete" -> "- ", "insert" -> "+ "; equal/delete print line_a, insert
  prints line_b, replace prints "{line_a}  ==>  {line_b}  ({score:.2f})".
- FileComparison dataclass (path_a, path_b, metric, similarity, line_similarity,
  lines_a, lines_b, equal=0, replaced=0, deleted=0, inserted=0, ops: list[DiffOp] =
  field(default_factory=list)): property identical = equal == lines_a == lines_b and
  no replaced/deleted/inserted; report(show_diff: bool = False) renders exactly:
  "Comparing:  {a}", "        vs: {b}", "Metric:     {metric}", "Similarity:
  {pct}%   (line-avg {pct}%)" (both one decimal), "Lines:      {n} vs {m}", then
  indented counts "  equal     n", "  replaced  n", "  deleted   n", "  inserted
  n", and with show_diff a blank line plus every op; __str__ = report().
- _NormalizedWrapper(SimilarityMetric): wraps a base metric (name copied from it) and
  compares normalize_text of both inputs.
- FileComparator(__init__(metric = "jaro_winkler", *, normalize: bool = True,
  normalize_lines: bool = False, encoding: str = "utf-8", errors: str = "replace")):
  wraps a FuzzyComparator (whole-text scoring respects normalize) and reads files
  with the given encoding/errors. compare(path_a, path_b, *, threshold=0.6,
  window=200) -> FileComparison: whole-text similarity, alignment with the plain
  metric or a _NormalizedWrapper when normalize_lines is set, op counts, and
  line_similarity = mean score over equal+replace ops (1.0 when none). diff_lines
  returns compare(...).ops. fuzzy_grep(path, query, *, threshold=0.7) -> list of
  (1-based line number, line text, score) for lines scoring >= threshold, sorted by
  score descending.

CLI SURFACE
- argparse description "Fuzzy text comparison CLI"; global -v/--version prints
  "fuzzycmp 1.0.0"; subparsers dest="command". Commands and flags exactly (every
  --metric flag uses choices=sorted(DEFAULT_METRICS) and is required):
- similarity: -m/--metric, -a/--a, -b/--b, -n/--normalize (store_true). Prints
  f"{score:.6f}". Returns 0.
- compare-all: -A/--a, -B/--b, -N/--normalize. Scores every metric via
  FuzzyComparator("levenshtein", normalize=...).compare_all and prints one line per
  metric, sorted by score descending, formatted f"{name:<{width}}  {score:.6f}"
  where width is the longest metric name. Returns 0.
- best-match: -M/--metric, -q/--query, -c/--candidate (dest candidates, append,
  default None), -t/--threshold (float, default 0.0), -o/--normalize, -r/--rank.
  With --rank prints f"{score:.6f}\t{cand}" for every candidate at or above the
  threshold; otherwise prints the best match the same way, or prints
  f"no match above {threshold:.3f}" to stderr and returns 1 when the best score is
  below the threshold. Returns 0 on success.
- files: -e/--metric, --a, --b (both required), -T/--threshold (float, 0.6),
  -w/--window (int, 200), -E/--encoding (default "utf-8"), -d/--diff, -O/--normalize,
  -R/--normalize-lines, -j/--json. Builds a FileComparator and compares; with --json
  prints a json.dumps(payload, ensure_ascii=False, indent=2) of path_a, path_b,
  metric, similarity, line_similarity, lines_a, lines_b, equal, replaced, deleted,
  inserted, identical and ops (each op as tag/line_a/line_b/index_a/index_b/score);
  otherwise prints result.report(show_diff=args.diff). Always returns 0.
- grep: -i/--metric, -f/--file, -Q/--query (all required), --threshold (float,
  default 0.7), -C/--encoding (default "utf-8"), -l/--normalize. No hits -> return 1
  with no output; each hit prints f"{line_no}\t{score:.4f}\t{line}".
- phonetic: -W/--word (required). Prints three lines: "soundex   {code}",
  "nysiis    {code}", "metaphone {code}". Returns 0.
- _DISPATCH maps the six command names to their handler functions; main(argv:
  Sequence[str] | None = None) -> int parses and dispatches (a missing subcommand
  raises KeyError from the dispatch lookup). Entry guard raises SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Stdlib: abc, argparse, collections.Counter, dataclasses, hashlib, json, math, os,
  pathlib.Path, random, re, sys, typing (TYPE_CHECKING; collections.abc Callable/
  Iterable/Sequence under TYPE_CHECKING). All metrics share the SimilarityMetric
  interface so comparators, aligners and the CLI can substitute them freely.
- Edit distances use O(min(len)) two-row DP (Levenshtein, LCS) or full matrices
  (Damerau); Jaro/Jaro-Winkler are O(la*lb); token metrics are linear in tokens;
  MinHash costs O(num_perm * shingles), SimHash O(bits * tokens).
- Determinism: MinHash derives its permutations from random.Random(seed) (default
  42) and hashing from keyed blake2b, so signatures are reproducible.

EDGE CASES & ERROR HANDLING
- Empty-vs-empty comparisons are 1.0 for every metric; one-sided empties are 0.0
  except edit-distance metrics where max(len) == 0 returns 1.0.
- ngrams and NGram raise ValueError("n must be >= 1"); MinHash raises ValueError
  ("num_perm must be >= 1"); strict Hamming raises ValueError on unequal lengths;
  unknown metric names raise KeyError listing the available names.
- Files are read with configurable encoding and errors="replace" so undecodable
  bytes never crash a comparison.
- best-match returns exit 1 when nothing scores above the threshold; grep returns 1
  on zero hits; all other commands return 0.

NON-FUNCTIONAL
- The library API (classes, DEFAULT_METRICS, align_lines, phonetic functions) is
  importable without invoking the CLI; __all__ pins the public surface.
- No file writes, no network, no subprocesses: the tool is read-only over its
  inputs. Output is plain text (tab-separated where noted) or JSON with
  ensure_ascii=False.
- Portability: pure Python; Termux shebang; metrics are Unicode-aware via \w
  tokenization."""

from __future__ import annotations
from abc import ABC, abstractmethod
import argparse
from collections import Counter
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import sys
from typing import TYPE_CHECKING

from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

__all__: list[str] = [
    "DEFAULT_METRICS",
    "Cosine",
    "DamerauLevenshtein",
    "Dice",
    "DiffOp",
    "EditDistanceMetric",
    "FileComparator",
    "FileComparison",
    "FuzzyComparator",
    "Hamming",
    "Jaccard",
    "Jaro",
    "JaroWinkler",
    "LCSSimilarity",
    "Levenshtein",
    "MetaphoneMetric",
    "MinHash",
    "NGram",
    "NYSIISMetric",
    "PartialRatio",
    "SimHash",
    "SimilarityMetric",
    "SoundexMetric",
    "TokenSet",
    "TokenSort",
    "align_lines",
    "build_parser",
    "default_tokenize",
    "main",
    "metaphone",
    "normalize_text",
    "nysiis",
    "soundex",
]
_WS_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WORD_RE = re.compile(r"\w+", re.UNICODE)


def default_tokenize(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def normalize_text(
    text: str, *, lowercase: bool = True, strip_punct: bool = True, collapse_ws: bool = True, strip: bool = True
) -> str:
    "Normalize text."
    if lowercase:
        text = text.lower()
    if strip_punct:
        text = _PUNCT_RE.sub(" ", text)
    if collapse_ws:
        text = _WS_RE.sub(" ", text)
    if strip:
        text = text.strip()
    return text


def ngrams(text: str, n: int) -> list[str]:
    if n <= 0:
        msg = "n must be >= 1"
        raise ValueError(msg)
    if len(text) < n:
        return [text] if text else []
    return [text[i : i + n] for i in range(len(text) - n + 1)]


class SimilarityMetric(ABC):
    name: str = "metric"

    @abstractmethod
    def similarity(self, a: str, b: str) -> float: ...

    def distance(self, a: str, b: str) -> float:
        return 1.0 - self.similarity(a, b)

    def __call__(self, a: str, b: str) -> float:
        "Invoke the behavior represented by this object."
        return self.similarity(a, b)

    def __repr__(self) -> str:
        "Return the object's developer-facing representation."
        return f"{type(self).__name__}()"


class EditDistanceMetric(SimilarityMetric):
    @abstractmethod
    def edit_distance(self, a: str, b: str) -> int: ...

    def similarity(self, a: str, b: str) -> float:
        if a == b:
            return 1.0
        denom = max(len(a), len(b))
        if denom == 0:
            return 1.0
        return 1.0 - self.edit_distance(a, b) / denom


class Levenshtein(EditDistanceMetric):
    name = "levenshtein"

    def edit_distance(self, a: str, b: str) -> int:
        if a == b:
            return 0
        if not a:
            return len(b)
        if not b:
            return len(a)
        if len(a) > len(b):
            a, b = b, a
        prev = list(range(len(a) + 1))
        for i, cb in enumerate(b, 1):
            curr = [i]
            for j, ca in enumerate(a, 1):
                cost = 0 if ca == cb else 1
                curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost))
            prev = curr
        return prev[-1]


class DamerauLevenshtein(EditDistanceMetric):
    name = "damerau"

    def edit_distance(self, a: str, b: str) -> int:
        la, lb = len(a), len(b)
        if a == b:
            return 0
        if not la:
            return lb
        if not lb:
            return la
        d = [[0] * (lb + 1) for _ in range(la + 1)]
        for i in range(la + 1):
            d[i][0] = i
        for j in range(lb + 1):
            d[0][j] = j
        for i in range(1, la + 1):
            for j in range(1, lb + 1):
                cost = 0 if a[i - 1] == b[j - 1] else 1
                d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
                if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                    d[i][j] = min(d[i][j], d[i - 2][j - 2] + cost)
        return d[la][lb]


class Hamming(EditDistanceMetric):
    name = "hamming"

    def __init__(self, strict: bool = False) -> None:
        "Initialize the instance state from the supplied arguments."
        self.strict = strict

    def edit_distance(self, a: str, b: str) -> int:
        if self.strict and len(a) != len(b):
            msg = "Hamming distance requires equal-length strings"
            raise ValueError(msg)
        common = min(len(a), len(b))
        mismatches = sum(1 for i in range(common) if a[i] != b[i])
        return mismatches + abs(len(a) - len(b))


class Jaro(SimilarityMetric):
    name = "jaro"

    def similarity(self, a: str, b: str) -> float:
        if a == b:
            return 1.0
        la, lb = len(a), len(b)
        if la == 0 or lb == 0:
            return 0.0
        window = max(la, lb) // 2 - 1
        window = max(window, 0)
        a_flags = [False] * la
        b_flags = [False] * lb
        matches = 0
        for i, ca in enumerate(a):
            lo = max(0, i - window)
            hi = min(i + window + 1, lb)
            for j in range(lo, hi):
                if b_flags[j] or ca != b[j]:
                    continue
                a_flags[i] = b_flags[j] = True
                matches += 1
                break
        if matches == 0:
            return 0.0
        k = transpositions = 0
        for i in range(la):
            if not a_flags[i]:
                continue
            while not b_flags[k]:
                k += 1
            if a[i] != b[k]:
                transpositions += 1
            k += 1
        transpositions //= 2
        return (matches / la + matches / lb + (matches - transpositions) / matches) / 3.0


class JaroWinkler(Jaro):
    name = "jaro_winkler"

    def __init__(self, prefix_scale: float = 0.1, max_prefix: int = 4) -> None:
        "Initialize the instance state from the supplied arguments."
        self.prefix_scale = prefix_scale
        self.max_prefix = max_prefix

    def similarity(self, a: str, b: str) -> float:
        j = super().similarity(a, b)
        if j <= 0.7:
            return j
        prefix = 0
        for ca, cb in zip(a, b):
            if ca != cb or prefix >= self.max_prefix:
                break
            prefix += 1
        return j + prefix * self.prefix_scale * (1.0 - j)

    def __repr__(self) -> str:
        "Return the object's developer-facing representation."
        return f"JaroWinkler(prefix_scale={self.prefix_scale}, max_prefix={self.max_prefix})"


class Jaccard(SimilarityMetric):
    name = "jaccard"

    def __init__(self, tokenizer: Callable[[str], list[str]] = default_tokenize) -> None:
        "Initialize the instance state from the supplied arguments."
        self.tokenizer = tokenizer

    def similarity(self, a: str, b: str) -> float:
        ta, tb = set(self.tokenizer(a)), set(self.tokenizer(b))
        if not ta and not tb:
            return 1.0
        union = ta | tb
        return len(ta & tb) / len(union) if union else 0.0


class Dice(SimilarityMetric):
    name = "dice"

    def __init__(self, tokenizer: Callable[[str], list[str]] = default_tokenize) -> None:
        "Initialize the instance state from the supplied arguments."
        self.tokenizer = tokenizer

    def similarity(self, a: str, b: str) -> float:
        ta, tb = set(self.tokenizer(a)), set(self.tokenizer(b))
        if not ta and not tb:
            return 1.0
        if not ta or not tb:
            return 0.0
        return 2.0 * len(ta & tb) / (len(ta) + len(tb))


class Cosine(SimilarityMetric):
    name = "cosine"

    def __init__(
        self, tokenizer: Callable[[str], list[str]] = default_tokenize, idf: dict[str, float] | None = None
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        self.tokenizer = tokenizer
        self.idf = idf or {}

    def _vector(self, text: str) -> dict[str, float]:
        tf = Counter(self.tokenizer(text))
        if not self.idf:
            return dict(tf)
        return {t: c * self.idf.get(t, 1.0) for t, c in tf.items()}

    def similarity(self, a: str, b: str) -> float:

        va, vb = self._vector(a), self._vector(b)
        if not va and not vb:
            return 1.0
        if not va or not vb:
            return 0.0
        common = set(va) & set(vb)
        dot = sum(va[t] * vb[t] for t in common)
        na = math.sqrt(sum(v * v for v in va.values()))
        nb = math.sqrt(sum(v * v for v in vb.values()))
        return dot / (na * nb) if na and nb else 0.0


class LCSSimilarity(SimilarityMetric):
    name = "lcs"

    def lcs_length(self, a: str, b: str) -> int:
        if not a or not b:
            return 0
        if len(a) < len(b):
            a, b = b, a
        prev = [0] * (len(b) + 1)
        for ca in a:
            curr = [0]
            for j, cb in enumerate(b, 1):
                if ca == cb:
                    curr.append(prev[j - 1] + 1)
                else:
                    curr.append(max(prev[j], curr[j - 1]))
            prev = curr
        return prev[-1]

    def similarity(self, a: str, b: str) -> float:
        if a == b:
            return 1.0
        denom = max(len(a), len(b))
        if denom == 0:
            return 1.0
        return self.lcs_length(a, b) / denom


class NGram(SimilarityMetric):
    name = "ngram"

    def __init__(self, n: int = 2) -> None:
        "Initialize the instance state from the supplied arguments."
        if n < 1:
            msg = "n must be >= 1"
            raise ValueError(msg)
        self.n = n

    def similarity(self, a: str, b: str) -> float:
        if a == b:
            return 1.0
        ga = Counter(ngrams(a, self.n))
        gb = Counter(ngrams(b, self.n))
        if not ga and not gb:
            return 1.0
        if not ga or not gb:
            return 0.0
        overlap = sum((ga & gb).values())
        total = sum(ga.values()) + sum(gb.values())
        return 2.0 * overlap / total

    def __repr__(self) -> str:
        "Return the object's developer-facing representation."
        return f"NGram(n={self.n})"


_SOUNDEX_CODES: dict[str, str] = {
    "B": "1",
    "F": "1",
    "P": "1",
    "V": "1",
    "C": "2",
    "G": "2",
    "J": "2",
    "K": "2",
    "Q": "2",
    "S": "2",
    "X": "2",
    "Z": "2",
    "D": "3",
    "T": "3",
    "L": "4",
    "M": "5",
    "N": "5",
    "R": "6",
}


def soundex(name: str) -> str:
    letters = [c for c in name.upper() if c.isalpha()]
    if not letters:
        return ""
    first = letters[0]
    prev = _SOUNDEX_CODES.get(first, "")
    out = [first]
    for ch in letters[1:]:
        if ch in ("H", "W"):
            continue
        code = _SOUNDEX_CODES.get(ch, "")
        if code:
            if code != prev:
                out.append(code)
            prev = code
        else:
            prev = ""
    return ("".join(out) + "000")[:4]


def nysiis(name: str) -> str:
    name = re.sub(r"[^A-Z]", "", name.upper())
    if not name:
        return ""
    for pre, rep in (("MAC", "MCC"), ("KN", "NN"), ("K", "C"), ("PH", "FF"), ("PF", "FF"), ("SCH", "SSS")):
        if name.startswith(pre):
            name = rep + name[len(pre) :]
            break
    for suf, rep in (("EE", "Y"), ("IE", "Y"), ("DT", "D"), ("RT", "D"), ("RD", "D"), ("NT", "D"), ("ND", "D")):
        if name.endswith(suf):
            name = name[: -len(suf)] + rep
            break
    if name.startswith("EV"):
        name = "AF" + name[2:]
    first = "A" if name[0] in "AEIOU" else name[0]
    key = [first]
    prev = first
    i = 1
    while i < len(name):
        ch = name[i]
        if name[i : i + 2] == "EV":
            ch = "AF"
            i += 2
        elif name[i : i + 2] == "SCH":
            ch = "SSS"
            i += 2
        elif name[i : i + 2] == "KN":
            ch = "NN"
            i += 2
        else:
            i += 1
        if ch in "AEIOU":
            ch = "A"
        elif ch == "Q":
            ch = "G"
        elif ch == "Z":
            ch = "S"
        elif ch == "M":
            ch = "N"
        elif ch == "K":
            ch = "C"
        if ch != prev:
            key.append(ch)
            prev = ch
    result = "".join(key)
    if result.endswith("AY"):
        result = result[:-2] + "Y"
    result = result.removesuffix("A")
    if len(result) >= 2 and result[-1] == result[-2]:
        result = result[:-1]
    return result


_METAPHONE_VOWELS = set("AEIOU")


def metaphone(word: str, max_length: int = 4) -> str:
    w = re.sub(r"[^A-Z]", "", word.upper())
    if not w:
        return ""
    if w[:2] in ("AE", "GN", "KN", "PN", "WR"):
        w = w[1:]
    elif w[0] == "X":
        w = "S" + w[1:]
    elif w[:2] == "WH":
        w = "W" + w[2:]
    out: list[str] = []
    i, n = 0, len(w)
    while i < n and len(out) < max_length:
        c = w[i]
        nxt = w[i + 1] if i + 1 < n else ""
        prv = out[-1] if out else ""
        if c in _METAPHONE_VOWELS:
            if i == 0:
                out.append("A")
        elif c == "B":
            if not (i == n - 1 and prv == "M"):
                out.append("B")
        elif c == "C":
            if nxt == "H":
                out.append("X")
                i += 1
            elif nxt in ("E", "I", "Y"):
                out.append("S")
            else:
                out.append("K")
        elif c == "D":
            if nxt == "G" and i + 2 < n and w[i + 2] in "EIY":
                out.append("J")
                i += 2
            else:
                out.append("T")
        elif c == "F":
            out.append("F")
        elif c == "G":
            if nxt == "H":
                if not (i > 0 and w[i - 1] in _METAPHONE_VOWELS):
                    out.append("K")
                i += 1
            elif nxt in ("E", "I", "Y"):
                out.append("J")
            else:
                out.append("K")
        elif c == "H":
            if i > 0 and w[i - 1] in _METAPHONE_VOWELS and nxt not in _METAPHONE_VOWELS:
                out.append("H")
        elif c == "J":
            out.append("J")
        elif c == "K":
            if i == 0 or w[i - 1] != "C":
                out.append("K")
        elif c == "L":
            out.append("L")
        elif c == "M":
            out.append("M")
        elif c == "N":
            out.append("N")
        elif c == "P":
            if nxt == "H":
                out.append("F")
                i += 1
            else:
                out.append("P")
        elif c == "Q":
            out.append("K")
        elif c == "R":
            out.append("R")
        elif c == "S":
            if nxt == "H":
                out.append("X")
                i += 1
            elif nxt == "C" and i + 2 < n and w[i + 2] in "EIY":
                out.append("S")
                i += 1
            else:
                out.append("S")
        elif c == "T":
            if nxt == "H":
                out.append("0")
                i += 1
            elif nxt == "I" and i + 2 < n and w[i + 2] in "AO":
                out.append("X")
            else:
                out.append("T")
        elif c == "V":
            out.append("F")
        elif c == "W":
            if nxt in _METAPHONE_VOWELS:
                out.append("W")
        elif c == "X":
            out.append("KS")
        elif c == "Y":
            if nxt in _METAPHONE_VOWELS:
                out.append("Y")
        elif c == "Z":
            out.append("S")
        if len(out) >= 2 and out[-1] == out[-2]:
            out.pop()
        i += 1
    return "".join(out)


class _PhoneticMetric(SimilarityMetric):
    encoder: Callable[[str], str] = staticmethod(lambda s: s)

    def __init__(self, code_metric: SimilarityMetric | None = None) -> None:
        "Initialize the instance state from the supplied arguments."
        self.code_metric = code_metric or JaroWinkler()

    def code(self, text: str) -> str:
        return self.encoder(text)

    def similarity(self, a: str, b: str) -> float:
        ca, cb = self.code(a), self.code(b)
        if not ca and not cb:
            return 1.0
        if not ca or not cb:
            return 0.0
        return self.code_metric.similarity(ca, cb)


class SoundexMetric(_PhoneticMetric):
    name = "soundex"
    encoder = staticmethod(soundex)


class NYSIISMetric(_PhoneticMetric):
    name = "nysiis"
    encoder = staticmethod(nysiis)


class MetaphoneMetric(_PhoneticMetric):
    name = "metaphone"
    encoder = staticmethod(metaphone)


_MERSENNE_61: int = (1 << 61) - 1


def _stable_hash(data: str, seed: int = 0) -> int:
    h = hashlib.blake2b(data.encode("utf-8"), digest_size=8, key=seed.to_bytes(8, "big")).digest()
    return int.from_bytes(h, "big")


class MinHash(SimilarityMetric):
    name = "minhash"

    def __init__(
        self,
        num_perm: int = 128,
        shingle_size: int = 3,
        seed: int = 42,
        tokenizer: Callable[[str], list[str]] | None = None,
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        if num_perm < 1:
            msg = "num_perm must be >= 1"
            raise ValueError(msg)
        self.num_perm = num_perm
        self.shingle_size = shingle_size
        self.seed = seed
        self.tokenizer = tokenizer
        rng = random.Random(seed)
        self._a = [rng.randrange(1, _MERSENNE_61) for _ in range(num_perm)]
        self._b = [rng.randrange(0, _MERSENNE_61) for _ in range(num_perm)]

    def _shingles(self, text: str) -> set[str]:
        if self.tokenizer is not None:
            tokens = self.tokenizer(text)
        else:
            tokens = list(text)
        n = self.shingle_size
        if len(tokens) < n:
            return {"".join(tokens)} if tokens else set()
        return {"".join(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}

    def signature(self, text: str) -> list[int]:
        shingles = self._shingles(text)
        if not shingles:
            return [0] * self.num_perm
        base = [_stable_hash(s, self.seed) for s in shingles]
        sig = []
        for a, b in zip(self._a, self._b):
            sig.append(min((a * h + b) % _MERSENNE_61 for h in base))
        return sig

    def similarity(self, a: str, b: str) -> float:
        sa, sb = self.signature(a), self.signature(b)
        equal = sum(1 for x, y in zip(sa, sb) if x == y)
        return equal / self.num_perm

    def __repr__(self) -> str:
        "Return the object's developer-facing representation."
        return f"MinHash(num_perm={self.num_perm}, shingle_size={self.shingle_size})"


class SimHash(SimilarityMetric):
    name = "simhash"

    def __init__(
        self,
        bits: int = 64,
        tokenizer: Callable[[str], list[str]] = default_tokenize,
        weights: dict[str, float] | None = None,
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        self.bits = bits
        self.tokenizer = tokenizer
        self.weights = weights or {}

    def fingerprint(self, text: str) -> int:
        tokens = self.tokenizer(text)
        if not tokens:
            return 0
        counts = Counter(tokens)
        vector = [0.0] * self.bits
        for token, count in counts.items():
            w = count * self.weights.get(token, 1.0)
            h = _stable_hash(token)
            for i in range(self.bits):
                vector[i] += w if (h >> i) & 1 else -w
        fp = 0
        for i in range(self.bits):
            if vector[i] > 0:
                fp |= 1 << i
        return fp

    def similarity(self, a: str, b: str) -> float:
        fa, fb = self.fingerprint(a), self.fingerprint(b)
        if fa == 0 and fb == 0:
            return 1.0
        return 1.0 - (fa ^ fb).bit_count() / self.bits

    def __repr__(self) -> str:
        "Return the object's developer-facing representation."
        return f"SimHash(bits={self.bits})"


class TokenSort(SimilarityMetric):
    name = "token_sort"

    def __init__(
        self, base: SimilarityMetric | None = None, tokenizer: Callable[[str], list[str]] = default_tokenize
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        self.base = base or Levenshtein()
        self.tokenizer = tokenizer

    def similarity(self, a: str, b: str) -> float:
        ta = " ".join(sorted(self.tokenizer(a)))
        tb = " ".join(sorted(self.tokenizer(b)))
        if not ta and not tb:
            return 1.0
        return self.base.similarity(ta, tb)


class TokenSet(SimilarityMetric):
    name = "token_set"

    def __init__(
        self, base: SimilarityMetric | None = None, tokenizer: Callable[[str], list[str]] = default_tokenize
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        self.base = base or Levenshtein()
        self.tokenizer = tokenizer

    def similarity(self, a: str, b: str) -> float:
        ta, tb = set(self.tokenizer(a)), set(self.tokenizer(b))
        if not ta and not tb:
            return 1.0
        if not ta or not tb:
            return 0.0
        inter = ta & tb
        s_inter = " ".join(sorted(inter))
        s_a = " ".join(sorted(inter | (ta - tb)))
        s_b = " ".join(sorted(inter | (tb - ta)))
        return max(
            self.base.similarity(s_inter, s_a), self.base.similarity(s_inter, s_b), self.base.similarity(s_a, s_b)
        )


class PartialRatio(SimilarityMetric):
    name = "partial"

    def __init__(self, base: SimilarityMetric | None = None) -> None:
        "Initialize the instance state from the supplied arguments."
        self.base = base or Levenshtein()

    def similarity(self, a: str, b: str) -> float:
        if not a or not b:
            return 0.0
        if len(a) > len(b):
            a, b = b, a
        best = 0.0
        for i in range(len(b) - len(a) + 1):
            s = self.base.similarity(a, b[i : i + len(a)])
            if s > best:
                best = s
                if best == 1.0:
                    break
        return best


DEFAULT_METRICS: dict[str, Callable[..., SimilarityMetric]] = {
    "levenshtein": Levenshtein,
    "damerau": DamerauLevenshtein,
    "hamming": Hamming,
    "jaro": Jaro,
    "jaro_winkler": JaroWinkler,
    "jaccard": Jaccard,
    "dice": Dice,
    "cosine": Cosine,
    "lcs": LCSSimilarity,
    "ngram": NGram,
    "soundex": SoundexMetric,
    "nysiis": NYSIISMetric,
    "metaphone": MetaphoneMetric,
    "minhash": MinHash,
    "simhash": SimHash,
    "token_sort": TokenSort,
    "token_set": TokenSet,
    "partial": PartialRatio,
}


class FuzzyComparator:
    def __init__(
        self, metric: str | SimilarityMetric = "jaro_winkler", *, normalize: bool = False, **metric_kwargs: object
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        self.normalize = normalize
        self.metric = self._resolve(metric, **metric_kwargs)

    @staticmethod
    def _resolve(metric: str | SimilarityMetric, **kwargs: object) -> SimilarityMetric:
        if isinstance(metric, SimilarityMetric):
            return metric
        try:
            factory = DEFAULT_METRICS[metric]
        except KeyError as exc:
            msg = f"Unknown metric {metric!r}. Available: {sorted(DEFAULT_METRICS)}"
            raise KeyError(msg) from exc
        return factory(**kwargs)

    def _prep(self, text: str) -> str:
        return normalize_text(text) if self.normalize else text

    def similarity(self, a: str, b: str) -> float:
        return self.metric.similarity(self._prep(a), self._prep(b))

    def distance(self, a: str, b: str) -> float:
        return self.metric.distance(self._prep(a), self._prep(b))

    def compare_all(
        self, a: str, b: str, metrics: Sequence[str] | None = None, **overrides: dict[str, object]
    ) -> dict[str, float]:
        "Compare all."
        names = list(metrics) if metrics else list(DEFAULT_METRICS)
        results: dict[str, float] = {}
        for name in names:
            m = self._resolve(name, **overrides.get(name, {}))
            results[name] = m.similarity(self._prep(a), self._prep(b))
        return results

    def best_match(self, query: str, candidates: Iterable[str]) -> tuple[str | None, float]:
        best, best_score = None, -1.0
        for cand in candidates:
            s = self.similarity(query, cand)
            if s > best_score:
                best, best_score = cand, s
        return best, max(best_score, 0.0)

    def matches_above(self, query: str, candidates: Iterable[str], threshold: float = 0.8) -> list[tuple[str, float]]:
        scored = [(c, self.similarity(query, c)) for c in candidates]
        return sorted(((c, s) for c, s in scored if s >= threshold), key=lambda t: t[1], reverse=True)

    def rank(self, query: str, candidates: Iterable[str]) -> list[tuple[str, float]]:
        scored = [(c, self.similarity(query, c)) for c in candidates]
        return sorted(scored, key=lambda t: t[1], reverse=True)

    def __call__(self, a: str, b: str) -> float:
        "Invoke the behavior represented by this object."
        return self.similarity(a, b)

    def __repr__(self) -> str:
        "Return the object's developer-facing representation."
        return f"FuzzyComparator(metric={self.metric!r}, normalize={self.normalize})"


@dataclass
class DiffOp:
    "Store tag, line_a, line_b, index_a, index_b and related state."

    tag: str
    line_a: str | None
    line_b: str | None
    index_a: int
    index_b: int
    score: float = 0.0

    def __str__(self) -> str:
        "Return the object's display string."
        marker = {"equal": "  ", "replace": "~ ", "delete": "- ", "insert": "+ "}[self.tag]
        if self.tag == "equal":
            return f"{marker}{self.line_a}"
        if self.tag == "delete":
            return f"{marker}{self.line_a}"
        if self.tag == "insert":
            return f"{marker}{self.line_b}"
        return f"{marker}{self.line_a}  ==>  {self.line_b}  ({self.score:.2f})"


@dataclass
class FileComparison:
    "Store path_a, path_b, metric, similarity, line_similarity and related state."

    path_a: str
    path_b: str
    metric: str
    similarity: float
    line_similarity: float
    lines_a: int
    lines_b: int
    equal: int = 0
    replaced: int = 0
    deleted: int = 0
    inserted: int = 0
    ops: list[DiffOp] = field(default_factory=list)

    @property
    def identical(self) -> bool:
        """Return the identical."""
        return self.equal == self.lines_a == self.lines_b and not (self.replaced or self.deleted or self.inserted)

    def report(self, show_diff: bool = False) -> str:
        pct = f"{self.similarity * 100:.1f}%"
        lines = [
            f"Comparing:  {self.path_a}",
            f"        vs: {self.path_b}",
            f"Metric:     {self.metric}",
            f"Similarity: {pct}   (line-avg {self.line_similarity * 100:.1f}%)",
            f"Lines:      {self.lines_a} vs {self.lines_b}",
            f"  equal     {self.equal}",
            f"  replaced  {self.replaced}",
            f"  deleted   {self.deleted}",
            f"  inserted  {self.inserted}",
        ]
        if show_diff:
            lines.append("")
            lines.extend(str(op) for op in self.ops)
        return "\n".join(lines)

    def __str__(self) -> str:
        "Return the object's display string."
        return self.report()


def align_lines(
    lines_a: Sequence[str], lines_b: Sequence[str], metric: SimilarityMetric, threshold: float = 0.6, window: int = 200
) -> list[DiffOp]:
    """Align lines."""
    n, m = len(lines_a), len(lines_b)
    ops: list[DiffOp] = []
    i = j = 0

    def _score(x: str, y: str) -> float:
        return metric.similarity(x, y) if x != y else 1.0

    while i < n and j < m:
        score = _score(lines_a[i], lines_b[j])
        if score >= threshold:
            tag = "equal" if lines_a[i] == lines_b[j] else "replace"
            ops.append(DiffOp(tag, lines_a[i], lines_b[j], i, j, score))
            i += 1
            j += 1
            continue
        best: tuple[str, int] | None = None
        for di in range(1, min(window, n - i)):
            if _score(lines_a[i + di], lines_b[j]) >= threshold:
                best = ("delete", di)
                break
        for dj in range(1, min(window, m - j)):
            if _score(lines_a[i], lines_b[j + dj]) >= threshold:
                if best is None or dj < best[1]:
                    best = ("insert", dj)
                break
        if best is None:
            ops.append(DiffOp("replace", lines_a[i], lines_b[j], i, j, score))
            i += 1
            j += 1
        elif best[0] == "delete":
            for k in range(best[1]):
                ops.append(DiffOp("delete", lines_a[i + k], None, i + k, -1, 0.0))
            i += best[1]
        else:
            for k in range(best[1]):
                ops.append(DiffOp("insert", None, lines_b[j + k], -1, j + k, 0.0))
            j += best[1]
    while i < n:
        ops.append(DiffOp("delete", lines_a[i], None, i, -1, 0.0))
        i += 1
    while j < m:
        ops.append(DiffOp("insert", None, lines_b[j], -1, j, 0.0))
        j += 1
    return ops


class _NormalizedWrapper(SimilarityMetric):
    def __init__(self, base: SimilarityMetric) -> None:
        "Initialize the instance state from the supplied arguments."
        self.base = base
        self.name = base.name

    def similarity(self, a: str, b: str) -> float:
        return self.base.similarity(normalize_text(a), normalize_text(b))


class FileComparator:
    def __init__(
        self,
        metric: str | SimilarityMetric = "jaro_winkler",
        *,
        normalize: bool = True,
        normalize_lines: bool = False,
        encoding: str = "utf-8",
        errors: str = "replace",
    ) -> None:
        "Initialize the instance state from the supplied arguments."
        self.comparator = FuzzyComparator(metric, normalize=normalize)
        self.metric = self.comparator.metric
        self.normalize = normalize
        self.normalize_lines = normalize_lines
        self.encoding = encoding
        self.errors = errors

    def _read(self, path: str | Path) -> str:
        return Path(path).read_text(encoding=self.encoding, errors=self.errors)

    def compare(
        self, path_a: str | Path, path_b: str | Path, *, threshold: float = 0.6, window: int = 200
    ) -> FileComparison:
        path_a, path_b = Path(path_a), Path(path_b)
        text_a = self._read(path_a)
        text_b = self._read(path_b)
        lines_a = text_a.splitlines()
        lines_b = text_b.splitlines()
        whole = self.comparator.similarity(text_a, text_b)
        align_metric: SimilarityMetric = _NormalizedWrapper(self.metric) if self.normalize_lines else self.metric
        ops = align_lines(lines_a, lines_b, align_metric, threshold, window)
        equal = sum(1 for op in ops if op.tag == "equal")
        replaced = sum(1 for op in ops if op.tag == "replace")
        deleted = sum(1 for op in ops if op.tag == "delete")
        inserted = sum(1 for op in ops if op.tag == "insert")
        scored = [op.score for op in ops if op.tag in ("equal", "replace")]
        line_avg = sum(scored) / len(scored) if scored else 1.0
        return FileComparison(
            path_a=str(path_a),
            path_b=str(path_b),
            metric=self.metric.name,
            similarity=whole,
            line_similarity=line_avg,
            lines_a=len(lines_a),
            lines_b=len(lines_b),
            equal=equal,
            replaced=replaced,
            deleted=deleted,
            inserted=inserted,
            ops=ops,
        )

    def diff_lines(
        self, path_a: str | Path, path_b: str | Path, *, threshold: float = 0.6, window: int = 200
    ) -> list[DiffOp]:
        return self.compare(path_a, path_b, threshold=threshold, window=window).ops

    def fuzzy_grep(self, path: str | Path, query: str, *, threshold: float = 0.7) -> list[tuple[int, str, float]]:
        hits: list[tuple[int, str, float]] = []
        for i, line in enumerate(self._read(path).splitlines(), 1):
            s = self.comparator.similarity(query, line)
            if s >= threshold:
                hits.append((i, line, s))
        return sorted(hits, key=lambda t: t[2], reverse=True)


def build_parser() -> argparse.ArgumentParser:
    """Build parser."""
    parser = argparse.ArgumentParser(description="Fuzzy text comparison CLI")
    parser.add_argument(
        "-v", "--version", action="version", version="fuzzycmp 1.0.0", help="show program's version number and exit"
    )
    subparsers = parser.add_subparsers(dest="command")
    sub_0 = subparsers.add_parser("similarity", help="Compare two strings with one metric")
    sub_0.add_argument("-m", "--metric", choices=sorted(DEFAULT_METRICS), required=True)
    sub_0.add_argument("-a", "--a", required=True)
    sub_0.add_argument("-b", "--b", required=True)
    sub_0.add_argument("-n", "--normalize", action="store_true", default=False)
    sub_1 = subparsers.add_parser("compare-all", help="Score two strings with every metric")
    sub_1.add_argument("-A", "--a", required=True)
    sub_1.add_argument("-B", "--b", required=True)
    sub_1.add_argument("-N", "--normalize", action="store_true", default=False)
    sub_2 = subparsers.add_parser("best-match", help="Find the best candidate for a query")
    sub_2.add_argument("-M", "--metric", choices=sorted(DEFAULT_METRICS), required=True)
    sub_2.add_argument("-q", "--query", required=True)
    sub_2.add_argument("-c", "--candidate", dest="candidates", action="append", default=None)
    sub_2.add_argument("-t", "--threshold", type=float, default=0.0)
    sub_2.add_argument("-o", "--normalize", action="store_true", default=False)
    sub_2.add_argument("-r", "--rank", action="store_true", default=False)
    sub_3 = subparsers.add_parser("files", help="Compare two files")
    sub_3.add_argument("-e", "--metric", choices=sorted(DEFAULT_METRICS), required=True)
    sub_3.add_argument("--a", required=True)
    sub_3.add_argument("--b", required=True)
    sub_3.add_argument("-T", "--threshold", type=float, default=0.6)
    sub_3.add_argument("-w", "--window", type=int, default=200)
    sub_3.add_argument("-E", "--encoding", default="utf-8")
    sub_3.add_argument("-d", "--diff", action="store_true", default=False)
    sub_3.add_argument("-O", "--normalize", action="store_true", default=False)
    sub_3.add_argument("-R", "--normalize-lines", action="store_true", default=False)
    sub_3.add_argument("-j", "--json", action="store_true", default=False)
    sub_4 = subparsers.add_parser("grep", help="Fuzzy-grep a file for a query")
    sub_4.add_argument("-i", "--metric", choices=sorted(DEFAULT_METRICS), required=True)
    sub_4.add_argument("-f", "--file", required=True)
    sub_4.add_argument("-Q", "--query", required=True)
    sub_4.add_argument("--threshold", type=float, default=0.7)
    sub_4.add_argument("-C", "--encoding", default="utf-8")
    sub_4.add_argument("-l", "--normalize", action="store_true", default=False)
    sub_5 = subparsers.add_parser("phonetic", help="Show phonetic codes for a word")
    sub_5.add_argument("-W", "--word", required=True)
    return parser


def _cmd_similarity(args: argparse.Namespace) -> int:
    fc = FuzzyComparator(args.metric, normalize=args.normalize)
    print(f"{fc.similarity(args.a, args.b):.6f}")
    return 0


def _cmd_compare_all(args: argparse.Namespace) -> int:
    fc = FuzzyComparator("levenshtein", normalize=args.normalize)
    results = fc.compare_all(args.a, args.b)
    width = max(len(k) for k in results)
    for name in sorted(results, key=lambda k: results[k], reverse=True):
        print(f"{name:<{width}}  {results[name]:.6f}")
    return 0


def _cmd_best_match(args: argparse.Namespace) -> int:
    fc = FuzzyComparator(args.metric, normalize=args.normalize)
    if args.rank:
        for cand, score in fc.matches_above(args.query, args.candidates, args.threshold):
            print(f"{score:.6f}\t{cand}")
        return 0
    best, score = fc.best_match(args.query, args.candidates)
    if score < args.threshold:
        print(f"no match above {args.threshold:.3f}", file=sys.stderr)
        return 1
    print(f"{score:.6f}\t{best}")
    return 0


def _cmd_files(args: argparse.Namespace) -> int:
    fc = FileComparator(
        args.metric, normalize=args.normalize, normalize_lines=args.normalize_lines, encoding=args.encoding
    )
    result = fc.compare(args.a, args.b, threshold=args.threshold, window=args.window)
    if args.json:
        payload = {
            "path_a": result.path_a,
            "path_b": result.path_b,
            "metric": result.metric,
            "similarity": result.similarity,
            "line_similarity": result.line_similarity,
            "lines_a": result.lines_a,
            "lines_b": result.lines_b,
            "equal": result.equal,
            "replaced": result.replaced,
            "deleted": result.deleted,
            "inserted": result.inserted,
            "identical": result.identical,
            "ops": [
                {
                    "tag": op.tag,
                    "line_a": op.line_a,
                    "line_b": op.line_b,
                    "index_a": op.index_a,
                    "index_b": op.index_b,
                    "score": op.score,
                }
                for op in result.ops
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(result.report(show_diff=args.diff))
    return 0 if not result.identical else 0


def _cmd_grep(args: argparse.Namespace) -> int:
    fc = FileComparator(args.metric, normalize=args.normalize, encoding=args.encoding)
    hits = fc.fuzzy_grep(args.file, args.query, threshold=args.threshold)
    if not hits:
        return 1
    for line_no, line, score in hits:
        print(f"{line_no}\t{score:.4f}\t{line}")
    return 0


def _cmd_phonetic(args: argparse.Namespace) -> int:
    word = args.word
    print(f"soundex   {soundex(word)}")
    print(f"nysiis    {nysiis(word)}")
    print(f"metaphone {metaphone(word)}")
    return 0


_DISPATCH: dict[str, Callable[[argparse.Namespace], int]] = {
    "similarity": _cmd_similarity,
    "compare-all": _cmd_compare_all,
    "best-match": _cmd_best_match,
    "files": _cmd_files,
    "grep": _cmd_grep,
    "phonetic": _cmd_phonetic,
}


def main(argv: Sequence[str] | None = None) -> int:
    "Run the command-line interface."
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = _DISPATCH[args.command]
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
