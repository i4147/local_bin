#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: fixfmt.py re-indents a flattened Python source file.

PURPOSE & SCOPE
- Standalone CLI (shebang "#!/data/data/com.termux/files/usr/bin/env
  python", "from __future__ import annotations", Python 3.11+) that
  reconstructs the indentation of a Python file whose leading
  whitespace was stripped (bad formatters, mail transports, markdown
  copy/paste). Statements survive in order; only the block structure is
  gone. Reconstruction works on the token level and uses two oracles:
  CPython's parser (validity) and a scope checker (no name read before
  it is bound).
- Depends on the sibling module dh for atomic_write(path, text,
  encoding="utf-8") -- an atomic text write (temporary file in the
  target directory, then os.replace); provide an equivalent helper when
  the sibling is unavailable. loguru is imported and configured at
  module import exactly as: logger.remove(); logger.add(sys.stderr,
  level=os.environ.get("LOGURU_LEVEL", "INFO"),
  format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> |
  <level>{message}</level>"). No logging calls are made.
- __version__ = "1.0.0". Constants: TERMINATORS = {return, raise,
  break, continue, pass}; CLAUSE_KEYWORDS = {else, elif, except,
  finally, case}; DEFINITION_KEYWORDS = {def, class}; LOOP_KEYWORDS =
  {for, while}; INDENT_UNIT = 4 spaces; _WINDOW = 40; _REGION_SIZE =
  60; _REGION_DECISIONS = 10 (tuning knobs, kept as module constants);
  _TYPE_ALIAS_RE = r"^(\s*)type\s+([A-Za-z_]\w*)\s*=\s*(.+)$".

CLI SURFACE (build_parser() -> argparse.ArgumentParser, description
"Restore indentation to a flattened Python source file.")
- "paths": nargs="*", type=Path, default=[], help "Python file(s) or
  directories to process (default: current directory, recursive)".
- "-o/--output": type=Path, default=None, help "write the result to
  this file instead of stdout".
- "-i/--in-place": action="store_true", help "overwrite the input file
  with the result".
- "-n/--no-validate": action="store_true", help "skip the final
  ast.parse() check" -- accepted for CLI compatibility; validation is
  built into reformat() and always runs.
- "-v/--version": action="version", version=__version__.
- main(argv=None) -> int: sources = collect_files(args.paths or
  [Path()]); empty -> parser.error("no Python source files found");
  --output with more than one source -> parser.error("-o/--output
  requires a single input file"). Per source: read text (utf-8);
  result = reformat(text); ReformatError -> print "error: {exc}" to
  stderr and return 1 (remaining files are not processed). Write with
  atomic_write(source, result, encoding="utf-8") for --in-place,
  atomic_write(output, ...) for --output, else sys.stdout.write.
  Return 0. Guard: "if __name__ == '__main__':
  raise SystemExit(main())".
- collect_files(paths: list[Path]) -> list[Path]: directories expand to
  the sorted .py files found by _scandir_glob(path, "*.py",
  recursive=True); plain files pass through; missing paths print
  "warning: path not found: {raw}" to stderr; deduplicate by resolved
  path.
- _scandir_glob(root, pattern, *, recursive=False): drop-in
  replacement for Path.glob()/Path.rglob() (same fnmatch component
  semantics, whole-component "**", dotfiles matched, no descent into
  symlinked directories) built on os.scandir; raises
  NotImplementedError for patterns starting with "/" and ValueError for
  an empty non-recursive pattern.

PUBLIC INTERFACE
- class ReformatError(Exception) -- the source cannot be re-indented.
- def reformat(source: str) -> str -- full pipeline (below); raises
  ReformatError("cannot tokenize input: {exc}") when tokenization
  fails and ReformatError("could not find an indentation that produces
  valid Python") when no parseable layout is found.
- def _logical_lines(source: str) -> list[LogicalLine]; def
  _finalise(ll: LogicalLine) -> None; def render(lines: Sequence[
  LogicalLine], levels: Sequence[int]) -> str; def render_with_map(
  lines, levels) -> tuple[str, list[int]]; def _sanitize(source: str)
  -> str; def check_syntax(source: str) -> SyntaxError | None; def
  undefined_names(source: str) -> list[tuple[str, int]]; def
  analyse(source: str) -> tuple[SyntaxError | None, list[tuple[str,
  int]]].
- class LogicalLine (dataclass, slots): physical (1-based line numbers),
  texts, tokens (comments/NL excluded), opens_block, inline_suite,
  verbatim (physical lines inside multi-line strings); properties head
  (first token string), is_code (bool(tokens)), is_decorator (first
  token is OP "@").
- class Frame (dataclass, slots): level, keyword, header_level=0,
  opened_at=-1, terminated=False, filled=False, from_clause=False,
  chain (defaults to keyword), chain_closed=False.
- class Indenter(lines) with run(nested, clause_of, sibling, escaped)
  -> list[int]; internal classification and look-ahead helpers
  (_is_clause, _is_terminator, _keyword_of, _try_has_handlers,
  _chain_is_continued, _handle_decorator, _handle_clause,
  _matching_frame).
- Scope oracle: class _Scope (names/globals/nonlocals with parent
  chain) and class _ScopeChecker (walks the AST; run(tree) -> list of
  (name, lineno) read-before-bind problems).
- Search helpers: _clause_candidates(lines, indenter, index),
  _clauses_after(lines, indenter, index), _region(lines, levels, start,
  end) (renders lines start..end as a standalone program, rebased;
  retained helper), _depth(levels), _escape_candidates(lines, indenter,
  levels).

TOKENISATION & LOGICAL LINES
- Tokenize with tokenize.generate_tokens over io.StringIO(source).
  Skip INDENT/DEDENT/ENCODING; stop at ENDMARKER. Track bracket depth
  for ()[]{}: NEWLINE only ends a logical line at depth 0; NL inside
  brackets is ignored. An NL at depth 0 closes the current logical line
  and emits a blank/comment-only line of its own (physical lines
  already consumed by a previous logical line are not duplicated).
  COMMENT tokens attach their physical line to the current logical
  line. A STRING token spanning several physical lines marks all of
  them verbatim. Every code token appends its physical lines and
  itself.
- _finalise classifies each logical line by scanning its tokens at
  bracket depth 0: opens_block when the last token is ":" at depth 0;
  inline_suite when a depth-0 ":" occurs before the last token (a
  one-liner suite).

BLOCK-STRUCTURE INFERENCE (Indenter.run)
- Inputs: "nested" (header indices forced to open a nested suite),
  "sibling" (headers starting a suite next to the enclosing one),
  "clause_of" (clause index -> construct index it continues), "escaped"
  (statements leaving the body of the definition they are written in).
  A header in neither set defaults to nested (suites only close when
  provably over). Records: self.decisions (every nested/sibling choice
  point), clause_targets, clause_parents, owners, owner_keywords.
- Blank/comment lines take the current level. Clause lines go through
  _handle_clause: the target frame is the one named by clause_of, or
  the innermost open frame that accepts the clause keyword and whose
  header level is below every frame above it (_matching_frame with
  _accepts_clause: except/finally -> try; elif -> if/elif; else ->
  if/elif/for/while; case -> match); every frame above it is closed;
  the clause sits at target.header_level and opens a fresh frame
  (from_clause=True, chain inherited, chain_closed for else/finally).
  No matching frame -> the clause is treated as a plain statement.
- _is_clause: head in CLAUSE_KEYWORDS genuinely starting a statement --
  "except" always qualifies; else/elif/finally/case are rejected when
  the second token is an operator other than "(" or ":" (they are then
  plain names, e.g. a dict key). _keyword_of maps "async" to the
  following def/for/with.
- Decorators take the level of the definition they precede; definition
  frames above are closed first (unless the decorator precedes the
  first method of a class).
- def/class: a method is a def that is the first statement of an
  unfilled class body; any other definition is a decision -- "nested"
  keeps it inside the enclosing blocks (popping only non-definition,
  non-sticky frames), otherwise it starts next to the enclosing
  definition (popping up to and including the innermost definition
  frame, stopping at sticky frames).
- Plain block headers after a suite that looks finished (top frame not
  a definition unless terminated, not an unclosed clause chain, not a
  try, not sticky, and filled or terminated) are decisions; a header
  whose enclosing if/elif chain is continued by a later clause
  (_chain_is_continued) is forced nested (not overridable). Simple
  statements after a terminated suite, and "escaped" statements inside
  definitions, are decisions that pop one frame.
- Terminators: return/raise mark only the innermost frame terminated;
  break/continue terminate the innermost frame and the frames below it
  up to (not through) a clause frame, stopping after a loop or
  definition frame; pass terminates only the innermost frame. A "try"
  whose forward scan (_try_has_handlers) finds an except/finally
  before any other clause or definition keeps its suite open.
- _chain_is_continued(index): forward simulation with a keyword stack
  (the construct at index marked "*", closed chains marked "!");
  clause keywords attach to the construct owning the statement before
  them, skipping definition barriers; True when a clause attaches to
  the marked construct.

RENDERING & ORACLES
- render_with_map: for each logical line at its level -- non-code lines
  render each physical text as "" when blank else INDENT_UNIT*level +
  text.strip(); code lines render the first physical line at
  INDENT_UNIT*level + stripped and continuation lines at
  INDENT_UNIT*(level+1) + stripped; physical lines marked verbatim
  (inside multi-line strings) are emitted text.rstrip() unchanged; the
  result joins with "\n" and ends with "\n". The returned map has one
  entry per rendered line: the index of its logical line.
- _sanitize rewrites PEP 695 type aliases for pre-3.12 parsers: "type
  X = expr" becomes "X: object = expr" (regex above, applied per line).
- check_syntax: ast.parse(source), then ast.parse(_sanitize(source));
  return None on the first success, else the last SyntaxError.
  undefined_names parses _sanitize(source) and runs _ScopeChecker.
  analyse does both with a single parse and returns (error, problems).
- _ScopeChecker: scope stack of module/function/class/comprehension
  scopes; module-level bindings are pre-visible everywhere (function
  bodies run later); builtins come from dir(builtins); global names
  bind into module_names; nonlocal binds in the nearest enclosing
  function scope; lambda and comprehension arguments create scopes; a
  walrus inside a comprehension binds in the enclosing scope; an
  ast.Name in Load context that no visible scope knows and that is
  neither a builtin nor a module-level name is recorded as (name,
  lineno). Assignments, imports, for/with targets, except handler
  names, function/class definitions and store-context Names bind.

SEARCH (reformat)
- attempt_error(): levels = indenter.run(nested, clause_of, sibling,
  escaped); text + mapping from render_with_map; syntax check. The
  first syntax error is translated to a logical-line index through the
  map (failing_index; the error position is compared by that index --
  further into the file is better).
- greedy_pass(): loop until the file parses. (a) When the error message
  contains both "except" and "finally", find the nearest preceding
  "try" line and try attaching each later candidate clause from
  _clauses_after via clause_of; keep the first attachment that parses
  or moves the error further. (b) When the failing line is a clause
  keyword, try _clause_candidates (the frame's own default target
  first), same acceptance rule. (c) Walk indenter.decisions in order
  with a cursor (only decisions at or before the failing index): flip
  each decision between nested and sibling, keeping the reading that
  moves the error further; nested is the default. No remaining decision
  -> give up (ReformatError).
- scope_pass(): up to 3 rounds. Compute the current layout; if it does
  not parse, return. best_score = number of undefined names;
  depth_limit = deepest level + 4. For every decision, try the opposite
  reading; keep it only when it parses, stays within depth_limit and
  strictly lowers the score. Then for every _escape_candidates index
  (the last simple statement of each definition body), try marking it
  escaped with the same acceptance rule. Stop when a full round
  improves nothing.
- Final attempt_error(): a remaining error raises ReformatError;
  otherwise return render(lines, levels).

EDGE CASES & ERROR HANDLING
- Untokenizable input raises ReformatError("cannot tokenize input:
  {exc}").
- Multi-line strings keep their interior lines byte-identical (only
  trailing whitespace is stripped); re-indenting them would change the
  program.
- A layout that never parses raises ReformatError; the CLI prints
  "error: {exc}" and exits 1 without touching the remaining files.
- No output file is ever partially written: -i and -o use atomic_write.
- Missing input paths warn on stderr and are skipped; empty expansion
  is a usage error (exit 2 via parser.error).
- PEP 695 "type" aliases parse on older interpreters via _sanitize.

NON-FUNCTIONAL
- Deterministic: no randomness, stable sorts, decisions visited in
  file order.
- Performance: the search re-parses the whole file per candidate
  (quadratic in the number of ambiguities, small constant -- only the
  first error is examined); analyse parses once for both oracles.
- The module never evaluates the input; it only parses (ast/tokenize)."""

from __future__ import annotations
import argparse
import ast
import builtins
from dataclasses import dataclass, field
from fnmatch import translate
import io
import os
from pathlib import Path
import re
import sys
import tokenize
from typing import TYPE_CHECKING

from dh import atomic_write
from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence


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

__version__: str = "1.0.0"

#: Statements that end the suite they appear in.
TERMINATORS = frozenset({"return", "raise", "break", "continue", "pass"})

#: Keywords that continue the suite of an enclosing construct.
CLAUSE_KEYWORDS = frozenset({"else", "elif", "except", "finally", "case"})

#: Keywords that introduce a definition.
DEFINITION_KEYWORDS = frozenset({"def", "class"})

#: Keywords whose suite may be continued by an ``else`` clause.
LOOP_KEYWORDS = frozenset({"for", "while"})

#: The indentation unit used for the output.
INDENT_UNIT: str = "    "

#: How far back the search looks for a block header that could repair a
#: syntax error.  The header that causes the problem is always close to
#: the statement the parser stumbled over.
_WINDOW: int = 40

#: How many logical lines the local region around a failure covers.
_REGION_SIZE: int = 60

#: How many decisions the local search flips at the same time.
_REGION_DECISIONS: int = 10

#: ``type Point = tuple[float, float]``  ->  ``Point: object = ...``
#:
#: Type aliases are a Python 3.12 feature.  When the script runs on an
#: older interpreter the check has to fall back to this rewrite, otherwise
#: perfectly fine 3.12 code would be reported as broken.
_TYPE_ALIAS_RE = re.compile(r"^(\s*)type\s+([A-Za-z_]\w*)\s*=\s*(.+)$")


class ReformatError(Exception):
    """Raised when the source cannot be re-indented."""


# --------------------------------------------------------------------------
# tokenisation helpers
# --------------------------------------------------------------------------


@dataclass(slots=True)
class LogicalLine:
    """One logical line: the physical lines that form a single statement."""

    #: Physical line numbers (1-based) that belong to this logical line.
    physical: list[int] = field(default_factory=list)
    #: The source text of every physical line (without the trailing newline).
    texts: list[str] = field(default_factory=list)
    #: Tokens of the logical line (comments and NL are not included).
    tokens: list[tokenize.TokenInfo] = field(default_factory=list)
    #: ``True`` when the logical line opens an indented suite.
    opens_block: bool = False
    #: ``True`` when the logical line is a one-liner suite (``if x: y``).
    inline_suite: bool = False
    #: The physical lines that belong to a multi-line string.  Their text
    #: is part of the string and must not be re-indented -- indenting them
    #: would change the value of the string.
    verbatim: set[int] = field(default_factory=set)

    @property
    def head(self) -> str:
        """The first keyword/identifier of the logical line."""
        return self.tokens[0].string if self.tokens else ""

    @property
    def is_code(self) -> bool:
        "Return whether code."
        return bool(self.tokens)

    @property
    def is_decorator(self) -> bool:
        """``True`` for a decorator line (``@dataclass``)."""
        return bool(self.tokens) and self.tokens[0].type == tokenize.OP and self.tokens[0].string == "@"


def _logical_lines(source: str) -> list[LogicalLine]:
    """Group the token stream of *source* into logical lines."""
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, IndentationError) as exc:  # pragma: no cover
        msg = f"cannot tokenize input: {exc}"
        raise ReformatError(msg) from exc

    physical = source.splitlines()
    result: list[LogicalLine] = []
    current = LogicalLine()
    used: set[int] = set()

    def close_current() -> None:
        "Close current."
        nonlocal current
        if current.physical:
            # The first line of a logical line carries the indentation;
            # only the continuation lines of a multi-line string have to
            # keep their text unchanged.
            current.verbatim = (set(current.physical) & verbatim) - {current.physical[0]}
            _finalise(current)
            result.append(current)
        current = LogicalLine()

    #: Nesting depth of ``(``/``[``/``{``.  Inside brackets the tokeniser
    #: emits ``NL`` for every physical line break, so the depth has to be
    #: tracked to know whether a ``NL`` really ends a logical line.
    depth = 0
    #: The physical lines that belong to a multi-line string.  They must
    #: not be re-indented, because their text is part of the string.
    verbatim: set[int] = set()

    for tok in tokens:
        ttype = tok.type
        if ttype in (tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING):
            continue
        if ttype == tokenize.ENDMARKER:
            break

        if ttype == tokenize.NEWLINE:
            # A logical line ends here.  ``NEWLINE`` is only emitted when
            # the bracket depth is zero.
            close_current()
            continue

        if ttype == tokenize.NL:
            if depth > 0:
                # Inside brackets: just a physical line break of the current
                # logical line.
                continue
            # A blank line or a comment-only line.  It cannot be part of a
            # logical line, so it terminates the current one.
            if current.physical:
                close_current()
            lineno = tok.start[0]
            if lineno in used:
                continue
            text = physical[lineno - 1] if lineno - 1 < len(physical) else ""
            used.add(lineno)
            current = LogicalLine(physical=[lineno], texts=[text])
            close_current()
            continue

        if ttype == tokenize.COMMENT:
            # A comment inside a logical line does not break the line, but
            # it has to be kept: the physical line it sits on carries
            # information that the code itself does not.
            lineno = tok.start[0]
            if lineno not in used:
                used.add(lineno)
                current.physical.append(lineno)
                current.texts.append(physical[lineno - 1] if lineno - 1 < len(physical) else "")
            continue

        if ttype == tokenize.OP:
            if tok.string in "([{":
                depth += 1
            elif tok.string in ")]}":
                depth -= 1

        if ttype == tokenize.STRING and tok.start[0] != tok.end[0]:
            # A multi-line string: every line it spans is part of the
            # string and must keep its text unchanged.
            verbatim.update(range(tok.start[0], tok.end[0] + 1))

        # A real code token.
        for lineno in range(tok.start[0], tok.end[0] + 1):
            if lineno in used:
                continue
            used.add(lineno)
            current.physical.append(lineno)
            current.texts.append(physical[lineno - 1] if lineno - 1 < len(physical) else "")
        current.tokens.append(tok)

    close_current()
    return result


def _finalise(ll: LogicalLine) -> None:
    """Classify a logical line (block opener / one-liner suite)."""
    if not ll.tokens:
        ll.opens_block = False
        ll.inline_suite = False
        return

    depth = 0
    last = None
    colon_at: int | None = None
    for idx, tok in enumerate(ll.tokens):
        if tok.type == tokenize.OP:
            if tok.string in "([{":
                depth += 1
            elif tok.string in ")]}":
                depth -= 1
            elif tok.string == ":" and depth == 0:
                colon_at = idx
        if tok.type not in (tokenize.COMMENT, tokenize.NL):
            last = tok

    if last is None:
        ll.opens_block = False
        ll.inline_suite = False
        return

    if last.type == tokenize.OP and last.string == ":" and depth == 0:
        ll.opens_block = True
        ll.inline_suite = False
    else:
        ll.opens_block = False
        ll.inline_suite = colon_at is not None and colon_at < len(ll.tokens) - 1


# --------------------------------------------------------------------------
# block structure inference
# --------------------------------------------------------------------------


@dataclass(slots=True)
class Frame:
    """One open suite in the reconstructed block structure."""

    #: Indentation level of the suite *body*.
    level: int
    #: Keyword that opened the frame (``if``, ``for``, ``def``, ...).
    keyword: str
    #: Indentation level of the header that opened the suite.
    header_level: int = 0
    #: The logical line the frame was opened by.
    opened_at: int = -1
    #: ``True`` when the suite already contains a terminating statement, so
    #: the next statement cannot belong to it any more.
    terminated: bool = False
    #: ``True`` when the suite already received at least one statement.
    filled: bool = False
    #: ``True`` when the frame was opened by a clause keyword (``elif``,
    #: ``else``, ``except``, ``finally``).  Such a suite may still be
    #: continued by another clause of the same chain.
    from_clause: bool = False
    #: The keyword of the construct this frame belongs to.  For a frame
    #: that was opened by a clause keyword this stays the keyword of the
    #: *original* construct (``if`` for an ``if``/``elif``/``else`` chain),
    #: so that the next clause of the chain can be recognised.
    chain: str = ""
    #: ``True`` when the chain of the construct is closed, so that no
    #: further clause can continue it.  An ``else`` closes the chain of an
    #: ``if``/``elif``; a ``finally`` closes the chain of a ``try``.
    chain_closed: bool = False

    def __post_init__(self) -> None:
        """Finish initialization after the dataclass fields are set."""
        if not self.chain:
            self.chain = self.keyword


def _accepts_clause(keyword: str, head: str) -> bool:
    """``True`` when a clause keyword can continue a construct."""
    if head in ("except", "finally"):
        return keyword == "try"
    if head == "elif":
        # ``elif`` continues the chain an ``if`` started.
        return keyword in ("if", "elif")
    if head == "else":
        # ``else`` closes an ``if``/``elif`` chain or a loop.
        return keyword in ("if", "elif") or keyword in LOOP_KEYWORDS
    if head == "case":
        return keyword == "match"
    return False


class Indenter:
    """Computes the indentation level of every logical line.

    The reconstruction is driven by a small set of rules that mirror the
    way Python itself decides where a suite ends:

    * A *clause* keyword (``else``, ``elif``, ``except``, ``finally``,
      ``case``) continues the innermost matching construct that is still
      open and closes every suite opened inside it.
    * A *terminating* statement (``return``, ``raise``, ``break``,
      ``continue``, ``pass``) ends the suite it belongs to.
    * A *definition* (``def``/``class``) never nests inside another
      definition.  The only exception is a method, i.e. a ``def`` that is
      the first statement of a class body.
    * A block header that follows a finished suite starts a new suite next
      to it.  Whether the suite is really finished is not always visible
      in a flattened file, so those places are recorded as decisions and can
      be flipped by the caller.

    Two kinds of decisions are not always visible in a flattened file and
    are therefore made configurable:

    ``nested``
        Does a block header open a nested suite or start a new suite next
        to the enclosing one?
    ``clause_of``
        Which construct does a clause keyword continue?
    """

    def __init__(self, lines: Sequence[LogicalLine]) -> None:
        "Initialize the instance state from the supplied arguments."
        self.lines = list(lines)
        self.levels: list[int] = [0] * len(self.lines)
        #: The block headers whose nesting was a decision.
        self.decisions: list[int] = []
        #: The clause keywords and the construct they continue.
        self.clause_targets: dict[int, int] = {}
        #: The construct a clause belongs to, together with the construct
        #: that encloses it.  The enclosing construct is the place where a
        #: standalone region around the clause starts.
        self.clause_parents: dict[int, int] = {}

    # -- classification --------------------------------------------------
    @staticmethod
    def _is_clause(ll: LogicalLine) -> bool:
        """``True`` for ``else``/``elif``/``except``/``finally``/``case``."""
        head = ll.head
        if head == "except":
            return True
        if head not in CLAUSE_KEYWORDS:
            return False
        # ``else``/``elif``/``finally``/``case`` must really start the
        # statement, not be used as a plain name inside an expression.
        return not (len(ll.tokens) >= 2 and ll.tokens[1].type == tokenize.OP and ll.tokens[1].string not in ("(", ":"))

    @staticmethod
    def _is_terminator(ll: LogicalLine) -> bool:
        return ll.head in TERMINATORS

    @staticmethod
    def _keyword_of(ll: LogicalLine) -> str:
        head = ll.head
        if head == "async":
            for tok in ll.tokens[1:]:
                if tok.type == tokenize.NAME and tok.string in ("def", "for", "with"):
                    return tok.string
        return head

    # -- forward look-ahead ----------------------------------------------
    def _try_has_handlers(self, index: int) -> bool:
        """``True`` when the ``try`` at *index* has an except/finally.

        A ``return`` inside a ``try`` block that has a handler does not
        end the function: the handler may catch the exception and let the
        execution continue behind the ``try`` statement.
        """
        for j in range(index + 1, len(self.lines)):
            ll = self.lines[j]
            if not ll.is_code:
                continue
            if ll.head in ("except", "finally"):
                return True
            if ll.head in CLAUSE_KEYWORDS:
                # A clause of another construct: the ``try`` has no
                # handler of its own.
                return False
            if ll.opens_block and self._keyword_of(ll) in ("def", "class"):
                return False
        return False

    def _chain_is_continued(self, index: int) -> bool:
        """``True`` when the construct at *index* gets a clause keyword.

        The question decides how a block header inside the construct is
        interpreted: a construct that is continued by an ``elif``/``else``
        keeps its suite open, so a header that follows it opens a *nested*
        suite; a construct that is not continued ends at that header, so
        the header starts a suite *next to* it.

        The scan walks forward and keeps a stack of the constructs that are
        open.  A clause keyword belongs to the construct that owns the
        statement in front of it -- the innermost open construct whose
        chain accepts the clause and that is not hidden behind a
        definition.
        """
        lines = self.lines
        # The stack holds the keyword of every construct that is open.
        # The construct at *index* is marked with a ``*`` so that it can
        # be recognised in the stack.  A construct whose chain is closed
        # (an ``else``/``finally`` was already seen) is marked with ``!``.
        stack: list[str] = []
        #: The stack position that owns the statement in front of the
        #: clause.  A clause continues the construct that owns the
        #: statement before it -- that is how Python itself decides.
        owner: int | None = None

        # The construct the scan starts at is open right away.  When the
        # scan starts at a clause keyword, the construct it continues is
        # the one in front of it.
        start_keyword = self._keyword_of(lines[index])
        starts_at_clause = lines[index].head in CLAUSE_KEYWORDS
        if starts_at_clause:
            for j in range(index - 1, -1, -1):
                if lines[j].is_code and lines[j].opens_block:
                    start_keyword = self._keyword_of(lines[j])
                    break
        stack.append(start_keyword + "*")

        for j in range(index, len(lines)):
            ll = lines[j]
            if not ll.is_code:
                continue
            head = ll.head

            if j == index and not starts_at_clause:
                # The construct at the start is already on the stack.
                owner = len(stack) - 1
                continue

            if head in CLAUSE_KEYWORDS:
                if not stack:
                    continue
                # A clause cannot live inside a definition: it continues a
                # construct that encloses the definition.
                barrier = None
                for position in range(len(stack) - 1, -1, -1):
                    if stack[position].rstrip("*!") in DEFINITION_KEYWORDS:
                        barrier = position
                        break

                # The clause continues the construct that owns the
                # statement in front of it.  When that construct does not
                # accept the clause, the clause belongs to an outer one.
                start = owner if owner is not None else len(stack) - 1
                while stack:
                    position = min(start, len(stack) - 1)
                    innermost = stack[position]
                    closed = innermost.endswith("!")
                    marked = innermost.endswith("*")
                    keyword = innermost.rstrip("*!")
                    inside_definition = barrier is not None and position > barrier
                    if not closed and not inside_definition and _accepts_clause(keyword, head):
                        # The clause replaces the suite of the construct.
                        if marked:
                            return True
                        # Close the suites that were opened inside it.
                        del stack[position + 1 :]
                        stack[position] = keyword
                        if head in ("else", "finally"):
                            # The chain is closed: no further clause can
                            # continue this construct.
                            stack[position] += "!"
                        owner = position
                        break
                    # The construct cannot be continued: close it.
                    if position < len(stack) - 1:
                        del stack[position + 1 :]
                    stack.pop()
                    owner = None
                    if marked:
                        # The construct we are looking at is over.
                        return False
                    start = min(start, len(stack) - 1)
                continue

            keyword = self._keyword_of(ll)
            if ll.opens_block and not ll.inline_suite:
                if keyword in DEFINITION_KEYWORDS:
                    # A definition closes the suites that were opened
                    # inside the enclosing definition.
                    while stack:
                        innermost = stack[-1]
                        marked = innermost.endswith("*")
                        if innermost.rstrip("*!") in DEFINITION_KEYWORDS:
                            break
                        if marked:
                            # The construct we are looking at may well
                            # contain the definition, so it stays open.
                            break
                        stack.pop()
                stack.append(keyword + ("*" if j == index else ""))
                # The header itself belongs to the suite it opens.
                owner = len(stack) - 1
            elif ll.opens_block:
                # A one-liner suite does not open a suite of its own.
                owner = len(stack) - 1
            else:
                # A simple statement belongs to the innermost open suite.
                owner = len(stack) - 1
                if keyword in TERMINATORS and stack:
                    # A terminating statement ends the innermost suite.
                    innermost = stack[-1]
                    if innermost.endswith("*"):
                        return False
                    stack.pop()
                    owner = len(stack) - 1
        return False

    # -- main ------------------------------------------------------------
    def run(
        self,
        nested: set[int] | None = None,
        clause_of: dict[int, int] | None = None,
        sibling: set[int] | None = None,
        escaped: set[int] | None = None,
    ) -> list[int]:
        """Compute the indentation levels.

        *nested* contains the indices of the block headers that have to open
        a nested suite.

        *sibling* contains the indices of the block headers that start a
        new suite *next to* the enclosing one.  A header that is in neither
        set opens a nested suite: a suite can only be closed when it is
        provably over, and in a flattened file that is rarely the case.

        *clause_of* maps the index of a clause keyword to the index of the
        construct it continues.

        *escaped* contains the indices of the statements that leave the
        suite they are written in and start a new suite *next to* it.  A
        constant that follows the body of a class may well belong to the
        module and not to the class.
        """
        nested = nested or set()
        clause_of = clause_of or {}
        sibling = sibling or set()
        escaped = escaped or set()
        #: Headers that the forward look-ahead proved to open a nested
        #: suite.  They are forced to be nested, whatever the caller says.
        forced_nested: set[int] = set()
        #: The constructs that a clause keyword continues.  Their suite must
        #: not be closed before the clause shows up.
        sticky = set(clause_of.values())
        lines = self.lines
        n = len(lines)
        self.levels = [0] * n
        self.decisions = []
        self.clause_targets = {}
        #: The construct whose body every statement belongs to.
        self.owners: dict[int, int] = {}
        #: The keyword of the construct whose body a statement belongs to.
        self.owner_keywords: dict[int, str] = {}
        #: Stack of open suites.  ``frames[-1]`` is the innermost suite.
        frames: list[Frame] = []
        #: Every suite that was opened, by the line that opened it.  It
        #: allows a closed suite to be revived when a clause keyword shows
        #: up that belongs to it.
        known: dict[int, Frame] = {}

        i = 0
        while i < n:
            ll = lines[i]
            if not ll.is_code:
                # Blank lines and comments belong to the current suite.
                self.levels[i] = frames[-1].level if frames else 0
                i += 1
                continue

            if self._is_clause(ll):
                i = self._handle_clause(lines, i, frames, clause_of, sticky)
                continue

            if ll.is_decorator:
                # A decorator belongs to the definition that follows it and
                # shares its indentation level.
                i = self._handle_decorator(lines, i, frames, nested)
                continue

            keyword = self._keyword_of(ll)
            is_header = ll.opens_block
            is_definition = is_header and keyword in DEFINITION_KEYWORDS

            # -- close the suites that cannot hold this statement --------
            if frames:
                top = frames[-1]
                if is_definition:
                    # A ``def`` in the body of a class is a method.  It
                    # is a method when it is the first statement of the
                    # class body; a ``def`` that follows another member
                    # may well be a function of the module.  The caller
                    # decides -- the scope oracle can tell the two apart.
                    is_method = top.keyword == "class" and keyword == "def" and not top.filled and not top.terminated
                    if not is_method:
                        # A definition starts a new suite next to the
                        # enclosing one: close every suite that was
                        # opened inside it.
                        #
                        # A definition may also live inside a block -- a
                        # function inside an ``if`` is quite normal -- or
                        # inside another definition as a nested function.
                        # That reading is recorded as a decision, so that
                        # the caller can choose it.
                        self.decisions.append(i)
                        if i in nested:
                            # The definition opens a nested suite: the
                            # blocks around it are closed, the
                            # definitions around it stay open.  A
                            # function inside a function is a nested
                            # function.
                            while frames:
                                frame = frames[-1]
                                if frame.opened_at in sticky:
                                    break
                                if frame.keyword in DEFINITION_KEYWORDS:
                                    break
                                frames.pop()
                        else:
                            # The definition starts a new suite next to
                            # the enclosing one: close every suite that
                            # was opened inside it.
                            while frames:
                                frame = frames[-1]
                                if frame.opened_at in sticky:
                                    break
                                frames.pop()
                                if frame.keyword in DEFINITION_KEYWORDS:
                                    break
                elif is_header:
                    # A plain block header never closes a definition: a
                    # function or class body usually contains ``if``/``for``
                    # statements of its own.  A suite that was opened by a
                    # clause keyword may still be continued by the next
                    # clause of the same chain, so it is kept as well.  A
                    # ``try`` suite is always continued by an ``except``/
                    # ``finally`` clause, so it is kept as well.
                    #
                    # A definition whose suite was left by a ``return`` or
                    # a ``raise`` *is* closed though.
                    if (
                        (top.keyword not in DEFINITION_KEYWORDS or top.terminated)
                        and not (top.from_clause and not top.chain_closed)
                        and top.keyword != "try"
                        and top.opened_at not in sticky
                        and (top.filled or top.terminated)
                    ):
                        # The suite looks finished, so the header starts a
                        # new suite next to it -- unless the caller decided
                        # that it nests after all.
                        #
                        # An ``if``/``elif`` construct whose chain is
                        # continued by another clause keeps its suite
                        # open: the header belongs *inside* that suite.
                        if (
                            top.chain in ("if", "elif")
                            and not top.chain_closed
                            and self._chain_is_continued(top.opened_at)
                        ):
                            # The header is nested inside the construct
                            # whose chain continues; that is not a decision
                            # the caller may overrule.
                            forced_nested.add(i)
                        elif i in sibling:
                            self.decisions.append(i)
                            frames.pop()
                        elif i in nested:
                            pass
                        else:
                            self.decisions.append(i)
                            frames.pop()
                elif top.terminated and top.opened_at not in sticky:
                    # The suite above is over: the statement starts a new
                    # suite next to it.  A ``return`` or a ``raise`` ends
                    # every suite up to the enclosing definition, so all
                    # of them have to be closed.
                    self.decisions.append(i)
                    frames.pop()
                elif i in escaped and top.keyword in DEFINITION_KEYWORDS:
                    # The statement leaves the body of the definition it
                    # is written in and starts a new suite next to it.
                    # A constant that follows a class may well belong to
                    # the module and not to the class.
                    self.decisions.append(i)
                    frames.pop()

            level = frames[-1].level if frames else 0
            self.levels[i] = level

            if frames:
                frames[-1].filled = True
                #: The construct whose body the statement belongs to.
                self.owners[i] = frames[-1].opened_at
                self.owner_keywords[i] = frames[-1].keyword

            if is_header:
                frame = Frame(level=level + 1, keyword=keyword, header_level=level, opened_at=i)
                known[i] = frame
                frames.append(frame)
            elif self._is_terminator(ll) and frames:
                # The suite this statement belongs to cannot contain any
                # further statement.  A ``return`` or ``raise`` leaves the
                # whole function, so every suite up to the enclosing
                # definition is over; a ``break`` or ``continue`` leaves
                # the innermost loop.
                head = ll.head
                if head in ("return", "raise"):
                    # A ``return`` or a ``raise`` ends the suite it is
                    # written in -- the block around it may well continue:
                    #
                    #     if not p:
                    #         return None
                    #     x = 1
                    frames[-1].terminated = True
                elif head in ("break", "continue"):
                    # A ``break`` or a ``continue`` leaves the innermost
                    # loop.  The suite it was written in ends, and so
                    # does the suite of the loop -- unless the statement
                    # sits inside the body of a clause (``elif``,
                    # ``else``, ``except``), which may well continue.
                    frames[-1].terminated = True
                    if not frames[-1].from_clause:
                        for frame in reversed(frames[:-1]):
                            if frame.from_clause:
                                # The body of a clause may still be
                                # continued by another clause of the
                                # same chain.
                                break
                            frame.terminated = True
                            if frame.keyword in LOOP_KEYWORDS:
                                break
                            if frame.keyword in DEFINITION_KEYWORDS:
                                break
                else:
                    # ``pass`` only ends its own suite.
                    frames[-1].terminated = True

            i += 1

        return self.levels

    # -- decorator handling -----------------------------------------------
    def _handle_decorator(self, lines: list[LogicalLine], i: int, frames: list[Frame], nested: set[int]) -> int:
        """Give a decorator the level of the definition it decorates."""
        # Find the definition the decorator belongs to.
        j = i + 1
        while j < len(lines) and not lines[j].is_code:
            j += 1
        target = None
        if j < len(lines):
            keyword = self._keyword_of(lines[j])
            if lines[j].opens_block and keyword in DEFINITION_KEYWORDS:
                target = keyword

        if target is not None:
            # Close the definition frames the same way the definition itself
            # would, so that the decorator and its definition end up on the
            # same level.
            if frames:
                top = frames[-1]
                if not (top.keyword == "class" and target == "def" and not top.filled):
                    while frames:
                        frame = frames.pop()
                        if frame.keyword in DEFINITION_KEYWORDS:
                            break

        level = frames[-1].level if frames else 0
        self.levels[i] = level
        if frames:
            frames[-1].filled = True
        return i + 1

    # -- clause handling -------------------------------------------------
    def _handle_clause(
        self,
        lines: list[LogicalLine],
        i: int,
        frames: list[Frame],
        clause_of: dict[int, int],
        sticky: set[int] | None = None,
    ) -> int:
        """Handle a clause keyword such as ``else`` or ``except``."""
        ll = lines[i]

        # The caller may have decided which construct the clause continues.
        target_idx = None
        wanted = clause_of.get(i)
        if wanted is not None:
            for index in range(len(frames) - 1, -1, -1):
                if frames[index].opened_at == wanted:
                    target_idx = index
                    break

        if target_idx is None:
            target_idx = self._matching_frame(frames, ll)
        if target_idx is None:
            # No matching construct -- treat the clause as a plain statement.
            self.levels[i] = frames[-1].level if frames else 0
            return i + 1

        # Close every suite that was opened inside the finished construct.
        target = frames[target_idx]
        del frames[target_idx + 1 :]
        clause_level = target.header_level  # the clause shares the header level
        self.levels[i] = clause_level
        clause_level = target.header_level  # the clause shares the header level
        self.levels[i] = clause_level

        # The clause opens a fresh suite at the same level as the construct.
        # The chain keyword is inherited from the construct the clause
        # continues, so that a second clause of the same chain (``elif``
        # after ``else``, ``else`` after ``elif``) is recognised, too.
        #
        # A closing clause (``else``, ``finally``) ends the chain: no
        # further clause can continue it.
        chain_closed = ll.head in ("else", "finally")
        frames[target_idx] = Frame(
            level=clause_level + 1,
            keyword=ll.head,
            header_level=clause_level,
            opened_at=target.opened_at,
            from_clause=True,
            chain=target.chain,
            chain_closed=chain_closed,
        )
        # Remember which construct the clause continues.
        self.clause_targets[i] = target.opened_at
        # The construct that encloses the one the clause continues.  A
        # standalone region around the clause has to start there, so that
        # the clause and the construct it continues are siblings.
        if target_idx > 0:
            self.clause_parents[i] = frames[target_idx - 1].opened_at
        else:
            self.clause_parents[i] = -1
        return i + 1

    @staticmethod
    def _matching_frame(frames: list[Frame], ll: LogicalLine) -> int | None:
        """Index of the innermost frame a clause keyword belongs to.

        A clause keyword (``elif``, ``else``, ``except``, ``finally``) is
        written at the same indentation level as the header of the construct
        it continues.  Therefore the frame it belongs to is the innermost
        frame that accepts the keyword *and* whose header level is lower
        than the header level of every frame above it -- a frame that sits
        at the same level as one of the frames above it belongs to a
        different chain.
        """
        head = ll.head
        for idx in range(len(frames) - 1, -1, -1):
            frame = frames[idx]
            if frame.chain_closed:
                continue
            if not _accepts_clause(frame.chain, head):
                continue
            if all(above.header_level > frame.header_level for above in frames[idx + 1 :]):
                return idx
        return None


# --------------------------------------------------------------------------
# rendering and validation
# --------------------------------------------------------------------------


def render(lines: Sequence[LogicalLine], levels: Sequence[int]) -> str:
    """Render the logical lines with the computed indentation."""
    return render_with_map(lines, levels)[0]


def render_with_map(lines: Sequence[LogicalLine], levels: Sequence[int]) -> tuple[str, list[int]]:
    """Render the logical lines and return a line number map.

    The map has one entry per rendered line; the entry is the index of the
    logical line the rendered line belongs to (``-1`` for a blank line).
    The map makes it possible to translate the line number of a syntax
    error in the rendered text back to the logical line it came from.
    """
    out: list[str] = []
    mapping: list[int] = []
    for index, (ll, level) in enumerate(zip(lines, levels)):
        if not ll.is_code:
            for text in ll.texts:
                out.append("" if text.strip() == "" else INDENT_UNIT * level + text.strip())
                mapping.append(index)
            continue
        first = True
        for lineno, text in zip(ll.physical, ll.texts):
            stripped = text.strip()
            if stripped == "":
                out.append("")
                mapping.append(index)
                continue
            if lineno in ll.verbatim:
                # The line is part of a multi-line string.  Its text is
                # part of the value of the string, so it must not be
                # re-indented.
                out.append(text.rstrip())
                mapping.append(index)
                continue
            if first:
                out.append(INDENT_UNIT * level + stripped)
                first = False
            else:
                # Continuation lines get one extra level: they belong to the
                # same logical line, so any indentation is syntactically
                # irrelevant -- but this keeps the result readable.
                out.append(INDENT_UNIT * (level + 1) + stripped)
            mapping.append(index)
    return "\n".join(out) + "\n", mapping


def _sanitize(source: str) -> str:
    """Rewrite Python 3.12-only syntax for older parsers."""
    out = []
    for line in source.splitlines():
        match = _TYPE_ALIAS_RE.match(line)
        if match:
            out.append(f"{match.group(1)}{match.group(2)}: object = {match.group(3)}")
        else:
            out.append(line)
    return "\n".join(out) + "\n"


def check_syntax(source: str) -> SyntaxError | None:
    """Return ``None`` when *source* parses, else the syntax error."""
    error: SyntaxError | None = None
    for candidate in (source, _sanitize(source)):
        try:
            ast.parse(candidate)
            return None
        except SyntaxError as exc:
            error = exc
    return error


# --------------------------------------------------------------------------
# the scope oracle
# --------------------------------------------------------------------------
#
# A flattened file often leaves one question open: does a statement belong
# to the block in front of it or to the block above?  Both readings are
# valid Python, so the parser cannot decide.  The *meaning* of the
# program can: a name that is read has to be bound before it is read, in
# the scope that reads it.
#
# The checker below walks the syntax tree with a scope stack and counts
# the names that are read before they are bound.  A layout that leaves no
# name unbound is more likely to be the original one.


class _Scope:
    """One lexical scope."""

    __slots__ = ("globals", "kind", "names", "nonlocals", "parent")

    def __init__(self, parent: _Scope | None = None, kind: str = "module") -> None:
        "Initialize the instance state from the supplied arguments."
        self.parent = parent
        self.kind = kind
        self.names: set[str] = set()
        self.globals: set[str] = set()
        self.nonlocals: set[str] = set()

    def bind(self, name: str) -> None:
        self.names.add(name)

    def knows(self, name: str) -> bool:
        scope: _Scope | None = self
        while scope is not None:
            if name in scope.names:
                return True
            scope = scope.parent
        return False


class _ScopeChecker:
    """Count the names that are read before they are bound."""

    def __init__(self) -> None:
        "Initialize the instance state from the supplied arguments."
        self.undefined: list[tuple[str, int]] = []
        self.scope = _Scope(None, "module")
        self.builtins = set(dir(builtins))
        #: The names the module binds.  They are visible everywhere, even
        #: before they are bound: a function body runs later than the
        #: module.
        self.module_names: set[str] = set()

    # -- helpers ---------------------------------------------------------
    def _bind(self, name: str) -> None:
        if name in self.scope.globals:
            self.module_names.add(name)
            return
        if name in self.scope.nonlocals:
            scope = self.scope.parent
            while scope is not None:
                if scope.kind == "function" or name in scope.nonlocals:
                    scope.bind(name)
                    return
                scope = scope.parent
            self.scope.bind(name)
            return
        self.scope.bind(name)
        if self.scope.kind == "module":
            self.module_names.add(name)

    def _bind_target(self, target: ast.AST) -> None:
        if isinstance(target, ast.Name):
            self._bind(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                self._bind_target(element)
        elif isinstance(target, ast.Starred):
            self._bind_target(target.value)

    def _collect_target_names(self, target: ast.AST) -> None:
        if isinstance(target, ast.Name):
            self.module_names.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                self._collect_target_names(element)
        elif isinstance(target, ast.Starred):
            self._collect_target_names(target.value)

    def _collect_module_names(self, node: ast.stmt) -> None:
        """The names a top level statement binds."""
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            self.module_names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                self._collect_target_names(target)
        elif isinstance(node, (ast.AnnAssign, ast.For, ast.AsyncFor)):
            self._collect_target_names(node.target)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    self._collect_target_names(item.optional_vars)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                self.module_names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                self.module_names.add(alias.asname or alias.name)

    # -- the walk --------------------------------------------------------
    def run(self, tree: ast.AST) -> list[tuple[str, int]]:
        body = tree.body if isinstance(tree, ast.Module) else []
        for statement in body:
            self._collect_module_names(statement)
        for node in ast.walk(tree):
            if isinstance(node, ast.Global):
                self.module_names.update(node.names)
        self._body(body, self.scope)
        return self.undefined

    def _body(self, body: list[ast.stmt], scope: _Scope) -> None:
        previous = self.scope
        self.scope = scope
        for statement in body:
            self._statement(statement)
        self.scope = previous

    def _statement(self, node: ast.stmt) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self._bind(node.name)
            args = node.args
            inner = _Scope(self.scope, "function")
            for arg in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
                inner.bind(arg.arg)
            if args.vararg:
                inner.bind(args.vararg.arg)
            if args.kwarg:
                inner.bind(args.kwarg.arg)
            for decorator in node.decorator_list:
                self._expr(decorator)
            for default in list(args.defaults) + [d for d in args.kw_defaults if d is not None]:
                self._expr(default)
            self._body(node.body, inner)
            return
        if isinstance(node, ast.ClassDef):
            self._bind(node.name)
            inner = _Scope(self.scope, "class")
            for decorator in node.decorator_list:
                self._expr(decorator)
            for base in node.bases:
                self._expr(base)
            for keyword in node.keywords:
                self._expr(keyword.value)
            self._body(node.body, inner)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                self._bind(alias.asname or alias.name.split(".")[0])
            return
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                self._bind(alias.asname or alias.name)
            return
        if isinstance(node, ast.Assign):
            for target in node.targets:
                self._bind_target(target)
            self._expr(node.value)
            return
        if isinstance(node, ast.AnnAssign):
            self._bind_target(node.target)
            if node.value is not None:
                self._expr(node.value)
            return
        if isinstance(node, ast.AugAssign):
            self._expr(node.target)
            self._expr(node.value)
            return
        if isinstance(node, (ast.For, ast.AsyncFor)):
            self._expr(node.iter)
            self._bind_target(node.target)
            self._body(node.body, self.scope)
            self._body(node.orelse, self.scope)
            return
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                self._expr(item.context_expr)
                if item.optional_vars is not None:
                    self._bind_target(item.optional_vars)
            self._body(node.body, self.scope)
            return
        if isinstance(node, ast.Try):
            self._body(node.body, self.scope)
            for handler in node.handlers:
                if handler.type is not None:
                    self._expr(handler.type)
                if handler.name:
                    self._bind(handler.name)
                self._body(handler.body, self.scope)
            self._body(node.orelse, self.scope)
            self._body(node.finalbody, self.scope)
            return
        if isinstance(node, ast.If):
            self._expr(node.test)
            self._body(node.body, self.scope)
            self._body(node.orelse, self.scope)
            return
        if isinstance(node, ast.While):
            self._expr(node.test)
            self._body(node.body, self.scope)
            self._body(node.orelse, self.scope)
            return
        if isinstance(node, (ast.Expr, ast.Return, ast.Delete, ast.Assert)):
            for child in ast.iter_child_nodes(node):
                self._expr(child)
            return
        if isinstance(node, ast.Match):
            self._expr(node.subject)
            for case in node.cases:
                if case.guard is not None:
                    self._expr(case.guard)
                self._body(case.body, self.scope)
            return
        if isinstance(node, ast.Raise):
            if node.exc is not None:
                self._expr(node.exc)
            if node.cause is not None:
                self._expr(node.cause)
            return
        if isinstance(node, ast.Global):
            self.scope.globals.update(node.names)
            self.module_names.update(node.names)
            return
        if isinstance(node, ast.Nonlocal):
            self.scope.nonlocals.update(node.names)
            return
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.stmt):
                self._statement(child)
            elif isinstance(child, ast.expr):
                self._expr(child)

    def _expr(self, node: ast.AST) -> None:
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                if not self.scope.knows(node.id) and node.id not in self.builtins and node.id not in self.module_names:
                    self.undefined.append((node.id, node.lineno))
            else:
                self._bind(node.id)
            return
        if isinstance(node, ast.Lambda):
            args = node.args
            inner = _Scope(self.scope, "function")
            for arg in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
                inner.bind(arg.arg)
            if args.vararg:
                inner.bind(args.vararg.arg)
            if args.kwarg:
                inner.bind(args.kwarg.arg)
            for default in list(args.defaults) + [d for d in args.kw_defaults if d is not None]:
                self._expr(default)
            previous = self.scope
            self.scope = inner
            self._expr(node.body)
            self.scope = previous
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            # A comprehension has a scope of its own.
            inner = _Scope(self.scope, "comprehension")
            previous = self.scope
            self.scope = inner
            for generator in node.generators:
                self._expr(generator.iter)
                self._bind_target(generator.target)
                for condition in generator.ifs:
                    self._expr(condition)
            if isinstance(node, ast.DictComp):
                self._expr(node.key)
                self._expr(node.value)
            else:
                self._expr(node.elt)
            self.scope = previous
            return
        if isinstance(node, ast.NamedExpr):
            self._expr(node.value)
            if self.scope.kind == "comprehension":
                # A walrus in a comprehension binds in the enclosing scope.
                if self.scope.parent is not None:
                    self.scope.parent.bind(node.target.id)  # type: ignore[attr-defined]
            else:
                self._bind_target(node.target)
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self._statement(node)
            return
        if isinstance(node, ast.ClassDef):
            self._statement(node)
            return
        for child in ast.iter_child_nodes(node):
            self._expr(child)


def undefined_names(source: str) -> list[tuple[str, int]]:
    """The names *source* reads before it binds them."""
    tree = ast.parse(_sanitize(source))
    return _ScopeChecker().run(tree)


def analyse(source: str) -> tuple[SyntaxError | None, list[tuple[str, int]]]:
    """Parse *source* once and report the syntax error and the unbound names.

    Doing both at once saves a second parse of the whole file, which
    matters: the search parses the file thousands of times.
    """
    error: SyntaxError | None = None
    tree: ast.AST | None = None
    for candidate in (source, _sanitize(source)):
        try:
            tree = ast.parse(candidate)
            break
        except SyntaxError as exc:
            error = exc
    if tree is None:
        return error, []
    return None, _ScopeChecker().run(tree)


def _clause_candidates(lines: Sequence[LogicalLine], indenter: Indenter, index: int) -> list[int]:
    """The constructs a clause keyword at *index* could continue.

    The candidates are the block headers in front of the clause that accept
    the keyword, the closest one first.
    """
    ll = lines[index]
    head = ll.head
    candidates = []
    for j in range(index - 1, -1, -1):
        candidate = lines[j]
        if not candidate.is_code or not candidate.opens_block:
            continue
        keyword = indenter._keyword_of(candidate)
        if _accepts_clause(keyword, head):
            candidates.append(j)
    return candidates


def _clauses_after(lines: Sequence[LogicalLine], indenter: Indenter, index: int) -> list[int]:
    """The clause keywords that could continue the construct at *index*.

    A ``try`` statement is continued by an ``except``/``finally`` clause
    and a loop may be followed by an ``else``.  The candidates are the
    clause keywords that follow the construct, the closest one first.

    Clauses that belong to a *nested* construct do not count: the ``else``
    of an ``if`` that lives inside the ``try`` suite belongs to that
    ``if``, not to the ``try``.  The scan therefore keeps track of the
    constructs that are open.
    """
    wanted = {"except", "finally"} if lines[index].head == "try" else {"else"}
    candidates = []
    #: The constructs that are open inside the suite of *index*.
    stack: list[str] = []

    for j in range(index + 1, len(lines)):
        candidate = lines[j]
        if not candidate.is_code:
            continue
        head = candidate.head

        if head in CLAUSE_KEYWORDS:
            if not stack:
                # The clause is at the level of the construct itself.
                if head in wanted:
                    candidates.append(j)
                else:
                    break
                continue
            # The clause belongs to the innermost open construct.
            keyword = stack[-1]
            if _accepts_clause(keyword, head):
                if head in ("else", "finally"):
                    # The chain is closed.
                    stack[-1] = keyword + "!"
                continue
            # The clause closes the suites that were opened inside the
            # construct; look for the construct it belongs to.
            while stack:
                keyword = stack[-1].rstrip("!")
                if _accepts_clause(keyword, head):
                    break
                stack.pop()
            if not stack:
                # The clause belongs to the construct itself.
                if head in wanted:
                    candidates.append(j)
                else:
                    break
                stack.append(keyword + ("!" if head in ("else", "finally") else ""))
            continue

        keyword = indenter._keyword_of(candidate)
        if candidate.opens_block and not candidate.inline_suite:
            stack.append(keyword)
        elif candidate.opens_block:
            continue
        elif keyword in TERMINATORS and stack:
            stack.pop()
    return candidates


def _region(lines: Sequence[LogicalLine], levels: Sequence[int], start: int, end: int) -> str:
    """Render the logical lines *start*..*end* as a standalone program."""
    out: list[str] = []
    base = levels[start]
    for ll, level in zip(lines[start : end + 1], levels[start : end + 1]):
        if not ll.is_code:
            for text in ll.texts:
                out.append("" if text.strip() == "" else INDENT_UNIT * (level - base) + text.strip())
            continue
        first = True
        for lineno, text in zip(ll.physical, ll.texts):
            stripped = text.strip()
            if stripped == "":
                out.append("")
                continue
            if lineno in ll.verbatim:
                # The line belongs to a multi-line string and must not be
                # re-indented.
                out.append(text.rstrip())
                continue
            out.append(INDENT_UNIT * (level - base if first else level - base + 1) + stripped)
            first = False
    return "\n".join(out) + "\n"


def _depth(levels: Sequence[int]) -> int:
    """The deepest indentation level of *levels*."""
    return max(levels) if levels else 0


def _escape_candidates(lines: Sequence[LogicalLine], indenter: Indenter, levels: Sequence[int]) -> list[int]:
    """The statements that could leave the body of a definition.

    A constant that follows the body of a class may well belong to the
    module and not to the class.  Only the statements that are written
    directly in the body of a ``def`` or a ``class`` can do that, and
    only the *last* such statement of a body is worth trying -- the
    others would leave the body in the middle.
    """
    #: The last statement of every definition body.
    last_of: dict[int, int] = {}
    for index, ll in enumerate(lines):
        if not ll.is_code:
            continue
        owner = indenter.owners.get(index)
        if owner is None:
            continue
        if indenter.owner_keywords.get(index) not in DEFINITION_KEYWORDS:
            continue
        last_of[owner] = index

    candidates: list[int] = []
    for owner, index in last_of.items():
        ll = lines[index]
        if ll.opens_block or ll.head in CLAUSE_KEYWORDS:
            continue
        candidates.append(index)
    return candidates


def reformat(source: str) -> str:
    """Re-indent *source* and return the result."""
    lines = _logical_lines(source)
    indenter = Indenter(lines)

    #: The block headers that open a nested suite.
    nested: set[int] = set()
    #: The block headers that start a new suite next to the enclosing one.
    sibling: set[int] = set()
    #: The statements that leave the body of the definition they are
    #: written in.
    escaped: set[int] = set()
    #: The construct every clause keyword continues.
    clause_of: dict[int, int] = {}

    def attempt_error() -> tuple[list[int], SyntaxError | None, list[int]]:
        """Compute the levels and check whether they produce valid Python."""
        levels = indenter.run(nested, clause_of, sibling, escaped)
        text, mapping = render_with_map(lines, levels)
        return levels, check_syntax(text), mapping

    def failing_index(error: SyntaxError, mapping: Sequence[int]) -> int:
        """The logical line the parser stumbled over.

        The line number of the error refers to the *rendered* text, so it
        has to be translated back with the map produced by
        :func:`render_with_map}.
        """
        lineno = error.lineno or 0
        index: int | None = None
        if 1 <= lineno <= len(mapping):
            candidate = mapping[lineno - 1]
            if candidate >= 0:
                index = candidate
        if index is None:
            return len(lines) - 1
        return index

    def error_position(error: SyntaxError, mapping: Sequence[int]) -> int:
        """A number that grows with the position of the error.

        The number is the index of the logical line the parser stumbled
        over.  Two errors are compared by this number: the error that
        happens further into the file is the better one.
        """
        lineno = error.lineno or 0
        if 1 <= lineno <= len(mapping):
            candidate = mapping[lineno - 1]
            if candidate >= 0:
                return candidate
        return len(lines)

    def reported_index(error: SyntaxError, mapping: Sequence[int]) -> int:
        """The logical line the error message points at.

        Some messages name the *offending* construct rather than the
        statement that follows it -- "expected an indented block after
        function definition on line N" points at the ``def`` on line N.
        """
        lineno = error.lineno or 0
        if 1 <= lineno <= len(mapping):
            candidate = mapping[lineno - 1]
            if candidate >= 0:
                return candidate
        return 0

    #: The states that were already tried, to avoid endless loops.
    #: The number of search steps; the search gives up when it explodes.

    def local_region(index: int) -> tuple[int, int]:
        """The region around *index* that is searched for a repair.

        The region starts at a block header that encloses the failure and
        ends far enough behind it to contain the whole construct.  It is
        rendered as a standalone program, so it has to start at a place
        where the enclosing suite begins.
        """
        # The region starts at the closest block header in front of the
        # failure that is not itself nested too deeply.
        start = index
        while start > 0:
            candidate = start - 1
            if not lines[candidate].is_code or not lines[candidate].opens_block:
                start = candidate
                continue
            if index - candidate >= _REGION_SIZE:
                break
            start = candidate
            break
        end = index
        while end < len(lines) - 1:
            end += 1
            if end - index >= _REGION_SIZE:
                break
        return start, end

    def scope_pass() -> None:
        """Improve the layout with the help of the scope oracle.

        The parser is happy with many readings of a flattened file, but
        most of them leave names unbound: a constant that ends up inside a
        function is not visible where it is used any more.  Every
        decision that is still open is therefore tried once more, and
        the reading that binds the most names is kept.

        The pass runs over the decisions in the order in which they
        appear in the file.  A decision that does not change the number
        of unbound names is left alone -- there is no reason to prefer
        one reading over the other then.  The whole file is swept again
        and again as long as something changes.

        Only the names that are read *near* the decision are counted: a
        decision far away from a name cannot change whether the name is
        bound, and counting every name of the file would make the pass
        very slow.
        """
        for _round in range(3):
            best_levels, _error, _mapping = attempt_error()
            best_text = render(lines, best_levels)
            error, problems = analyse(best_text)
            if error is not None:
                return
            improved = False
            #: The number of unbound names of the layout that is in place.
            best_score = len(problems)
            #: The deepest indentation the layout may reach.  The first
            #: reading of the file gives the rough shape of the program;
            #: a reading that nests the file much deeper than that is
            #: almost certainly wrong, even when it binds more names.
            depth_limit = _depth(best_levels) + 4

            decisions = list(indenter.decisions)
            for decision in decisions:
                # Try the reading that is not in place at the moment.  A
                # header that is in neither set starts a suite next to
                # the enclosing one, so that is the reading that is
                # tried first.
                was_nested = decision in nested
                was_sibling = decision in sibling
                if was_nested:
                    nested.discard(decision)
                    sibling.add(decision)
                else:
                    sibling.discard(decision)
                    nested.add(decision)
                trial_levels = indenter.run(nested, clause_of, sibling, escaped)
                trial_text, trial_mapping = render_with_map(lines, trial_levels)
                score = None
                if check_syntax(trial_text) is None and _depth(trial_levels) <= depth_limit:
                    score = len(undefined_names(trial_text))
                if score is None:
                    # The reading does not even parse -- or it nests the
                    # file far deeper than any real program would.  Keep
                    # the old one.
                    nested.discard(decision)
                    sibling.discard(decision)
                    if was_nested:
                        nested.add(decision)
                    elif was_sibling:
                        sibling.add(decision)
                    continue
                if score < best_score:
                    best_score = score
                    best_levels = trial_levels
                    improved = True
                else:
                    # The other reading was better: undo the change and
                    # restore the state the decision was in.
                    nested.discard(decision)
                    sibling.discard(decision)
                    if was_nested:
                        nested.add(decision)
                    elif was_sibling:
                        sibling.add(decision)

            # -- statements that leave the body of a definition -------
            # A constant that follows the body of a class may well belong
            # to the module and not to the class.  Every statement that
            # is written directly in the body of a definition is
            # therefore tried once as a statement that leaves that body.
            candidates = _escape_candidates(lines, indenter, best_levels)
            for index in candidates:
                if index in escaped:
                    continue
                escaped.add(index)
                trial_levels = indenter.run(nested, clause_of, sibling, escaped)
                trial_text, _trial_mapping = render_with_map(lines, trial_levels)
                score = None
                if check_syntax(trial_text) is None and _depth(trial_levels) <= depth_limit:
                    score = len(undefined_names(trial_text))
                if score is None:
                    escaped.discard(index)
                    continue
                if score < best_score:
                    best_score = score
                    best_levels = trial_levels
                    improved = True
                else:
                    escaped.discard(index)

            if not improved:
                break

    def greedy_pass() -> bool:
        """Repair the file by deciding one ambiguity after the other.

        The ambiguities are visited in the order in which they appear in
        the file.  For every one of them both possibilities are tried: the
        block header either opens a *nested* suite or starts a new suite
        *next to* the enclosing one; a clause keyword either continues the
        construct in front of it or one of the constructs further up.

        The possibility that moves the first syntax error further into the
        file wins.  When neither possibility does, the more likely one --
        the nested suite -- is kept.

        Working through the file from the front keeps the number of parses
        small: an ambiguity that comes after the first error cannot change
        it, so it is not tried at all.  The whole file is parsed after
        every step, which makes the procedure quadratic in the number of
        ambiguities -- but with a very small constant, because only the
        *first* error is looked at.
        """
        # The decisions that have been looked at already.  The cursor
        # makes sure that every decision is tried at most once per round.
        cursor = 0

        while True:
            _levels, error, mapping = attempt_error()
            if error is None:
                return True
            baseline = failing_index(error, mapping)

            changed = False

            # -- a try that misses its except/finally -------------------
            # "expected 'except' or 'finally' block" points at the
            # statement behind the ``try``; the construct that misses its
            # clause is the ``try`` in front of it.
            if "except" in error.msg and "finally" in error.msg:
                try_index = None
                for j in range(baseline - 1, -1, -1):
                    if lines[j].is_code and lines[j].head == "try":
                        try_index = j
                        break
                if try_index is not None:
                    for clause in _clauses_after(lines, indenter, try_index):
                        previous = clause_of.get(clause)
                        clause_of[clause] = try_index
                        trial_levels = indenter.run(nested, clause_of, sibling, escaped)
                        text, trial_mapping = render_with_map(lines, trial_levels)
                        trial_error = check_syntax(text)
                        if trial_error is None:
                            return True
                        trial_index = error_position(trial_error, trial_mapping)
                        if trial_index > baseline:
                            changed = True
                            baseline = trial_index
                            break
                        if previous is None:
                            clause_of.pop(clause, None)
                        else:
                            clause_of[clause] = previous

            if changed:
                continue

            # -- the clause that could not be attached ------------------
            ll = lines[baseline]
            if ll.is_code and ll.head in CLAUSE_KEYWORDS:
                # The construct the clause belongs to is normally found by
                # the rules of the language: the innermost open construct
                # that accepts the clause.  That choice is tried first --
                # it is the one that reproduces the original indentation
                # in the overwhelming majority of the cases.
                candidates = _clause_candidates(lines, indenter, baseline)
                default = indenter.clause_targets.get(baseline)
                if default is not None and default in candidates:
                    candidates.remove(default)
                    candidates.insert(0, default)
                for candidate in candidates:
                    previous = clause_of.get(baseline)
                    clause_of[baseline] = candidate
                    trial_levels = indenter.run(nested, clause_of, sibling, escaped)
                    text, trial_mapping = render_with_map(lines, trial_levels)
                    trial_error = check_syntax(text)
                    if trial_error is None:
                        return True
                    trial_index = error_position(trial_error, trial_mapping)
                    if trial_index > baseline:
                        changed = True
                        baseline = trial_index
                        break
                    if previous is None:
                        clause_of.pop(baseline, None)
                    else:
                        clause_of[baseline] = previous

            if changed:
                continue

            # -- a block header on the wrong level ----------------------
            # The header either opens a nested suite or starts a new suite
            # next to the enclosing one.  The nested suite is the default;
            # it is only given up when the sibling suite brings the first
            # error further into the file.
            decisions = indenter.decisions
            while cursor < len(decisions):
                decision = decisions[cursor]
                cursor += 1
                if decision > baseline:
                    # The header comes after the error; it cannot help
                    # yet.  It is looked at again in the next round.
                    cursor -= 1
                    break
                if decision in nested:
                    # The nested suite is already chosen; try the sibling
                    # suite instead.
                    nested.discard(decision)
                    sibling.add(decision)
                    trial_levels = indenter.run(nested, clause_of, sibling, escaped)
                    text, trial_mapping = render_with_map(lines, trial_levels)
                    trial_error = check_syntax(text)
                    if trial_error is None:
                        return True
                    trial_index = error_position(trial_error, trial_mapping)
                    sibling.discard(decision)
                    if trial_index > baseline:
                        sibling.add(decision)
                        baseline = trial_index
                        changed = True
                        break
                    nested.add(decision)
                    continue

                # The sibling suite is in place; try the nested one.
                sibling.discard(decision)
                nested.add(decision)
                trial_levels = indenter.run(nested, clause_of, sibling, escaped)
                text, trial_mapping = render_with_map(lines, trial_levels)
                trial_error = check_syntax(text)
                if trial_error is None:
                    return True
                trial_index = error_position(trial_error, trial_mapping)
                nested.discard(decision)
                if trial_index > baseline:
                    # The nested suite moves the error forward: keep it.
                    nested.add(decision)
                    baseline = trial_index
                    changed = True
                    break
                sibling.add(decision)

            if changed:
                continue

            if cursor >= len(decisions):
                # Every decision has been looked at and none of them
                # brings the file closer to a valid program.
                return False

    levels, error, _mapping = attempt_error()
    if error is not None and not greedy_pass():
        msg = "could not find an indentation that produces valid Python"
        raise ReformatError(msg)

    levels, error, _mapping = attempt_error()
    if error is not None:
        msg = "could not find an indentation that produces valid Python"
        raise ReformatError(msg)

    # -- the scope pass --------------------------------------------------
    # The parser is happy with many readings of a flattened file, but
    # most of them leave names unbound.  Every decision that is still
    # open is therefore tried once more: the reading that binds the
    # most names wins.
    scope_pass()

    levels, error, _mapping = attempt_error()
    if error is not None:
        msg = "could not find an indentation that produces valid Python"
        raise ReformatError(msg)
    return render(lines, levels)


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(description="Restore indentation to a flattened Python source file.")
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        default=[],
        help="Python file(s) or directories to process (default: current directory, recursive)",
    )
    parser.add_argument(
        "-o", "--output", type=Path, default=None, help="write the result to this file instead of stdout"
    )
    parser.add_argument("-i", "--in-place", action="store_true", help="overwrite the input file with the result")
    parser.add_argument("-n", "--no-validate", action="store_true", help="skip the final ast.parse() check")
    parser.add_argument(
        "-v", "--version", action="version", version=__version__, help="show program's version number and exit"
    )
    return parser


def collect_files(paths: list[Path]) -> list[Path]:
    """Expand directory arguments to the .py files they contain, recursively."""
    out: list[Path] = []
    seen: set[Path] = set()
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            candidates = sorted(p for p in _scandir_glob(path, "*.py", recursive=True) if p.is_file())
        elif path.is_file():
            candidates = [path]
        else:
            print(f"warning: path not found: {raw}", file=sys.stderr)
            continue
        for candidate in candidates:
            key = candidate.resolve()
            if key not in seen:
                seen.add(key)
                out.append(candidate)
    return out


def main(argv: Sequence[str] | None = None) -> int:
    "Run the command-line interface."
    parser = build_parser()
    args = parser.parse_args(argv)
    output: Path | None = args.output
    in_place: bool = args.in_place

    sources = collect_files(args.paths or [Path()])
    if not sources:
        parser.error("no Python source files found")
    if output is not None and len(sources) > 1:
        parser.error("-o/--output requires a single input file")

    for source in sources:
        text = source.read_text(encoding="utf-8")
        try:
            result = reformat(text)
        except ReformatError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

        if in_place:
            atomic_write(source, result, encoding="utf-8")
        elif output:
            atomic_write(output, result, encoding="utf-8")
        else:
            sys.stdout.write(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
