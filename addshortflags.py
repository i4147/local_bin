#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: addshortflags.py, a LibCST-based codemod CLI that adds,
rewrites, or strips one-letter short flag aliases on argparse, click and typer CLI
definitions across files and directories, with dry-run/check/diff/backup/parallel modes and
stdin/stdout piping support.

PURPOSE & SCOPE
- Single-file executable, shebang "#!/data/data/com.termux/files/usr/bin/env python",
  Python 3.11+, Linux and Termux/Android.
- Parses Python source with libcst (import libcst as cst) so formatting and comments are
  preserved; only flag definitions are touched. Depends on a sibling module dh for
  SKIP_DIRS (built-in directory exclusion patterns), imported as "from dh import SKIP_DIRS".
- Three transform modes: "add" (default; insert a short alias for long flags that lack one),
  "fresh" (strip existing shorts, then redesign new ones), "strip" (remove shorts, keep
  longs). Version constant __version__ = "0.3.0".

FUNCTIONAL REQUIREMENTS - CLI SURFACE
- argparse.ArgumentParser(prog="add_short_flags.py", RawDescriptionHelpFormatter),
  description explaining it adds/rewrites/strips one-letter short flag aliases for argparse,
  click and typer definitions, scanning files or directories, defaulting to the current
  directory. "--version" prints "%(prog)s {__version__}".
- Positional: paths nargs="*" metavar PATH (files or directories; default current dir).
- Options exactly: --path/-p (append, metavar PATH, extra paths); --backup/-b (store_true,
  backup before modifying); --backup-suffix/-S (default ".bak", metavar SUFFIX); --diff/-d
  (unified diff per change); --diff-context/-C (int, default 3, metavar N); --write/-w
  (modify in place); --force/-f (alias for --write); --dry-run/-n (never modify, overrides
  --write); --check/-c (CI mode: exit 1 if any file would change; implies dry-run);
  --fresh/-r; --strip/-s; --list/-l (print only paths that would change); --exclude/-e
  (append, metavar GLOB); --exclude-dir (append, metavar GLOB); --include/-I (append,
  metavar GLOB, default "*.py"); --ext/-E (append, metavar EXT, comma-separated extensions
  like "py,pyi" expanded to "*.py" style patterns); --frameworks (metavar LIST, default
  "argparse,click,typer", comma-separated); --jobs/-j (int, default 0 = CPU count,
  metavar N); --max-files (int, default 0 = unlimited, metavar N); --depth (int, default
  None = unlimited, metavar N); --quiet/-q; --verbose/-v; --ignore-errors/-i; --fail-fast;
  --stats/-t; --alias-strategy (choices first-letter/sequential/alphabetical, default
  first-letter, metavar STRATEGY); --require-short; --no-verify; --no-default-excludes;
  --follow-symlinks; --color (choices auto/always/never, default auto, metavar WHEN);
  --no-color; --stdin; --stdout; --report-json (metavar FILE, default None);
  --no-summary; --file-timeout (float, default 30.0, metavar SECONDS, hint only - stored
  in options but never enforced); --version.
- Validation via parser.error (exit 2): --quiet with --verbose; --jobs < 0; --file-timeout
  <= 0; --diff-context < 0; --max-files < 0; --depth < 0; empty --backup-suffix; --fresh
  with --strip; --force with --dry-run; --force with --check; empty or unknown
  --frameworks ("unknown framework(s): {names}"). --stdin additionally errors with paths or
  --path, --backup, --write/--apply/--force (message text mentions --apply verbatim even
  though no such flag exists), --list, --report-json, --stats, or when stdin is a tty.
  --stdout errors with --write/--apply/--force, --backup, --list, --report-json, or when
  the matched file count is not exactly 1.
- Mode resolution: fresh wins over strip, else add. Write intent: --force -> True;
  --dry-run or --check -> False; otherwise the value of --write. Colour: disabled by
  --no-color or --color=never, enabled otherwise.

FUNCTIONAL REQUIREMENTS - TRANSFORM SEMANTICS
- Option calls are cst.Call nodes whose callee name (Attribute attr or Name) is in
  OPTION_CALL_NAMES = {"add_argument", "option", "Option"}; "Option" alone marks a typer
  option call. A flag is a SimpleString argument whose evaluated value starts with "-".
  A short flag is exactly 2 chars: "-" plus an alphabetic.
- Framework detection: inspect top-level Import/ImportFrom statements; roots in
  SUPPORTED_FRAMEWORKS = {"argparse", "click", "typer"}. If no imports match (e.g. a piped
  snippet), fall back to idiom detection: Call add_argument -> argparse, option -> click,
  Option -> typer; Decorator option -> click, command -> typer. A file is processed only
  when detected frameworks intersect the requested --frameworks set.
- Flag inventory (_UsedFlagCollector, a cst.CSTVisitor over all option calls): collects
  every flag string; for each "--x" also records "--no-x" (argparse BooleanOptionalAction
  convention); for each short flag records both its lower- and upper-case forms so the
  picker never reuses a letter already bound case-insensitively.
- Short-flag picking (_pick_short_flag) over the letters of the long flag (leading dashes
  stripped, underscores replaced by "-"): strategy "first-letter" tries the first letter
  (lower then upper), then remaining letters in order; "sequential" walks every letter in
  order (lower then upper each); "alphabetical" takes the first free "-a".."-z", "-A".."-Z".
  Returns None when everything is taken.
- add mode (on each option call): find the long ("--") flag args; skip a long that already
  has a paired short (a short whose letter equals the long flag's first letter, compared
  case-insensitively after stripping dashes and mapping "_" to "-"); when the call already
  contains ANY short and --require-short is off, skip entirely; otherwise pick a free short
  and insert it as a new string argument immediately before the long flag's position,
  matching the original argument's quote character (single-char quotes only, default
  double), with an explicit trailing comma. Chosen shorts are added to the used set as the
  transform proceeds.
- strip/fresh modes: remove every short flag argument from option calls, but only when the
  call still has at least one long flag (never leave a call flagless); removed shorts are
  discarded from the used set and recorded; commas are fixed so remaining args stay valid.
  fresh then re-runs the add pass with the freed letters available. leave_Call always
  applies strip first, then add.
- typer synthesis (leave_Param, add mode only): when a function parameter's default or an
  Annotated[...] annotation slice contains a typer Option(...) call with no flag strings,
  synthesize a pair: long flag from the parameter name (strip leading/trailing "_", must
  start with a letter, "_" -> "-"), short flag via the picker; bool parameters (annotation
  exactly bool, Optional[bool], or Annotated[bool, ...]) get the combined spec
  "--name/--no-name". Both strings are inserted after the Option call's existing
  positional args (before the first keyword/star arg), preserving commas; the annotation
  Subscript slice is rebuilt in place. Counts as 2 additions.
- Post-transform verification (_verify_transform, skipped with --no-verify): the result
  must re-parse; no previously declared flag may disappear (fresh/strip: no long flag may
  disappear; strip additionally allows no new short flags); in add mode every new flag must
  be a short, or a "--x/--no-x" pair, or a long flag matching some parameter name of the
  transformed source. Violations raise ValueError with messages like "lost flags after
  transform: [...]", "lost long flags: [...]", "unexpected new short flags: [...]",
  "unexpected new flag: '...'".

FUNCTIONAL REQUIREMENTS - FILE PROCESSING AND OUTPUT
- process_source(source, path, opts): parse (libcst ParserSyntaxError -> status "error",
  error "libcst: {exc}"); skip frameworks not requested (status "unchanged"); run the
  collector then the transformer (unexpected exceptions -> "transform: {exc}"); identical
  code -> "unchanged"; verify failures -> "verify: {exc}"; compute a unified diff
  (fromfile "a/{path}", tofile "b/{path}", context opts.diff_context) when --diff.
  Without --write return status "would_change"; with --write optionally copy2 the file to
  path + backup_suffix first, then rewrite it with plain open(path, "w", encoding="utf-8"),
  returning "changed" (write failures -> "write: {exc}").
- Discovery: os.walk (sorted dirnames/filenames), honoring --include globs on file names
  (default "*.py"), --exclude on file names and full paths, --exclude-dir on directory
  names and full paths, built-in SKIP_DIRS unless --no-default-excludes, --depth by
  counting os.sep in the relative path, symlinked dirs only with --follow-symlinks, and
  self-exclusion by absolute path. Explicit file arguments must match includes/excludes;
  missing paths warn "[warning] path does not exist: {path}" on stderr; results deduped by
  absolute path. --max-files truncates with an "[info] limiting to N of M matching
  file(s)" stderr note; zero files prints "No matching Python files found." and exits 0.
- Per-file reporting to stderr with badges: "[error]" red + message; "[=]" dim for
  unchanged and "[.]" dim for skipped (verbose only); --list prints just the path to
  stdout; --diff writes the diff text to stdout; otherwise "[dry-run]" yellow or
  "[updated]" green followed by the path and a delta label ("+added", "-removed", or
  "+added/-removed"). Colour is disabled when opts.color is off, NO_COLOR is set, or the
  stream is not a tty (ANSI_COLORS: green 32, yellow 33, red 31, cyan 36, dim 2).
- Execution: workers = --jobs when > 0 else os.cpu_count() or 1; sequential loop when
  workers <= 1 or a single file, otherwise concurrent.futures.ProcessPoolExecutor with
  as_completed (future exceptions become per-file errors); --fail-fast stops at the first
  error (cancelling pending futures in parallel mode); KeyboardInterrupt prints
  "Interrupted." and returns 130.
- Summary (stderr, suppressed by --quiet or --no-summary): "\nDone. {modified|would modify}
  {changed+would_change} file(s); {unchanged} unchanged; {errors} error(s)." --stats adds
  "Total aliases {added|pending}: {aliases}  removed: {removed}" and "Scanned {total}
  file(s) in {elapsed:.2f}s ({total/files:.1f} files/s)".
- --report-json writes a JSON object (indent=2, trailing newline) with keys version, mode,
  write, check, elapsed_seconds (round 3), stats{total, changed, would_change, unchanged,
  errors, skipped, aliases_added, aliases_removed}, and files[{path, status, added,
  removed, new_aliases, removed_aliases, error, elapsed_seconds (round 4)}]. Write failure
  prints "[error] could not write JSON report: {exc}" and exits 2 unless --ignore-errors.
- --stdin: read all of stdin, transform as path "<stdin>" with write forced off and output
  captured; on error print "[error] {error}" and return 2; on would-change write the
  transformed source to stdout (diff to stderr first when --diff) and return 1 under
  --check, else 0; unchanged echoes the original source and returns 0. --stdout behaves
  identically for the single matched file.
- Exit codes: 0 success/no changes; 1 --check with would-change files (or stdin/stdout
  would-change under --check); 2 argument errors, per-file errors (unless
  --ignore-errors), stdin/stdout read/transform errors, JSON report failures; 130 on
  KeyboardInterrupt.

PUBLIC INTERFACE (exact names and signatures)
- Constants: __version__ = "0.3.0"; DEFAULT_INCLUDES = ("*.py",); DEFAULT_BACKUP_SUFFIX =
  ".bak"; DEFAULT_FILE_TIMEOUT = 30.0; DEFAULT_DIFF_CONTEXT = 3; SUPPORTED_FRAMEWORKS;
  OPTION_CALL_NAMES; ALIAS_STRATEGIES = ("first-letter", "sequential", "alphabetical");
  TRANSFORM_MODES = ("add", "fresh", "strip"); ANSI_COLORS.
- Dataclasses: ScanOptions (frozen; fields write=False, backup=False, backup_suffix,
  diff=False, diff_context, list_only=False, check=False, quiet=False, verbose=False,
  ignore_errors=False, fail_fast=False, alias_strategy="first-letter", require_short=False,
  color=True, file_timeout, no_verify=False, mode="add", frameworks=SUPPORTED_FRAMEWORKS);
  FileResult (path: str, status: str, added=0, removed=0, diff_text="", error="",
  elapsed=0.0, new_aliases=list, removed_aliases=list, output_source=""); AggregateStats
  (total, changed, would_change, unchanged, errors, skipped, aliases, removed, elapsed).
- CST helpers: _call_name(node: cst.Call) -> str | None; _is_option_call(node: cst.Call)
  -> bool; _is_typer_option_call(node: cst.Call) -> bool; _flag_string_value(expr:
  cst.BaseExpression) -> str | None; _is_short_flag(flag: str) -> bool;
  _flag_pair_matches_short(long_flag: str, short_flag: str, long_name: str) -> bool;
  _detect_frameworks_from_module(module: cst.Module) -> set[str]; _pick_short_flag(
  long_flag: str, used: set[str], strategy: str = "first-letter") -> str | None;
  _param_name_to_long_flag(param_name: str) -> str | None; _subscript_slice_nodes(sub:
  cst.Subscript) -> list[cst.BaseExpression]; _is_bool_annotation(param: cst.Param) ->
  bool; _make_comma() -> cst.Comma.
- Analysis/verification: _detect_frameworks(source: str) -> set[str];
  _uses_supported_cli(source: str) -> bool (defined twice with identical bodies - one
  definition suffices); _extract_declared_flags(source: str) -> set[str];
  _extract_param_names(source: str) -> set[str]; _verify_transform(original_src: str,
  transformed_src: str, mode: str = "add") -> None.
- Classes: _UsedFlagCollector(cst.CSTVisitor) with flags: set[str] and visit_Call;
  _ShortFlagTransformer(cst.CSTTransformer) with __init__(self, used_flags: set[str],
  strategy: str = "first-letter", require_short: bool = False, mode: str = "add"),
  counters added/removed, lists new_aliases/removed_aliases, helpers _flag_args(node),
  _fix_commas(args) (staticmethod), _add_shorts(node), _strip_shorts(node), leave_Call,
  _find_flagless_typer_option(param), leave_Param.
- Processing/discovery/reporting: process_source(source: str, path: str, opts: ScanOptions,
  *, capture_output: bool = False, start: float | None = None) -> FileResult;
  process_file(path: str, opts: ScanOptions) -> FileResult; _matches_any(name, patterns)
  -> bool; iter_python_files(root, includes, excludes, *, exclude_dirs=(), self_path=None,
  use_default_excludes=True, follow_symlinks=False, max_depth=None) -> Iterator[str];
  iter_input_paths(paths, includes, excludes, *, exclude_dirs=(), self_path=None,
  use_default_excludes=True, follow_symlinks=False, max_depth=None, warn=True) ->
  Iterator[str]; _colorize(text: str, color: str, *, enabled: bool, stream: Any =
  sys.stderr) -> str; _delta_label(added: int, removed: int) -> str; report_result(result:
  FileResult, opts: ScanOptions) -> None.
- Drivers/entry: build_parser() -> argparse.ArgumentParser; _run_sequential(files:
  list[str], opts: ScanOptions) -> list[FileResult]; _run_parallel(files: list[str], opts:
  ScanOptions, workers: int) -> list[FileResult]; _aggregate(results: list[FileResult],
  elapsed: float) -> AggregateStats; _write_json_report(report_path: str, results:
  list[FileResult], stats: AggregateStats, opts: ScanOptions) -> None; _expand_exts(
  ext_args: list[str]) -> list[str]; main(argv: list[str] | None = None) -> int; __main__
  guard raises SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- Stdlib: argparse, dataclasses, difflib, fnmatch, json, os, shutil, sys, time, typing
  (Any, Iterator). Third-party: libcst (required, hard dependency), dh (SKIP_DIRS).
- Single-pass design: parse once, reuse the tree for framework detection, flag inventory
  and transformation; the transformer mutates a shared used-flags set so picks are unique
  within a file. Timings use time.monotonic().
- File status values: "changed", "would_change", "unchanged", "error", "skipped";
  AggregateStats counts each bucket and sums added/removed aliases over changed and
  would_change results.
- Parallelism uses ProcessPoolExecutor (lazy import inside _run_parallel); ScanOptions is
  frozen so it pickles safely.

EDGE CASES & ERROR HANDLING
- Unparsable source (libcst or verification) never becomes a file write: the result is an
  error status with the reason prefixed "libcst: ", "transform: ", "verify: " or
  "write: ".
- Files that use none of the requested frameworks are silently unchanged (reported only
  in verbose mode).
- A short flag is never removed if that would leave an option call without any long flag
  (argparse requires at least one option string).
- The tool never processes its own file (self_path exclusion by absolute path).
- --dry-run and --check force write off regardless of --write; --force cannot be combined
  with either.
- Keyboard interrupt during parallel execution shuts the executor down with
  cancel_futures and exits 130.

NON-FUNCTIONAL
- Determinism: directory entries walked in sorted order; alias picks depend only on the
  used-flag set built in a deterministic visit order.
- Safety: writes are plain utf-8 rewrites (not atomic) but optional copy2 backups and a
  default dry-run posture (--write is opt-in); post-transform verification re-parses and
  audits flags unless --no-verify.
- Performance: per-file processing parallelized with ProcessPoolExecutor; single file or
  jobs <= 1 runs inline; --max-files caps work; elapsed times reported per file and in
  aggregate.
- Portability: pure Python plus libcst; no shell-outs; Termux shebang; NO_COLOR and tty
  detection honoured for colour."""

from __future__ import annotations
import argparse
import dataclasses
import difflib
import fnmatch
import json
import os
import shutil
import sys
import time
from typing import Any, Iterator

from dh import SKIP_DIRS
import libcst as cst


__version__: str = "0.3.0"
DEFAULT_INCLUDES: tuple[str, ...] = ("*.py",)
DEFAULT_BACKUP_SUFFIX: str = ".bak"
DEFAULT_FILE_TIMEOUT: float = 30.0
DEFAULT_DIFF_CONTEXT: int = 3
SUPPORTED_FRAMEWORKS: frozenset[str] = frozenset({"argparse", "click", "typer"})
OPTION_CALL_NAMES: frozenset[str] = frozenset({"add_argument", "option", "Option"})
ALIAS_STRATEGIES: tuple[str, ...] = ("first-letter", "sequential", "alphabetical")
TRANSFORM_MODES: tuple[str, ...] = ("add", "fresh", "strip")
ANSI_COLORS: dict[str, str] = {"green": "32", "yellow": "33", "red": "31", "cyan": "36", "dim": "2"}


# --------------------------------------------------------------------------- #
# Dataclasses
# --------------------------------------------------------------------------- #


@dataclasses.dataclass(frozen=True)
class ScanOptions:
    write: bool = False
    backup: bool = False
    backup_suffix: str = DEFAULT_BACKUP_SUFFIX
    diff: bool = False
    diff_context: int = DEFAULT_DIFF_CONTEXT
    list_only: bool = False
    check: bool = False
    quiet: bool = False
    verbose: bool = False
    ignore_errors: bool = False
    fail_fast: bool = False
    alias_strategy: str = "first-letter"
    require_short: bool = False
    color: bool = True
    file_timeout: float = DEFAULT_FILE_TIMEOUT
    no_verify: bool = False
    mode: str = "add"  # "add" | "fresh" | "strip"
    frameworks: frozenset[str] = SUPPORTED_FRAMEWORKS


@dataclasses.dataclass
class FileResult:
    path: str
    status: str
    added: int = 0
    removed: int = 0
    diff_text: str = ""
    error: str = ""
    elapsed: float = 0.0
    new_aliases: list[str] = dataclasses.field(default_factory=list)
    removed_aliases: list[str] = dataclasses.field(default_factory=list)
    output_source: str = ""


@dataclasses.dataclass
class AggregateStats:
    total: int = 0
    changed: int = 0
    would_change: int = 0
    unchanged: int = 0
    errors: int = 0
    skipped: int = 0
    aliases: int = 0
    removed: int = 0
    elapsed: float = 0.0


# --------------------------------------------------------------------------- #
# Low-level helpers
# --------------------------------------------------------------------------- #


def _call_name(node: cst.Call) -> str | None:
    func = node.func
    if isinstance(func, cst.Attribute):
        return func.attr.value
    if isinstance(func, cst.Name):
        return func.value
    return None


def _is_option_call(node: cst.Call) -> bool:
    return _call_name(node) in OPTION_CALL_NAMES


def _is_typer_option_call(node: cst.Call) -> bool:
    return _call_name(node) == "Option"


# -----------------------

# ---- replacement for _flag_string_value and _is_short_flag ---------------


def _flag_string_value(expr: cst.BaseExpression) -> str | None:
    """Return the flag string if `expr` is a string literal starting with `-`."""
    if isinstance(expr, cst.SimpleString):
        val = expr.evaluated_value
        if isinstance(val, str) and val.startswith("-"):
            return val
    return None


def _is_short_flag(flag: str) -> bool:
    return len(flag) == 2 and flag[0] == "-" and flag[1].isalpha()


def _flag_pair_matches_short(long_flag: str, short_flag: str, long_name: str) -> bool:
    """True when `short_flag` is a conventional alias for `long_flag`."""
    cleaned = long_flag.lstrip("-").replace("_", "-").lower()
    if _is_short_flag(short_flag):
        return short_flag[1].lower() == (cleaned[:1] or "")
    return False


# ---- replacement for _detect_frameworks ---------------------------------


def _detect_frameworks_from_module(module: cst.Module) -> set[str]:
    found: set[str] = set()
    for stmt in module.body:
        if isinstance(stmt, cst.Import):
            for alias in stmt.names:
                if isinstance(alias, cst.ImportAlias):
                    root = alias.name.value.split(".", 1)[0]
                    if root in SUPPORTED_FRAMEWORKS:
                        found.add(root)
        elif isinstance(stmt, cst.ImportFrom) and stmt.module is not None:
            root = stmt.module.value.split(".", 1)[0]
            if root in SUPPORTED_FRAMEWORKS:
                found.add(root)
    if found:
        return found

    # Fallback: a bare snippet (e.g. piped through --stdin) without imports.
    # Recognise the idioms of each framework.
    class _FrameworkHint(cst.CSTVisitor):
        def __init__(self) -> None:
            self.hits: set[str] = set()

        def visit_Call(self, node: cst.Call) -> None:
            name = _call_name(node)
            if name == "add_argument":
                self.hits.add("argparse")
            elif name == "option":
                self.hits.add("click")
            elif name == "Option":
                self.hits.add("typer")

        def visit_Decorator(self, node: cst.Decorator) -> None:
            dec = node.decorator
            if isinstance(dec, cst.Call):
                name = _call_name(dec)
                if name == "option":
                    self.hits.add("click")
                elif name == "command":
                    self.hits.add("typer")

    hint = _FrameworkHint()
    module.visit(hint)
    return hint.hits


def _uses_supported_cli(source: str) -> bool:
    return bool(_detect_frameworks(source))


# ---- replacement for _UsedFlagCollector ---------------------------------


class _UsedFlagCollector(cst.CSTVisitor):
    """Collect every short/long flag string used anywhere in option calls."""

    def __init__(self) -> None:
        self.flags: set[str] = set()

    def visit_Call(self, node: cst.Call) -> None:
        if not _is_option_call(node):
            return
        for arg in node.args:
            flag = _flag_string_value(arg.value)
            if flag is None:
                continue
            self.flags.add(flag)
            # argparse.BooleanOptionalAction auto-registers --no-<name>
            if flag.startswith("--"):
                self.flags.add("--no-" + flag[2:])
            # click exposes -X/--xxx pairs; the short is already captured,
            # but its long partner may share the same char; mark the pair
            # so _pick_short_flag doesn't reuse the letter.
            if _is_short_flag(flag):
                self.flags.add(flag.upper())
                self.flags.add(flag.lower())


# ---- replacement for _add_shorts inside _ShortFlagTransformer -----------


# -----------------------


def _pick_short_flag(long_flag: str, used: set[str], strategy: str = "first-letter") -> str | None:
    cleaned = long_flag.lstrip("-").replace("_", "-")
    letters = [ch for ch in cleaned if ch.isalpha()]
    if strategy == "alphabetical":
        for ch in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ":
            candidate = f"-{ch}"
            if candidate not in used:
                return candidate
        return None
    if strategy == "sequential":
        for ch in letters:
            for variant in (ch.lower(), ch.upper()):
                candidate = f"-{variant}"
                if candidate not in used:
                    return candidate
        return None
    # "first-letter"
    if letters:
        first = letters[0]
        for variant in (first.lower(), first.upper()):
            candidate = f"-{variant}"
            if candidate not in used:
                return candidate
    for ch in letters[1:]:
        for variant in (ch.lower(), ch.upper()):
            candidate = f"-{variant}"
            if candidate not in used:
                return candidate
    return None


def _param_name_to_long_flag(param_name: str) -> str | None:
    stripped = param_name.strip("_")
    if not stripped or not stripped[0].isalpha():
        return None
    return "--" + stripped.replace("_", "-")


def _subscript_slice_nodes(sub: cst.Subscript) -> list[cst.BaseExpression]:
    items: list[cst.BaseExpression] = []
    for elem in sub.slice:
        if isinstance(elem.slice, cst.Index):
            items.append(elem.slice.value)
    return items


def _is_bool_annotation(param: cst.Param) -> bool:
    """Only report True for `bool`, `Optional[bool]`, `Annotated[bool, ...]`."""
    if param.annotation is None:
        return False
    ann: cst.BaseExpression = param.annotation.annotation
    if isinstance(ann, cst.Subscript) and isinstance(ann.value, cst.Name) and ann.value.value == "Annotated":
        args = _subscript_slice_nodes(ann)
        if not args:
            return False
        ann = args[0]
    if isinstance(ann, cst.Name):
        return ann.value == "bool"
    if isinstance(ann, cst.Subscript) and isinstance(ann.value, cst.Name) and ann.value.value in ("Optional", "Union"):
        inner = _subscript_slice_nodes(ann)
        if len(inner) == 1 and isinstance(inner[0], cst.Name):
            return inner[0].value == "bool"
    return False


def _make_comma() -> cst.Comma:
    """Explicit comma so inserted args always get one."""
    return cst.Comma(whitespace_after=cst.SimpleWhitespace(" "))


# --------------------------------------------------------------------------- #
# CST visitors
# --------------------------------------------------------------------------- #


class _ShortFlagTransformer(cst.CSTTransformer):
    def __init__(
        self, used_flags: set[str], strategy: str = "first-letter", require_short: bool = False, mode: str = "add"
    ) -> None:
        self._used = used_flags
        self._strategy = strategy
        self._require_short = require_short
        self._mode = mode
        self.added = 0
        self.removed = 0
        self.new_aliases: list[str] = []
        self.removed_aliases: list[str] = []

    # ---- helpers -------------------------------------------------------- #

    def _flag_args(self, node: cst.Call) -> list[tuple[int, cst.Arg, str]]:
        out: list[tuple[int, cst.Arg, str]] = []
        for idx, arg in enumerate(node.args):
            flag = _flag_string_value(arg.value)
            if flag is not None:
                out.append((idx, arg, flag))
        return out

    @staticmethod
    def _fix_commas(args: list[cst.Arg]) -> list[cst.Arg]:
        result = list(args)
        for i in range(len(result) - 1):
            if result[i].comma is None:
                result[i] = result[i].with_changes(comma=_make_comma())
        return result

    def _add_shorts(self, node: cst.Call) -> cst.Call:
        if self._mode == "strip":
            return node

        flag_args = self._flag_args(node)  # (idx, arg, flag)
        if not flag_args:
            return node

        # Group flags per *declaration*. For click/argparse each flag string is
        # its own positional arg; the pair (-x, --exclude) lives in two slots.
        # We treat "one long flag = one option" and look for a paired short
        # immediately preceding it.
        longs = [(i, f) for i, _, f in flag_args if f.startswith("--")]
        shorts = {f for _, _, f in flag_args if not f.startswith("--")}

        if not longs:
            return node

        # Decide which long flags still need a short.
        #
        #   add     -> only add if the *whole call* has no short yet
        #              (matches the original, conservative behaviour)
        #   fresh   -> strip shorts first (handled by _strip_shorts), then add
        #   require_short -> add even if the call has a short, but skip longs
        #                    that already have their own paired short
        to_add: list[tuple[int, str]] = []
        for idx, long_flag in longs:
            # Does this long already have a matching short right next to it?
            paired = any(_flag_pair_matches_short(long_flag, s, long_flag) for s in shorts)
            if paired:
                continue
            if shorts and not self._require_short:
                # Original behaviour: don't touch calls that already have ANY short.
                continue
            to_add.append((idx, long_flag))

        if not to_add:
            return node

        new_args = list(node.args)
        insertions: list[tuple[int, cst.Arg]] = []

        for idx, long_flag in to_add:
            short = _pick_short_flag(long_flag, self._used, self._strategy)
            if short is None:
                continue
            self._used.add(short)
            self.new_aliases.append(short)

            orig_arg = node.args[idx]
            quote = '"'
            if isinstance(orig_arg.value, cst.SimpleString):
                q = orig_arg.value.quote
                if len(q) == 1:
                    quote = q

            new_arg = cst.Arg(
                value=cst.SimpleString(f"{quote}{short}{quote}"),
                comma=_make_comma(),
                whitespace_after_arg=orig_arg.whitespace_after_arg,
            )
            insertions.append((idx, new_arg))
            self.added += 1

        for idx, new_arg in sorted(insertions, key=lambda item: item[0], reverse=True):
            new_args.insert(idx, new_arg)

        return node.with_changes(args=new_args)

    # ---- strip / fresh -------------------------------------------------- #

    def _strip_shorts(self, node: cst.Call) -> cst.Call:
        if self._mode == "add":
            return node
        flags = self._flag_args(node)
        long_count = sum(1 for _, _, f in flags if f.startswith("--"))
        short_indices = [idx for idx, _, f in flags if not f.startswith("--")]
        if not short_indices or long_count == 0:
            # Don't leave a call with zero flags (invalid for argparse).
            return node
        drop = set(short_indices)
        for idx in short_indices:
            flag = _flag_string_value(node.args[idx].value)
            if flag:
                self._used.discard(flag)
                self.removed_aliases.append(flag)
                self.removed += 1
        new_args = [arg for idx, arg in enumerate(node.args) if idx not in drop]
        new_args = self._fix_commas(new_args)
        return node.with_changes(args=new_args)

    # ---- public visitor hooks ------------------------------------------ #

    def leave_Call(self, original_node: cst.Call, updated_node: cst.Call) -> cst.BaseExpression:
        if not _is_option_call(updated_node):
            return updated_node
        node = self._strip_shorts(updated_node)
        return self._add_shorts(node)

    def _find_flagless_typer_option(self, param: cst.Param) -> cst.Call | None:
        default = param.default
        if isinstance(default, cst.Call) and _is_typer_option_call(default):
            if not any(_flag_string_value(arg.value) is not None for arg in default.args):
                return default
        if param.annotation is not None:
            ann = param.annotation.annotation
            if isinstance(ann, cst.Subscript) and isinstance(ann.value, cst.Name) and ann.value.value == "Annotated":
                for sub_node in _subscript_slice_nodes(ann):
                    if isinstance(sub_node, cst.Call) and _is_typer_option_call(sub_node):
                        if not any(_flag_string_value(arg.value) is not None for arg in sub_node.args):
                            return sub_node
        return None

    def leave_Param(self, original_node: cst.Param, updated_node: cst.Param) -> cst.Param:
        # Only synthesize long+short pairs in plain "add" mode; in fresh/strip
        # the user explicitly wants to operate on existing flags only.
        if self._mode != "add":
            return updated_node
        opt_call = self._find_flagless_typer_option(updated_node)
        if opt_call is None:
            return updated_node
        long_flag = _param_name_to_long_flag(updated_node.name.value)
        if long_flag is None:
            return updated_node
        short_flag = _pick_short_flag(long_flag, self._used, self._strategy)
        if short_flag is None:
            return updated_node
        self._used.add(short_flag)
        self._used.add(long_flag)
        if _is_bool_annotation(updated_node):
            long_spec = f"{long_flag}/--no-{long_flag[2:]}"
        else:
            long_spec = long_flag
        args_list = list(opt_call.args)
        pos_count = 0
        for arg in args_list:
            if arg.keyword is not None or arg.star:
                break
            pos_count += 1
        if pos_count > 0 and args_list[pos_count - 1].comma is None:
            args_list[pos_count - 1] = args_list[pos_count - 1].with_changes(comma=_make_comma())
        short_arg = cst.Arg(value=cst.SimpleString(f'"{short_flag}"'), comma=_make_comma())
        long_arg = cst.Arg(
            value=cst.SimpleString(f'"{long_spec}"'), comma=_make_comma() if pos_count < len(args_list) else None
        )
        args_list[pos_count:pos_count] = [short_arg, long_arg]
        self.added += 2
        new_opt_call = opt_call.with_changes(args=args_list)
        if updated_node.default is opt_call:
            return updated_node.with_changes(default=new_opt_call)
        if updated_node.annotation is not None and isinstance(updated_node.annotation.annotation, cst.Subscript):
            outer_sub = updated_node.annotation.annotation
            new_slice = [
                (
                    elem.with_changes(slice=cst.Index(value=new_opt_call))
                    if isinstance(elem.slice, cst.Index) and elem.slice.value is opt_call
                    else elem
                )
                for elem in outer_sub.slice
            ]
            new_outer_sub = outer_sub.with_changes(slice=new_slice)
            return updated_node.with_changes(annotation=updated_node.annotation.with_changes(annotation=new_outer_sub))
        return updated_node


# --------------------------------------------------------------------------- #
# Framework detection
# --------------------------------------------------------------------------- #


def _detect_frameworks(source: str) -> set[str]:
    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError:
        return set()
    return _detect_frameworks_from_module(module)


def _uses_supported_cli(source: str) -> bool:
    return bool(_detect_frameworks(source))


# --------------------------------------------------------------------------- #
# Flag extraction / verification
# --------------------------------------------------------------------------- #


def _extract_declared_flags(source: str) -> set[str]:
    try:
        mod = cst.parse_module(source)
    except cst.ParserSyntaxError:
        return set()
    collector = _UsedFlagCollector()
    mod.visit(collector)
    return collector.flags


def _extract_param_names(source: str) -> set[str]:
    try:
        mod = cst.parse_module(source)
    except cst.ParserSyntaxError:
        return set()
    names: set[str] = set()

    class ParamVisitor(cst.CSTVisitor):
        def visit_Param(self, node: cst.Param) -> None:
            names.add(node.name.value)

    mod.visit(ParamVisitor())
    return names


def _verify_transform(original_src: str, transformed_src: str, mode: str = "add") -> None:
    cst.parse_module(transformed_src)
    orig_flags = _extract_declared_flags(original_src)
    new_flags = _extract_declared_flags(transformed_src)

    if mode == "add":
        lost = orig_flags - new_flags
        if lost:
            msg = f"lost flags after transform: {sorted(lost)}"
            raise ValueError(msg)
    elif mode in ("fresh", "strip"):
        orig_longs = {f for f in orig_flags if f.startswith("--")}
        new_longs = {f for f in new_flags if f.startswith("--")}
        lost_longs = orig_longs - new_longs
        if lost_longs:
            msg = f"lost long flags: {sorted(lost_longs)}"
            raise ValueError(msg)
        if mode == "strip":
            orig_shorts = {f for f in orig_flags if not f.startswith("--")}
            new_shorts = {f for f in new_flags if not f.startswith("--")}
            spurious = new_shorts - orig_shorts
            if spurious:
                msg = f"unexpected new short flags: {sorted(spurious)}"
                raise ValueError(msg)

    if mode == "add":
        added_flags = new_flags - orig_flags
        if added_flags:
            param_longs = {_param_name_to_long_flag(p) for p in _extract_param_names(transformed_src)} - {None}
            for flag in sorted(added_flags):
                if _is_short_flag(flag):
                    continue
                head, sep, tail = flag.partition("/")
                if sep and tail != f"--no-{head[2:]}":
                    msg = f"unexpected new flag: {flag!r}"
                    raise ValueError(msg)
                if head.startswith("--") and head in param_longs:
                    continue
                msg = f"unexpected new flag: {flag!r}"
                raise ValueError(msg)


# --------------------------------------------------------------------------- #
# Core processing
# --------------------------------------------------------------------------- #


def process_source(
    source: str, path: str, opts: ScanOptions, *, capture_output: bool = False, start: float | None = None
) -> FileResult:
    if start is None:
        start = time.monotonic()

    # Parse once; reuse the tree for framework detection.
    try:
        tree = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        return FileResult(path=path, status="error", error=f"libcst: {exc}", elapsed=time.monotonic() - start)

    detected = _detect_frameworks_from_module(tree)
    if not detected & opts.frameworks:
        return FileResult(path=path, status="unchanged", elapsed=time.monotonic() - start)

    collector = _UsedFlagCollector()
    tree.visit(collector)
    transformer = _ShortFlagTransformer(
        used_flags=set(collector.flags), strategy=opts.alias_strategy, require_short=opts.require_short, mode=opts.mode
    )
    try:
        updated_tree = tree.visit(transformer)
    except Exception as exc:
        return FileResult(path=path, status="error", error=f"transform: {exc}", elapsed=time.monotonic() - start)

    updated_source = updated_tree.code
    if updated_source == source:
        return FileResult(path=path, status="unchanged", elapsed=time.monotonic() - start)

    if not opts.no_verify:
        try:
            _verify_transform(source, updated_source, mode=opts.mode)
        except Exception as exc:
            return FileResult(path=path, status="error", error=f"verify: {exc}", elapsed=time.monotonic() - start)

    diff_text = ""
    if opts.diff:
        diff_text = "".join(
            difflib.unified_diff(
                source.splitlines(keepends=True),
                updated_source.splitlines(keepends=True),
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
                n=opts.diff_context,
            )
        )
    captured = updated_source if capture_output else ""
    if not opts.write:
        return FileResult(
            path=path,
            status="would_change",
            added=transformer.added,
            removed=transformer.removed,
            diff_text=diff_text,
            elapsed=time.monotonic() - start,
            new_aliases=list(transformer.new_aliases),
            removed_aliases=list(transformer.removed_aliases),
            output_source=captured,
        )
    try:
        if opts.backup:
            shutil.copy2(path, path + opts.backup_suffix)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(updated_source)
    except OSError as exc:
        return FileResult(path=path, status="error", error=f"write: {exc}", elapsed=time.monotonic() - start)
    return FileResult(
        path=path,
        status="changed",
        added=transformer.added,
        removed=transformer.removed,
        diff_text=diff_text,
        elapsed=time.monotonic() - start,
        new_aliases=list(transformer.new_aliases),
        removed_aliases=list(transformer.removed_aliases),
        output_source=captured,
    )


def process_file(path: str, opts: ScanOptions) -> FileResult:
    start = time.monotonic()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            source = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        return FileResult(path=path, status="error", error=str(exc), elapsed=time.monotonic() - start)
    return process_source(source, path, opts, start=start)


# --------------------------------------------------------------------------- #
# File discovery
# --------------------------------------------------------------------------- #


def _matches_any(name: str, patterns: list[str] | tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(name, pat) for pat in patterns)


def iter_python_files(
    root: str,
    includes: list[str] | tuple[str, ...],
    excludes: list[str] | tuple[str, ...],
    *,
    exclude_dirs: list[str] | tuple[str, ...] = (),
    self_path: str | None = None,
    use_default_excludes: bool = True,
    follow_symlinks: bool = False,
    max_depth: int | None = None,
) -> Iterator[str]:
    abs_self = os.path.abspath(self_path) if self_path else None
    default_ex = SKIP_DIRS if use_default_excludes else ()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=follow_symlinks):
        if max_depth is not None:
            rel = os.path.relpath(dirpath, root)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            if depth > max_depth:
                dirnames[:] = []
                continue
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            full_d = os.path.join(dirpath, d)
            if _matches_any(d, default_ex):
                continue
            if _matches_any(d, exclude_dirs) or _matches_any(full_d, exclude_dirs):
                continue
            if _matches_any(d, excludes) or _matches_any(full_d, excludes):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            if not _matches_any(fname, includes):
                continue
            full_path = os.path.join(dirpath, fname)
            if abs_self and os.path.abspath(full_path) == abs_self:
                continue
            if _matches_any(fname, excludes) or _matches_any(full_path, excludes):
                continue
            yield full_path


def iter_input_paths(
    paths: list[str],
    includes: list[str] | tuple[str, ...],
    excludes: list[str] | tuple[str, ...],
    *,
    exclude_dirs: list[str] | tuple[str, ...] = (),
    self_path: str | None = None,
    use_default_excludes: bool = True,
    follow_symlinks: bool = False,
    max_depth: int | None = None,
    warn: bool = True,
) -> Iterator[str]:
    seen: set[str] = set()
    abs_self = os.path.abspath(self_path) if self_path else None
    for path in paths:
        if os.path.isfile(path):
            abs_path = os.path.abspath(path)
            if abs_self and abs_path == abs_self:
                continue
            fname = os.path.basename(path)
            if not _matches_any(fname, includes):
                continue
            if _matches_any(fname, excludes) or _matches_any(path, excludes):
                continue
            if abs_path not in seen:
                seen.add(abs_path)
                yield path
        elif os.path.isdir(path):
            for found in iter_python_files(
                path,
                includes,
                excludes,
                exclude_dirs=exclude_dirs,
                self_path=self_path,
                use_default_excludes=use_default_excludes,
                follow_symlinks=follow_symlinks,
                max_depth=max_depth,
            ):
                abs_f = os.path.abspath(found)
                if abs_f not in seen:
                    seen.add(abs_f)
                    yield found
        elif warn:
            print(f"[warning] path does not exist: {path}", file=sys.stderr)


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #


def _colorize(text: str, color: str, *, enabled: bool, stream: Any = sys.stderr) -> str:
    if not enabled or os.environ.get("NO_COLOR") or not getattr(stream, "isatty", lambda: False)():
        return text
    code = ANSI_COLORS.get(color, "0")
    return f"\x1b[{code}m{text}\x1b[0m"


def _delta_label(added: int, removed: int) -> str:
    if removed and added:
        return f"+{added}/-{removed}"
    if removed:
        return f"-{removed}"
    return f"+{added}"


def report_result(result: FileResult, opts: ScanOptions) -> None:
    use_color = opts.color and not opts.quiet
    status = result.status
    if status == "error":
        badge = _colorize("[error]", "red", enabled=use_color, stream=sys.stderr)
        print(f"{badge}     {result.path}: {result.error}", file=sys.stderr)
        return
    if status == "unchanged":
        if opts.verbose and not opts.quiet:
            badge = _colorize("[=]", "dim", enabled=use_color, stream=sys.stderr)
            print(f"{badge}         {result.path}", file=sys.stderr)
        return
    if status == "skipped":
        if opts.verbose and not opts.quiet:
            badge = _colorize("[.]", "dim", enabled=use_color, stream=sys.stderr)
            print(f"{badge}         {result.path}", file=sys.stderr)
        return
    if opts.list_only:
        print(result.path)
        return
    if opts.diff:
        sys.stdout.write(result.diff_text)
        sys.stdout.flush()
        return
    if opts.quiet:
        return
    delta = _delta_label(result.added, result.removed)
    if status == "would_change":
        badge = _colorize("[dry-run]", "yellow", enabled=use_color, stream=sys.stderr)
        print(f"{badge}   {result.path}  ({delta})", file=sys.stderr)
    elif status == "changed":
        badge = _colorize("[updated]", "green", enabled=use_color, stream=sys.stderr)
        print(f"{badge}   {result.path}  ({delta})", file=sys.stderr)


# --------------------------------------------------------------------------- #
# Argument parser
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="add_short_flags.py",
        description=(
            "Add, rewrite, or strip one-letter short flag aliases for argparse, click, "
            "and typer CLI definitions. Accepts one or more file or directory paths; "
            "if none are given, the current directory is scanned."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "paths", nargs="*", metavar="PATH", help="files or directories to scan (default: current directory)"
    )
    parser.add_argument(
        "--path", "-p", action="append", default=None, metavar="PATH", help="additional path to scan (repeatable)"
    )
    parser.add_argument("--backup", "-b", action="store_true", help="write a backup copy before modifying each file")
    parser.add_argument(
        "--backup-suffix",
        "-S",
        default=DEFAULT_BACKUP_SUFFIX,
        metavar="SUFFIX",
        help=f"suffix for backups (default: {DEFAULT_BACKUP_SUFFIX})",
    )
    parser.add_argument("--diff", "-d", action="store_true", help="print a unified diff for each proposed change")
    parser.add_argument(
        "--diff-context",
        "-C",
        type=int,
        default=DEFAULT_DIFF_CONTEXT,
        metavar="N",
        help=f"lines of context in unified diffs (default: {DEFAULT_DIFF_CONTEXT})",
    )
    parser.add_argument("--write", "-w", action="store_true", help="alias for --write (modify files in place)")
    parser.add_argument(
        "--force",
        "-f",
        action="store_true",
        help="apply changes by force (alias for --write; cannot combine with --dry-run/--check)",
    )
    parser.add_argument("--dry-run", "-n", action="store_true", help="never modify anything (overrides --write)")
    parser.add_argument(
        "--check", "-c", action="store_true", help="CI mode: exit 1 if any file would change; implies --dry-run"
    )
    parser.add_argument(
        "--fresh", "-r", action="store_true", help="rewrite short flags: strip existing shorts and redesign new ones"
    )
    parser.add_argument(
        "--strip", "-s", action="store_true", help="strip existing short flags (leave long flags intact)"
    )
    parser.add_argument("--list", "-l", action="store_true", help="print only the paths that would change")
    parser.add_argument(
        "--exclude",
        "-e",
        action="append",
        default=[],
        metavar="GLOB",
        help="exclude files/dirs matching GLOB (repeatable)",
    )
    parser.add_argument(
        "--exclude-dir",
        action="append",
        default=[],
        metavar="GLOB",
        help="exclude only directories matching GLOB (repeatable)",
    )
    parser.add_argument(
        "--include",
        "-I",
        action="append",
        default=[],
        metavar="GLOB",
        help="include only file names matching GLOB (default: *.py)",
    )
    parser.add_argument(
        "--ext",
        "-E",
        action="append",
        default=[],
        metavar="EXT",
        help="include file extensions, comma-separated (e.g. py,pyi or .py,.pyi)",
    )
    parser.add_argument(
        "--frameworks",
        default=",".join(sorted(SUPPORTED_FRAMEWORKS)),
        metavar="LIST",
        help=f"comma-separated frameworks to process (default: {','.join(sorted(SUPPORTED_FRAMEWORKS))})",
    )
    parser.add_argument(
        "--jobs", "-j", type=int, default=0, metavar="N", help="number of parallel workers (default: CPU count)"
    )
    parser.add_argument("--max-files", type=int, default=0, metavar="N", help="process at most N files (0 = no limit)")
    parser.add_argument(
        "--depth", type=int, default=None, metavar="N", help="maximum directory recursion depth (default: unlimited)"
    )
    parser.add_argument("--quiet", "-q", action="store_true", help="suppress non-error output")
    parser.add_argument("--verbose", "-v", action="store_true", help="also report unchanged and skipped files")
    parser.add_argument("--ignore-errors", "-i", action="store_true", help="don't exit non-zero on per-file errors")
    parser.add_argument("--fail-fast", action="store_true", help="stop after the first per-file error")
    parser.add_argument("--stats", "-t", action="store_true", help="print aggregate statistics at the end")
    parser.add_argument(
        "--alias-strategy",
        choices=ALIAS_STRATEGIES,
        default="first-letter",
        metavar="STRATEGY",
        help="how to pick aliases: first-letter (default), sequential, or alphabetical",
    )
    parser.add_argument(
        "--require-short",
        action="store_true",
        help="add a short flag for every long flag even if the call already has one",
    )
    parser.add_argument("--no-verify", action="store_true", help="skip post-transform verification")
    parser.add_argument("--no-default-excludes", action="store_true", help="do not apply built-in exclude patterns")
    parser.add_argument("--follow-symlinks", action="store_true", help="follow symlinked directories during the scan")
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        metavar="WHEN",
        help="colorize output (auto|always|never; default: auto)",
    )
    parser.add_argument("--no-color", action="store_true", help="shortcut for --color=never")
    parser.add_argument(
        "--stdin",
        action="store_true",
        help="read a single source from stdin and print the transformed result to stdout",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="with exactly one matching input file, print the transformed result to stdout",
    )
    parser.add_argument(
        "--report-json", metavar="FILE", default=None, help="write machine-readable JSON results to FILE"
    )
    parser.add_argument("--no-summary", action="store_true", help="suppress the final summary line")
    parser.add_argument(
        "--file-timeout",
        type=float,
        default=DEFAULT_FILE_TIMEOUT,
        metavar="SECONDS",
        help=f"per-file processing timeout hint (default: {DEFAULT_FILE_TIMEOUT})",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


# --------------------------------------------------------------------------- #
# Execution drivers
# --------------------------------------------------------------------------- #


def _run_sequential(files: list[str], opts: ScanOptions) -> list[FileResult]:
    results: list[FileResult] = []
    for path in files:
        res = process_file(path, opts)
        results.append(res)
        report_result(res, opts)
        if res.status == "error" and opts.fail_fast:
            break
    return results


def _run_parallel(files: list[str], opts: ScanOptions, workers: int) -> list[FileResult]:
    from concurrent.futures import ProcessPoolExecutor, as_completed

    results: list[FileResult] = []
    executor = ProcessPoolExecutor(max_workers=workers)
    try:
        futures = {executor.submit(process_file, path, opts): path for path in files}
        try:
            for fut in as_completed(futures):
                try:
                    res = fut.result()
                except Exception as exc:
                    res = FileResult(path=futures[fut], status="error", error=str(exc))
                results.append(res)
                report_result(res, opts)
                if res.status == "error" and opts.fail_fast:
                    for pending in futures:
                        pending.cancel()
                    break
        finally:
            executor.shutdown(wait=True)
    except KeyboardInterrupt:
        executor.shutdown(wait=False, cancel_futures=True)
        raise
    return results


def _aggregate(results: list[FileResult], elapsed: float) -> AggregateStats:
    stats = AggregateStats(total=len(results), elapsed=elapsed)
    for res in results:
        if res.status == "changed":
            stats.changed += 1
            stats.aliases += res.added
            stats.removed += res.removed
        elif res.status == "would_change":
            stats.would_change += 1
            stats.aliases += res.added
            stats.removed += res.removed
        elif res.status == "unchanged":
            stats.unchanged += 1
        elif res.status == "error":
            stats.errors += 1
        elif res.status == "skipped":
            stats.skipped += 1
    return stats


def _write_json_report(report_path: str, results: list[FileResult], stats: AggregateStats, opts: ScanOptions) -> None:
    payload = {
        "version": __version__,
        "mode": opts.mode,
        "write": opts.write,
        "check": opts.check,
        "elapsed_seconds": round(stats.elapsed, 3),
        "stats": {
            "total": stats.total,
            "changed": stats.changed,
            "would_change": stats.would_change,
            "unchanged": stats.unchanged,
            "errors": stats.errors,
            "skipped": stats.skipped,
            "aliases_added": stats.aliases,
            "aliases_removed": stats.removed,
        },
        "files": [
            {
                "path": r.path,
                "status": r.status,
                "added": r.added,
                "removed": r.removed,
                "new_aliases": r.new_aliases,
                "removed_aliases": r.removed_aliases,
                "error": r.error,
                "elapsed_seconds": round(r.elapsed, 4),
            }
            for r in results
        ],
    }
    with open(report_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")


def _expand_exts(ext_args: list[str]) -> list[str]:
    out: list[str] = []
    for chunk in ext_args:
        for piece in chunk.split(","):
            piece = piece.strip()
            if not piece:
                continue
            if not piece.startswith("."):
                piece = "." + piece
            out.append("*" + piece)
    return out


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    # -- validation -------------------------------------------------------
    if args.quiet and args.verbose:
        parser.error("--quiet and --verbose are mutually exclusive")
    if args.jobs < 0:
        parser.error("--jobs must be >= 0")
    if args.file_timeout <= 0:
        parser.error("--file-timeout must be > 0")
    if args.diff_context < 0:
        parser.error("--diff-context must be >= 0")
    if args.max_files < 0:
        parser.error("--max-files must be >= 0")
    if args.depth is not None and args.depth < 0:
        parser.error("--depth must be >= 0")
    if args.backup_suffix == "":
        parser.error("--backup-suffix must not be empty")

    if args.fresh and args.strip:
        parser.error("--fresh and --strip are mutually exclusive")
    if args.force and args.dry_run:
        parser.error("--force and --dry-run are mutually exclusive")
    if args.force and args.check:
        parser.error("--force and --check are mutually exclusive")

    # Determine transform mode.
    if args.fresh:
        mode = "fresh"
    elif args.strip:
        mode = "strip"
    else:
        mode = "add"

    # Determine write intent.
    if args.force:
        effective_write = True
    elif args.dry_run or args.check:
        effective_write = False
    else:
        effective_write = bool(args.write or args.write)

    # Colour policy.
    if args.no_color or args.color == "never":
        color_enabled = False
    elif args.color == "always":
        color_enabled = True
    else:
        color_enabled = True

    # Framework filter.
    requested_frameworks = frozenset(f.strip().lower() for f in args.frameworks.split(",") if f.strip())
    if not requested_frameworks:
        parser.error("--frameworks must list at least one framework")
    unknown = requested_frameworks - SUPPORTED_FRAMEWORKS
    if unknown:
        parser.error(f"unknown framework(s): {', '.join(sorted(unknown))}")

    opts = ScanOptions(
        write=effective_write,
        backup=args.backup,
        backup_suffix=args.backup_suffix,
        diff=args.diff,
        diff_context=args.diff_context,
        list_only=args.list,
        check=args.check,
        quiet=args.quiet,
        verbose=args.verbose,
        ignore_errors=args.ignore_errors,
        fail_fast=args.fail_fast,
        alias_strategy=args.alias_strategy,
        require_short=args.require_short,
        color=color_enabled,
        file_timeout=args.file_timeout,
        no_verify=args.no_verify,
        mode=mode,
        frameworks=requested_frameworks,
    )

    # -------------------------------------------------------------- --stdin
    if args.stdin:
        if args.paths or args.path:
            parser.error("--stdin cannot be combined with positional PATHs or --path")
        if args.backup:
            parser.error("--stdin cannot be combined with --backup")
        if args.write or args.write or args.force:
            parser.error("--stdin cannot be combined with --write/--apply/--force")
        if args.list:
            parser.error("--stdin cannot be combined with --list")
        if args.report_json:
            parser.error("--stdin cannot be combined with --report-json")
        if args.stats:
            parser.error("--stdin cannot be combined with --stats")
        if sys.stdin.isatty():
            parser.error("--stdin requires piped input (stdin is a tty)")

        source = sys.stdin.read()
        stdin_opts = dataclasses.replace(opts, write=False)
        res = process_source(source, "<stdin>", stdin_opts, capture_output=True)
        if res.status == "error":
            print(f"[error] {res.error}", file=sys.stderr)
            return 2
        if res.status == "would_change":
            if opts.diff and res.diff_text:
                sys.stderr.write(res.diff_text)
            sys.stdout.write(res.output_source)
            if opts.check:
                return 1
        else:
            sys.stdout.write(source)
        return 0

    # --------------------------------------------------- gather file list
    input_paths: list[str] = []
    if args.path:
        input_paths.extend(args.path)
    if args.paths:
        input_paths.extend(args.paths)
    if not input_paths:
        input_paths = ["."]

    includes: list[str] = list(args.include) if args.include else []
    if args.ext:
        includes.extend(_expand_exts(args.ext))
    if not includes:
        includes = list(DEFAULT_INCLUDES)

    t0 = time.monotonic()
    files = list(
        iter_input_paths(
            input_paths,
            includes=includes,
            excludes=args.exclude,
            exclude_dirs=args.exclude_dir,
            self_path=os.path.abspath(__file__),
            use_default_excludes=not args.no_default_excludes,
            follow_symlinks=args.follow_symlinks,
            max_depth=args.depth,
        )
    )

    if args.max_files > 0 and len(files) > args.max_files:
        if not args.quiet:
            print(f"[info] limiting to {args.max_files} of {len(files)} matching file(s)", file=sys.stderr)
        files = files[: args.max_files]

    if not files:
        if not args.quiet:
            print("No matching Python files found.", file=sys.stderr)
        return 0

    # -------------------------------------------------------------- --stdout
    if args.stdout:
        if args.write or args.write or args.force:
            parser.error("--stdout cannot be combined with --write/--apply/--force")
        if args.backup:
            parser.error("--stdout cannot be combined with --backup")
        if args.list:
            parser.error("--stdout cannot be combined with --list")
        if args.report_json:
            parser.error("--stdout cannot be combined with --report-json")
        if len(files) != 1:
            parser.error(f"--stdout requires exactly one matching file; found {len(files)}")
        file_path = files[0]
        try:
            with open(file_path, "r", encoding="utf-8") as fh:
                source = fh.read()
        except (OSError, UnicodeDecodeError) as exc:
            print(f"[error] {file_path}: {exc}", file=sys.stderr)
            return 2
        stdout_opts = dataclasses.replace(opts, write=False)
        res = process_source(source, file_path, stdout_opts, capture_output=True)
        if res.status == "error":
            print(f"[error] {file_path}: {res.error}", file=sys.stderr)
            return 2
        if res.status == "would_change":
            if opts.diff and res.diff_text:
                sys.stderr.write(res.diff_text)
            sys.stdout.write(res.output_source)
            if opts.check:
                return 1
        else:
            sys.stdout.write(source)
        return 0

    # -------------------------------------------------------------- execute
    workers = args.jobs if args.jobs > 0 else (os.cpu_count() or 1)
    try:
        if workers <= 1 or len(files) == 1:
            results = _run_sequential(files, opts)
        else:
            results = _run_parallel(files, opts, workers)
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130

    elapsed = time.monotonic() - t0
    stats = _aggregate(results, elapsed)
    modified_count = stats.changed + stats.would_change
    error_count = stats.errors

    if args.report_json:
        try:
            _write_json_report(args.report_json, results, stats, opts)
        except OSError as exc:
            print(f"[error] could not write JSON report: {exc}", file=sys.stderr)
            if not opts.ignore_errors:
                return 2

    if not args.quiet and not args.no_summary:
        verb = "modified" if effective_write else "would modify"
        print(
            f"\nDone. {verb} {modified_count} file(s); {stats.unchanged} unchanged; {error_count} error(s).",
            file=sys.stderr,
        )
    if args.stats and not args.quiet:
        noun = "added" if effective_write else "pending"
        print(f"Total aliases {noun}: {stats.aliases}  removed: {stats.removed}", file=sys.stderr)
        print(
            f"Scanned {stats.total} file(s) in {elapsed:.2f}s ({stats.total / max(elapsed, 1e-6):.1f} files/s)",
            file=sys.stderr,
        )

    if error_count and not opts.ignore_errors:
        return 2
    if opts.check and modified_count > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
