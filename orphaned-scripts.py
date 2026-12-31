#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: orphaned-scripts.py implements script-inventory, a read-only
CLI that archaeologizes a repository's one-off scripts -- discovering scripts, indexing
references, runtime/history usage, git history, broken imports, env/binary/date/self-declared
signals, and near-duplicate modern replacements -- then classifies each script and prints text,
Markdown-checklist or JSON reports. It never modifies anything.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI in a Linux/Termux bin repo; first line is the Termux env-python
  shebang (hash-bang followed by /data/data/com.termux/files/usr/bin/env python); begins with
  "from __future__ import annotations".
- Stdlib only: argparse, ast, collections (Counter, defaultdict), dataclasses (asdict,
  dataclass, field), datetime as dt, fnmatch.translate, json, os, pathlib.Path, re, shlex,
  sys, tokenize, typing (TYPE_CHECKING, Iterable); subprocess imported lazily in git_history;
  collections.abc.Iterator under TYPE_CHECKING. No third-party dependencies.
- The tool is strictly read-only: it may invoke git once with "git log" but never writes,
  deletes or stages anything.

FUNCTIONAL REQUIREMENTS
- Discovery: scan each root (positional paths plus repeatable -R/--root, resolved against the
  repository root when relative; default root "." i.e. the current directory). A root that is
  a file is included when it looks like a script; a directory is walked recursively with
  _scandir_glob("*", recursive=True) keeping regular files that are not under a SKIP_DIRS
  component and look like scripts (suffix in SCRIPT_SUFFIXES, or first 4096 bytes start with
  the two-byte shebang marker "#!"). Scripts deduplicate by resolved path and sort by
  casefolded repo-relative posix path. Language: .py -> "Python"; .sh/.bash/.zsh/.fish ->
  "shell"; any other suffix -> "other"; extensionless files use the first line (contains
  "python" -> Python; "bash"/"sh"/"zsh"/"fish" -> shell; else "other").
- Reference index: for every non-script text file in the repo (is_text_file: name in
  IGNORE_NAMES, or suffix in TEXT_SUFFIXES, or lowercased name in {makefile, dockerfile,
  justfile, crontab}, or name starts with "dockerfile."/"crontab", or name ends with
  ".timer"/".service"), scan lines for three per-script regexes (all case-insensitive): the
  full repo-relative path; the basename with boundaries (?<![\w./-])name(?![\w.-]); the stem
  with the same boundaries. Each matching line yields Evidence kind "reference" with the
  message "{category}: {line truncated to 240 chars}" where category comes from
  reference_category(path): cron/systemd reference (path contains "cron" or "systemd", or name
  ends .timer/.service), CI reference (.github/workflows, "/ci/", jenkins, buildkite),
  Makefile/justfile reference, documentation reference (readme in name or docs/ path),
  Dockerfile reference, else "repository caller/reference". Same (source, line) is recorded
  once per script.
- Runtime index: candidate files are repeatable --history arguments, ~/.bash_history when it
  exists, and every non-skipped *.log under the repo; deduplicated by expanded resolved path;
  matching lines yield Evidence kind "runtime" with message "runtime/history match: {first 240
  chars}".
- Broken imports (Python scripts only): parse with ast; a SyntaxError yields Evidence kind
  "parse" ("Python parse error: {msg}" at the failing line). Every ast.Import alias name and
  ast.ImportFrom module is checked: when the top-level package appears to exist in the repo
  (repo, repo/src or repo/lib contains the name as a path or a .py file) but the full dotted
  module does not resolve to a local .py/.pyi file or package __init__ (repo plus src/lib
  layouts), record Evidence kind "broken-import" with message "imports missing project module
  `{module}`" (backtick-quoted).
- Environment signals: names used via os.environ/os.environ.get/getenv (regex capturing
  upper-case identifiers) that are not declared (KEY= or "export KEY=") in repo/.env.example
  or repo/.env.sample produce Evidence kind "environment" ("uses `{name}` absent from
  .env.example/.env.sample") once per line containing the name.
- Binary signals: collect candidate command names from Dockerfiles (name "dockerfile" or
  "dockerfile.*", stripping a leading "RUN " case-insensitively) and .github/workflows files
  via shlex.split (plain split on ValueError), keeping words matching [A-Za-z0-9_.+-]+ (basename
  only). Any subprocess.run/call/Popen or os.system first argument in a script whose leading
  word's basename is not in that set yields Evidence kind "binary" ("calls `{binary}`, not
  found in Dockerfiles or CI command lines").
- Date signals: hard-coded dates matched by the regex \b(19\d{2}|20\d{2})[-_/](0?[1-9]|1[0-2])
  (optional day group)[-_/](0?[1-9]|[12]\d|3[01])?\b that parse as a real (year, month) and are
  older than today minus 365*2 days yield Evidence kind "old-date" ("hard-coded date `{date}`
  is older than two years").
- Self-declared signals: any of the first 10 lines containing TODO, FIXME (word-bounded,
  case-insensitive) or "sys.exit(" yields Evidence kind "self-declared" ("one-off marker in
  first 10 lines: {line, 200 chars}").
- Maintained-tool guard: True when the language is Python and the first 5000 chars contain
  "#!/usr/bin/env", contain "argparse", and match \b(?:usage|examples?|options?)\b
  case-insensitively.
- Duplicate detection: tokenize scripts (Python: tokenize.generate_tokens over the source
  lines keeping NAME/STRING/NUMBER/OP tokens except ()[]{}:, .=, falling back to the regex
  [A-Za-z_]\w*|quoted string|\d+ on TokenError/IndentationError/StopIteration; non-Python:
  regex [A-Za-z_][A-Za-z0-9_.-]*|\d+ minus {if, then, fi, do, done, echo}). Build 5-token
  shingle sets; Jaccard similarity between a script (with at least 30 significant tokens and a
  non-empty shingle set) and every other repo *.py file with at least 30 tokens (excluding the
  scripts themselves and skipped dirs). The best match with similarity >= 0.80 becomes
  script.replacement = (relative path of the modern file, its first non-blank non-comment
  line number, score).
- Git evidence: one subprocess call "git -C {repo} log --follow --format=@@%H%x09%aI%x09%an%
  x09%s --name-only -- {all script paths}" (timeout 15 s, check=False); absent .git, errors or
  nonzero exit yield no evidence. Blocks are split on "@@"; the tab-separated header gives
  commit/date/author/message and the remaining lines the touched files; per script with
  history, Evidence kind "git" states: "last modified {latest date[:10]}; last commit:
  {message!r} by {author}; touched in {n} commit(s); first recorded commit {first date[:10]}".
- Classification per script: protected = any reference whose message contains one of
  "cron/systemd", "CI", "documentation", "Makefile/justfile", "Dockerfile"; broken = any
  broken-import evidence. Rules in order: protected and broken -> "LIVE BUT FRAGILE";
  protected or any reference or any runtime use -> "DO NOT TOUCH" when protected else
  "REVIEW"; broken and not maintained-tool guard -> "HIGH CONFIDENCE DEAD"; otherwise
  "REVIEW".
- Reports (mutually exclusive, first match wins: --explain, --export-candidates, --json,
  --dead-only, default full text):
  - --explain PATH: resolve the path (against the repo unless absolute) and match by resolved
    path or relative posix path; unknown -> stderr "script not found among scanned roots:
    {path}", exit 2. Prints "{rel}: {classification}", the maintained-tool guard line when
    applicable ("  maintained-tool guard: shebang, argparse, and usage-style documentation
    detected"), "  no signals found" when evidence is empty, one "  [{kind}] {display}" line
    per evidence item (display is "source:line: message", "source: message" or the bare
    message), a "  [similarity] {score:.2f} similarity to {path}:{line} (candidate
    replacement; review manually)" line for replacements, and a trailing note "  runtime
    matches are usage evidence, not proof of an automated reference" when runtime uses exist.
  - --export-candidates: a Markdown checklist starting with a level-one heading reading
    "Script cleanup candidates" (hash + space prefix), a blank line, a blockquote line
    "> Review every item before acting. This tool never deletes files or runs `git rm`." and a
    blank line; then either "- [ ] No high-confidence candidates found." or, per HIGH
    CONFIDENCE DEAD script, "- [ ] Review `{rel}` " + chr(0x2014) + " broken dependency and no
    indexed reference/runtime match." followed by "  - Suggested command for a human-reviewed
    PR: `git rm -- {shlex-quoted rel}`"; printed with end="".
  - --json: an object {"summary": {"total", "languages" (Counter dict), "classifications"
    (Counter dict)}, "scripts": [{"path", "language", "classification",
    "maintained_tool_guard", "replacement" ({"path", "line", "similarity"} or null),
    "evidence": [asdict per evidence]}], "duplicate_candidates": [{"script", "similar_script",
    "similarity"}]} printed with json.dumps(indent=2).
  - --dead-only: "HIGH CONFIDENCE DEAD ({n})" then per script "  {rel}  {first broken import
    display or 'broken dependency'}; no indexed caller/runtime use".
  - default: the full text report: "INVENTORY {n} scripts ({p} Python, {s} shell, {o}
    other)"; "HIGH CONFIDENCE DEAD ({n})" and "LIVE BUT FRAGILE ({n})" sections ("  {rel}
    {broken display}; no indexed caller/runtime use" and "  {rel}  {cron reference display;
    }{broken display}" + " " + chr(0x2192) + " may fail at next run"); "DUPLICATE PAIRS ({n})"
    with "  {a} " + chr(0x2248) + " {b} ({score:.2f})" lines or "  (none detected)";
    "DO NOT TOUCH ({n} shown) " + chr(0x2014) + " referenced by CI, cron, docs, Makefile, or
    Dockerfile" with "  {rel}  {first reference display}"; finally "REVIEW ({n}) " +
    chr(0x2014) + " no confident deletion recommendation".
- Exit codes: 0 on success, 2 when --explain names an unknown script. __main__ guard:
  raise SystemExit(main()).

PUBLIC INTERFACE
- Constants (exact): SKIP_DIRS = {".git", ".hg", ".svn", ".venv", "venv", "node_modules",
  "__pycache__", "build", "dist", ".tox", ".mypy_cache"}; SCRIPT_SUFFIXES = {".py", ".sh",
  ".bash", ".zsh", ".fish", ".pl", ".rb", ".js"}; TEXT_SUFFIXES = {".py", ".pyi", ".sh",
  ".bash", ".zsh", ".fish", ".pl", ".rb", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java",
  ".kt", ".scala", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".md", ".rst", ".txt",
  ".json", ".xml", ".properties", ".service", ".timer", ".dockerfile"}; IGNORE_NAMES =
  {".env", ".env.example", ".env.sample"}; OLD_DATE_YEARS: int = 2; SIMILARITY_THRESHOLD:
  float = 0.80; MIN_SIGNIFICANT_TOKENS: int = 30.
- @dataclass Evidence(kind: str, message: str, source: str | None = None, line: int | None =
  None) with display() -> str. @dataclass Script(path: Path, rel: str, language: str, text:
  str, evidence: list[Evidence] = [], references: list[Evidence] = [], runtime_uses:
  list[Evidence] = [], imports_broken: list[Evidence] = [], maintained_tool: bool = False,
  token_set: set[tuple[str, ...]] = set(), significant_tokens: int = 0, classification: str =
  "REVIEW", replacement: tuple[str, int, float] | None = None).
- Functions (exact signatures): _scandir_glob(root: Path, pattern: str, *, recursive: bool =
  False) -> Iterator[Path] (os.scandir-based Path.glob/rglob drop-in: same pattern semantics,
  NotImplementedError for absolute patterns, ValueError for empty non-recursive patterns or
  non-component "**", nothing yielded for non-directory roots); read_text(path: Path) -> str
  (utf-8, errors="replace", "" on OSError/ValueError); relpath(path: Path, repo: Path) -> str;
  should_skip(path: Path) -> bool; looks_like_script(path: Path) -> bool; language_of(path:
  Path, text: str) -> str; discover_scripts(repo: Path, roots: Iterable[Path]) -> list[Script];
  is_text_file(path: Path) -> bool; line_matches(text: str, patterns: list[re.Pattern[str]])
  -> Iterable[tuple[int, str]]; reference_patterns(script: Script) -> list[re.Pattern[str]];
  reference_category(path: Path) -> str; index_references(repo: Path, scripts: list[Script])
  -> None; index_runtime(repo: Path, scripts: list[Script], history_files: list[Path]) ->
  None; local_module_exists(module: str, repo: Path) -> bool; python_imports(script: Script,
  repo: Path) -> list[Evidence]; env_signals(script: Script, repo: Path) -> list[Evidence];
  binary_signals(script: Script, repo: Path) -> list[Evidence]; date_signals(script: Script)
  -> list[Evidence]; self_declared_signals(script: Script) -> list[Evidence];
  maintained_tool_guard(script: Script) -> bool; significant_tokens(script: Script) ->
  tuple[list[str], int]; shingles(tokens: list[str], size: int = 5) -> set[tuple[str, ...]];
  similarity(a: set[tuple[str, ...]], b: set[tuple[str, ...]]) -> float; modern_files(repo:
  Path, scripts: list[Script]) -> list[tuple[Path, str, set[tuple[str, ...]], int]];
  find_replacements(repo: Path, scripts: list[Script]) -> list[tuple[str, str, float]];
  git_history(repo: Path, scripts: list[Script]) -> dict[str, list[dict[str, str]]];
  apply_git_evidence(scripts: list[Script], history: dict[str, list[dict[str, str]]]) -> None;
  analyze(repo: Path, scripts: list[Script], history_files: list[Path]) -> list[tuple[str,
  str, float]]; script_counts(scripts: list[Script]) -> str; format_report(scripts:
  list[Script], duplicates: list[tuple[str, str, float]]) -> str; explain(script: Script) ->
  str; markdown_candidates(scripts: list[Script]) -> str; json_report(scripts: list[Script],
  duplicates: list[tuple[str, str, float]]) -> str; main(argv: list[str] | None = None) ->
  int.
- CLI (argparse inside main, prog "script-inventory", description "Read-only evidence report
  for scripts that may be obsolete."): positional paths nargs="*" help "script
  directories/files to scan (default: current directory, recursive)"; -r/--repo default "."
  help "repository root (default: .)"; -R/--root action="append" default [] help "additional
  script root; repeatable"; --history action="append" default [] help "runtime history/log
  file; repeatable"; -d/--dead-only store_true help "show only high-confidence dead scripts";
  -e/--explain metavar="PATH" help "show all evidence for one script"; -E/--export-candidates
  store_true help "emit a reviewable Markdown checklist"; -j/--json store_true help "emit
  JSON".

ARCHITECTURE & ALGORITHMS
- Pipeline: discover -> index references -> index runtime -> find replacements -> git history
  -> per-script signal collection -> classification -> report. Signal functions are pure
  per-script analyzers returning Evidence lists; analyze() orchestrates and mutates Script
  records in place.
- Duplicate detection uses 5-token shingles with Jaccard similarity, an O(scripts x files)
  comparison bounded by the 30-token minimum.
- All file traversal goes through _scandir_glob with os.scandir (no Path.glob, no recursion in
  Python frames beyond the generator structure).
- read_text never raises; unreadable files degrade to empty strings and drop out of indexing.

EDGE CASES & ERROR HANDLING
- Unreadable files, missing .env samples, missing git and empty histories are all silently
  skipped; git subprocess errors and timeouts yield no git evidence.
- Python files that fail to tokenize fall back to a regex tokenizer; files that fail to parse
  produce a parse-error evidence entry rather than aborting.
- Non-repository roots are resolved against --repo; --explain accepts absolute or
  repo-relative paths.
- No mutations: the tool writes nothing to disk and only reads git history.

NON-FUNCTIONAL
- Deterministic output for a fixed repository state and date (the old-date cutoff depends on
  the current date).
- Performance: repository walks are single-pass with scandir; the git call is a single
  invocation for all scripts; the whole scan is I/O bound.
- Pure ASCII source except the report separators chr(0x2014), chr(0x2192) and chr(0x2248)
  described above; output encoding follows stdout."""

from __future__ import annotations
import argparse
import ast
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
import datetime as dt
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import shlex
import sys
import tokenize
from typing import TYPE_CHECKING, Iterable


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


SKIP_DIRS: set[str] = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "build",
    "dist",
    ".tox",
    ".mypy_cache",
}
SCRIPT_SUFFIXES: set[str] = {".py", ".sh", ".bash", ".zsh", ".fish", ".pl", ".rb", ".js"}
TEXT_SUFFIXES: set[str] = {
    ".py",
    ".pyi",
    ".sh",
    ".bash",
    ".zsh",
    ".fish",
    ".pl",
    ".rb",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".scala",
    ".yml",
    ".yaml",
    ".toml",
    ".ini",
    ".cfg",
    ".conf",
    ".md",
    ".rst",
    ".txt",
    ".json",
    ".xml",
    ".properties",
    ".service",
    ".timer",
    ".dockerfile",
}
IGNORE_NAMES: set[str] = {".env", ".env.example", ".env.sample"}
OLD_DATE_YEARS: int = 2
SIMILARITY_THRESHOLD: float = 0.80
MIN_SIGNIFICANT_TOKENS: int = 30


@dataclass
class Evidence:
    kind: str
    message: str
    source: str | None = None
    line: int | None = None

    def display(self) -> str:
        if self.source and self.line:
            return f"{self.source}:{self.line}: {self.message}"
        if self.source:
            return f"{self.source}: {self.message}"
        return self.message


@dataclass
class Script:
    path: Path
    rel: str
    language: str
    text: str
    evidence: list[Evidence] = field(default_factory=list)
    references: list[Evidence] = field(default_factory=list)
    runtime_uses: list[Evidence] = field(default_factory=list)
    imports_broken: list[Evidence] = field(default_factory=list)
    maintained_tool: bool = False
    token_set: set[tuple[str, ...]] = field(default_factory=set)
    significant_tokens: int = 0
    classification: str = "REVIEW"
    replacement: tuple[str, int, float] | None = None


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return ""


def relpath(path: Path, repo: Path) -> str:
    try:
        return path.resolve().relative_to(repo.resolve()).as_posix()
    except (OSError, ValueError):
        return path.as_posix()


def should_skip(path: Path) -> bool:
    return any(part in SKIP_DIRS for part in path.parts)


def looks_like_script(path: Path) -> bool:
    if path.suffix.lower() in SCRIPT_SUFFIXES:
        return True
    if not path.is_file():
        return False
    try:
        with path.open("rb") as f:
            return f.readline(4096).startswith(b"#!")
    except OSError:
        return False


def language_of(path: Path, text: str) -> str:
    suffix = path.suffix.lower()
    if suffix == ".py":
        return "Python"
    if suffix in {".sh", ".bash", ".zsh", ".fish"}:
        return "shell"
    if suffix:
        return "other"
    first = text.splitlines()[0] if text.splitlines() else ""
    if "python" in first.lower():
        return "Python"
    if any(x in first.lower() for x in ("bash", "sh", "zsh", "fish")):
        return "shell"
    return "other"


def discover_scripts(repo: Path, roots: Iterable[Path]) -> list[Script]:
    found: dict[str, Script] = {}
    for root in roots:
        directory = root if root.is_absolute() else repo / root
        if directory.is_file():
            candidates = [directory] if looks_like_script(directory) else []
        elif directory.exists():
            candidates = (
                p
                for p in _scandir_glob(directory, "*", recursive=True)
                if p.is_file() and not should_skip(p) and looks_like_script(p)
            )
        else:
            candidates = []
        for path in candidates:
            key = str(path.resolve())
            if key in found:
                continue
            text = read_text(path)
            language = language_of(path, text)
            found[key] = Script(path=path, rel=relpath(path, repo), language=language, text=text)
    return sorted(found.values(), key=lambda s: s.rel.casefold())


def is_text_file(path: Path) -> bool:
    return (
        path.name in IGNORE_NAMES
        or path.suffix.lower() in TEXT_SUFFIXES
        or path.name.lower() in {"makefile", "dockerfile", "justfile", "crontab"}
        or path.name.lower().startswith(("dockerfile.", "crontab"))
        or path.name.endswith((".timer", ".service"))
    )


def line_matches(text: str, patterns: list[re.Pattern[str]]) -> Iterable[tuple[int, str]]:
    for number, line in enumerate(text.splitlines(), 1):
        if any(pattern.search(line) for pattern in patterns):
            yield number, line.strip()


def reference_patterns(script: Script) -> list[re.Pattern[str]]:
    # Match the path or basename without its extension, with boundaries that
    # avoid finding "fix.py" inside unrelated longer identifiers.
    name = re.escape(Path(script.rel).name)
    stem = re.escape(Path(script.rel).stem)
    path = re.escape(script.rel)
    return [
        re.compile(path, re.IGNORECASE),
        re.compile(rf"(?<![\w./-]){name}(?![\w.-])", re.IGNORECASE),
        re.compile(rf"(?<![\w./-]){stem}(?![\w.-])", re.IGNORECASE),
    ]


def reference_category(path: Path) -> str:
    p = path.as_posix().lower()
    name = path.name.lower()
    if "cron" in p or name.endswith((".timer", ".service")) or "systemd" in p:
        return "cron/systemd reference"
    if any(x in p for x in (".github/workflows", "/ci/", "jenkins", "buildkite")):
        return "CI reference"
    if name in {"makefile", "justfile"}:
        return "Makefile/justfile reference"
    if "readme" in name or p.startswith("docs/") or "/docs/" in p:
        return "documentation reference"
    if name == "dockerfile" or name.startswith("dockerfile."):
        return "Dockerfile reference"
    return "repository caller/reference"


def index_references(repo: Path, scripts: list[Script]) -> None:
    script_paths = {s.path.resolve() for s in scripts}
    patterns = {s.rel: reference_patterns(s) for s in scripts}
    for path in _scandir_glob(repo, "*", recursive=True):
        if not path.is_file() or should_skip(path) or path.resolve() in script_paths:
            continue
        if not is_text_file(path):
            continue
        text = read_text(path)
        if not text:
            continue
        source = relpath(path, repo)
        for script in scripts:
            for number, content in line_matches(text, patterns[script.rel]):
                # Avoid recording the same source line twice if both path and
                # basename patterns matched it.
                evidence = Evidence("reference", f"{reference_category(path)}: {content[:240]}", source, number)
                if not any(e.source == source and e.line == number for e in script.references):
                    script.references.append(evidence)


def index_runtime(repo: Path, scripts: list[Script], history_files: list[Path]) -> None:
    files = list(history_files)
    home_history = Path.home() / ".bash_history"
    if home_history.exists():
        files.append(home_history)
    files.extend(p for p in _scandir_glob(repo, "*.log", recursive=True) if p.is_file() and not should_skip(p))

    # Deduplicate paths and limit matching to readable, likely-text sources.
    seen: set[str] = set()
    for path in files:
        key = str(path.expanduser().resolve())
        if key in seen or not path.expanduser().is_file():
            continue
        seen.add(key)
        text = read_text(path.expanduser())
        source = relpath(path.expanduser(), repo)
        for script in scripts:
            for number, content in line_matches(text, reference_patterns(script)):
                evidence = Evidence("runtime", f"runtime/history match: {content[:240]}", source, number)
                if not any(e.source == source and e.line == number for e in script.runtime_uses):
                    script.runtime_uses.append(evidence)


def local_module_exists(module: str, repo: Path) -> bool:
    parts = module.split(".")
    for base in (repo,):
        stem = base.joinpath(*parts)
        if stem.with_suffix(".py").is_file() or stem.with_suffix(".pyi").is_file():
            return True
        if (stem / "__init__.py").is_file() or (stem / "__init__.pyi").is_file():
            return True
    # Support common src-layout packages.
    for src in (repo / "src", repo / "lib"):
        stem = src.joinpath(*parts)
        if stem.with_suffix(".py").is_file() or (stem / "__init__.py").is_file():
            return True
    return False


def python_imports(script: Script, repo: Path) -> list[Evidence]:
    if script.language != "Python":
        return []
    try:
        tree = ast.parse(script.text, filename=script.rel)
    except SyntaxError as exc:
        return [Evidence("parse", f"Python parse error: {exc.msg}", script.rel, exc.lineno)]

    imports: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append((node.module, node.lineno))

    broken: list[Evidence] = []
    for module, line in imports:
        top = module.split(".", 1)[0]
        # Only assert a removed dependency when it appears to be a project-local
        # module: a same-named top-level package exists elsewhere in the repo.
        has_local_top = any(
            (base / top).exists() or (base / f"{top}.py").exists() for base in (repo, repo / "src", repo / "lib")
        )
        if has_local_top and not local_module_exists(module, repo):
            broken.append(Evidence("broken-import", f"imports missing project module `{module}`", script.rel, line))
    return broken


def env_signals(script: Script, repo: Path) -> list[Evidence]:
    declared: set[str] = set()
    for env_file in (repo / ".env.example", repo / ".env.sample"):
        if not env_file.is_file():
            continue
        for line in read_text(env_file).splitlines():
            match = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
            if match:
                declared.add(match.group(1))

    used = set(re.findall(r"\b(?:os\.environ(?:\.get)?|getenv)\s*(?:\[\s*|\(\s*)['\"]([A-Z][A-Z0-9_]*)", script.text))
    missing = used - declared
    return [
        Evidence("environment", f"uses `{name}` absent from .env.example/.env.sample", script.rel, line)
        for name in sorted(missing)
        for line, text in enumerate(script.text.splitlines(), 1)
        if name in text
    ]


def binary_signals(script: Script, repo: Path) -> list[Evidence]:
    known_binaries: set[str] = set()
    for path in _scandir_glob(repo, "*", recursive=True):
        if not path.is_file() or should_skip(path):
            continue
        name = path.name.lower()
        if name == "dockerfile" or name.startswith("dockerfile.") or (".github/workflows" in path.as_posix()):
            for line in read_text(path).splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                # Gather likely command names from RUN steps and CI command lines.
                if name.startswith("dockerfile"):
                    stripped = re.sub(r"^RUN\s+", "", stripped, flags=re.IGNORECASE)
                try:
                    words = shlex.split(stripped)
                except ValueError:
                    words = stripped.split()
                for word in words:
                    if re.fullmatch(r"[A-Za-z0-9_.+-]+", word):
                        known_binaries.add(Path(word).name)

    signals: list[Evidence] = []
    for number, line in enumerate(script.text.splitlines(), 1):
        for command in re.findall(r"(?:subprocess\.(?:run|call|Popen)|os\.system)\s*\(\s*['\"]([^'\"]+)", line):
            binary = Path(command.split()[0]).name
            if binary and binary not in known_binaries:
                signals.append(
                    Evidence(
                        "binary", f"calls `{binary}`, not found in Dockerfiles or CI command lines", script.rel, number
                    )
                )
    return signals


def date_signals(script: Script) -> list[Evidence]:
    cutoff = dt.date.today() - dt.timedelta(days=365 * OLD_DATE_YEARS)
    result: list[Evidence] = []
    pattern = re.compile(r"\b(19\d{2}|20\d{2})[-_/](0?[1-9]|1[0-2])(?:[-_/](0?[1-9]|[12]\d|3[01]))?\b")
    for number, line in enumerate(script.text.splitlines(), 1):
        for match in pattern.finditer(line):
            try:
                value = dt.date(int(match.group(1)), int(match.group(2)), 1)
            except ValueError:
                continue
            if value < cutoff:
                result.append(
                    Evidence(
                        "old-date", f"hard-coded date `{match.group(0)}` is older than two years", script.rel, number
                    )
                )
    return result


def self_declared_signals(script: Script) -> list[Evidence]:
    result: list[Evidence] = []
    for number, line in enumerate(script.text.splitlines()[:10], 1):
        if re.search(r"\b(?:TODO|FIXME)\b|sys\.exit\s*\(", line, re.IGNORECASE):
            result.append(
                Evidence("self-declared", f"one-off marker in first 10 lines: {line.strip()[:200]}", script.rel, number)
            )
    return result


def maintained_tool_guard(script: Script) -> bool:
    first = script.text[:5000]
    return (
        script.language == "Python"
        and "#!/usr/bin/env" in first
        and "argparse" in first
        and bool(re.search(r"\b(?:usage|examples?|options?)\b", first, re.IGNORECASE))
    )


def significant_tokens(script: Script) -> tuple[list[str], int]:
    if script.language == "Python":
        try:
            tokens = [
                t.string
                for t in tokenize.generate_tokens(iter(script.text.splitlines(keepends=True)).__next__)
                if t.type in {tokenize.NAME, tokenize.STRING, tokenize.NUMBER, tokenize.OP}
                and t.string not in {"(", ")", "[", "]", "{", "}", ",", ":", ".", "="}
            ]
        except (tokenize.TokenError, IndentationError, StopIteration):
            tokens = re.findall(r"[A-Za-z_]\w*|['\"][^'\"]*['\"]|\d+", script.text)
    else:
        # Light token scan for non-Python scripts; no semantic claims are made.
        tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_.-]*|\d+", script.text)
        tokens = [t for t in tokens if t not in {"if", "then", "fi", "do", "done", "echo"}]
    return tokens, len(tokens)


def shingles(tokens: list[str], size: int = 5) -> set[tuple[str, ...]]:
    if len(tokens) < size:
        return set()
    return {tuple(tokens[i : i + size]) for i in range(len(tokens) - size + 1)}


def similarity(a: set[tuple[str, ...]], b: set[tuple[str, ...]]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def modern_files(repo: Path, scripts: list[Script]) -> list[tuple[Path, str, set[tuple[str, ...]], int]]:
    excluded = {s.path.resolve() for s in scripts}
    results = []
    for path in _scandir_glob(repo, "*.py", recursive=True):
        if should_skip(path) or path.resolve() in excluded:
            continue
        text = read_text(path)
        if not text:
            continue
        temp = Script(path, relpath(path, repo), "Python", text)
        tokens, count = significant_tokens(temp)
        if count >= MIN_SIGNIFICANT_TOKENS:
            results.append((path, text, shingles(tokens), count))
    return results


def find_replacements(repo: Path, scripts: list[Script]) -> list[tuple[str, str, float]]:
    modern = modern_files(repo, scripts)
    results: list[tuple[str, str, float]] = []
    for script in scripts:
        tokens, count = significant_tokens(script)
        script.significant_tokens = count
        script.token_set = shingles(tokens)
        if count < MIN_SIGNIFICANT_TOKENS or not script.token_set:
            continue
        best: tuple[Path, str, float] | None = None
        for path, text, token_set, _ in modern:
            score = similarity(script.token_set, token_set)
            if score >= SIMILARITY_THRESHOLD and (best is None or score > best[2]):
                best = (path, text, score)
        if best:
            path, text, score = best
            line = 1
            for line, content in enumerate(text.splitlines(), 1):
                if content.strip() and not content.lstrip().startswith("#"):
                    break
            script.replacement = (relpath(path, repo), line, score)
            results.append((script.rel, relpath(path, repo), score))
    return results


def git_history(repo: Path, scripts: list[Script]) -> dict[str, list[dict[str, str]]]:
    """Collect history in one read-only git invocation; no shell is used."""
    import subprocess

    if not (repo / ".git").exists():
        return {}
    paths = [s.rel for s in scripts]
    if not paths:
        return {}
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "log",
                "--follow",
                "--format=@@%H%x09%aI%x09%an%x09%s",
                "--name-only",
                "--",
                *paths,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if proc.returncode != 0:
        return {}

    by_path: dict[str, list[dict[str, str]]] = defaultdict(list)
    for block in proc.stdout.split("@@"):
        block = block.strip("\n")
        if not block:
            continue
        lines = block.splitlines()
        header = lines[0].split("\t", 3)
        if len(header) < 4:
            continue
        commit, date, author, message = header
        for filename in lines[1:]:
            filename = filename.strip()
            if filename:
                by_path[filename].append({"commit": commit, "date": date, "author": author, "message": message})
    return by_path


def apply_git_evidence(scripts: list[Script], history: dict[str, list[dict[str, str]]]) -> None:
    for script in scripts:
        commits = history.get(script.rel, [])
        if not commits:
            continue
        latest = commits[0]
        first = commits[-1]
        script.evidence.append(
            Evidence(
                "git",
                f"last modified {latest['date'][:10]}; last commit: {latest['message']!r} "
                f"by {latest['author']}; touched in {len(commits)} commit(s); "
                f"first recorded commit {first['date'][:10]}",
            )
        )


def analyze(repo: Path, scripts: list[Script], history_files: list[Path]) -> list[tuple[str, str, float]]:
    index_references(repo, scripts)
    index_runtime(repo, scripts, history_files)
    duplicate_replacements = find_replacements(repo, scripts)
    git = git_history(repo, scripts)
    apply_git_evidence(scripts, git)

    for script in scripts:
        script.imports_broken = python_imports(script, repo)
        script.evidence.extend(script.imports_broken)
        script.evidence.extend(env_signals(script, repo))
        script.evidence.extend(binary_signals(script, repo))
        script.evidence.extend(date_signals(script))
        script.evidence.extend(self_declared_signals(script))
        script.maintained_tool = maintained_tool_guard(script)
        script.evidence.extend(script.references)
        script.evidence.extend(script.runtime_uses)

        protected = any(
            e.kind == "reference"
            and any(
                category in e.message
                for category in ("cron/systemd", "CI", "documentation", "Makefile/justfile", "Dockerfile")
            )
            for e in script.references
        )
        broken = bool(script.imports_broken)

        if protected and broken:
            script.classification = "LIVE BUT FRAGILE"
        elif protected or script.references or script.runtime_uses:
            script.classification = "DO NOT TOUCH" if protected else "REVIEW"
        elif broken and not script.maintained_tool:
            script.classification = "HIGH CONFIDENCE DEAD"
        else:
            script.classification = "REVIEW"

    return duplicate_replacements


def script_counts(scripts: list[Script]) -> str:
    counts = Counter(s.language for s in scripts)
    return f"{len(scripts)} scripts ({counts['Python']} Python, {counts['shell']} shell, {counts['other']} other)"


def format_report(scripts: list[Script], duplicates: list[tuple[str, str, float]]) -> str:
    lines = [f"INVENTORY {script_counts(scripts)}"]
    groups = [
        ("HIGH CONFIDENCE DEAD", [s for s in scripts if s.classification == "HIGH CONFIDENCE DEAD"]),
        ("LIVE BUT FRAGILE", [s for s in scripts if s.classification == "LIVE BUT FRAGILE"]),
    ]
    for title, items in groups:
        lines.append(f"{title} ({len(items)})")
        for script in items:
            if title == "HIGH CONFIDENCE DEAD":
                broken = script.imports_broken[0].display() if script.imports_broken else "broken dependency"
                lines.append(f"  {script.rel}  {broken}; no indexed caller/runtime use")
            else:
                reference = next((e for e in script.references if "cron" in e.message.lower()), None)
                broken = script.imports_broken[0].display() if script.imports_broken else "broken dependency"
                detail = f"{reference.display()}; " if reference else ""
                lines.append(f"  {script.rel}  {detail}{broken} → may fail at next run")
    lines.append(f"DUPLICATE PAIRS ({len(duplicates)})")
    if duplicates:
        for first, replacement, score in duplicates:
            lines.append(f"  {first} ≈ {replacement} ({score:.2f})")
    else:
        lines.append("  (none detected)")
    protected = [s for s in scripts if s.classification == "DO NOT TOUCH"]
    lines.append(f"DO NOT TOUCH ({len(protected)} shown) — referenced by CI, cron, docs, Makefile, or Dockerfile")
    for script in protected:
        ref = script.references[0].display() if script.references else "indexed reference"
        lines.append(f"  {script.rel}  {ref}")
    review_count = sum(s.classification == "REVIEW" for s in scripts)
    lines.append(f"REVIEW ({review_count}) — no confident deletion recommendation")
    return "\n".join(lines)


def explain(script: Script) -> str:
    lines = [f"{script.rel}: {script.classification}"]
    if script.maintained_tool:
        lines.append("  maintained-tool guard: shebang, argparse, and usage-style documentation detected")
    evidence = script.evidence
    if not evidence:
        lines.append("  no signals found")
    for item in evidence:
        lines.append(f"  [{item.kind}] {item.display()}")
    if script.replacement:
        path, line, score = script.replacement
        lines.append(f"  [similarity] {score:.2f} similarity to {path}:{line} (candidate replacement; review manually)")
    if script.runtime_uses:
        lines.append("  runtime matches are usage evidence, not proof of an automated reference")
    return "\n".join(lines)


def markdown_candidates(scripts: list[Script]) -> str:
    lines = [
        "# Script cleanup candidates",
        "",
        "> Review every item before acting. This tool never deletes files or runs `git rm`.",
        "",
    ]
    candidates = [s for s in scripts if s.classification == "HIGH CONFIDENCE DEAD"]
    if not candidates:
        lines.append("- [ ] No high-confidence candidates found.")
    for script in candidates:
        lines.append(f"- [ ] Review `{script.rel}` — broken dependency and no indexed reference/runtime match.")
        lines.append(f"  - Suggested command for a human-reviewed PR: `git rm -- {shlex.quote(script.rel)}`")
    return "\n".join(lines) + "\n"


def json_report(scripts: list[Script], duplicates: list[tuple[str, str, float]]) -> str:
    payload = {
        "summary": {
            "total": len(scripts),
            "languages": dict(Counter(s.language for s in scripts)),
            "classifications": dict(Counter(s.classification for s in scripts)),
        },
        "scripts": [
            {
                "path": s.rel,
                "language": s.language,
                "classification": s.classification,
                "maintained_tool_guard": s.maintained_tool,
                "replacement": (
                    {"path": s.replacement[0], "line": s.replacement[1], "similarity": s.replacement[2]}
                    if s.replacement
                    else None
                ),
                "evidence": [asdict(e) for e in s.evidence],
            }
            for s in scripts
        ],
        "duplicate_candidates": [{"script": a, "similar_script": b, "similarity": score} for a, b, score in duplicates],
    }
    return json.dumps(payload, indent=2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="script-inventory", description="Read-only evidence report for scripts that may be obsolete."
    )
    parser.add_argument(
        "paths", nargs="*", help="script directories/files to scan (default: current directory, recursive)"
    )
    parser.add_argument("-r", "--repo", default=".", help="repository root (default: .)")
    parser.add_argument("-R", "--root", action="append", default=[], help="additional script root; repeatable")
    parser.add_argument("--history", action="append", default=[], help="runtime history/log file; repeatable")
    parser.add_argument("-d", "--dead-only", action="store_true", help="show only high-confidence dead scripts")
    parser.add_argument("-e", "--explain", metavar="PATH", help="show all evidence for one script")
    parser.add_argument("-E", "--export-candidates", action="store_true", help="emit a reviewable Markdown checklist")
    parser.add_argument("-j", "--json", action="store_true", help="emit JSON")
    args = parser.parse_args(argv)

    repo = Path(args.repo).expanduser().resolve()
    roots = [Path(p) for p in args.paths] + [Path(p) for p in args.root]
    if not roots:
        roots = [Path()]
    scripts = discover_scripts(repo, roots)
    history_files = [Path(p).expanduser() for p in args.history]
    duplicates = analyze(repo, scripts, history_files)

    if args.explain:
        wanted = Path(args.explain)
        resolved = (repo / wanted).resolve() if not wanted.is_absolute() else wanted.resolve()
        matches = [s for s in scripts if s.path.resolve() == resolved or s.rel == wanted.as_posix()]
        if not matches:
            print(f"script not found among scanned roots: {args.explain}", file=sys.stderr)
            return 2
        print(explain(matches[0]))
    elif args.export_candidates:
        print(markdown_candidates(scripts), end="")
    elif args.json:
        print(json_report(scripts, duplicates))
    elif args.dead_only:
        dead = [s for s in scripts if s.classification == "HIGH CONFIDENCE DEAD"]
        print(f"HIGH CONFIDENCE DEAD ({len(dead)})")
        for script in dead:
            cause = script.imports_broken[0].display() if script.imports_broken else "broken dependency"
            print(f"  {script.rel}  {cause}; no indexed caller/runtime use")
    else:
        print(format_report(scripts, duplicates))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
