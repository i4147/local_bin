#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: refactor_imports.py - an import-refactoring CLI (libcst).

PURPOSE & SCOPE
- Implement a single-file CLI (shebang "#!/data/data/com.termux/files/usr/bin/env
  python") that rewrites qualified Python imports into direct attribute imports:
  when a dotted import such as "import os.path" is only ever used through deeper
  attribute reads (os.path.join), it replaces the binding with a direct
  from-import ("from os.path import join as _join") and rewrites the uses,
  iterating to a fixpoint. Files are rewritten in place by default.
- With no positional paths it recursively processes Python files under the current
  directory. PROG = Path(sys.argv[0]).name or "refactor-imports"; VERSION = "2.0.0".
- Hard dependency: libcst (cst, cst.matchers as m, libcst.helpers.
  get_full_name_for_node, libcst.metadata as md). A missing libcst raises
  SystemExit with "{PROG}: libcst is required; install it with 'python -m pip
  install libcst' ({exc})". loguru is configured at import (logger.remove();
  logger.add(sys.stderr, level=os.environ.get("LOGURU_LEVEL", "INFO"), format
  "<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}
  </level>")) but never called.
- The CLI carries vestigial Typer-era backend flags; the implementation always
  parses with argparse (see CLI SURFACE).

CLI SURFACE (build_argparse_parser(); argparse only, allow_abbrev=False,
formatter_class=argparse.RawDescriptionHelpFormatter)
- description: "Rewrite Python imports in place; with no paths, scan '.'
  recursively."
- epilog (dedented text, every line shifted two spaces right here):
  examples:
    {PROG}                         # rewrite every .py file under . recursively
    {PROG} src tests               # rewrite files and directories recursively
    {PROG} --diff -U 5 src         # preview a unified diff, no writes
    {PROG} --check .               # exit 1 if any file needs changes
    {PROG} --stdout app.py         # print one refactored file, no writes
    {PROG} --parser argparse       # force argparse even when Typer is installed

  explicit files are processed regardless of --ext; --ext and --exclude apply to
  directory discovery. Typer is used when installed, otherwise argparse is used.
- files: nargs="*", type=Path, metavar="FILE_OR_DIR".
- --version/-V: store_true (handled manually: print "{PROG} {VERSION}", exit 0).
- Mutually exclusive mode group (dest="mode", store_const, default Mode.write):
  --write/-w -> write; --dry-run/--no-write/-n -> dry_run; --diff/-d -> diff;
  --check/-c -> check; -s/--stdout -> stdout.
- -o/--color: type=Color, choices=tuple(Color), default auto (auto/always/never).
- --context/-U: type=nonnegative_int, default 3, metavar="N".
- --conservative/-C: store_true (only unique standalone top-level imports with
  later uses; skip files with star imports).
- -S/--skip: append, metavar="NAME" (do not bind this module/attribute directly;
  repeatable/comma-separated, e.g. sys.stderr).
- --keep-imports/-k: store_true (retain module bindings, e.g. for re-exports).
- -i/--include-from-imports: store_true (assume absolute from-imported objects are
  submodules; unsafe for classes/functions).
- -e/--ext/-E/--extension: append, metavar="EXT" (directory-discovery extension,
  default .py; add .pyi for stubs).
- -x/--exclude: append, metavar="GLOB".
- -N/--no-default-excludes: store_true.
- --follow-symlinks/-L: store_true (loop-protected).
- --jobs/--workers/-j: type=positive_int, default 1, metavar="N".
- -m/--max-passes: type=positive_int, default 100, metavar="N".
- --quiet/-q and --verbose/-v: store_true.
- Argument group "CLI backend": -p/--parser (dest="parser_backend",
  type=ParserBackend, choices auto/typer/argparse, default auto, metavar
  "BACKEND"); -t/--typer (store_const typer); -a/--argparse/-O/--no-typer
  (store_const argparse). These only affect the recorded requested backend that
  the verbose note reports; run_cli always invokes the argparse parser.
- argparse types: nonnegative_int / positive_int raise argparse.ArgumentTypeError
  "expected an integer" / "must be >= 0" / "must be >= 1".

FUNCTIONAL REQUIREMENTS
- Modes: write (default; rewrite in place), dry_run (report what would change),
  diff (unified diff, no writes), check (exit 1 if any file would change),
  stdout (print the refactored bytes of exactly one file).
- Validation in build_options (raises UsageError, surfaced via parser.error):
  "--context must be >= 0"; "--jobs/--workers must be >= 1"; "--max-passes must
  be >= 1"; "--quiet and --verbose are mutually exclusive".
- Option normalization: flatten_values splits every repeatable option value on
  commas, strips and order-dedupes; extensions are lowercased, dot-prefixed and
  deduped (empty -> (".py",)); excludes = DEFAULT_EXCLUDES (dropped with -N)
  followed by user globs, order-deduped; skip uses flatten_values unchanged.
- Discovery (discover/collect_paths): no paths -> os.walk(".") ; each path: a
  directory is walked (os.walk with followlinks per --follow-symlinks, an onerror
  callback collecting "{target}: {strerror}" problems), a file is used directly
  (unreadable files are reported as "{path}: file is not readable"), anything
  else reports "{path}: no such file or directory". With --follow-symlinks,
  directories are deduplicated by (st_dev, st_ino) for loop protection. Excluded
  directories are pruned from dirnames; files need a matching extension
  (case-insensitive) and must not be excluded; both lists are processed sorted and
  results sorted by posix path. Inputs are deduplicated by resolved path
  (lowercased on Windows). Explicit files bypass extension and exclude filters.
- Excluder: patterns normalized (strip, backslashes to "/", leading "./" removed,
  trailing "/" removed, empty and "." dropped, deduped); a relative path is
  excluded when fnmatchcase matches the path, "/"+path, pattern+"/*", or any
  single component.
- run(options) -> int: verbose note "backend={backend} (requested={requested}),
  mode={mode}"; report discovery problems ("{PROG}: {problem}" on stderr);
  --stdout requires exactly one input file ("--stdout requires exactly one input
  file ({n} selected)") and no errors; no files -> note "no Python files found"
  and exit 2 when there were errors else 0; note "selected {n} file(s)";
  process files (process_all); per result: errors are reported as "{PROG}:
  {path}: {error}" plus "File not written." in write mode; stdout writes the
  candidate bytes (BrokenPipeError propagates; OSError/ValueError -> "error
  displaying result: {exc}"); write mode atomically writes changed files ("error
  writing file: {exc}" on failure), noting "Updated: {path}" or verbose-only
  "Unchanged: {path}"; diff mode emits diffs for changed files; check notes
  "Would reformat: {path}" for changed files; dry_run notes "Would update:
  {path}" (verbose-only "Would leave unchanged: {path}"); an unhandled mode
  raises AssertionError "unhandled mode: {mode}". Exit codes: 2 when any error,
  1 when check mode found changes, else 0.
- Notes are suppressed by --quiet; verbose_only notes need --verbose; everything
  goes to stderr with the "{PROG}: " prefix.
- Diffs (emit_diff): difflib.unified_diff with fromfile str(path), tofile
  "{path} (refactored)", n=options.context; the two header lines are cyan, "+"
  lines green, "-" lines red, "@@" lines cyan (ANSI SGR via chr(27), codes 36/32/
  31/0); each line is written newline-terminated even when the source lacked one,
  appending a backslash + "No newline at end of file" marker line; color is
  enabled per color_enabled (always/never; NO_COLOR disables; FORCE_COLOR other
  than "0" forces; TERM=dumb disables; else stdout isatty, OSError-safe).
- Entry chain: run_cli(argv=None) takes sys.argv[1:] by default, computes the
  requested backend by scanning argv before "--" for --argparse/--no-typer,
  --typer, --parser VALUE or --parser=VALUE, then always calls run_argparse(args,
  backend=ParserBackend.argparse, requested=requested); SystemExit is converted
  by system_exit_code (None -> 0, int -> itself, other -> printed to stderr, 1).
  main(argv=None) wraps run_cli: KeyboardInterrupt prints "{PROG}: interrupted"
  and returns 130; BrokenPipeError silences stdout (dup2 of devnull onto the
  stdout fd, best-effort) and returns 0. "if __name__ == '__main__': raise
  SystemExit(main())".

PUBLIC INTERFACE (module top level; exact)
- Constants: PROG, VERSION, DEFAULT_EXTENSIONS=(".py",), DEFAULT_EXCLUDES=
  (".git", ".hg", ".svn", ".bzr", ".tox", ".nox", ".venv", "venv", "env", ".env",
  "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".hypothesis",
  ".idea", ".vscode", "build", "dist", "node_modules", "site-packages",
  "*.egg-info", "*.egg", ".eggs"), ANSI_RESET/GREEN/RED/CYAN (chr(27)+"[0m"/
  "[32m"/"[31m"/"[36m"), DEFAULT = cst.MaybeSentinel.DEFAULT.
- Type aliases: Import = cst.Import | cst.ImportFrom; Line =
  cst.SimpleStatementLine | cst.SimpleStatementSuite; Small =
  cst.BaseSmallStatement; Parents = Mapping[cst.CSTNode, cst.CSTNode].
- class UsageError(Exception); str-Enums Color (auto/always/never), ParserBackend
  (auto/typer/argparse) and Mode (write/dry_run/diff/check/stdout), each with
  __str__ returning the value.
- @dataclass(frozen=True, slots=True) Options: paths: tuple[Path, ...] = ();
  mode=Mode.write; color=Color.auto; context=3; conservative=False; skip=();
  keep_imports=False; include_from_imports=False; extensions=DEFAULT_EXTENSIONS;
  exclude=DEFAULT_EXCLUDES; follow_symlinks=False; jobs=1; max_passes=100;
  quiet=False; verbose=False; backend=ParserBackend.auto;
  requested_backend=ParserBackend.auto.
- @dataclass(frozen=True, slots=True) FileResult: path: Path; changed=False;
  before=""; after=""; candidate=b""; encoding="utf-8"; error: str | None = None.
- Core: def refactor_imports(source: str, *, include_from_imports: bool = False,
  keep_imports: bool = False, conservative: bool = False, skip: Collection[str]
  = (), max_passes: int = 100) -> str; class Planner(wrapper: md.MetadataWrapper,
  keep_imports: bool, skip: Collection[str], conservative: bool) with
  plan_alias(stmt: Import, alias: cst.ImportAlias, path: str, legacy:
  Mapping[str, str]) -> tuple[bool, cst.ImportFrom | None] | None and
  plan(include_from_imports: bool) -> None; class Rewrite(cst.CSTTransformer)
  taking a Planner.
- Helpers (exact signatures): fresh(attribute: str, occupied: set[str]) -> str;
  successors(parents: Parents) -> dict[Small, Small]; legacy_names(stmt: Import,
  paths: set[str], following: Mapping[Small, Small]) -> dict[str, dict[str, str]];
  standalone(stmt: Import, parents: Parents) -> bool; imported_paths(stmt:
  Import, include_from: bool) -> list[tuple[cst.ImportAlias, str]];
  syntax_sensitive(node: cst.Attribute, parents: Parents) -> bool;
  flatten_values(values: Sequence[str] | None) -> tuple[str, ...];
  normalize_extensions(values: Sequence[str]) -> tuple[str, ...]; normalize_paths(
  files: Sequence[Path] | Path | None) -> tuple[Path, ...]; normalize_pattern(
  pattern: str) -> str; resolve_mode(*, write: bool, dry_run: bool, diff: bool,
  check: bool, stdout: bool) -> Mode (mutual-exclusion check kept as a public
  helper; the argparse group already enforces it); build_options(*, files, mode,
  color, context, conservative, skip, keep_imports, include_from_imports,
  extensions, exclude, no_default_excludes, follow_symlinks, jobs, max_passes,
  quiet, verbose, backend, requested_backend) -> Options; class Excluder with
  __init__(patterns: Sequence[str]) and excluded(relative: str) -> bool;
  color_enabled(color: Color) -> bool; stdout_buffer() -> BinaryIO | None;
  write_stdout_text(text: str) -> None; write_stdout_bytes(data: bytes,
  encoding: str) -> None; flush_stdout() -> None; emit_diff(...);
  validate_python(source: str | bytes, filename: str | Path, *, stage: str =
  "Output") -> None; fsync_directory(directory: Path) -> None; atomic_write(
  path: Path, data: bytes) -> None; process_file(path: Path, options: Options)
  -> FileResult; process_all(paths: Sequence[Path], options: Options) ->
  list[FileResult]; directory_key(path: Path) -> tuple[int, int] | None;
  discover(root: Path, options: Options) -> tuple[list[Path], list[str]];
  collect_paths(options: Options) -> tuple[list[Path], list[str]]; note(options,
  message, *, verbose_only=False); report_problem(message); report_file_error(
  path, error, options); run(options: Options) -> int; nonnegative_int(value:
  str) -> int; positive_int(value: str) -> int; build_argparse_parser() ->
  argparse.ArgumentParser; run_argparse(args, *, backend, requested) -> int;
  before_separator(argv) -> list[str]; requested_backend(argv) -> ParserBackend;
  system_exit_code(exc: SystemExit) -> int; silence_broken_pipe() -> None;
  run_cli(argv=None) -> int; main(argv=None) -> int.

ARCHITECTURE & ALGORITHMS
- refactor_imports(source, ...): max_passes < 1 raises ValueError "max_passes must
  be >= 1"; remembers whether the source ends with a newline; one transform pass
  parses with cst.parse_module inside a MetadataWrapper(unsafe_skip_copy=True),
  runs Planner.plan, and (when anything is planned) visits with Rewrite, restoring
  the trailing-newline flag; passes repeat until a pass changes nothing, at most
  max_passes times, after which one extra no-op pass is allowed - a further real
  change raises RuntimeError "refactoring did not converge after {max_passes}
  passes".
- Planner resolves ParentNodeProvider, ScopeProvider, ExpressionContextProvider
  and (conservative only) PositionProvider. It precomputes: the successor map of
  small statements; occupied = every cst.Name value; pinned = identifiers from
  "# type:" comments plus identifier-valued string literals in statements that
  mention __all__, globals, locals or vars; ambiguous = names used in NameItem,
  MatchAs, MatchStar or MatchMapping patterns; star_scopes = scopes containing
  "from x import *"; blocked = the skip set plus every name that a non-LOAD
  attribute access (e.g. an assignment target) binds through an import.
- plan(): with conservative and any star scope, does nothing. Candidates are all
  Import/ImportFrom statements (conservative: only standalone top-level
  single-statement import lines). Statements containing "#" in their source text
  are skipped. Each alias contributes a dotted path (plain imports: the alias
  name; from-imports only with --include-from-imports: module + "." + name, never
  relative or __future__). Aliases whose asname starts with "_" are skipped;
  conservative additionally requires the path to be imported exactly once in the
  file.
- plan_alias(stmt, alias, path, legacy): bails (None) when the alias's scope is
  unknown, lies in a star-import scope, the path is __future__, the root name is
  ambiguous, the root or full spelling has no or multiple assignments, the
  spelling's single binding is not this import statement, or the path is blocked
  (equal to or under a blocked name). keep is forced when --keep-imports, the
  root is pinned, the scope is a class scope, or the alias is an explicit
  re-export (asname == name), or any parent prefix of the spelling is still
  referenced. Each reference of the binding must be a pure LOAD of an Attribute
  whose value is the referenced name, with exactly one referent, consistent root
  assignments, a source line after the import line (conservative), an unblocked
  "path.attr", no private-mangling/f-string/match syntax sensitivity, and no "#"
  in its source text - any violation forces keep. Otherwise each accessed
  attribute becomes a from-import alias: an existing generated underscore alias
  from a following peer from-import of the same module is reused when its binding
  is unambiguous; else fresh() mints "_attr", "_attr_2", ... The result is
  (keep, cst.ImportFrom(cst.parse_expression(path), aliases)) or None.
- legacy_names: a chain of following from-import statements whose aliases all
  match the generated-name pattern (underscore + original name, optionally "_N"
  with digits) from one of the rewritten modules maps field -> existing local.
- Rewrite(CSTTransformer): replaces each planned Attribute read with the minted
  Name (preserving any parentheses); rebuilds each touched import line so every
  planned small statement becomes its own SimpleStatementLine (semicolons reset
  to the sentinel default; the last statement keeps the original trailing
  whitespace and comment); a line whose statements all disappear is removed,
  carrying its leading lines (and trailing comment, as an EmptyLine) to the next
  statement in the same parent; a rewritten one-line suite becomes an
  IndentedBlock.
- process_file(path, options): read bytes; validate with compile(..., "exec",
  dont_inherit=True) (stage "Input"); detect the encoding (tokenize) and decode;
  refactor; candidate = original bytes when unchanged else the refactored text
  re-encoded with the same encoding; changed files are re-validated (stage
  "Refactored output"); any exception becomes FileResult.error "{ExcType}: {exc}".
  validate_python raises ValueError "{stage} validation failed at line {n},
  column {c}: {msg}" (location parts only when positive).
- process_all: serial when jobs == 1 or a single file; otherwise a
  ThreadPoolExecutor (thread_name_prefix="refactor", workers = min(jobs, files))
  mapping process_file.
- atomic_write: resolve(strict=True); NamedTemporaryFile in the target directory
  (delete=False); short writes raise OSError "Incomplete write to temporary
  file"; flush + fsync; chmod to the original mode; os.replace; then
  fsync_directory (best-effort open O_RDONLY|O_DIRECTORY + fsync); the temp file
  is unlinked on any failure.

EDGE CASES & ERROR HANDLING
- Explicit file inputs bypass extension/exclude filtering; unreadable, missing or
  unwritable paths are reported per file and force exit code 2 without aborting
  the run.
- Symlinked directories are not followed by default; with --follow-symlinks,
  (device, inode) dedupe prevents cycles; file-level symlinks are processed like
  files.
- Star imports, "# type:" pins, __all__/globals/locals/vars string mentions,
  private-name mangling (leading double underscore without trailing double
  underscore), f-string expressions with "=", match-pattern contexts, class
  scopes, explicit re-exports, aliased-underscore bindings, comments inside
  touched statements, and any skip name (or its children) all suppress rewriting.
- Non-converging refactors raise RuntimeError after max_passes (+1 probe) passes
  and are reported as per-file errors.
- Output keeps the file's original encoding (BOM/PEP 263 via tokenize) and
  trailing-newline state; both input and output must compile.
- BrokenPipeError on stdout propagates out of run to main, which silences the fd
  and exits 0; Ctrl-C exits 130.
- Windows: input dedupe lowercases resolved paths; path patterns accept "/" and
  "\".

NON-FUNCTIONAL
- Determinism: sorted discovery and processing, stable name minting, fixpoint
  iteration; identical inputs produce identical outputs.
- Safety: two-stage compile validation, atomic writes with fsync of file and
  directory, per-file error isolation, no writes in dry-run/diff/check/stdout
  modes.
- Performance: thread pool for multi-file runs, single libcst parse per pass,
  metadata resolved once per pass; conservative mode short-circuits early."""

from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
import contextlib
from dataclasses import dataclass
import difflib
from enum import Enum
from fnmatch import fnmatchcase
import io
import os
from pathlib import Path
import re
import stat
import sys
from textwrap import dedent
import tokenize
from typing import Any, BinaryIO, Final, TypeAlias, cast

from loguru import logger


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

PROG: Final = Path(sys.argv[0]).name or "refactor-imports"
VERSION: Final = "2.0.0"

try:
    import libcst as cst
    from libcst import matchers as m
    from libcst.helpers import get_full_name_for_node
    import libcst.metadata as md
except ModuleNotFoundError as exc:
    msg = f"{PROG}: libcst is required; install it with 'python -m pip install libcst' ({exc})"
    raise SystemExit(msg) from exc

Import: TypeAlias = cst.Import | cst.ImportFrom
Line: TypeAlias = cst.SimpleStatementLine | cst.SimpleStatementSuite
Small: TypeAlias = cst.BaseSmallStatement
Parents: TypeAlias = Mapping[cst.CSTNode, cst.CSTNode]
DEFAULT: Final = cst.MaybeSentinel.DEFAULT

DEFAULT_EXTENSIONS: Final[tuple[str, ...]] = (".py",)
DEFAULT_EXCLUDES: Final[tuple[str, ...]] = (
    ".git",
    ".hg",
    ".svn",
    ".bzr",
    ".tox",
    ".nox",
    ".venv",
    "venv",
    "env",
    ".env",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".hypothesis",
    ".idea",
    ".vscode",
    "build",
    "dist",
    "node_modules",
    "site-packages",
    "*.egg-info",
    "*.egg",
    ".eggs",
)
ANSI_RESET: Final = "\033[0m"
ANSI_GREEN: Final = "\033[32m"
ANSI_RED: Final = "\033[31m"
ANSI_CYAN: Final = "\033[36m"


class UsageError(Exception):
    """A command-line usage error that both parser backends can report."""


class Color(str, Enum):
    auto = "auto"
    always = "always"
    never = "never"

    def __str__(self) -> str:
        return self.value


class ParserBackend(str, Enum):
    auto = "auto"
    typer = "typer"
    argparse = "argparse"

    def __str__(self) -> str:
        return self.value


class Mode(str, Enum):
    write = "write"
    dry_run = "dry_run"
    diff = "diff"
    check = "check"
    stdout = "stdout"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True)
class Options:
    paths: tuple[Path, ...] = ()
    mode: Mode = Mode.write
    color: Color = Color.auto
    context: int = 3
    conservative: bool = False
    skip: tuple[str, ...] = ()
    keep_imports: bool = False
    include_from_imports: bool = False
    extensions: tuple[str, ...] = DEFAULT_EXTENSIONS
    exclude: tuple[str, ...] = DEFAULT_EXCLUDES
    follow_symlinks: bool = False
    jobs: int = 1
    max_passes: int = 100
    quiet: bool = False
    verbose: bool = False
    backend: ParserBackend = ParserBackend.auto
    requested_backend: ParserBackend = ParserBackend.auto


@dataclass(frozen=True, slots=True)
class FileResult:
    path: Path
    changed: bool = False
    before: str = ""
    after: str = ""
    candidate: bytes = b""
    encoding: str = "utf-8"
    error: str | None = None


def fresh(attribute: str, occupied: set[str]) -> str:
    base = name = f"_{attribute}"
    n = 2
    while name in occupied:
        name = f"{base}_{n}"
        n += 1
    occupied.add(name)
    return name


def successors(parents: Parents) -> dict[Small, Small]:
    result: dict[Small, Small] = {}
    for block in set(parents.values()):
        if isinstance(block, (cst.SimpleStatementLine, cst.SimpleStatementSuite)):
            result.update(zip(block.body, block.body[1:]))
        elif isinstance(block, (cst.Module, cst.IndentedBlock)):
            for left, right in zip(block.body, block.body[1:]):
                if isinstance(left, cst.SimpleStatementLine) and isinstance(right, cst.SimpleStatementLine):
                    result[left.body[-1]] = right.body[0]
    return result


def legacy_names(stmt: Import, paths: set[str], following: Mapping[Small, Small]) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    peer: Small | None = following.get(stmt)
    while isinstance(peer, cst.ImportFrom) and not peer.relative and peer.module is not None:
        if isinstance(peer.names, cst.ImportStar) or not all(
            re.fullmatch(rf"_{re.escape(a.evaluated_name)}(?:_\d+)?", a.evaluated_alias or "") for a in peer.names
        ):
            break
        origin: str | None = get_full_name_for_node(peer.module)
        if origin is None or origin not in paths:
            break
        result.setdefault(origin, {}).update((a.evaluated_name, a.evaluated_alias or "") for a in peer.names)
        peer = following.get(peer)
    return result


def standalone(stmt: Import, parents: Parents) -> bool:
    line: cst.CSTNode = parents[stmt]
    parent: cst.CSTNode | None = parents.get(line)
    return isinstance(line, cst.SimpleStatementLine) and len(line.body) == 1 and isinstance(parent, cst.Module)


def imported_paths(stmt: Import, include_from: bool) -> list[tuple[cst.ImportAlias, str]]:
    prefix = ""
    if isinstance(stmt, cst.ImportFrom):
        if not include_from or stmt.relative or stmt.module is None:
            return []
        origin: str | None = get_full_name_for_node(stmt.module)
        if not origin or origin == "__future__":
            return []
        prefix = origin + "."
    if isinstance(stmt.names, cst.ImportStar):
        return []
    return [(a, prefix + a.evaluated_name) for a in stmt.names]


def syntax_sensitive(node: cst.Attribute, parents: Parents) -> bool:
    name = node.attr.value
    if name.startswith("__") and not name.endswith("__"):
        return True
    parent: cst.CSTNode = parents[node]
    if isinstance(parent, (cst.MatchValue, cst.MatchMappingElement)):
        return True
    while not isinstance(parent, cst.BaseStatement) and parent in parents:
        if isinstance(parent, cst.FormattedStringExpression) and parent.equal is not None:
            return True
        parent = parents[parent]
    return False


class Planner:
    def __init__(
        self, wrapper: md.MetadataWrapper, keep_imports: bool, skip: Collection[str], conservative: bool
    ) -> None:
        self.module: cst.Module = wrapper.module
        self.parents: Parents = wrapper.resolve(md.ParentNodeProvider)
        self.scopes: Mapping[cst.CSTNode, md.Scope | None] = wrapper.resolve(md.ScopeProvider)
        self.contexts: Mapping[cst.CSTNode, md.ExpressionContext] = wrapper.resolve(md.ExpressionContextProvider)
        self.keep_imports: bool = keep_imports
        self.conservative: bool = conservative
        self.positions: Mapping[cst.CSTNode, md.CodeRange] = (
            wrapper.resolve(md.PositionProvider) if conservative else {}
        )
        self.following: Mapping[Small, Small] = successors(self.parents)
        self.occupied: set[str] = {n.value for n in self.parents if isinstance(n, cst.Name)}
        self.pinned: set[str] = set()
        self.ambiguous: set[str] = set()
        self.reads: dict[cst.Attribute, str] = {}
        self.statements: dict[Small, list[Small]] = {}
        self.star_scopes: set[md.Scope | None] = {
            self.scopes.get(n)
            for n in self.parents
            if isinstance(n, cst.ImportFrom) and isinstance(n.names, cst.ImportStar)
        }
        for node, parent in self.parents.items():
            if isinstance(node, cst.Comment) and node.value.startswith("# type:"):
                self.pinned.update(re.findall(r"\w+", node.value))
            if not isinstance(node, cst.Name):
                continue
            if isinstance(parent, (cst.NameItem, cst.MatchAs, cst.MatchStar, cst.MatchMapping)):
                self.ambiguous.add(node.value)
            if node.value in {"__all__", "globals", "locals", "vars"}:
                while parent in self.parents and not isinstance(parent, (Small, cst.BaseStatement)):
                    parent = self.parents[parent]
                for literal in m.findall(parent, m.SimpleString() | m.ConcatenatedString()):
                    if isinstance(literal, (cst.SimpleString, cst.ConcatenatedString)):
                        value: object | None = literal.evaluated_value
                        if isinstance(value, str) and value.isidentifier():
                            self.pinned.add(value)
        self.occupied.update(self.pinned)
        self.blocked: set[str] = set(skip) | {
            q.name
            for node, ctx in self.contexts.items()
            if isinstance(node, cst.Attribute) and ctx != md.ExpressionContext.LOAD
            if (scope := self.scopes.get(node)) is not None
            for q in scope.get_qualified_names_for(node)
            if q.source is md.QualifiedNameSource.IMPORT
        }

    def plan_alias(
        self, stmt: Import, alias: cst.ImportAlias, path: str, legacy: Mapping[str, str]
    ) -> tuple[bool, cst.ImportFrom | None] | None:
        spelling = alias.evaluated_alias or alias.evaluated_name
        root = spelling.split(".", 1)[0]
        scope: md.Scope | None = self.scopes.get(alias)
        if scope is None or scope in self.star_scopes or path == "__future__" or root in self.ambiguous:
            return None
        roots = scope.assignments[root]
        full = scope.assignments[spelling]
        if not roots or len(full) != 1:
            return None
        if len(roots) > 1 and any(
            not isinstance(a, md.ImportAssignment)
            or a.get_qualified_names_for(root) != {md.QualifiedName(root, md.QualifiedNameSource.IMPORT)}
            for a in roots
        ):
            return None
        binding = next(iter(full))
        if not isinstance(binding, md.ImportAssignment) or binding.node is not stmt:
            return None
        if any(path == name or path.startswith(name + ".") for name in self.blocked):
            return None

        keep = (
            self.keep_imports
            or root in self.pinned
            or isinstance(scope, md.ClassScope)
            or alias.evaluated_alias == alias.evaluated_name
        )
        prefix = spelling
        while "." in prefix:
            prefix = prefix.rsplit(".", 1)[0]
            keep |= any(a.references for a in scope.assignments[prefix])

        reads: defaultdict[str, list[cst.Attribute]] = defaultdict(list)
        for ref in binding.references:
            attr: cst.CSTNode | None = self.parents.get(ref.node)
            if (
                not isinstance(attr, cst.Attribute)
                or attr.value is not ref.node
                or set(ref.referents) != {binding}
                or (root != spelling and ref.scope[root] != roots)
                or (self.conservative and self.positions[attr].start.line <= self.positions[stmt].start.line)
                or self.contexts.get(attr) != md.ExpressionContext.LOAD
                or f"{path}.{attr.attr.value}" in self.blocked
                or syntax_sensitive(attr, self.parents)
                or "#" in self.module.code_for_node(attr)
            ):
                keep = True
            else:
                reads[attr.attr.value].append(attr)

        names: list[cst.ImportAlias] = []
        for field, uses in sorted(reads.items()):
            existing: str | None = legacy.get(field)
            if (
                existing
                and len(scope.assignments[existing]) == 1
                and all((here := self.scopes.get(n)) is not None and here[existing] == scope[existing] for n in uses)
            ):
                local = existing
            else:
                local = fresh(field, self.occupied)
                names.append(cst.ImportAlias(cst.Name(field), asname=cst.AsName(cst.Name(local))))
            self.reads.update((n, local) for n in uses)
        if not names:
            return (keep, None) if legacy else None
        module: cst.BaseExpression = cst.parse_expression(path)
        assert isinstance(module, (cst.Name, cst.Attribute))
        return keep, cst.ImportFrom(module, names)

    def plan(self, include_from_imports: bool) -> None:
        if self.conservative and self.star_scopes:
            return
        candidates: dict[Import, list[tuple[cst.ImportAlias, str]]] = {
            stmt: imported_paths(stmt, include_from_imports)
            for stmt in self.parents
            if isinstance(stmt, (cst.Import, cst.ImportFrom))
            and (not self.conservative or standalone(stmt, self.parents))
        }
        counts: Counter[str] = Counter(path for pairs in candidates.values() for path in {p for _, p in pairs})
        for stmt, pairs in candidates.items():
            if not pairs or "#" in self.module.code_for_node(stmt):
                continue
            legacy: dict[str, dict[str, str]] = legacy_names(stmt, {p for _, p in pairs}, self.following)
            parts: list[Small] = []
            changed = False
            for alias, path in pairs:
                edit: tuple[bool, cst.ImportFrom | None] | None = None
                if not (alias.evaluated_alias or "").startswith("_") and (not self.conservative or counts[path] == 1):
                    edit = self.plan_alias(stmt, alias, path, legacy.get(path, {}))
                keep, direct = edit if edit is not None else (True, None)
                changed |= edit is not None
                if keep:
                    parts.append(stmt.with_changes(names=[alias.with_changes(comma=DEFAULT)]))
                if direct is not None:
                    parts.append(direct)
            if changed:
                self.statements[stmt] = parts


class Rewrite(cst.CSTTransformer):
    def __init__(self, plan: Planner) -> None:
        self.plan: Planner = plan
        self.leading: dict[cst.CSTNode, list[cst.EmptyLine]] = {}

    def leave_Attribute(self, original_node: cst.Attribute, updated_node: cst.Attribute) -> cst.BaseExpression:
        name = self.plan.reads.get(original_node)
        if name is None:
            return updated_node
        base: cst.BaseExpression = updated_node
        while isinstance(base, cst.Attribute) and not base.lpar:
            base = base.value
        lpar: Any = getattr(base, "lpar", ())
        rpar: Any = getattr(base, "rpar", ())
        return cst.Name(name, lpar=lpar, rpar=rpar)

    def lines(self, old: Line, new: Line) -> list[cst.SimpleStatementLine] | None:
        if not any(s in self.plan.statements for s in old.body):
            return None
        tail: cst.TrailingWhitespace = new.trailing_whitespace
        lines: list[cst.SimpleStatementLine] = [
            cst.SimpleStatementLine(
                [s.with_changes(semicolon=DEFAULT)], trailing_whitespace=cst.TrailingWhitespace(newline=tail.newline)
            )
            for before, after in zip(old.body, new.body)
            for s in self.plan.statements.get(before, [after])
        ]
        if lines:
            lines[-1] = lines[-1].with_changes(trailing_whitespace=tail)
        return lines

    def leave_SimpleStatementLine(
        self, original_node: cst.SimpleStatementLine, updated_node: cst.SimpleStatementLine
    ) -> cst.SimpleStatementLine | cst.FlattenSentinel[cst.BaseStatement] | cst.RemovalSentinel:
        parent: cst.CSTNode = self.plan.parents[original_node]
        carry: list[cst.EmptyLine] = self.leading.pop(parent, [])
        lines = self.lines(original_node, updated_node)
        if lines is None and not carry:
            return updated_node
        carry.extend(updated_node.leading_lines)
        if lines is None:
            return updated_node.with_changes(leading_lines=carry)
        if not lines:
            tail: cst.TrailingWhitespace = updated_node.trailing_whitespace
            if tail.comment is not None:
                carry.append(cst.EmptyLine(comment=tail.comment, newline=tail.newline))
            self.leading[parent] = carry
            return cst.RemoveFromParent()
        lines[0] = lines[0].with_changes(leading_lines=carry)
        return cst.FlattenSentinel(lines)

    def leave_SimpleStatementSuite(
        self, original_node: cst.SimpleStatementSuite, updated_node: cst.SimpleStatementSuite
    ) -> cst.BaseSuite:
        lines = self.lines(original_node, updated_node)
        if lines is None:
            return updated_node
        return cst.IndentedBlock(lines, header=cst.TrailingWhitespace(newline=updated_node.trailing_whitespace.newline))


def refactor_imports(
    source: str,
    *,
    include_from_imports: bool = False,
    keep_imports: bool = False,
    conservative: bool = False,
    skip: Collection[str] = (),
    max_passes: int = 100,
) -> str:
    if max_passes < 1:
        msg = "max_passes must be >= 1"
        raise ValueError(msg)
    trailing = source.endswith(("\n", "\r"))

    def transform(current: str) -> str:
        wrapper: md.MetadataWrapper = md.MetadataWrapper(cst.parse_module(current), unsafe_skip_copy=True)
        plan = Planner(wrapper, keep_imports, skip, conservative)
        plan.plan(include_from_imports)
        if not plan.statements:
            return current
        result: str = wrapper.module.visit(Rewrite(plan)).with_changes(has_trailing_newline=trailing).code
        return result if result != current else current

    for _ in range(max_passes):
        result = transform(source)
        if result == source:
            return source
        source = result
    # A final no-op pass is allowed; a further real change means non-convergence.
    if transform(source) == source:
        return source
    msg = f"refactoring did not converge after {max_passes} passes"
    raise RuntimeError(msg)


def flatten_values(values: Sequence[str] | None) -> tuple[str, ...]:
    result: list[str] = []
    for value in values or ():
        for piece in value.split(","):
            piece = piece.strip()
            if piece:
                result.append(piece)
    return tuple(dict.fromkeys(result))


def normalize_extensions(values: Sequence[str]) -> tuple[str, ...]:
    result: list[str] = []
    for value in values:
        value = value.strip().lower()
        if not value:
            continue
        if not value.startswith("."):
            value = "." + value
        result.append(value)
    return tuple(dict.fromkeys(result)) or DEFAULT_EXTENSIONS


def normalize_paths(files: Sequence[Path] | Path | None) -> tuple[Path, ...]:
    if files is None:
        return ()
    if isinstance(files, Path):
        return (files,)
    return tuple(files)


def normalize_pattern(pattern: str) -> str:
    value = pattern.strip().replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value.rstrip("/")


def resolve_mode(*, write: bool, dry_run: bool, diff: bool, check: bool, stdout: bool) -> Mode:
    flags: tuple[tuple[Mode, bool], ...] = (
        (Mode.write, write),
        (Mode.dry_run, dry_run),
        (Mode.diff, diff),
        (Mode.check, check),
        (Mode.stdout, stdout),
    )
    selected = [mode for mode, enabled in flags if enabled]
    if len(selected) > 1:
        names = ", ".join(mode.value.replace("_", "-") for mode in selected)
        msg = f"--write, --dry-run, --diff, --check and --stdout are mutually exclusive ({names} given)"
        raise UsageError(msg)
    return selected[0] if selected else Mode.write


def build_options(
    *,
    files: Sequence[Path] | Path | None,
    mode: Mode,
    color: Color,
    context: int,
    conservative: bool,
    skip: Sequence[str] | None,
    keep_imports: bool,
    include_from_imports: bool,
    extensions: Sequence[str] | None,
    exclude: Sequence[str] | None,
    no_default_excludes: bool,
    follow_symlinks: bool,
    jobs: int,
    max_passes: int,
    quiet: bool,
    verbose: bool,
    backend: ParserBackend,
    requested_backend: ParserBackend,
) -> Options:
    if context < 0:
        msg = "--context must be >= 0"
        raise UsageError(msg)
    if jobs < 1:
        msg = "--jobs/--workers must be >= 1"
        raise UsageError(msg)
    if max_passes < 1:
        msg = "--max-passes must be >= 1"
        raise UsageError(msg)
    if quiet and verbose:
        msg = "--quiet and --verbose are mutually exclusive"
        raise UsageError(msg)

    skip_values = flatten_values(skip)
    user_excludes = flatten_values(exclude)
    base_excludes: tuple[str, ...] = () if no_default_excludes else DEFAULT_EXCLUDES
    exclude_values = tuple(dict.fromkeys((*base_excludes, *user_excludes)))

    return Options(
        paths=normalize_paths(files),
        mode=Mode(mode),
        color=Color(color),
        context=context,
        conservative=conservative,
        skip=skip_values,
        keep_imports=keep_imports,
        include_from_imports=include_from_imports,
        extensions=normalize_extensions(flatten_values(extensions)),
        exclude=exclude_values,
        follow_symlinks=follow_symlinks,
        jobs=jobs,
        max_passes=max_passes,
        quiet=quiet,
        verbose=verbose,
        backend=ParserBackend(backend),
        requested_backend=ParserBackend(requested_backend),
    )


class Excluder:
    __slots__ = ("patterns",)

    def __init__(self, patterns: Sequence[str]) -> None:
        normalized = (normalize_pattern(p) for p in patterns)
        self.patterns: tuple[str, ...] = tuple(dict.fromkeys(p for p in normalized if p and p != "."))

    def excluded(self, relative: str) -> bool:
        rel = relative.replace("\\", "/")
        while rel.startswith("./"):
            rel = rel[2:]
        rel = rel.rstrip("/")
        parts = tuple(part for part in rel.split("/") if part)
        for pattern in self.patterns:
            if (
                fnmatchcase(rel, pattern)
                or fnmatchcase("/" + rel, pattern)
                or fnmatchcase(rel, pattern + "/*")
                or any(fnmatchcase(part, pattern) for part in parts)
            ):
                return True
        return False


def color_enabled(color: Color) -> bool:
    if color is Color.always:
        return True
    if color is Color.never:
        return False
    if os.getenv("NO_COLOR"):
        return False
    force = os.getenv("FORCE_COLOR")
    if force and force != "0":
        return True
    if os.getenv("TERM") == "dumb":
        return False
    try:
        return bool(sys.stdout.isatty())
    except (OSError, ValueError):
        return False


def stdout_buffer() -> BinaryIO | None:
    return cast("BinaryIO | None", getattr(sys.stdout, "buffer", None))


def write_stdout_text(text: str) -> None:
    buffer = stdout_buffer()
    if buffer is not None:
        encoding = sys.stdout.encoding or "utf-8"
        buffer.write(text.encode(encoding, errors="backslashreplace"))
    else:
        sys.stdout.write(text)


def write_stdout_bytes(data: bytes, encoding: str) -> None:
    buffer = stdout_buffer()
    if buffer is not None:
        buffer.write(data)
    else:
        sys.stdout.write(data.decode(encoding, errors="replace"))
    flush_stdout()


def flush_stdout() -> None:
    buffer = stdout_buffer()
    if buffer is not None:
        buffer.flush()
    sys.stdout.flush()


def emit_diff(before: str, after: str, path: Path, context: int, color: Color) -> None:

    enabled = color_enabled(color)
    diff: Iterable[str] = difflib.unified_diff(
        before.splitlines(True), after.splitlines(True), str(path), f"{path} (refactored)", n=context
    )
    palette: dict[str, str] = {"+": ANSI_GREEN, "-": ANSI_RED, "@": ANSI_CYAN}
    for index, line in enumerate(diff):
        code = ANSI_CYAN if index < 2 else palette.get(line[:1], "")
        text = line.rstrip("\r\n")
        if enabled and code:
            write_stdout_text(f"{code}{text}{ANSI_RESET}\n")
        else:
            write_stdout_text(text + "\n")
        if not line.endswith(("\n", "\r")):
            write_stdout_text("\\ No newline at end of file\n")
    flush_stdout()


def validate_python(source: str | bytes, filename: str | Path, *, stage: str = "Output") -> None:
    try:
        compile(source, str(filename), "exec", dont_inherit=True, optimize=0)
    except SyntaxError as exc:
        location = f" at line {exc.lineno}" if exc.lineno and exc.lineno > 0 else ""
        if location and exc.offset and exc.offset > 0:
            location += f", column {exc.offset}"
        msg = f"{stage} validation failed{location}: {exc.msg}"
        raise ValueError(msg) from exc


def fsync_directory(directory: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(directory, flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write(path: Path, data: bytes) -> None:
    import tempfile

    path = path.resolve(strict=True)
    mode = stat.S_IMODE(path.stat().st_mode)
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            tmp = Path(handle.name)
            if handle.write(data) != len(data):
                msg = "Incomplete write to temporary file"
                raise OSError(msg)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.chmod(mode)
        os.replace(tmp, path)
        tmp = None
        fsync_directory(path.parent)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def process_file(path: Path, options: Options) -> FileResult:
    try:
        raw = path.read_bytes()
        validate_python(raw, path, stage="Input")
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
        before = raw.decode(encoding)
        after = refactor_imports(
            before,
            include_from_imports=options.include_from_imports,
            keep_imports=options.keep_imports,
            conservative=options.conservative,
            skip=options.skip,
            max_passes=options.max_passes,
        )
        candidate = raw if after == before else after.encode(encoding)
        changed = candidate != raw
        if changed:
            validate_python(candidate, path, stage="Refactored output")
        return FileResult(
            path=path, changed=changed, before=before, after=after, candidate=candidate, encoding=encoding
        )
    except Exception as exc:
        return FileResult(path=path, error=f"{type(exc).__name__}: {exc}")


def process_all(paths: Sequence[Path], options: Options) -> list[FileResult]:
    from concurrent.futures import ThreadPoolExecutor

    if not paths:
        return []
    if options.jobs == 1 or len(paths) == 1:
        return [process_file(path, options) for path in paths]
    workers = min(options.jobs, len(paths))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="refactor") as pool:
        return list(pool.map(lambda path: process_file(path, options), paths))


def directory_key(path: Path) -> tuple[int, int] | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_dev, info.st_ino)


def discover(root: Path, options: Options) -> tuple[list[Path], list[str]]:
    excluder = Excluder(options.exclude)
    extensions = set(options.extensions)
    found: list[Path] = []
    problems: list[str] = []
    visited: set[tuple[int, int]] = set()

    def onerror(exc: OSError) -> None:
        target = exc.filename or str(root)
        problems.append(f"{target}: {exc.strerror or exc}")

    for dirpath, dirnames, filenames in os.walk(root, followlinks=options.follow_symlinks, onerror=onerror):
        current = Path(dirpath)
        try:
            rel_dir = current.relative_to(root)
        except ValueError:
            rel_dir = Path()

        def relative(name: str) -> str:
            return (rel_dir / name).as_posix()

        if options.follow_symlinks:
            key = directory_key(current)
            if key is None or key in visited:
                dirnames[:] = []
                continue
            visited.add(key)

        kept: list[str] = []
        for name in sorted(dirnames):
            if excluder.excluded(relative(name)):
                continue
            if options.follow_symlinks:
                child_key = directory_key(current / name)
                if child_key is None or child_key in visited:
                    continue
            kept.append(name)
        dirnames[:] = kept

        for name in sorted(filenames):
            path = current / name
            if path.suffix.lower() not in extensions:
                continue
            if excluder.excluded(relative(name)):
                continue
            found.append(path)

    found.sort(key=lambda path: path.as_posix())
    return found, problems


def collect_paths(options: Options) -> tuple[list[Path], list[str]]:
    if not options.paths:
        return discover(Path(), options)

    result: list[Path] = []
    problems: list[str] = []
    for path in options.paths:
        try:
            if path.is_dir():
                found, more = discover(path, options)
            elif path.is_file():
                if not os.access(path, os.R_OK):
                    problems.append(f"{path}: file is not readable")
                    continue
                found, more = [path], []
            else:
                problems.append(f"{path}: no such file or directory")
                continue
        except OSError as exc:
            problems.append(f"{path}: {exc}")
            continue
        result.extend(found)
        problems.extend(more)

    seen: set[str] = set()
    unique: list[Path] = []
    for path in result:
        try:
            resolved_str = str(path.resolve())
            key = resolved_str.lower() if os.name == "nt" else resolved_str
        except (OSError, RuntimeError, ValueError) as exc:
            problems.append(f"{path}: {exc}")
            continue
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)
    return unique, problems


def note(options: Options, message: str, *, verbose_only: bool = False) -> None:
    if options.quiet or (verbose_only and not options.verbose):
        return
    print(f"{PROG}: {message}", file=sys.stderr)


def report_problem(message: str) -> None:
    print(f"{PROG}: {message}", file=sys.stderr)


def report_file_error(path: Path, error: str, options: Options) -> None:
    suffix = "\nFile not written." if options.mode is Mode.write else ""
    print(f"{PROG}: {path}: {error}{suffix}", file=sys.stderr)


def run(options: Options) -> int:
    note(
        options,
        f"backend={options.backend.value} (requested={options.requested_backend.value}), mode={options.mode.value}",
        verbose_only=True,
    )
    paths, problems = collect_paths(options)
    for problem in problems:
        report_problem(problem)
    had_errors = bool(problems)

    if options.mode is Mode.stdout:
        if len(paths) != 1:
            report_problem(f"--stdout requires exactly one input file ({len(paths)} selected)")
            return 2
        if had_errors:
            return 2

    if not paths:
        note(options, "no Python files found")
        return 2 if had_errors else 0

    note(options, f"selected {len(paths)} file(s)", verbose_only=True)
    results = process_all(paths, options)
    changed_any = False

    for result in results:
        if result.error is not None:
            report_file_error(result.path, result.error, options)
            had_errors = True
            continue
        changed_any |= result.changed

        if options.mode is Mode.stdout:
            try:
                write_stdout_bytes(result.candidate, result.encoding)
            except BrokenPipeError:
                raise
            except (OSError, ValueError) as exc:
                report_file_error(result.path, f"error displaying result: {exc}", options)
                had_errors = True
            continue

        if options.mode is Mode.write:
            if result.changed:
                try:
                    atomic_write(result.path, result.candidate)
                except Exception as exc:
                    report_file_error(result.path, f"error writing file: {exc}", options)
                    had_errors = True
                    continue
                note(options, f"Updated: {result.path}")
            else:
                note(options, f"Unchanged: {result.path}", verbose_only=True)
            continue

        if options.mode is Mode.diff:
            if result.changed:
                try:
                    emit_diff(result.before, result.after, result.path, options.context, options.color)
                except BrokenPipeError:
                    raise
                except (OSError, UnicodeError, ValueError) as exc:
                    report_file_error(result.path, f"error displaying result: {exc}", options)
                    had_errors = True
            else:
                note(options, f"Unchanged: {result.path}", verbose_only=True)
            continue

        if options.mode is Mode.check:
            if result.changed:
                note(options, f"Would reformat: {result.path}")
            else:
                note(options, f"Unchanged: {result.path}", verbose_only=True)
            continue

        if options.mode is Mode.dry_run:
            if result.changed:
                note(options, f"Would update: {result.path}")
            else:
                note(options, f"Would leave unchanged: {result.path}", verbose_only=True)
            continue

        msg = f"unhandled mode: {options.mode}"
        raise AssertionError(msg)

    if had_errors:
        return 2
    if options.mode is Mode.check and changed_any:
        return 1
    return 0


def nonnegative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        msg = "expected an integer"
        raise argparse.ArgumentTypeError(msg) from exc
    if number < 0:
        msg = "must be >= 0"
        raise argparse.ArgumentTypeError(msg)
    return number


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        msg = "expected an integer"
        raise argparse.ArgumentTypeError(msg) from exc
    if number < 1:
        msg = "must be >= 1"
        raise argparse.ArgumentTypeError(msg)
    return number


def build_argparse_parser() -> argparse.ArgumentParser:

    parser = argparse.ArgumentParser(
        prog=PROG,
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Rewrite Python imports in place; with no paths, scan '.' recursively.",
        epilog=dedent(f"""\
            examples:
              {PROG}                         # rewrite every .py file under . recursively
              {PROG} src tests               # rewrite files and directories recursively
              {PROG} --diff -U 5 src         # preview a unified diff, no writes
              {PROG} --check .               # exit 1 if any file needs changes
              {PROG} --stdout app.py         # print one refactored file, no writes
              {PROG} --parser argparse       # force argparse even when Typer is installed

            explicit files are processed regardless of --ext; --ext and --exclude apply to
            directory discovery. Typer is used when installed, otherwise argparse is used.
            """),
    )
    parser.add_argument(
        "files",
        nargs="*",
        type=Path,
        metavar="FILE_OR_DIR",
        help="Files/directories to process. If omitted, recursively process Python files under '.'.",
    )
    parser.add_argument("--version", "-V", action="store_true", help="Show version and exit.")

    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--write",
        "-w",
        dest="mode",
        action="store_const",
        const=Mode.write,
        help="Rewrite files in place (default behavior).",
    )
    mode_group.add_argument(
        "--dry-run",
        "--no-write",
        "-n",
        dest="mode",
        action="store_const",
        const=Mode.dry_run,
        help="Report what would change without writing (does not print file contents).",
    )
    mode_group.add_argument(
        "--diff", "-d", dest="mode", action="store_const", const=Mode.diff, help="Show a unified diff without writing."
    )
    mode_group.add_argument(
        "--check",
        "-c",
        dest="mode",
        action="store_const",
        const=Mode.check,
        help="Exit 1 if any file would change; never write.",
    )
    mode_group.add_argument(
        "-s",
        "--stdout",
        dest="mode",
        action="store_const",
        const=Mode.stdout,
        help="Print the refactored bytes of exactly one file to stdout; never write.",
    )
    parser.set_defaults(mode=Mode.write)

    parser.add_argument(
        "-o",
        "--color",
        type=Color,
        choices=tuple(Color),
        default=Color.auto,
        help="Diff coloring: auto, always or never (auto honors NO_COLOR/FORCE_COLOR).",
    )
    parser.add_argument(
        "--context", "-U", type=nonnegative_int, default=3, metavar="N", help="Unified diff context lines (default: 3)."
    )
    parser.add_argument(
        "--conservative",
        "-C",
        action="store_true",
        help="Only unique standalone top-level imports and later uses; skip files with star imports.",
    )
    parser.add_argument(
        "-S",
        "--skip",
        action="append",
        metavar="NAME",
        help="Do not bind this module/attribute directly (repeatable/comma-separated, e.g. sys.stderr).",
    )
    parser.add_argument(
        "--keep-imports", "-k", action="store_true", help="Retain module bindings, e.g. for re-exports."
    )
    parser.add_argument(
        "-i",
        "--include-from-imports",
        action="store_true",
        help="Assume absolute from-imported objects are submodules. Unsafe for classes/functions.",
    )
    parser.add_argument(
        "-e",
        "--ext",
        "-E",
        "--extension",
        action="append",
        metavar="EXT",
        help="Directory-discovery extension (repeatable/comma-separated; default .py). Add .pyi for stubs.",
    )
    parser.add_argument(
        "-x",
        "--exclude",
        action="append",
        metavar="GLOB",
        help="Additional path glob to skip during directory discovery (repeatable/comma-separated).",
    )
    parser.add_argument(
        "-N", "--no-default-excludes", action="store_true", help="Do not apply the built-in directory excludes."
    )
    parser.add_argument(
        "--follow-symlinks",
        "-L",
        action="store_true",
        help="Follow directory symlinks during discovery (with loop protection).",
    )
    parser.add_argument(
        "--jobs",
        "--workers",
        "-j",
        type=positive_int,
        default=1,
        metavar="N",
        help="Number of files to process in parallel (default: 1).",
    )
    parser.add_argument(
        "-m",
        "--max-passes",
        type=positive_int,
        default=100,
        metavar="N",
        help="Maximum refactoring passes per file (default: 100).",
    )
    parser.add_argument("--quiet", "-q", action="store_true", help="Suppress non-error status messages.")
    parser.add_argument("--verbose", "-v", action="store_true", help="Print extra status messages.")

    backend_group = parser.add_argument_group("CLI backend")
    backend_group.add_argument(
        "-p",
        "--parser",
        dest="parser_backend",
        type=ParserBackend,
        choices=tuple(ParserBackend),
        default=ParserBackend.auto,
        metavar="BACKEND",
        help="Parser backend: auto, typer or argparse (default: auto).",
    )
    backend_group.add_argument(
        "-t",
        "--typer",
        dest="parser_backend",
        action="store_const",
        const=ParserBackend.typer,
        help="Force the Typer backend (error if Typer is unavailable).",
    )
    backend_group.add_argument(
        "-a",
        "--argparse",
        "-O",
        "--no-typer",
        dest="parser_backend",
        action="store_const",
        const=ParserBackend.argparse,
        help="Force the argparse backend, even if Typer is installed.",
    )
    return parser


def run_argparse(args: Sequence[str], *, backend: ParserBackend, requested: ParserBackend) -> int:
    parser = build_argparse_parser()
    namespace = parser.parse_args(list(args))
    if namespace.version:
        print(f"{PROG} {VERSION}")
        return 0
    try:
        options = build_options(
            files=namespace.files,
            mode=namespace.mode,
            color=namespace.color,
            context=namespace.context,
            conservative=namespace.conservative,
            skip=namespace.skip,
            keep_imports=namespace.keep_imports,
            include_from_imports=namespace.include_from_imports,
            extensions=namespace.ext,
            exclude=namespace.exclude,
            no_default_excludes=namespace.no_default_excludes,
            follow_symlinks=namespace.follow_symlinks,
            jobs=namespace.jobs,
            max_passes=namespace.max_passes,
            quiet=namespace.quiet,
            verbose=namespace.verbose,
            backend=backend,
            requested_backend=requested,
        )
        return run(options)
    except UsageError as exc:
        parser.error(str(exc))
        return 2  # pragma: no cover


def before_separator(argv: Sequence[str]) -> list[str]:
    result: list[str] = []
    for arg in argv:
        if arg == "--":
            break
        result.append(arg)
    return result


def requested_backend(argv: Sequence[str]) -> ParserBackend:
    requested = ParserBackend.auto
    head = before_separator(argv)
    for index, arg in enumerate(head):
        if arg in {"--argparse", "--no-typer"}:
            requested = ParserBackend.argparse
        elif arg == "--typer":
            requested = ParserBackend.typer
        elif arg == "--parser":
            if index + 1 < len(head):
                with contextlib.suppress(ValueError):
                    requested = ParserBackend(head[index + 1])
        elif arg.startswith("--parser="):
            with contextlib.suppress(ValueError):
                requested = ParserBackend(arg.split("=", 1)[1])
    return requested


def system_exit_code(exc: SystemExit) -> int:
    code = exc.code
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    print(code, file=sys.stderr)
    return 1


def silence_broken_pipe() -> None:
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)
    except (OSError, ValueError, AttributeError):
        pass


def run_cli(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    requested = requested_backend(args)
    try:
        return run_argparse(args, backend=ParserBackend.argparse, requested=requested)
    except SystemExit as exc:
        return system_exit_code(exc)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return run_cli(argv)
    except KeyboardInterrupt:
        print(f"\n{PROG}: interrupted", file=sys.stderr)
        return 130
    except BrokenPipeError:
        silence_broken_pipe()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
