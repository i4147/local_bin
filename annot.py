#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: annot.py, a LibCST-based type-annotation inferrer.

PURPOSE & SCOPE
- Implement "annot": a CLI that parses Python files with LibCST (libcst as cst), infers
  parameter, return, module-level and self-attribute type annotations from local
  evidence, rewrites the source, and validates that nothing but annotations changed.
  Supports stripping annotations, check/diff/backup modes, multi-pass inference, a
  process pool, and an on-disk resume cache. Shebang
  "#!/data/data/com.termux/files/usr/bin/env python"; "from __future__ import
  annotations" first; on Python >= 3.12 import NotRequired and override from typing,
  else from typing_extensions.
- Dependencies: libcst (including libcst.codemod AddImportsVisitor and
  libcst.helpers.filter_node_fields), loguru (imported locally inside functions), and
  a sibling module dh exporting SKIP_DIRS, a frozenset of directory names pruned
  during file collection. Everything else is stdlib.
- Module works as a library (build_ctx, annotate_source, strip_annotations,
  repair_imports, validate_result, check_equivalence) and as a CLI returning an int.

CLI SURFACE (argparse in main; prog "annot"; description "Infer and insert type
annotations into Python files.")
- paths: nargs="*", type=Path, default [Path()], help "Files or directories to process
  (default: '.')."
- --jobs/-j: type=int, default DEFAULT_JOBS (4), help "Parallel worker count (default
  4)." --passes/-p: type=int, default DEFAULT_PASSES (6), help "Max annotation passes
  per file (default 6)."
- -s/--style: choices ("auto", "pep604", "optional"), default "auto", help "Union
  rendering style."
- --in-place/-i: "Write annotations back to the source files." -c/--check: "Don't
  write; exit 1 if any file would change." --diff/-d: "Print a unified diff of
  changes." -S/--strip: "Remove existing annotations instead of adding." -b/--backup:
  "Write ``.bak`` backups before modifying files." -n/--no-future: "Do not add ``from
  __future__ import annotations``." -r/--resume: "Resume from a previous run using the
  cache." -N/--no-cache: "Disable the on-disk cache entirely." -C/--cache-dir:
  type=Path, default None, "Directory to store the cache file." All flags store_true
  except --cache-dir. --verbose/-v and --quiet/-q take no help text.

EXECUTION MODEL (main(argv) -> int)
- main: local "from loguru import logger"; logger.remove(); unless quiet, add a
  stderr sink at level DEBUG when verbose else INFO.
- _collect_python_files(paths): each path resolve()d; a file is included iff its
  suffix is ".py"; a directory is os.walked pruning dir names in SKIP_DIRS or starting
  with "."; files ending ".py" collected; deduplicated preserving order.
- No files: logger.warning("No Python files matched."); return 0.
- Cache: None with --no-cache, else ResumeCache((args.cache_dir or Path.cwd()) /
  CACHE_DEFAULT_NAME) where CACHE_DEFAULT_NAME = ".annot_cache.json"; with --resume
  log "Resuming with {len(cache)} cached entries from {cache.path}".
- SIGINT handler installed when a cache exists: first interrupt sets a flag, logs
  "Interrupt received " + chr(0x2014) + " finishing current file and saving cache" +
  chr(0x2026) and flushes the cache; a second interrupt logs "Second interrupt " +
  chr(0x2014) + " forcing exit." and raises SystemExit(130).
- opts dict keys: resume, jobs, passes, style, in_place, check, diff, strip, backup,
  add_future (not args.no_future), quiet. results = _run_batch(files, opts, cache,
  interrupt, verbose=args.verbose); finally cache.flush(force=True) when present.
- _run_batch: sequential (per-file _process_single, cache flush and _log_result after
  each, stop on interrupt) when jobs <= 1 or a single file; otherwise
  ProcessPoolExecutor(max_workers=jobs) submitting _process_file_worker with
  str(path.resolve()) and opts. Cache hits are consumed and logged immediately
  (skipped count); as_completed results are cached (keyed by resolved path, only when
  src_sha256 is non-empty) and flushed per file; worker exceptions become results
  with status "error" and error "{type}: {exc}"; KeyboardInterrupt flushes the cache
  and re-raises; finally pool.shutdown(wait=True, cancel_futures=True). With skips
  and not quiet: log "Skipped {n} file(s) already processed (cache hit).".
- _process_single: with resume and a cache hit, return the cached result (adds
  "cached": True, "elapsed": 0.0); else run the worker and store the entry.
- _process_file_worker(path_str, opts): --strip routes to _strip_file else
  _annotate_file; cst.ParserSyntaxError -> status "parse-error", error
  "ParserSyntaxError: {exc}"; any other exception -> status "error", error
  "{type name}: {exc}". Both include empty edits/imports and empty sha fields.
- Exit code via _summarize: log "Done: " plus "k=v" pairs sorted by status; return 1
  when any status is in ERROR_STATUSES (rejected, compile-error, undefined-name,
  encoding-error, infer-error, parse-error, write-error); also 1 with --check when
  any status is "changed"; else 0. Note status "error" (generic worker failure) is
  not in ERROR_STATUSES: it neither fails the run nor logs above DEBUG.

FILE PIPELINE
- _annotate_file(path, opts, started): read bytes; parsed = cst.parse_module(raw);
  work with parsed.code and parsed.encoding; sha256 of the original code (encoded)
  and of the raw bytes. Multi-pass loop, at most max(1, passes) iterations: ctx =
  build_ctx(path, current_text, encoding, style_override=opts style); new_text,
  edits, imports = annotate_source(ctx, add_future=opts add_future); stop when no
  edits or unchanged text; accumulate edit details and import descriptors. Then
  repair_imports(current_text) inside try/except (exceptions ignored) merging its
  added imports. changed = sha256 of result differs from the original.
- Result dict: file, status "changed"/"unchanged", edits, imports, error "", src and
  out sha256, elapsed (time.monotonic delta). When changed: validate_result first -
  a validation failure replaces status/error and returns early (no write, no diff);
  --diff attaches unified-diff lines (difflib.unified_diff, keepends, n=3,
  fromfile=tofile=str(path)) plus added/removed counts (lines starting "+" / "-"
  excluding "+++"/"---"); --in-place (and not --check) optionally writes a backup
  path.with_suffix(path.suffix + ".bak") containing the original raw bytes, then
  writes the new text encoded with the original encoding, setting status "written".
- _strip_file: single strip_annotations pass over the original code; compile() check
  (failure -> status "compile-error", error "stripped result does not compile: {e}");
  the same diff/backup/in-place logic keyed on opts values (in_place and not check).
- validate_result(old_tree, path, encoding, new_text) -> (status, error):
  reparse failure -> ("compile-error", "syntax error after edit: {e}"); structural
  mismatch -> ("rejected", "CST changed beyond annotations"); compile() failure ->
  ("compile-error", "result does not compile: {e}"); annotation names introduced that
  are neither defined in the new tree nor type parameters -> ("undefined-name",
  "annotation(s) use undefined name(s): {sorted names}"); encoding round-trip failure
  (text.encode(encoding) must succeed and decode back identically) ->
  ("encoding-error", detail); else ("changed", "").
- Equivalence: _normalize_cst strips every param/return annotation, converts AnnAssign
  to Assign (valueless ones removed), drops module-level Import/ImportFrom, then
  compares nested (class name, ((field name, value), ...)) tuples built via
  filter_node_fields(show_defaults=False, show_syntax=False, show_whitespace=False).
  check_equivalence(old, new_text) exposes the same comparison returning
  (bool, message).
- _log_result(result, verbose): ERROR_STATUSES -> logger.error("{file}: {error}");
  changed/written -> logger.info("{file}: {status} ({n} edits)") plus per-edit
  logger.debug when verbose; otherwise only verbose logger.debug. Diff lines go to
  sys.stderr, ANSI-colored when _color_active() (no NO_COLOR env, TERM != "dumb",
  stderr isatty): "+++"/"---" bold white, "@@" cyan, "+" green, "-" red, context
  gray, each wrapped with the color then chr(27) + "[0m".

RESUME CACHE
- CacheEntry (dataclass, slots): src_sha256, out_sha256, status, edits list, imports
  list, timestamp, elapsed, error, diff list, added, removed.
- ResumeCache(path): thread-locked entries dict keyed by str(resolved path). _load
  reads JSON {"version": 1, "updated": iso, "entries": {...}}; a version mismatch
  yields an empty cache; malformed entries (KeyError/TypeError/ValueError) are
  skipped. get/put/__contains__/__len__ under the lock; put marks dirty. flush(force=
  False) writes only when dirty or forced: payload {"version": CACHE_VERSION,
  "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "entries":
  {key: asdict(entry)}} serialized with json.dumps(indent=2, sort_keys=True) to a
  sibling temp file (name + ".tmp") then os.replace; OSError logs "Failed to flush
  cache to {path}: {exc}".
- _cache_hit(path, cache): entry exists, its status is not in ERROR_STATUSES, and
  sha256 of the current file bytes equals entry.src_sha256.

CONTEXT MODEL
- FileCtx (dataclass, slots): path, text, encoding, tree (cst.Module),
  future_annotations, style, plus mutable state: defined_names, needed (typing
  names), need_re, need_path, module_consts, class_bases, class_attr_types,
  class_method_returns, class_method_returns_all, module_classes, method_returns,
  local_returns, local_types, func (current cst.FunctionDef | None), param_types.
  has_name(name): defined or a builtin type name. can_use(name): builtins, names
  starting "cst."/"re."/"subprocess.", or defined. request(typ): returns typ while
  recording required typing names (word-boundary regex per TYPING_NAMES member),
  need_path when Path appears, need_re when "re." appears.
- build_ctx(path, text, encoding, *, style_override="auto", tree=None): parse unless
  a tree is given; future = has "from __future__ import annotations"; style =
  override when pep604/optional, else "pep604" when future or PEP 604 pipe-None
  occurrences >= Optional[/Union[ occurrences, else "optional". Then collect defined
  names (imports and aliases, function/class/type-alias names, assign/annassign
  targets, for/with targets, except handler names, params), module-level constants
  (top-level assigns and AnnAssigns), module_classes (class name -> method name
  set), per-class method returns, and module-wide most-common method returns.
- load_ctx(path, *, style_override="auto"): read bytes, cst.parse_module, build_ctx
  with parsed.code/parsed.encoding and the pre-parsed tree.

PARAMETER INFERENCE (infer_param_type cascade; params without existing annotations)
- Skip self/cls/mcs (inside a class or first positional). In classes with cst
  imported, params named original_node/updated_node/node get "cst.{Kind}" derived
  from the visit_/leave_ method-name prefix (else cst.CSTNode); node params of
  ast.NodeVisitor/NodeTransformer subclasses get "ast.{Kind}".
- Names that look like tree-sitter nodes (attribute-usage scoring: TS_ATTRS beats
  AST_ATTRS) get "Any". *args/**kwargs: "_"-prefixed -> Any; else the evidence type
  when it is one of str/int/float/bool/bytes, else Any. Functions decorated with
  @override (Name or Attribute) are skipped entirely. A parameter used as a
  percent-format template (param % tuple/dict/list/name) gets "Any".
- Evidence (function-body scan skipping lambdas and annotations): attribute access on
  the parameter scored via the ATTR_EVIDENCE table list (Path/str/bytes/dict/list/
  set/TextIO/Match/CompletedProcess/Response/datetime attribute sets with integer
  weights and hard flags); call evidence: command subprocess calls (first positional
  or args=) -> Command hard 8; os.path string helpers -> str hard 6; json/pickle
  dump/load -> FileLike hard 8; shutil copy/move -> Path hard 5 (+str 2); builtin
  constructor calls per CALL_EVIDENCE (Path 12 hard, open 6 hard, str 8, int/float/
  bool/bytes 8 hard, print/repr 2, range 4); passing the param itself as a callback
  -> Callable hard 10; sequence builtins -> Sequence 3; iteration builtins (iter,
  list, sorted, enumerate, ...) with the param first -> Iterable hard 5; param.decode
  -> bytes hard 10; param.encode -> str hard 10; parameterless Path-ish method calls
  (exists/is_file/is_dir/mkdir/unlink) -> Path hard 10; positional open/Path ->
  Path hard 6; comparisons against literals -> that type 3; binary + with int/str/
  float literal -> 4; for-loop iteration -> Iterable hard 4 (plus a loop-body scan
  adding PathElem/StrElem 3); comprehension iteration -> Iterable hard 4; subscript
  with a string literal -> Mapping and dict hard 5, other literal -> Sequence 4, slice
  -> Sequence 4; f-string interpolation -> str 3; assignment to the parameter ->
  Any 6 (conflict signal).
- evidence_to_type: prefer the hard pool, else weighted counts; best by score with
  ties broken by the PRIORITIES order (Response, CompletedProcess, datetime, Match,
  Path, TextIO, FileLike, bytes, set, list, dict, Mapping, Sequence, Iterable,
  Callable, float, int, bool, str; unknown 99); map through EVIDENCE_TYPES (Command
  -> str, FileLike -> TextIO, Match -> "re.Match[str]", Response -> Any,
  CompletedProcess -> "subprocess.CompletedProcess[str]", datetime -> Any, dict ->
  "dict[str, Any]", list -> "list[Any]", set -> "set[Any]", Sequence ->
  "Sequence[Any]", Iterable -> "Iterable[Any]", Callable -> "Callable[..., Any]");
  Path demoted to str when Path is not defined in the module; Iterable[Any] plus
  PathElem evidence -> Sequence[Path] (or Sequence[str] without Path).
- Decision order after evidence: default-value type wins except: str default with
  Path evidence >= 10 -> Path; str/int/float/bytes default contradicted by evidence
  -> evidence type (wrapped Optional when the default is None); bool default stays
  bool unless str and int evidence both >= 10 -> Any; non-Any defaults (including
  container defaults and Path) are used directly (a dict default other than
  "dict[str, Any]" is discarded). Then name-based hints (skipped for names of at most
  2 characters when hard evidence exists): NAME_HINTS/suffix rules below. Then the
  evidence type, unless >= 3 distinct signals with conflicting pairs (Path/str/dict/
  TextIO versus list, both >= 6) -> Any. Then container default; None default with
  name timezone/tz -> Optional[str]; "_"-prefixed names -> no annotation; final
  fallback "Any". None defaults wrap the chosen type via the style (X | None vs
  Optional[X], Union inside Optional for unions in optional style).
- name_based_type (lowercased): ast-node expression names (node/expr/stmt/tree/...)
  -> "ast.X" when ast is imported; node/original_node/updated_node with cst ->
  cst.CSTNode; tree with cst -> cst.Module; ANY_OBJECT_NAMES (event, lock, client,
  session, ...) -> Any; ITERABLE_NAMES (it, iterable, seq, gen, stream, rows) ->
  Iterable[Any]; bytes suffixes/names -> bytes; path-like names (PATH_LIKE_NAMES or
  *_path/_file/_folder/_dir suffixes) -> Path or str when Path is undefined;
  CONTAINER_NAMES (items, lines, paths, ...) -> list[Any] ("argv" -> list[str]),
  set-ish -> set[str], dict-ish -> dict[str, Any]; args/cli_args -> list[Any], argv
  -> list[str]; NAME_HINTS exact matches (name/text/msg -> str, count/n/size -> int,
  verbose/force/dry_run -> bool, timeout/delay -> float, ...); index/cache/lookup/
  table/registry/packages -> dict[str, Any]; STR_SUFFIXES/_name/_text/... -> str;
  INT_SUFFIXES/_count/_size/... -> int; BOOL_SUFFIXES/_flag/... and is_/has_/should_/
  use_/allow_/can_/enable_ prefixes -> bool; signum names -> int; cls/klass -> Any;
  CALLABLE_HINTS (callback, func, handler, predicate, ...) -> Callable[..., Any];
  list_*/all_* -> list[Any]; dict_*/map_* -> dict[str, Any].
- param_annotations(ctx, func, in_class): iterate params in order posonly, positional,
  *args, keyword-only, **kwargs; skip already-annotated and duplicate names; first
  positional is_first; vararg/kwarg have no default and are keyed "*name"/"**name".

EXPRESSION & RETURN INFERENCE
- infer_expr(ctx, node, depth=0) returns "" beyond MAX_INFER_DEPTH (6). Literals:
  int/float/complex; f-strings and str literals -> str (bytes literal -> bytes);
  True/False -> bool; None -> None. Names resolve through local types, parameter
  annotations, module constants, local function returns, and __file__/__name__ ->
  str. Sequences: tuples shaped up to MAX_TUPLE_ELEMENTS (4) element types else
  "tuple[T, ...]" or tuple[Any, ...]; list/set of the joined element types. Dicts ->
  dict[joined keys, joined values] (Any for unions). Comprehensions -> list[T]/
  set[T]/dict[K, V]/Iterator[T]. Operators: str + or % with a str operand -> str;
  numeric arithmetic -> float on divide or a float operand else the numeric type;
  unary not -> bool; boolean ops of bools -> bool else the join. Comparisons -> bool;
  IfExp joins branches; NamedExpr/Await/Starred unwrap. Subscript returns element
  types: dict[...] -> value type, list/set[...] -> element, tuple[...] -> first,
  str/bytes[...] -> str. sys.stdin/stdout/stderr -> TextIO.
- Calls: container constructors without positional args or default_factory (list,
  dict, set, tuple, frozenset, OrderedDict, defaultdict) map via CONTAINER_CALLS;
  Path(...) -> Path (records need_path); builtin calls map via BUILTIN_CALL_RETURNS
  (len -> int, sorted -> list[Any], open -> TextIO, divmod -> tuple[int, int], ...);
  calls of module classes -> the class name; parameters typed Callable -> Any. Dotted
  calls consult module constants, then MODULE_CALL_RETURNS by longest module prefix
  (subprocess.run -> CompletedProcess[str], os.listdir -> list[str], json.dumps ->
  str, re.compile -> re.Pattern[str], ...), then MODULE_ATTR_RETURNS, then
  str./Path.-prefixed METHOD_RETURNS, then receiver-based inference: Path or str
  receivers -> METHOD_RETURNS; bytes.decode/hex -> str; re.Match/Any receivers ->
  match methods (group/expand -> str, groupdict -> Any, groups -> tuple[Any, ...],
  span -> tuple[int, int], start/end -> int); dict.get with a second positional arg
  -> that argument's type else Any; self/cls calls consult class method-return maps;
  final fallback METHOD_RETURNS then the receiver class's method returns.
- Attributes: module constants first; os.sep/os.linesep/os.pathsep/sys.platform/
  sys.executable/sys.version -> str; sys.argv -> list[str]; Path attributes (parent
  -> Path; name/stem/suffix/anchor/drive -> str; suffixes -> list[str]; parts ->
  tuple[str, ...]); CompletedProcess.returncode -> int, .stdout/.stderr -> str;
  self/cls attributes -> class attribute types.
- join_types: split unions at top level, dedupe preserving order, widen all-numeric
  sets (complex > float > int), merge two members via merge_generics (same base and
  arity, element-wise merge with Any absorption and numeric widening) else Any, more
  than two distinct -> Any, then wrap None as X | None or Optional[X] per style.
- infer_return_type(ctx, func, in_class): base-class rules first (BASE_METHOD_RETURNS
  exact pairs; ast NodeTransformer/NodeVisitor visit_ -> ""; CSTTransformer leave_ ->
  cst.CSTNode; CSTVisitor/CSTTransformer visit_ -> "bool | None"; FileSystemEventHandler
  on_* -> None); factory functions (>= 2 statements, final return of a name defined
  by an earlier nested def) -> Callable[..., Any]; dunders map via DUNDER_RETURNS
  (__init__ -> None, __str__/__repr__ -> str, __len__/__hash__ -> int, comparisons ->
  bool, ...); generators -> Iterator[T] from joined yield values (yield from
  list/set/tuple[X] contributes X); no returns -> NoReturn when the body always
  raises (<= 2 statements ending in raise, an if/else both raising, or a with-block
  ending in raise) else None; returns with unknown types only annotate shaped tuples
  (all returns tuple/list literals of one arity >= 2 -> tuple[...]); mixed distinct
  non-None types (>= 2 that do not join into a tuple) -> ""; bool requires every
  return to be bool; the joined type must not be empty or in ANY_ONLY; finally, when
  control flow can fall through the function (stmt_falls_through), join with None.
- Control-flow helpers: Return/Raise and expression calls to .exit/.error (sys.exit,
  os._exit, parser.error, or any dotted name ending .exit/.error) do not fall
  through; If needs both branches; "while True" without an enclosing break does not
  fall through; With follows its body; Try checks finally, body, handlers, orelse;
  Match falls through when any case does or there are none.

TRANSFORMATION & IMPORTS
- _AnnotateTransformer (CSTTransformer) drives rewriting with a module/class/function
  state stack on FileCtx: module-level simple assigns to a single Name (non-dunder
  except __version__/__all__, no parens, inferable non-None type, unions only in
  pep604 style, value a Call only when it is Path(...) with Path defined) become
  AnnAssigns; per-class state (bases, method returns, attribute types) is swapped on
  ClassDef entry/exit; per-function state (current func, existing param annotation
  types, local returns, local types) is swapped on FunctionDef entry; leave_FunctionDef
  applies param annotations and the inferred return annotation (preserving default
  spacing); __init__ bodies of ctor-heavy classes (>= 50% of self.X stores come from
  parameters, no risky base classes) annotate "self.X = value" assigns as
  "self.X: T = value"; leave_Assign converts recorded module/attribute assigns to
  AnnAssign preserving whitespace. Every applied change records an Edit(kind, detail):
  ("param", "{fname}({key}): {typ}"), ("return", "{fname} -> {typ}"), ("module",
  "{name}: {typ}"), ("attr", "self.{name}: {typ}").
- annotate_source(ctx, add_future=True): run the transformer; when add_future and any
  edit contains "|" and the file lacks the future import and the style is pep604,
  request it; then _apply_needed_imports via libcst.codemod AddImportsVisitor:
  sorted typing names from ctx.needed not already defined, "import re" when need_re,
  "from pathlib import Path" when need_path, "from __future__ import annotations"
  when need_future - each only when the name/module is not already defined; returns
  (new code, edits, list of added import descriptors).
- repair_imports(text): standalone pass that collects names referenced by param/
  return/AnnAssign annotations (including names inside string annotations via a
  word-leaf regex), and adds missing TYPING_NAMES imports, "import re" when "re." is
  used, and Path when referenced - never the future import. Returns (code, added).
- strip_annotations(text) via _AnnotationRemover: removes parameter annotations,
  return annotations, and AnnAssigns that carry values (converted to plain Assign);
  valueless AnnAssigns stay; classes that are annotation-driven (decorator
  dataclass/define/frozen/attrs or base NamedTuple/TypedDict/BaseModel/
  DeclarativeBase, matched on the last dotted segment) keep all their AnnAssigns.
  Records Edit kinds strip-param/strip-return/strip-ann with the removed text.

HINT DATA TABLES (module-level dicts/sets/frozensets/tuples; data-driven, exactness
matters more than the specific split between tables)
- BUILTIN_TYPES, NUMERIC {"int","float","complex"}, TYPING_NAMES (Any, Optional,
  Union, Iterator, Iterable, Sequence, Mapping, MutableMapping, TextIO, IO, Callable,
  Generator, AsyncIterator, AsyncIterable, NoReturn, TypeVar, ClassVar, Final,
  Literal, TypedDict, NamedTuple, Protocol, overload, cast, TYPE_CHECKING, Self).
- ATTR_EVIDENCE: tuple of (attribute->weight dict, type, hard flag) triples over
  PATH_ATTRS, STR_ATTRS, RICH_STR_ATTRS, BYTES_ATTRS, DICT_ATTRS, RICH_DICT_ATTRS,
  LIST_ATTRS, SET_ATTRS, FILE_ATTRS, FILE_STR_ATTRS, MATCH_ATTRS, MATCH_RICH,
  PROCESS_ATTRS, PROCESS_RICH, REQUESTS_ATTRS, DT_ATTRS.
- NAME_HINTS, PATH_LIKE_NAMES, EXPR_NAME_HINTS, CONTAINER_NAMES, CALLABLE_HINTS,
  ANY_OBJECT_NAMES, ITERABLE_NAMES, BYTES_SUFFIXES, BYTES_NAMES, STR_SUFFIXES,
  INT_SUFFIXES, BOOL_SUFFIXES, BOOL_PREFIXES: name/suffix -> type heuristics.
- BUILTIN_CALL_RETURNS, CONTAINER_CALLS, METHOD_RETURNS, MODULE_CALL_RETURNS,
  MODULE_ATTR_RETURNS, DUNDER_RETURNS, BASE_METHOD_RETURNS, DUNDER_CONST_OK,
  RISKY_BASES, ANNOTATION_DRIVEN_DECORATORS {dataclass, define, frozen, attrs},
  ANNOTATION_DRIVEN_BASES {NamedTuple, TypedDict, BaseModel, DeclarativeBase},
  PRIORITIES, ANY_ONLY, EVIDENCE_TYPES, CALL_EVIDENCE, SEQUENCE_CALLS, ITER_CALLS,
  STR_PASS_CALLS, FILE_PASS_CALLS, PATH_PASS_CALLS, COMMAND_PASS_CALLS,
  PATH_CALL_ATTRS, TS_ATTRS, AST_ATTRS, ERROR_STATUSES, VARARG "__VARARG__", KWARG
  "__KWARG__".

CONSTANTS
- Tunables: DEFAULT_JOBS 4; DEFAULT_PASSES 6; MAX_INFER_DEPTH 6; MAX_TUPLE_ELEMENTS
  4; MIN_CTOR_STORE_RATIO 0.5; MIN_DIFF_MATCH_RATIO 0.4 (declared, currently
  unused); HIGH_EVIDENCE_SCORE 10; CONFLICT_EVIDENCE_SCORE 6; MIN_CONFLICT_SIGNALS
  3; ALWAYS_RAISES_MAX_STMTS 2; MIN_FACTORY_BODY_STMTS 2; SHORT_NAME_MAX_LEN 2;
  TWO_ARGS_COUNT 2; FALLBACK_PRIORITY 99; CACHE_VERSION 1; CACHE_DEFAULT_NAME
  ".annot_cache.json". ERROR_STATUSES also declares infer-error and write-error,
  which the pipeline never produces. ANSI colors for diffs; DIFF_STYLES includes an
  unused "meta" entry.
- Regexes compiled at import: PEP604 pipe-None, generic "Name[args]", iterable
  element extraction, name-leaf, yield-from container, bare "re." usage - plus
  atom_re(name) building cached word-boundary patterns per name.

EDGE CASES & ERROR HANDLING
- A file that fails LibCST parsing becomes parse-error and never raises; worker
  crashes never abort the batch. Cache writes are atomic; a corrupt or version-
  mismatched cache file is silently ignored.
- Encoding safety: results must re-encode through the file's detected encoding, so
  files that cannot round-trip are rejected with encoding-error and never written.
- Structural safety: any change beyond annotations (CST comparison with whitespace,
  defaults, and syntax hidden) rejects the file; the new text must also compile().
- Undefined names introduced by inferred annotations are rejected; repair_imports
  runs after the multi-pass loop to backfill missing typing imports.
- SIGINT is cooperative: finish the current file, flush the cache, exit 0 via the
  normal summary (or 130 on a second press). --check and --diff never write.
- Backup files are the raw original bytes with a ".py.bak"-style double suffix.

NON-FUNCTIONAL
- Determinism: single-threaded per file; parallelism only across files; sorted
  import insertion; order-preserving unions. Multi-pass inference converges because
  earlier passes annotate names later passes read.
- Performance: one LibCST parse per pass per file; process pool with configurable
  jobs; cache prevents reprocessing unchanged files across runs (--resume).
- Portability: Linux/Termux first; no Windows-specific code; Python 3.11+; below 3.12
  the NotRequired/override imports come from typing_extensions.
- Logging via loguru to stderr only; --quiet silences everything; --verbose logs
  each edit and unchanged files at DEBUG."""

from __future__ import annotations
import argparse
import builtins
import contextlib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, Iterable, TypedDict, cast

from dh import SKIP_DIRS
import libcst as cst


if TYPE_CHECKING:
    from collections.abc import Iterator


if sys.version_info >= (3, 12):
    from typing import NotRequired, override
else:
    from typing_extensions import NotRequired, override


DEFAULT_JOBS: int = 4
DEFAULT_PASSES: int = 6
MAX_INFER_DEPTH: int = 6
MAX_TUPLE_ELEMENTS: int = 4
MIN_CTOR_STORE_RATIO: float = 0.5
MIN_DIFF_MATCH_RATIO: float = 0.4
HIGH_EVIDENCE_SCORE: int = 10
CONFLICT_EVIDENCE_SCORE: int = 6
MIN_CONFLICT_SIGNALS: int = 3
ALWAYS_RAISES_MAX_STMTS: int = 2
MIN_FACTORY_BODY_STMTS: int = 2
SHORT_NAME_MAX_LEN: int = 2
TWO_ARGS_COUNT: int = 2
FALLBACK_PRIORITY: int = 99
BUILTIN_TYPES: set[str] = {
    "int",
    "float",
    "complex",
    "bool",
    "str",
    "bytes",
    "bytearray",
    "list",
    "dict",
    "set",
    "frozenset",
    "tuple",
    "object",
    "type",
    "range",
    "None",
}
NUMERIC: set[str] = {"int", "float", "complex"}
TYPING_NAMES = frozenset({
    "Any",
    "Optional",
    "Union",
    "Iterator",
    "Iterable",
    "Sequence",
    "Mapping",
    "MutableMapping",
    "TextIO",
    "IO",
    "Callable",
    "Generator",
    "AsyncIterator",
    "AsyncIterable",
    "NoReturn",
    "TypeVar",
    "ClassVar",
    "Final",
    "Literal",
    "TypedDict",
    "NamedTuple",
    "Protocol",
    "overload",
    "cast",
    "TYPE_CHECKING",
    "Self",
})
_TYPING_PATTERNS: dict[str, re.Pattern[str]] = {
    name: re.compile(rf"(?<![\w.]){re.escape(name)}(?![\w.])") for name in (*TYPING_NAMES, "Path")
}
PATH_ATTRS: dict[str, int] = {
    "resolve": 6,
    "read_text": 8,
    "write_text": 8,
    "read_bytes": 8,
    "write_bytes": 8,
    "is_file": 6,
    "is_dir": 6,
    "exists": 6,
    "unlink": 8,
    "mkdir": 8,
    "rglob": 8,
    "iterdir": 8,
    "relative_to": 6,
    "as_posix": 6,
    "expanduser": 6,
    "with_suffix": 6,
    "with_name": 6,
    "is_symlink": 6,
    "glob": 6,
    "is_absolute": 6,
    "touch": 6,
    "chmod": 6,
}
STR_ATTRS: dict[str, int] = {
    "strip": 4,
    "lstrip": 4,
    "rstrip": 4,
    "splitlines": 5,
    "split": 3,
    "rsplit": 3,
    "lower": 5,
    "upper": 5,
    "casefold": 5,
    "startswith": 6,
    "endswith": 6,
    "zfill": 4,
    "isdigit": 5,
    "isalpha": 5,
    "isalnum": 5,
    "isspace": 5,
    "capitalize": 4,
    "title": 4,
    "removesuffix": 4,
    "removeprefix": 4,
}
RICH_STR_ATTRS: dict[str, int] = {"replace": 3, "join": 4, "encode": 5, "format": 2, "partition": 3, "rpartition": 3}
BYTES_ATTRS: dict[str, int] = {"decode": 8}
DICT_ATTRS: dict[str, int] = {"keys": 5, "setdefault": 6, "popitem": 5, "get": 2}
RICH_DICT_ATTRS: dict[str, int] = {"items": 3, "values": 2, "update": 2}
LIST_ATTRS: dict[str, int] = {"append": 5, "extend": 4, "insert": 4, "sort": 4, "reverse": 4}
SET_ATTRS: dict[str, int] = {"discard": 5, "issubset": 5, "issuperset": 5, "symmetric_difference": 5}
FILE_ATTRS: dict[str, int] = {
    "readlines": 8,
    "readline": 6,
    "writelines": 8,
    "fileno": 8,
    "readable": 8,
    "writable": 8,
    "truncate": 8,
    "read": 4,
    "write": 3,
    "seek": 4,
    "tell": 3,
}
FILE_STR_ATTRS: dict[str, int] = {"seek": 3, "tell": 3, "read": 2, "write": 2}
MATCH_ATTRS: dict[str, int] = {"groupdict": 8, "groups": 8, "span": 6}
MATCH_RICH: dict[str, int] = {"group": 4, "expand": 3}
PROCESS_ATTRS: dict[str, int] = {"returncode": 8, "check_returncode": 8}
PROCESS_RICH: dict[str, int] = {"stdout": 3, "stderr": 3}
REQUESTS_ATTRS: dict[str, int] = {
    "json": 4,
    "raise_for_status": 8,
    "content": 6,
    "iter_content": 8,
    "text": 2,
    "status_code": 6,
}
DT_ATTRS: dict[str, int] = {"isoformat": 8, "timestamp": 8, "strftime": 6}
ATTR_EVIDENCE: tuple[tuple[dict[str, int], str, bool], ...] = (
    (PATH_ATTRS, "Path", True),
    (STR_ATTRS, "str", True),
    (RICH_STR_ATTRS, "str", True),
    (BYTES_ATTRS, "bytes", True),
    (DICT_ATTRS, "dict", True),
    (RICH_DICT_ATTRS, "dict", True),
    (LIST_ATTRS, "list", True),
    (SET_ATTRS, "set", True),
    (FILE_ATTRS, "TextIO", True),
    (FILE_STR_ATTRS, "str", False),
    (MATCH_ATTRS, "Match", True),
    (MATCH_RICH, "Match", False),
    (PROCESS_ATTRS, "CompletedProcess", True),
    (PROCESS_RICH, "CompletedProcess", False),
    (REQUESTS_ATTRS, "Response", True),
    (DT_ATTRS, "datetime", True),
)
NAME_HINTS: dict[str, str] = {
    "name": "str",
    "text": "str",
    "msg": "str",
    "message": "str",
    "content": "str",
    "pattern": "str",
    "line": "str",
    "label": "str",
    "prefix": "str",
    "suffix": "str",
    "encoding": "str",
    "mode": "str",
    "command": "str",
    "cmd": "str",
    "title": "str",
    "url": "str",
    "html": "str",
    "markdown": "str",
    "source": "str",
    "target_lang": "str",
    "lang": "str",
    "lang_code": "str",
    "revision": "str",
    "branch": "str",
    "ref": "str",
    "rev": "str",
    "sha": "str",
    "hash": "str",
    "token": "str",
    "key": "str",
    "separator": "str",
    "sep": "str",
    "delimiter": "str",
    "ext": "str",
    "extension": "str",
    "new": "str",
    "old": "str",
    "reason": "str",
    "description": "str",
    "version": "str",
    "tag": "str",
    "username": "str",
    "email": "str",
    "password": "str",
    "host": "str",
    "user": "str",
    "dir_name": "str",
    "file_name": "str",
    "basename": "str",
    "module": "str",
    "attr": "str",
    "attribute": "str",
    "method": "str",
    "column": "str",
    "comment": "str",
    "raw": "str",
    "text_data": "str",
    "body": "str",
    "html_text": "str",
    "snippet": "str",
    "query": "str",
    "prompt": "str",
    "answer": "str",
    "response": "str",
    "count": "int",
    "n": "int",
    "num": "int",
    "index": "int",
    "idx": "int",
    "size": "int",
    "limit": "int",
    "offset": "int",
    "port": "int",
    "width": "int",
    "height": "int",
    "depth": "int",
    "level": "int",
    "retries": "int",
    "max_workers": "int",
    "workers": "int",
    "line_no": "int",
    "lineno": "int",
    "line_number": "int",
    "min_size": "int",
    "max_size": "int",
    "chunk_size": "int",
    "compression_level": "int",
    "min_mb": "float",
    "max_mb": "float",
    "mb": "float",
    "kb": "float",
    "gb": "float",
    "size_bytes": "int",
    "num_bytes": "int",
    "total_bytes": "int",
    "total_size": "int",
    "total_files": "int",
    "file_count": "int",
    "saved_count": "int",
    "n_files": "int",
    "radius": "float",
    "sigma": "float",
    "alpha": "float",
    "beta": "float",
    "gamma": "float",
    "spaces": "int",
    "indent": "int",
    "indent_size": "int",
    "tab_size": "int",
    "start": "int",
    "stop": "int",
    "step": "int",
    "end": "int",
    "r": "int",
    "g": "int",
    "b": "int",
    "timeout": "float",
    "delay": "float",
    "interval": "float",
    "ratio": "float",
    "threshold": "float",
    "factor": "float",
    "scale": "float",
    "ratio_threshold": "float",
    "verbose": "bool",
    "debug": "bool",
    "force": "bool",
    "enabled": "bool",
    "flag": "bool",
    "dry_run": "bool",
    "recursive": "bool",
    "quiet": "bool",
    "check": "bool",
    "capture": "bool",
    "overwrite": "bool",
    "include_hidden": "bool",
    "follow_links": "bool",
    "as_bytes": "bool",
    "append": "bool",
    "create": "bool",
    "strict": "bool",
    "absolute": "bool",
    "verify": "bool",
    "show": "bool",
    "write": "bool",
    "read": "bool",
    "clean": "bool",
    "sync": "bool",
    "trim": "bool",
    "use_cache": "bool",
}
PATH_LIKE_NAMES: set[str] = {
    "path",
    "src",
    "dst",
    "dest",
    "target",
    "dest_path",
    "src_path",
    "base",
    "base_dir",
    "root",
    "directory",
    "dir",
    "folder",
    "folder_path",
    "file",
    "file_name",
    "filename",
    "file_path",
    "filepath",
    "out",
    "output",
    "output_path",
    "output_dir",
    "input",
    "input_path",
    "source_path",
    "dest_dir",
    "target_dir",
    "workdir",
    "repo",
    "repo_path",
    "archive_path",
    "patch_file",
    "meta_file",
    "cwd",
    "parent",
    "archive",
    "src_dir",
    "tmpdir",
    "tmp_dir",
    "tempdir",
    "repos_dir",
    "clone_dir",
    "wheel_path",
    "script_path",
    "out_dir",
    "base_path",
    "trash_dir",
    "cache_dir",
    "temp_path",
}
EXPR_NAME_HINTS: dict[str, str] = {
    "node": "ast.AST",
    "expr": "ast.expr",
    "stmt": "ast.stmt",
    "tree": "ast.AST",
    "module_node": "ast.Module",
    "call_node": "ast.Call",
    "func_node": "ast.FunctionDef",
    "assign": "ast.Assign",
    "body": "ast.Module",
    "arguments": "ast.arguments",
    "arg_node": "ast.arg",
    "exc_node": "ast.ExceptHandler",
}
CONTAINER_NAMES: dict[str, str] = {
    "items": "list",
    "values": "list",
    "entries": "list",
    "files": "list",
    "paths": "list",
    "lines": "list",
    "rows": "list",
    "results": "list",
    "found": "list",
    "matches": "list",
    "ids": "list",
    "names": "list",
    "suffixes": "list",
    "parts": "list",
    "tokens": "list",
    "words": "list",
    "sents": "list",
    "sentences": "list",
    "records": "list",
    "args": "list",
    "argv": "list",
    "elts": "list",
    "elements": "list",
    "members": "list",
    "exts": "list",
    "keys": "list",
    "errors": "list",
    "warnings": "list",
    "targets": "list",
    "kwargs": "dict",
    "options": "dict",
    "config": "dict",
    "configs": "dict",
    "params": "dict",
    "settings": "dict",
    "env": "dict",
    "metadata": "dict",
    "mapping": "dict",
}
CALLABLE_HINTS: set[str] = {
    "callback",
    "func",
    "handler",
    "hook",
    "keyfunc",
    "predicate",
    "action",
    "convert",
    "transform",
    "factory",
    "visitor",
}
BUILTIN_CALL_RETURNS: dict[str, str] = {
    "len": "int",
    "int": "int",
    "float": "float",
    "str": "str",
    "bool": "bool",
    "bytes": "bytes",
    "bytearray": "bytearray",
    "repr": "str",
    "sorted": "list[Any]",
    "reversed": "list[Any]",
    "range": "range",
    "enumerate": "enumerate[Any]",
    "zip": "zip[Any]",
    "iter": "Iterator[Any]",
    "open": "TextIO",
    "input": "str",
    "isinstance": "bool",
    "issubclass": "bool",
    "hasattr": "bool",
    "callable": "bool",
    "print": "None",
    "type": "type",
    "id": "int",
    "ord": "int",
    "chr": "str",
    "round": "int",
    "format": "str",
    "any": "bool",
    "all": "bool",
    "hex": "str",
    "oct": "str",
    "bin": "str",
    "hash": "int",
    "exit": "None",
    "quit": "None",
    "sum": "Any",
    "max": "Any",
    "min": "Any",
    "abs": "Any",
    "divmod": "tuple[int, int]",
    "getattr": "Any",
    "next": "Any",
    "vars": "dict[str, Any]",
    "dir": "list[str]",
    "globals": "dict[str, Any]",
    "locals": "dict[str, Any]",
    "super": "Any",
    "property": "property",
    "staticmethod": "Any",
    "classmethod": "Any",
    "eval": "Any",
    "exec": "None",
    "compile": "Any",
    "memoryview": "memoryview",
    "object": "object",
    "frozenset": "frozenset[Any]",
    "tuple": "tuple[Any, ...]",
    "list": "list[Any]",
    "dict": "dict[Any, Any]",
    "set": "set[Any]",
}
CONTAINER_CALLS: dict[str, str] = {
    "list": "list[Any]",
    "dict": "dict[str, Any]",
    "set": "set[Any]",
    "tuple": "tuple[Any, ...]",
    "frozenset": "frozenset[Any]",
    "OrderedDict": "Any",
    "defaultdict": "Any",
}
METHOD_RETURNS: dict[str, str] = {
    "strip": "str",
    "lstrip": "str",
    "rstrip": "str",
    "lower": "str",
    "upper": "str",
    "casefold": "str",
    "replace": "str",
    "join": "str",
    "encode": "bytes",
    "decode": "str",
    "format": "str",
    "title": "str",
    "capitalize": "str",
    "removeprefix": "str",
    "removesuffix": "str",
    "zfill": "str",
    "center": "str",
    "ljust": "str",
    "rjust": "str",
    "expandtabs": "str",
    "splitlines": "list[str]",
    "partition": "tuple[str, str, str]",
    "rpartition": "tuple[str, str, str]",
    "split": "list[str]",
    "rsplit": "list[str]",
    "startswith": "bool",
    "endswith": "bool",
    "isdigit": "bool",
    "isalpha": "bool",
    "isalnum": "bool",
    "isspace": "bool",
    "is_file": "bool",
    "is_dir": "bool",
    "exists": "bool",
    "is_symlink": "bool",
    "is_absolute": "bool",
    "is_relative": "bool",
    "isupper": "bool",
    "islower": "bool",
    "istitle": "bool",
    "isnumeric": "bool",
    "isdecimal": "bool",
    "isidentifier": "bool",
    "isprintable": "bool",
    "find": "int",
    "rfind": "int",
    "count": "int",
    "index": "int",
    "getsize": "int",
    "hexdigest": "str",
    "digest": "bytes",
    "resolve": "Path",
    "absolute": "Path",
    "expanduser": "Path",
    "joinpath": "Path",
    "with_suffix": "Path",
    "with_name": "Path",
    "relative_to": "Path",
    "read_text": "str",
    "read_bytes": "bytes",
    "write_text": "int",
    "write_bytes": "int",
    "as_posix": "str",
    "as_uri": "str",
    "iterdir": "Iterator[Path]",
    "rglob": "Iterator[Path]",
    "glob": "Iterator[Path]",
    "stat": "Any",
    "open": "TextIO",
    "readlines": "list[str]",
    "readline": "str",
    "read": "str",
    "keys": "Any",
    "values": "Any",
    "items": "Any",
    "get": "Any",
    "pop": "Any",
    "setdefault": "Any",
    "copy": "Any",
    "append": "None",
    "extend": "None",
    "insert": "None",
    "sort": "None",
    "reverse": "None",
    "update": "None",
    "add": "None",
    "discard": "None",
    "remove": "None",
    "clear": "None",
    "close": "None",
    "flush": "None",
    "seek": "int",
    "tell": "int",
    "write": "int",
    "writelines": "None",
    "match": "Any",
    "search": "Any",
    "fullmatch": "Any",
    "findall": "Any",
    "finditer": "Any",
    "sub": "str",
    "compile": "Any",
    "dumps": "str",
    "dump": "None",
    "loads": "Any",
    "load": "Any",
    "run": "Any",
    "check_output": "bytes",
}
MODULE_CALL_RETURNS: dict[tuple[Any, ...], str] = {
    ("subprocess", "run"): "subprocess.CompletedProcess[str]",
    ("subprocess", "check_output"): "bytes",
    ("subprocess", "check_call"): "int",
    ("os", "getcwd"): "str",
    ("os", "listdir"): "list[str]",
    ("os", "makedirs"): "None",
    ("os", "remove"): "None",
    ("os", "unlink"): "None",
    ("os", "rename"): "None",
    ("os", "chdir"): "None",
    ("os", "path", "join"): "str",
    ("os", "path", "exists"): "bool",
    ("os", "path", "isfile"): "bool",
    ("os", "path", "isdir"): "bool",
    ("os", "path", "basename"): "str",
    ("os", "path", "dirname"): "str",
    ("os", "path", "abspath"): "str",
    ("json", "dumps"): "str",
    ("json", "dump"): "None",
    ("json", "loads"): "Any",
    ("json", "load"): "Any",
    ("re", "sub"): "str",
    ("re", "match"): "re.Match[str] | None",
    ("re", "search"): "re.Match[str] | None",
    ("re", "fullmatch"): "re.Match[str] | None",
    ("re", "compile"): "re.Pattern[str]",
    ("re", "findall"): "list[Any]",
    ("re", "finditer"): "Iterator[re.Match[str]]",
    ("re", "escape"): "str",
    ("ast", "iter_child_nodes"): "Iterator[ast.AST]",
    ("ast", "walk"): "Iterator[ast.AST]",
    ("shutil", "which"): "str | None",
    ("shutil", "rmtree"): "None",
    ("shutil", "copy"): "str",
    ("shutil", "copy2"): "str",
    ("shutil", "copyfile"): "str",
    ("shutil", "move"): "str",
    ("tempfile", "mkdtemp"): "str",
    ("tempfile", "mkstemp"): "tuple[int, str]",
    ("time", "time"): "float",
    ("time", "strftime"): "str",
    ("pathlib", "Path"): "Path",
}
MODULE_ATTR_RETURNS: dict[tuple[Any, ...], str] = {
    ("os.path", "join"): "str",
    ("os.path", "basename"): "str",
    ("os.path", "dirname"): "str",
    ("os.path", "abspath"): "str",
    ("os.path", "realpath"): "str",
    ("os.path", "expanduser"): "str",
    ("os.path", "relpath"): "str",
    ("os.path", "normpath"): "str",
    ("os.path", "splitext"): "tuple[str, str]",
    ("os.path", "exists"): "bool",
    ("os.path", "isfile"): "bool",
    ("os.path", "isdir"): "bool",
    ("os.path", "islink"): "bool",
    ("os.path", "getsize"): "int",
    ("os", "getcwd"): "str",
    ("os", "listdir"): "list[str]",
}
DUNDER_RETURNS: dict[str, str] = {
    "__init__": "None",
    "__post_init__": "None",
    "__str__": "str",
    "__repr__": "str",
    "__format__": "str",
    "__eq__": "bool",
    "__ne__": "bool",
    "__lt__": "bool",
    "__le__": "bool",
    "__gt__": "bool",
    "__ge__": "bool",
    "__contains__": "bool",
    "__bool__": "bool",
    "__hash__": "int",
    "__len__": "int",
    "__index__": "int",
    "__next__": "Any",
}
BASE_METHOD_RETURNS: dict[tuple[Any, ...], str] = {
    ("ast.NodeVisitor", "generic_visit"): "None",
    ("ast.NodeTransformer", "generic_visit"): "ast.AST | None",
    ("cst.CSTVisitor", "generic_visit"): "bool | None",
    ("cst.CSTTransformer", "generic_visit"): "cst.CSTNode",
    ("HTMLParser", "getpos"): "tuple[int, int]",
    ("HTMLParser", "feed"): "None",
    ("HTMLParser", "close"): "None",
    ("HTMLParser", "handle_starttag"): "None",
    ("HTMLParser", "handle_endtag"): "None",
    ("HTMLParser", "handle_data"): "None",
    ("HTMLParser", "handle_comment"): "None",
    ("HTMLParser", "handle_decl"): "None",
    ("HTMLParser", "handle_pi"): "None",
    ("HTMLParser", "handle_entityref"): "None",
    ("HTMLParser", "handle_charref"): "None",
    ("HTMLParser", "handle_startendtag"): "None",
}
TS_ATTRS: set[str] = {
    "type",
    "children",
    "start_byte",
    "end_byte",
    "start_point",
    "end_point",
    "text",
    "child_by_field_name",
    "is_named",
    "named_children",
    "grammar_name",
    "has_error",
    "child_count",
    "field_name_for_child",
    "prev_named_sibling",
    "next_named_sibling",
}
AST_ATTRS: set[str] = {
    "body",
    "targets",
    "id",
    "lineno",
    "col_offset",
    "annotation",
    "returns",
    "decorator_list",
    "elts",
    "name",
    "func",
    "args",
    "value",
    "op",
    "attr",
    "ctx",
    "orelse",
    "handlers",
    "test",
    "iter",
    "generators",
    "keys",
    "values",
    "slice",
    "level",
    "module",
    "names",
}
PRIORITIES: list[str] = [
    "Response",
    "CompletedProcess",
    "datetime",
    "Match",
    "Path",
    "TextIO",
    "FileLike",
    "bytes",
    "set",
    "list",
    "dict",
    "Mapping",
    "Sequence",
    "Iterable",
    "Callable",
    "float",
    "int",
    "bool",
    "str",
]
ANY_ONLY: set[str] = {
    "Any",
    "tuple[Any, ...]",
    "dict[Any, Any]",
    "list[tuple[Any, ...]]",
    "Iterator[Any]",
    "list",
    "dict",
    "set",
    "tuple",
    "list[Any]",
    "set[Any]",
    "dict[str, Any]",
}
EVIDENCE_TYPES: dict[str, str] = {
    "Path": "Path",
    "Command": "str",
    "TextIO": "TextIO",
    "FileLike": "TextIO",
    "Match": "re.Match[str]",
    "Response": "Any",
    "CompletedProcess": "subprocess.CompletedProcess[str]",
    "datetime": "Any",
    "dict": "dict[str, Any]",
    "Mapping": "dict[str, Any]",
    "list": "list[Any]",
    "set": "set[Any]",
    "Sequence": "Sequence[Any]",
    "Iterable": "Iterable[Any]",
    "Callable": "Callable[..., Any]",
}
ANY_OBJECT_NAMES: tuple[str, ...] = (
    "event",
    "lock",
    "detector",
    "translator",
    "client",
    "session",
    "backend",
    "engine",
    "browser",
    "page",
    "driver",
    "log",
    "console",
    "progress",
    "bar",
    "task",
    "instance",
    "inst",
    "worker",
    "pool",
    "executor",
    "manager",
    "app",
    "frame",
    "img",
    "image",
    "tiles",
    "arr",
    "array",
)
ITERABLE_NAMES: tuple[str, ...] = (
    "it",
    "iterable",
    "iterator",
    "seq",
    "sequence",
    "gen",
    "generator",
    "stream",
    "rows",
)
BYTES_SUFFIXES: tuple[str, ...] = ("_bytes", "_blob", "_buf", "_buffer", "_raw")
BYTES_NAMES: tuple[str, ...] = ("data_bytes", "byte_content", "src_bytes", "raw_bytes", "blob", "buf", "buffer")
STR_SUFFIXES: tuple[str, ...] = (
    "_name",
    "_text",
    "_str",
    "_msg",
    "_message",
    "_url",
    "_key",
    "_pattern",
    "_label",
    "_title",
    "_lang",
    "_mode",
    "_prefix",
    "_suffix",
    "_ext",
    "_encoding",
    "_sep",
    "_tag",
    "_comment",
    "_reason",
    "_revision",
    "_branch",
    "_ref",
    "_sha",
    "_hash",
    "_token",
    "_user",
    "_username",
    "_email",
    "_host",
    "_version",
    "_format",
)
INT_SUFFIXES: tuple[str, ...] = (
    "_count",
    "_num",
    "_size",
    "_len",
    "_idx",
    "_index",
    "_level",
    "_depth",
    "_limit",
    "_port",
    "_number",
    "_width",
    "_height",
    "_offset",
    "_n",
)
BOOL_SUFFIXES: tuple[str, str, str] = ("_flag", "_enabled", "_allowed")
BOOL_PREFIXES: tuple[str, ...] = ("is_", "has_", "should_", "use_", "allow_", "can_", "enable_")
CALL_EVIDENCE: dict[str, tuple[Any, ...]] = {
    "Path": ("Path", 12, True),
    "open": ("Path", 6, True),
    "str": ("str", 8, False),
    "int": ("int", 8, True),
    "float": ("float", 8, True),
    "bool": ("bool", 8, True),
    "bytes": ("bytes", 8, True),
    "print": ("str", 2, False),
    "repr": ("str", 2, False),
    "range": ("int", 4, False),
}
SEQUENCE_CALLS: set[str] = {"len", "sorted", "list", "tuple", "set", "enumerate", "iter", "reversed", "any", "all"}
ITER_CALLS: set[str] = {"iter", "list", "sorted", "set", "tuple", "enumerate", "reversed", "any", "all"}
STR_PASS_CALLS: set[str] = {
    "os.path.join",
    "os.path.basename",
    "os.path.dirname",
    "os.path.abspath",
    "os.path.normpath",
}
FILE_PASS_CALLS: set[str] = {"json.dump", "json.load", "pickle.dump", "pickle.load"}
PATH_PASS_CALLS: set[str] = {"shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.move"}
COMMAND_PASS_CALLS: set[str] = {
    "subprocess.run",
    "subprocess.check_output",
    "subprocess.Popen",
    "subprocess.call",
    "subprocess.check_call",
}
PATH_CALL_ATTRS: set[str] = {"exists", "is_file", "is_dir", "mkdir", "unlink"}
RISKY_BASES: tuple[str, ...] = (
    "NamedTuple",
    "TypedDict",
    "Enum",
    "Protocol",
    "App",
    "Widget",
    "ModalScreen",
    "Static",
    "Structure",
    "BaseTransformer",
    "urwid",
    "StreamResponse",
    "ScrollableContainer",
    "str",
)
DUNDER_CONST_OK: set[str] = {"__version__", "__all__"}
ANNOTATION_DRIVEN_DECORATORS = frozenset({"dataclass", "define", "frozen", "attrs"})
ANNOTATION_DRIVEN_BASES = frozenset({"NamedTuple", "TypedDict", "BaseModel", "DeclarativeBase"})
ERROR_STATUSES: set[str] = {
    "rejected",
    "compile-error",
    "undefined-name",
    "encoding-error",
    "infer-error",
    "parse-error",
    "write-error",
}
VARARG: str = "__VARARG__"
KWARG: str = "__KWARG__"
PEP604_RE = re.compile(r"\|\s*None\b")
_GENERIC_RE = re.compile(r"(\w+)\[(.+)\]")
_ITERABLE_RE = re.compile(r"(?:\w+\.)?(?:Iterator|Iterable|Sequence|list|set|tuple|Generator|AsyncIterator)\[(.+)\]")
_NAME_LEAF_RE = re.compile(r"[A-Za-z_][\w.]*")
_YIELD_FROM_CONTAINER_RE = re.compile(r"(?:list|set|tuple)\[(.+)\]")
_RE_USAGE_RE = re.compile(r"(?<![\w.])re\.")
_ATOM_CACHE: dict[str, Any] = {}
ANSI_RESET: str = "\x1b[0m"
ANSI_BOLD: str = "\x1b[1m"
DIFF_STYLES: dict[str, str] = {
    "file": "\x1b[1;37m",
    "hunk": "\x1b[36m",
    "add": "\x1b[32m",
    "del": "\x1b[31m",
    "meta": "\x1b[33m",
    "ctx": "\x1b[90m",
}
CACHE_VERSION: int = 1
CACHE_DEFAULT_NAME: str = ".annot_cache.json"


def _color_active() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    try:
        return bool(sys.stderr.isatty())
    except Exception:
        return False


def atom_re(name: str) -> re.Pattern[str]:
    pat = _ATOM_CACHE.get(name)
    if pat is None:
        pat = re.compile(rf"(?<![\w.]){re.escape(name)}(?![\w.])")
        _ATOM_CACHE[name] = pat
    return pat


def is_param(node: cst.CSTNode, name: str) -> bool:
    return isinstance(node, cst.Name) and node.value == name


def node_code(tree: cst.Module, node: cst.CSTNode) -> str:
    return tree.code_for_node(node).strip()


def suite_stmts(suite: Any):
    if isinstance(suite, cst.IndentedBlock):
        return suite.body
    if isinstance(suite, cst.SimpleStatementSuite):
        return suite.body
    return ()


def dotted_name(node: cst.CSTNode) -> str:
    parts = []
    cur = node
    while isinstance(cur, cst.Attribute):
        parts.append(cur.attr.value)
        cur = cur.value
    if isinstance(cur, cst.Name):
        parts.append(cur.value)
        return ".".join(reversed(parts))
    return ""


def literal_type(node: cst.CSTNode) -> str:
    if node is None:
        return ""
    if isinstance(node, cst.Integer):
        return "int"
    if isinstance(node, cst.Float):
        return "float"
    if isinstance(node, cst.Imaginary):
        return "complex"
    if isinstance(node, cst.FormattedString):
        return "str"
    if isinstance(node, (cst.SimpleString, cst.ConcatenatedString)):
        val = node.evaluated_value
        if isinstance(val, bytes):
            return "bytes"
        return "str"
    if isinstance(node, cst.Name):
        if node.value in ("True", "False"):
            return "bool"
        if node.value == "None":
            return "None"
    return ""


def _collect_target_names(node: cst.CSTNode):
    if isinstance(node, cst.Name):
        return {node.value}
    if isinstance(node, (cst.Tuple, cst.List)):
        names = set()
        for elem in node.elements:
            names.update(_collect_target_names(elem.value))
        return names
    if isinstance(node, cst.StarredElement):
        return _collect_target_names(node.value)
    if isinstance(node, cst.Attribute):
        return _collect_target_names(node.value)
    if isinstance(node, cst.Subscript):
        names = _collect_target_names(node.value)
        for sub in node.slice:
            if isinstance(sub.slice, cst.Index):
                names.update(_collect_target_names(sub.slice.value))
        return names
    return set()


def iter_params(params: dict[str, Any]) -> list[Iterator[tuple[str,]]]:
    ordered = [*((p, "pos") for p in params.posonly_params), *((p, "pos") for p in params.params)]
    if isinstance(params.star_arg, cst.Param):
        ordered.append((params.star_arg, "vararg"))
    ordered.extend((p, "kwonly") for p in params.kwonly_params)
    if params.star_kwarg is not None:
        ordered.append((params.star_kwarg, "kwarg"))
    return ordered


def _has_future_annotations(tree: cst.Module) -> bool:
    for stmt in tree.body:
        if not isinstance(stmt, cst.SimpleStatementLine):
            continue
        for small in stmt.body:
            if not isinstance(small, cst.ImportFrom):
                continue
            if small.module is None or dotted_name(small.module) != "__future__":
                continue
            if isinstance(small.names, cst.ImportStar):
                continue
            if any(a.evaluated_name == "annotations" for a in small.names):
                return True
    return False


@dataclass(slots=True)
class FileCtx:
    path: Path
    text: str
    encoding: str
    tree: cst.Module
    future_annotations: bool
    style: str
    defined_names: set[str] = field(default_factory=set[str])
    needed: set[str] = field(default_factory=set[str])
    need_re: bool = False
    need_path: bool = False
    module_consts: dict[str, str] = field(default_factory=dict[str, str])
    class_bases: list[str] = field(default_factory=list[str])
    class_attr_types: dict[str, str] = field(default_factory=dict[str, str])
    class_method_returns: dict[str, str] = field(default_factory=dict[str, str])
    class_method_returns_all: dict[str, dict[str, str]] = field(default_factory=dict[str, dict[str, str]])
    module_classes: dict[str, set[str]] = field(default_factory=dict[str, set[str]])
    method_returns: dict[str, str] = field(default_factory=dict[str, str])
    local_returns: dict[str, str] = field(default_factory=dict[str, str])
    local_types: dict[str, str] = field(default_factory=dict[str, str])
    func: cst.FunctionDef | None = None
    param_types: dict[str, str] = field(default_factory=dict[str, str])

    def has_name(self, name: str) -> bool:
        return name in self.defined_names or name in BUILTIN_TYPES

    def can_use(self, name: str) -> bool:
        if name in BUILTIN_TYPES:
            return True
        if name.startswith(("cst.", "re.", "subprocess.")):
            return True
        return name in self.defined_names

    def request(self, typ: str) -> str:
        if typ in BUILTIN_TYPES:
            return typ
        if typ == "Any":
            self.needed.add("Any")
            return typ
        if typ == "Path":
            if not self.has_name("Path"):
                self.need_path = True
            return typ
        for name in TYPING_NAMES:
            if name not in self.needed and name in typ and _TYPING_PATTERNS[name].search(typ):
                self.needed.add(name)
        if not self.need_path and "Path" in typ and not self.has_name("Path") and _TYPING_PATTERNS["Path"].search(typ):
            self.need_path = True
        if not self.need_re and "re." in typ:
            self.need_re = True
        return typ


@dataclass(frozen=True, slots=True)
class Edit:
    kind: str
    detail: str


class FileResult(TypedDict):
    file: str
    status: str
    edits: list[str]
    imports: list[str]
    error: str
    src_sha256: NotRequired[str]
    out_sha256: NotRequired[str]
    elapsed: NotRequired[float]
    diff: NotRequired[list[str]]
    added: NotRequired[int]
    removed: NotRequired[int]
    backup: NotRequired[str]
    cached: NotRequired[bool]


class _ModuleNameCollector(cst.CSTVisitor):
    def __init__(self, *, include_builtins: bool = False) -> None:
        self.defined = set(dir(builtins)) if include_builtins else set()

    @override
    def visit_Import(self, node: cst.Import) -> bool | None:
        for alias in node.names:
            bound = (alias.evaluated_alias or alias.evaluated_name).split(".")[0]
            if bound:
                self.defined.add(bound)
        return False

    @override
    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool | None:
        if isinstance(node.names, cst.ImportStar):
            return False
        for alias in node.names:
            bound = alias.evaluated_alias or alias.evaluated_name
            if bound:
                self.defined.add(bound)
        return False

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        self.defined.add(node.name.value)
        return True

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        self.defined.add(node.name.value)
        return True

    @override
    def visit_TypeAlias(self, node: cst.TypeAlias) -> bool | None:
        self.defined.add(node.name.value)
        return True

    @override
    def visit_Assign(self, node: cst.Assign) -> bool | None:
        for target in node.targets:
            self.defined.update(_collect_target_names(target.target))
        return True

    @override
    def visit_AnnAssign(self, node: cst.AnnAssign) -> bool | None:
        if isinstance(node.target, cst.Name):
            self.defined.add(node.target.value)
        return True

    @override
    def visit_For(self, node: cst.For) -> bool | None:
        self.defined.update(_collect_target_names(node.target))
        return True

    @override
    def visit_With(self, node: cst.With) -> bool | None:
        for item in node.items:
            if item.asname is not None:
                self.defined.update(_collect_target_names(item.asname.name))
        return True

    @override
    def visit_ExceptHandler(self, node: cst.ExceptHandler) -> bool | None:
        if node.name is not None and isinstance(node.name.name, cst.Name):
            self.defined.add(node.name.name.value)
        return True

    @override
    def visit_Param(self, node: cst.Param) -> bool | None:
        self.defined.add(node.name.value)
        return True


def collect_names(ctx: Any) -> None:
    collector = _ModuleNameCollector()
    ctx.tree.visit(collector)
    ctx.defined_names.update(collector.defined)


def names_defined_in(tree: cst.Module):
    collector = _ModuleNameCollector(include_builtins=True)
    tree.visit(collector)
    return collector.defined


def collect_module_consts(ctx: Any) -> None:
    consts = ctx.module_consts
    for stmt in ctx.tree.body:
        if not isinstance(stmt, cst.SimpleStatementLine):
            continue
        for small in stmt.body:
            if isinstance(small, cst.Assign):
                typ = infer_expr(ctx, small.value)
                if not typ:
                    continue
                for tgt in small.targets:
                    if isinstance(tgt.target, cst.Name):
                        consts[tgt.target.value] = typ
            elif isinstance(small, cst.AnnAssign) and isinstance(small.target, cst.Name):
                consts[small.target.value] = node_code(ctx.tree, small.annotation.annotation)


def build_ctx(
    path: Path, text: str, encoding: str, *, style_override: str = "auto", tree: cst.Module | None = None
) -> FileCtx:
    parsed = cst.parse_module(text) if tree is None else tree
    future = _has_future_annotations(parsed)
    if style_override in ("pep604", "optional"):
        style = style_override
    else:
        n_opt = text.count("Optional[") + text.count("Union[")
        n_604 = len(PEP604_RE.findall(text))
        style = "pep604" if future or n_604 >= n_opt else "optional"
    ctx = FileCtx(path=path, text=text, encoding=encoding, tree=parsed, future_annotations=future, style=style)
    collect_names(ctx)
    collect_module_consts(ctx)
    ctx.module_classes = collect_module_classes(ctx)
    ctx.class_method_returns_all = collect_all_class_returns(ctx)
    ctx.method_returns = collect_method_returns(ctx)
    return ctx


def load_ctx(path: Path, *, style_override: str = "auto"):
    raw = path.read_bytes()
    parsed = cst.parse_module(raw)
    return build_ctx(path, parsed.code, parsed.encoding, style_override=style_override, tree=parsed)


def split_top_level(typ: Iterable[Any]):
    parts = []
    depth = 0
    cur = ""
    for ch in typ:
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth = max(0, depth - 1)
        if ch == "|" and depth == 0:
            if cur.strip():
                parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur.strip())
    return parts


def _split_args(inner: Iterable[Any]):
    parts = []
    depth = 0
    cur = ""
    for ch in inner:
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    if cur:
        parts.append(cur)
    return parts


def merge_generics(a: str, b: int):
    if a == b:
        return a
    ma, mb = _GENERIC_RE.fullmatch(a), _GENERIC_RE.fullmatch(b)
    if ma and mb and ma.group(1) == mb.group(1):
        base = ma.group(1)
        ea = [p.strip() for p in _split_args(ma.group(2))]
        eb = [p.strip() for p in _split_args(mb.group(2))]
        if len(ea) == len(eb):
            merged = []
            for x, y in zip(ea, eb, strict=True):
                if x == y:
                    merged.append(x)
                elif "Any" in (x, y):
                    merged.append(y if x == "Any" else x)
                elif {x, y} <= NUMERIC:
                    merged.append("float")
                else:
                    return None
            return f"{base}[{', '.join(merged)}]"
    if {a, b} <= NUMERIC:
        return "complex" if "complex" in (a, b) else ("float" if "float" in (a, b) else "int")
    if "Any" in (a, b):
        return b if a == "Any" else a
    return None


def _union_none(ctx: Any, typ: str) -> str:
    if typ == "Any" or typ.endswith("| None") or typ.startswith("Optional["):
        return typ
    if ctx.style == "pep604":
        return f"{typ} | None"
    ctx.needed.add("Optional")
    if "|" in typ:
        ctx.needed.add("Union")
        return f"Optional[Union[{', '.join(split_top_level(typ))}]]"
    return f"Optional[{typ}]"


def join_types(ctx: Any, types: Iterable[Any]):
    flat = []
    for t in types:
        if t:
            flat.extend(split_top_level(t))
    seen = []
    for t in flat:
        if t not in seen:
            seen.append(t)
    if not seen:
        return ""
    has_none = "None" in seen
    rest = [t for t in seen if t != "None"]
    if not rest:
        return "None"
    if set(rest) <= NUMERIC and len(rest) > 1:
        rest = ["complex" if "complex" in rest else ("float" if "float" in rest else "int")]
    if len(rest) > TWO_ARGS_COUNT:
        rest = ["Any"]
    elif len(rest) == TWO_ARGS_COUNT:
        merged = merge_generics(rest[0], rest[1])
        rest = [merged] if merged is not None else ["Any"]
    inner = rest[0]
    if not has_none:
        return inner
    return _union_none(ctx, inner)


def _infer_name_expr(ctx: Any, node: cst.CSTNode):
    name = node.value
    if name in ("True", "False"):
        return "bool"
    if name == "None":
        return "None"
    t = ctx.param_types.get(name, "") or ctx.module_consts.get(name, "") or ctx.local_returns.get(name, "")
    if not t and ctx.func is not None:
        for param, _ in iter_params(ctx.func.params):
            if param.name.value == name and param.annotation is not None:
                t = node_code(ctx.tree, param.annotation.annotation)
                ctx.param_types[name] = t
                break
    if t:
        return t
    if name in ("__file__", "__name__"):
        return "str"
    return ""


def _infer_sequence_expr(ctx: Any, node: cst.CSTNode, depth: int) -> str:
    elts = [
        e
        for e in (infer_expr(ctx, el.value if isinstance(el, cst.Element) else el, depth + 1) for el in node.elements)
        if e
    ]
    if isinstance(node, cst.Tuple):
        if not elts:
            return "tuple[Any, ...]"
        if len(elts) == 1:
            return "tuple[Any, ...]" if "|" in elts[0] else f"tuple[{elts[0]}, ...]"
        if len(elts) <= MAX_TUPLE_ELEMENTS and all("|" not in e for e in elts):
            return f"tuple[{', '.join(elts)}]"
        if len(set(elts)) == 1 and "|" not in elts[0]:
            return f"tuple[{elts[0]}, ...]"
        return "tuple[Any, ...]"
    base = "list" if isinstance(node, cst.List) else "set"
    inner = join_types(ctx, elts)
    if not elts or not inner or "|" in inner:
        return f"{base}[Any]"
    return f"{base}[{inner}]"


def _infer_dict_expr(ctx: Any, node: cst.CSTNode, depth: int) -> str:
    if not node.elements:
        return "dict[str, Any]"
    ks = [
        k for k in (infer_expr(ctx, el.key, depth + 1) for el in node.elements if isinstance(el, cst.DictElement)) if k
    ]
    vs = [v for v in (infer_expr(ctx, el.value, depth + 1) for el in node.elements) if v]
    kt = join_types(ctx, ks) or "Any"
    vt = join_types(ctx, vs) or "Any"
    if "|" in kt:
        kt = "Any"
    if "|" in vt:
        vt = "Any"
    return f"dict[{kt}, {vt}]"


def _infer_comp_expr(ctx: Any, node: cst.CSTNode, depth: int) -> str:
    if isinstance(node, cst.DictComp):
        k = infer_expr(ctx, node.key, depth + 1) or "Any"
        v = infer_expr(ctx, node.value, depth + 1) or "Any"
        k_str = k if "|" not in k else "Any"
        v_str = v if "|" not in v else "Any"
        return f"dict[{k_str}, {v_str}]"
    inner = infer_expr(ctx, node.elt, depth + 1)
    if isinstance(node, cst.ListComp):
        return f"list[{inner}]" if inner else "list[Any]"
    if isinstance(node, cst.SetComp):
        return f"set[{inner}]" if inner else "set[Any]"
    return f"Iterator[{inner}]" if inner else "Iterator[Any]"


def _infer_op_expr(ctx: Any, node: cst.CSTNode, depth: int):
    if isinstance(node, cst.BinaryOperation):
        left = infer_expr(ctx, node.left, depth + 1)
        right = infer_expr(ctx, node.right, depth + 1)
        if (left == "str" or right == "str") and isinstance(node.operator, (cst.Add, cst.Modulo)):
            return "str"
        if not left and isinstance(node.left, cst.Subscript) and right in NUMERIC:
            return right
        if left in NUMERIC and right in NUMERIC:
            if isinstance(node.operator, cst.Divide) or "float" in (left, right):
                return "float"
            return left or right
        return ""
    if isinstance(node, cst.UnaryOperation):
        if isinstance(node.operator, cst.Not):
            return "bool"
        inner = infer_expr(ctx, node.expression, depth + 1)
        return inner if inner in NUMERIC else ""
    parts = [p for p in (infer_expr(ctx, node.left, depth + 1), infer_expr(ctx, node.right, depth + 1)) if p]
    if parts and all(p == "bool" for p in parts):
        return "bool"
    return join_types(ctx, parts)


def _infer_subscript_expr(ctx: Any, node: cst.CSTNode, depth: int) -> str:
    base = infer_expr(ctx, node.value, depth + 1)
    m = _GENERIC_RE.fullmatch(base)
    if m is not None:
        name = str(m[1])
        inner = str(m[2])
        if name == "dict":
            parts = _split_args(inner)
            return parts[-1].strip() if len(parts) == TWO_ARGS_COUNT else "Any"
        if name in ("list", "set"):
            return inner if "|" not in inner else "Any"
        if name == "tuple":
            first = _split_args(inner)[0].strip()
            return first if first and "|" not in first else "Any"
        if name in ("str", "bytes"):
            return "str"
        return ""
    if base.startswith("dict[") and base.endswith("]"):
        parts = _split_args(base[len("dict[") : -1])
        return parts[-1].strip() if len(parts) == TWO_ARGS_COUNT else "Any"
    return ""


def infer_expr(ctx: Any, node: cst.CSTNode, depth: int = 0):
    if node is None or depth > MAX_INFER_DEPTH:
        return ""
    if ctx.func is not None and isinstance(node, cst.Name):
        local = ctx.local_types.get(node.value, "")
        if local and node.value not in ctx.param_types:
            return local
    lit = literal_type(node)
    if lit:
        return lit
    if isinstance(node, cst.Ellipsis):
        return ""
    if isinstance(node, cst.FormattedStringExpression):
        return infer_expr(ctx, node.expression, depth + 1)
    if isinstance(node, cst.Name):
        return _infer_name_expr(ctx, node)
    if isinstance(node, (cst.List, cst.Tuple, cst.Set)):
        return _infer_sequence_expr(ctx, node, depth)
    if isinstance(node, cst.Dict):
        return _infer_dict_expr(ctx, node, depth)
    if isinstance(node, (cst.ListComp, cst.SetComp, cst.DictComp, cst.GeneratorExp)):
        return _infer_comp_expr(ctx, node, depth)
    if isinstance(node, (cst.BinaryOperation, cst.UnaryOperation, cst.BooleanOperation)):
        return _infer_op_expr(ctx, node, depth)
    if isinstance(node, cst.Comparison):
        return "bool"
    if isinstance(node, cst.IfExp):
        return join_types(ctx, [infer_expr(ctx, node.body, depth + 1), infer_expr(ctx, node.orelse, depth + 1)])
    if isinstance(node, cst.NamedExpr):
        return infer_expr(ctx, node.value, depth + 1)
    if isinstance(node, cst.Await):
        return infer_expr(ctx, node.expression, depth + 1)
    if isinstance(node, cst.Subscript):
        return _infer_subscript_expr(ctx, node, depth)
    if isinstance(node, cst.Attribute) and dotted_name(node) in ("sys.stderr", "sys.stdout", "sys.stdin"):
        return "TextIO"
    if isinstance(node, cst.Call):
        has_pos = any(a.keyword is None for a in node.args)
        has_df = any(a.keyword is not None and a.keyword.value == "default_factory" for a in node.args)
        if isinstance(node.func, cst.Name) and not has_pos and node.func.value in CONTAINER_CALLS and not has_df:
            return CONTAINER_CALLS[node.func.value]
        return infer_call(ctx, node, depth)
    if isinstance(node, cst.Attribute):
        return infer_attr(ctx, node, depth)
    if isinstance(node, cst.StarredElement):
        return infer_element(ctx, node)
    return ""


def _infer_dict_get_call(ctx: Any, node: cst.CSTNode):
    pos_args = [a for a in node.args if a.keyword is None]
    if len(pos_args) >= TWO_ARGS_COUNT:
        default_t = infer_expr(ctx, pos_args[1].value)
        if default_t and "|" not in default_t:
            return default_t
    return "Any"


def _infer_match_method(attr: str) -> str:
    if attr in ("group", "expand"):
        return "str"
    if attr == "groupdict":
        return "Any"
    if attr == "groups":
        return "tuple[Any, ...]"
    if attr == "span":
        return "tuple[int, int]"
    if attr in ("start", "end"):
        return "int"
    return ""


def _infer_receiver_method(ctx: Any, node: cst.CSTNode, func: Callable[..., Any], recv: str, attr: str):
    if recv == "Path" and attr in METHOD_RETURNS:
        return METHOD_RETURNS[attr]
    if recv.startswith("str") and attr in METHOD_RETURNS:
        return METHOD_RETURNS[attr]
    if recv == "bytes" and attr in ("decode", "hex"):
        return "str"
    if recv.startswith("re.Match") or recv == "Any":
        match_ret = _infer_match_method(attr)
        if match_ret:
            return match_ret
    if recv.startswith("dict") and attr == "get":
        return _infer_dict_get_call(ctx, node)
    if isinstance(func.value, cst.Name) and func.value.value in ("self", "cls") and attr in ctx.class_method_returns:
        return ctx.class_method_returns[attr]
    if isinstance(func.value, cst.Name) and func.value.value in ctx.module_classes:
        cls_returns = ctx.class_method_returns_all.get(func.value.value, {})
        if attr in cls_returns:
            return cls_returns[attr]
    if (
        isinstance(func.value, cst.Attribute)
        and isinstance(func.value.value, cst.Name)
        and func.value.value.value == "self"
        and attr in ctx.method_returns
    ):
        return ctx.method_returns[attr]
    if attr in METHOD_RETURNS:
        return METHOD_RETURNS[attr]
    return ctx.class_method_returns_all.get(recv, {}).get(attr, "")


def infer_call(ctx: Any, node: cst.CSTNode, depth: int):
    func = node.func
    if isinstance(func, cst.Name):
        name = func.value
        if name == "Path":
            ctx.need_path = True
            return "Path"
        if name in BUILTIN_CALL_RETURNS:
            return BUILTIN_CALL_RETURNS[name]
        if name in ctx.module_classes:
            return name
        if name in ctx.param_types and "Callable" in ctx.param_types[name]:
            return "Any"
        return ""
    if not isinstance(func, cst.Attribute):
        return ""
    dotted = dotted_name(func)
    if dotted and dotted in ctx.module_consts:
        return ctx.module_consts[dotted]
    parts = dotted.split(".") if dotted else []
    for i in range(len(parts), 0, -1):
        key = tuple(parts[:i])
        if key in MODULE_CALL_RETURNS:
            return MODULE_CALL_RETURNS[key]
    attr = func.attr.value
    if "." in dotted:
        mod, attr_name = dotted.rsplit(".", 1)
        if (mod, attr_name) in MODULE_ATTR_RETURNS:
            return MODULE_ATTR_RETURNS[(mod, attr_name)]
        if mod in ("str", "Path") and attr_name in METHOD_RETURNS:
            return METHOD_RETURNS[attr_name]
    recv = infer_expr(ctx, func.value, depth + 1)
    return _infer_receiver_method(ctx, node, func, recv, attr)


def infer_attr(ctx: Any, node: cst.CSTNode, depth: int):
    dotted = dotted_name(node)
    if dotted in ctx.module_consts:
        return ctx.module_consts[dotted]
    if dotted in ("os.sep", "os.linesep", "os.pathsep", "sys.platform", "sys.executable", "sys.version"):
        return "str"
    if dotted == "sys.argv":
        return "list[str]"
    recv = infer_expr(ctx, node.value, depth + 1)
    attr = node.attr.value
    if recv == "Path":
        if attr == "parent":
            return "Path"
        if attr in ("name", "stem", "suffix", "anchor", "drive"):
            return "str"
        if attr == "suffixes":
            return "list[str]"
        if attr == "parts":
            return "tuple[str, ...]"
    if recv == "subprocess.CompletedProcess[str]":
        if attr == "returncode":
            return "int"
        if attr in ("stdout", "stderr"):
            return "str"
    if isinstance(node.value, cst.Name) and node.value.value in ("self", "cls"):
        return ctx.class_attr_types.get(attr, "")
    return ""


def iterable_element(typ: Any) -> str:
    m = _ITERABLE_RE.fullmatch(typ)
    if m is None:
        return ""
    inner = str(m[1])
    if inner.startswith(("tuple[", "dict[")):
        return ""
    first = inner.split(",", maxsplit=1)[0].strip()
    if not first or first == "Any" or "|" in first:
        return ""
    return first


def infer_element(ctx: Any, node: cst.CSTNode):
    if node is None:
        return ""
    if isinstance(node, cst.StarredElement):
        return iterable_element(infer_expr(ctx, node.value)) or infer_expr(ctx, node.value)
    typ = infer_expr(ctx, node)
    return iterable_element(typ) or typ


class Evidence:
    def __init__(self) -> None:
        self.counts = {}
        self.hard = {}

    def add(self, typ: Any, weight: int = 1, *, hard: bool = False) -> None:
        if not typ:
            return
        self.counts[typ] = self.counts.get(typ, 0) + weight
        if hard:
            self.hard[typ] = self.hard.get(typ, 0) + weight

    def score(self, typ: Any):
        return self.counts.get(typ, 0)

    def signals(self):
        return {k for k, v in self.counts.items() if v > 0 and k != "Any"}


def collect_call_evidence(ev: Any, node: cst.CSTNode, param: Any) -> None:
    func = node.func
    positional = any(arg.keyword is None and is_param(arg.value, param) for arg in node.args)
    keywords = {arg.keyword.value for arg in node.args if arg.keyword is not None and is_param(arg.value, param)}
    if not positional and not keywords:
        return
    if isinstance(func, cst.Name):
        fn = func.value
        if fn == param:
            ev.add("Callable", HIGH_EVIDENCE_SCORE, hard=True)
            return
        if not positional:
            return
        hit = CALL_EVIDENCE.get(fn)
        if hit is not None:
            typ, weight, hard = hit
            ev.add(typ, weight, hard=hard)
        elif fn in SEQUENCE_CALLS:
            ev.add("Sequence", 3)
        return
    if not isinstance(func, cst.Attribute):
        return
    dotted = dotted_name(func)
    if dotted in COMMAND_PASS_CALLS:
        pos_args = [a for a in node.args if a.keyword is None]
        first = pos_args[0].value if pos_args else None
        if is_param(first, param) or "args" in keywords:
            ev.add("Command", 8, hard=True)
        return
    if dotted in STR_PASS_CALLS:
        ev.add("str", CONFLICT_EVIDENCE_SCORE, hard=True)
        return
    if dotted in FILE_PASS_CALLS:
        ev.add("FileLike", 8, hard=True)
        return
    if dotted in PATH_PASS_CALLS:
        ev.add("Path", 5, hard=True)
        ev.add("str", 2)
        return
    attr = func.attr.value
    if attr == "decode" and is_param(func.value, param):
        ev.add("bytes", HIGH_EVIDENCE_SCORE, hard=True)
    elif attr == "encode" and is_param(func.value, param):
        ev.add("str", HIGH_EVIDENCE_SCORE, hard=True)
    elif attr in PATH_CALL_ATTRS and not node.args and is_param(func.value, param):
        ev.add("Path", HIGH_EVIDENCE_SCORE, hard=True)
    elif positional and attr in ("open", "Path"):
        ev.add("Path", CONFLICT_EVIDENCE_SCORE, hard=True)


class _LoopAttrScanner(cst.CSTVisitor):
    def __init__(self, target_names: Any, ev: Any) -> None:
        self._target_names = target_names
        self._ev = ev

    @override
    def visit_Attribute(self, node: cst.Attribute) -> bool | None:
        if isinstance(node.value, cst.Name) and node.value.value in self._target_names:
            attr = node.attr.value
            if attr in PATH_ATTRS:
                self._ev.add("PathElem", 3)
            elif attr in STR_ATTRS:
                self._ev.add("StrElem", 3)
        return True


class _ParamEvidenceVisitor(cst.CSTVisitor):
    def __init__(self, param: Any, ev: Any) -> None:
        self._param = param
        self._ev = ev

    @override
    def visit_Lambda(self, node: cst.Lambda) -> bool | None:
        del node
        return False

    @override
    def visit_Annotation(self, node: cst.Annotation) -> bool | None:
        del node
        return False

    @override
    def visit_Attribute(self, node: cst.Attribute) -> bool | None:
        if is_param(node.value, self._param):
            attr = node.attr.value
            for table, typ, hard in ATTR_EVIDENCE:
                weight = table.get(attr)
                if weight is not None and weight > self._ev.hard.get(typ, 0):
                    self._ev.add(typ, weight, hard=hard)
        return True

    @override
    def visit_Call(self, node: cst.Call) -> bool | None:
        collect_call_evidence(self._ev, node, self._param)
        if (
            isinstance(node.func, cst.Name)
            and node.func.value in ITER_CALLS
            and node.args
            and node.args[0].keyword is None
            and is_param(node.args[0].value, self._param)
        ):
            self._ev.add("Iterable", 5, hard=True)
        return True

    @override
    def visit_Comparison(self, node: cst.Comparison) -> bool | None:
        operands = [node.left, *(c.comparator for c in node.comparisons)]
        for i, operand in enumerate(operands):
            if not is_param(operand, self._param):
                continue
            for j, other in enumerate(operands):
                if j == i:
                    continue
                t = literal_type(other)
                if t and t != "bool":
                    self._ev.add(t, 3)
        return True

    @override
    def visit_BinaryOperation(self, node: cst.BinaryOperation) -> bool | None:
        for side, other in ((node.left, node.right), (node.right, node.left)):
            if is_param(side, self._param):
                t = literal_type(other)
                if t in ("int", "str", "float"):
                    self._ev.add(t, 4)
        return True

    @override
    def visit_For(self, node: cst.For) -> bool | None:
        if is_param(node.iter, self._param):
            self._ev.add("Iterable", 4, hard=True)
            target_names = _collect_target_names(node.target)
            node.body.visit(_LoopAttrScanner(target_names, self._ev))
        return True

    @override
    def visit_CompFor(self, node: cst.CompFor) -> bool | None:
        if is_param(node.iter, self._param):
            self._ev.add("Iterable", 4, hard=True)
        return True

    @override
    def visit_Subscript(self, node: cst.Subscript) -> bool | None:
        if not is_param(node.value, self._param) or len(node.slice) != 1:
            return True
        elem = node.slice[0].slice
        if isinstance(elem, cst.Index):
            lit = literal_type(elem.value)
            if lit == "str":
                self._ev.add("Mapping", 5, hard=True)
                self._ev.add("dict", 5, hard=True)
            elif lit:
                self._ev.add("Sequence", 4)
        else:
            self._ev.add("Sequence", 4)
        return True

    @override
    def visit_FormattedStringExpression(self, node: cst.FormattedStringExpression) -> bool | None:
        if is_param(node.expression, self._param):
            self._ev.add("str", 3)
        return True

    @override
    def visit_Assign(self, node: cst.Assign) -> bool | None:
        for tgt in node.targets:
            if is_param(tgt.target, self._param):
                self._ev.add("Any", CONFLICT_EVIDENCE_SCORE)
        return True


def collect_param_evidence(func: Callable[..., Any], param: Any) -> Evidence:
    ev = Evidence()
    func.body.visit(_ParamEvidenceVisitor(param, ev))
    return ev


def evidence_to_type(ev: Any, ctx: Any):
    counts = {k: v for k, v in ev.counts.items() if k != "Any"}
    hard = {k: v for k, v in ev.hard.items() if k != "Any"}
    pool = hard or counts
    if not pool:
        return ""
    best = min(
        pool.items(), key=lambda kv: (-kv[1], PRIORITIES.index(kv[0]) if kv[0] in PRIORITIES else FALLBACK_PRIORITY)
    )[0]
    typ = EVIDENCE_TYPES.get(best, best)
    if typ == "Path" and not ctx.has_name("Path"):
        return "str"
    if typ == "Iterable[Any]" and ev.score("PathElem"):
        return "Sequence[Path]" if ctx.has_name("Path") else "Sequence[str]"
    return typ


def _name_path_hint(ctx: Any, lname: str) -> str:
    if lname in ("paths", "dirs", "files", "folders", "repos", "archives", "sources", "destinations"):
        return "list[Path]" if ctx.has_name("Path") else "list[str]"
    if lname in (
        "filename",
        "file_name",
        "fname",
        "basename",
        "dirname",
        "path_str",
        "str_path",
        "root_dir",
        "trash_dir",
        "dest_str",
        "src_str",
        "target_str",
    ):
        return "Path" if lname.endswith("_dir") and ctx.has_name("Path") else "str"
    if lname in PATH_LIKE_NAMES or lname.endswith(("_path", "_file", "_folder", "_dir")):
        return "Path" if ctx.has_name("Path") else "str"
    return ""


def name_based_type(ctx: Any, name: str):
    lname = name.lower()
    if lname in EXPR_NAME_HINTS and ctx.has_name("ast"):
        return EXPR_NAME_HINTS[lname]
    if lname in ("node", "original_node", "updated_node") and ctx.has_name("cst"):
        return "cst.CSTNode"
    if lname == "tree" and ctx.has_name("cst"):
        return "cst.Module"
    if lname in ANY_OBJECT_NAMES:
        return "Any"
    if lname in ITERABLE_NAMES:
        return "Iterable[Any]"
    if lname.endswith(BYTES_SUFFIXES) or lname in BYTES_NAMES:
        return "bytes"
    path_guess = _name_path_hint(ctx, lname)
    if path_guess:
        return path_guess
    if lname in CONTAINER_NAMES:
        base = CONTAINER_NAMES[lname]
        if base == "list":
            return "list[str]" if lname == "argv" else "list[Any]"
        if base == "set":
            return "set[str]"
        return "dict[str, Any]"
    if lname in ("args", "argv", "arguments", "cli_args", "extra_args"):
        return "list[str]" if lname == "argv" else "list[Any]"
    if lname in NAME_HINTS:
        return NAME_HINTS[lname]
    if lname in ("pypi_index", "index", "cache", "lookup", "table", "registry", "packages", "imports", "deps"):
        return "dict[str, Any]"
    if lname.endswith(STR_SUFFIXES):
        return "str"
    if lname.endswith(INT_SUFFIXES):
        return "int"
    if lname.endswith(BOOL_SUFFIXES) or lname.startswith(BOOL_PREFIXES):
        return "bool"
    if lname in ("signum", "sig", "_signum", "signal_num", "signo"):
        return "int"
    if lname in ("cls", "klass", "kls"):
        return "Any"
    if lname in CALLABLE_HINTS:
        return "Callable[..., Any]"
    if lname.startswith(("list_", "all_")):
        return "list[Any]"
    if lname.startswith(("dict_", "map_")):
        return "dict[str, Any]"
    return ""


class _PercentFormatChecker(cst.CSTVisitor):
    def __init__(self, name: str) -> None:
        self._name = name
        self.found = False

    @override
    def visit_BinaryOperation(self, node: cst.BinaryOperation) -> bool | None:
        if self.found:
            return False
        if (
            isinstance(node.operator, cst.Modulo)
            and is_param(node.left, self._name)
            and isinstance(node.right, (cst.Tuple, cst.Dict, cst.List, cst.Name))
        ):
            self.found = True
            return False
        return True


def param_message_percent(func: Callable[..., Any], name: str):
    checker = _PercentFormatChecker(name)
    func.body.visit(checker)
    return checker.found


def infer_default(ctx: Any, default: None):
    if default is None:
        return ""
    lit = literal_type(default)
    if lit:
        return "" if lit == "None" else lit
    if isinstance(default, cst.UnaryOperation) and isinstance(default.operator, (cst.Minus, cst.Plus)):
        return infer_expr(ctx, default.expression)
    if isinstance(default, cst.Name):
        return ctx.module_consts.get(default.value, "")
    if isinstance(default, cst.Attribute):
        return infer_attr(ctx, default, 0)
    if isinstance(default, (cst.Tuple, cst.List, cst.Set)):
        return infer_expr(ctx, default)
    if isinstance(default, cst.Call) and isinstance(default.func, cst.Name):
        fname = default.func.value
        if not default.args:
            if fname in ("list", "set"):
                return f"{fname}[Any]"
            if fname == "dict":
                return "dict[str, Any]"
            if fname == "tuple":
                return "tuple[Any, ...]"
        if fname == "Path":
            return "Path"
    return infer_expr(ctx, default)


def is_override(func: Callable[..., Any]) -> bool:
    return any(
        (isinstance(d.decorator, cst.Name) and d.decorator.value == "override")
        or (isinstance(d.decorator, cst.Attribute) and d.decorator.attr.value == "override")
        for d in func.decorators
    )


def _visitor_kind(func: Callable[..., Any]):
    name = func.name.value
    for prefix in ("visit_", "leave_"):
        if name.startswith(prefix) and len(name) > len(prefix):
            kind = name[len(prefix) :]
            if kind[:1].isupper():
                return kind
    return ""


class _TsNodeChecker(cst.CSTVisitor):
    def __init__(self, name: str) -> None:
        self._name = name
        self.ts_score = 0
        self.ast_score = 0

    @override
    def visit_Attribute(self, node: cst.Attribute) -> bool | None:
        if isinstance(node.value, cst.Name) and node.value.value == self._name:
            if node.attr.value in TS_ATTRS:
                self.ts_score += 1
            elif node.attr.value in AST_ATTRS:
                self.ast_score += 1
        return True


def looks_like_ts_node(func: Callable[..., Any], name: str) -> bool:
    checker = _TsNodeChecker(name)
    func.body.visit(checker)
    return checker.ts_score > checker.ast_score


def infer_param_type(
    ctx: Any, func: Callable[..., Any], param: Any, default: None, default_repr: Any, *, is_first: bool, in_class: Any
):
    name = param.name.value
    if name in ("self", "cls", "mcs") and (in_class or is_first):
        return ""
    if in_class and name in ("original_node", "updated_node", "node") and ctx.has_name("cst"):
        kind = _visitor_kind(func)
        if kind and (name != "node" or ctx.class_bases):
            return f"cst.{kind}"
        return "cst.CSTNode"
    if in_class and name == "node" and any("NodeVisitor" in b or "NodeTransformer" in b for b in ctx.class_bases):
        kind = _visitor_kind(func) or "AST"
        return f"ast.{kind}" if ctx.has_name("ast") else ""
    if name in ("node", "root_node", "child", "parent_node") and looks_like_ts_node(func, name):
        return "Any"
    if default_repr in (VARARG, KWARG):
        if name.startswith("_"):
            return "Any"
        typ = evidence_to_type(collect_param_evidence(func, name), ctx)
        return typ if typ in ("str", "int", "float", "bool", "bytes") else "Any"
    if is_override(func):
        return ""
    if param_message_percent(func, name):
        return "Any"
    ev = collect_param_evidence(func, name)
    default_type = infer_default(ctx, default) if default is not None else ""
    ev_type = evidence_to_type(ev, ctx)
    none_default = isinstance(default, cst.Name) and default.value == "None"
    container_default = (
        default_type
        if default_type
        in ("list[Any]", "dict[str, Any]", "set[Any]", "tuple[Any, ...]", "frozenset[Any]", "dict[Any, Any]")
        else ""
    )
    if default_type.startswith("dict[") and default_type != "dict[str, Any]":
        default_type = ""
    if default_type:
        if default_type == "str" and ev.score("Path") >= HIGH_EVIDENCE_SCORE:
            return ctx.request("Path")
        if default_type in ("str", "int", "float", "bytes") and ev_type and ev_type != default_type:
            return ctx.request(_union_none(ctx, ev_type) if none_default else ev_type)
        if default_type == "bool":
            if ev.score("str") >= HIGH_EVIDENCE_SCORE and ev.score("int") >= HIGH_EVIDENCE_SCORE:
                return "Any"
            return "bool"
        if default_type != "Any":
            return ctx.request(default_type)
    named = name_based_type(ctx, name)
    if named and len(name) <= SHORT_NAME_MAX_LEN and ev.hard:
        hard_type = evidence_to_type(ev, ctx)
        if hard_type and hard_type != "Any":
            named = ""
    if named:
        if none_default and named != "Any":
            return ctx.request(_union_none(ctx, named))
        return ctx.request(named)
    if ev_type:
        if ev_type == "dict[str, Any]" and CONTAINER_NAMES.get(name) == "list":
            return "list[Any]"
        if len(ev.signals()) >= MIN_CONFLICT_SIGNALS and (
            (ev.score("Path") >= CONFLICT_EVIDENCE_SCORE and ev.score("list") >= CONFLICT_EVIDENCE_SCORE)
            or (ev.score("str") >= CONFLICT_EVIDENCE_SCORE and ev.score("list") >= CONFLICT_EVIDENCE_SCORE)
            or (ev.score("dict") >= CONFLICT_EVIDENCE_SCORE and ev.score("list") >= CONFLICT_EVIDENCE_SCORE)
            or (ev.score("TextIO") >= CONFLICT_EVIDENCE_SCORE and ev.score("list") >= CONFLICT_EVIDENCE_SCORE)
        ):
            return "Any"
        if none_default:
            return ctx.request(_union_none(ctx, ev_type))
        return ctx.request(ev_type)
    if container_default:
        return ctx.request(container_default)
    if none_default and name in ("timezone", "tz"):
        return _union_none(ctx, "str")
    if name.startswith("_"):
        return ""
    return "Any"


class ReturnCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.returns = []
        self.yields = []
        self.has_yield = False

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        del node
        return False

    @override
    def visit_Lambda(self, node: cst.Lambda) -> bool | None:
        del node
        return False

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        del node
        return False

    @override
    def visit_Return(self, node: cst.Return) -> bool | None:
        self.returns.append(node)
        return True

    @override
    def visit_Yield(self, node: cst.Yield) -> bool | None:
        self.has_yield = True
        self.yields.append(node)
        return True


def _is_exit_call(node: cst.CSTNode) -> bool:
    if not isinstance(node, cst.Call):
        return False
    dotted = dotted_name(node.func)
    return dotted in ("sys.exit", "os._exit", "parser.error", "ap.error") or dotted.endswith((".exit", ".error"))


class _BreakFinder(cst.CSTVisitor):
    def __init__(self) -> None:
        self.found = False

    @override
    def visit_For(self, node: cst.For) -> bool | None:
        del node
        return False

    @override
    def visit_While(self, node: cst.While) -> bool | None:
        del node
        return False

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        del node
        return False

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        del node
        return False

    @override
    def visit_Break(self, node: cst.Break) -> bool | None:
        del node
        self.found = True
        return False


def _contains_break(loop: Any):
    finder = _BreakFinder()
    loop.body.visit(finder)
    return finder.found


def small_stmt_falls_through(stmt: Any) -> bool:
    if isinstance(stmt, (cst.Return, cst.Raise)):
        return False
    return not (isinstance(stmt, cst.Expr) and _is_exit_call(stmt.value))


def stmt_falls_through(node: cst.CSTNode):
    if isinstance(node, cst.SimpleStatementLine):
        if not node.body:
            return True
        return small_stmt_falls_through(node.body[-1])
    if isinstance(node, cst.BaseSmallStatement):
        return small_stmt_falls_through(node)
    if isinstance(node, cst.If):
        if node.orelse is None:
            return True
        if isinstance(node.orelse, cst.Else):
            return suite_falls_through(node.body) or suite_falls_through(node.orelse.body)
        return suite_falls_through(node.body) or stmt_falls_through(node.orelse)
    if isinstance(node, cst.While):
        return not (isinstance(node.test, cst.Name) and node.test.value == "True" and not _contains_break(node))
    if isinstance(node, cst.With):
        return suite_falls_through(node.body)
    if isinstance(node, (cst.Try, cst.TryStar)):
        if node.finalbody is not None and not suite_falls_through(node.finalbody.body):
            return False
        ok = suite_falls_through(node.body)
        if node.handlers:
            ok = ok or any(suite_falls_through(h.body) for h in node.handlers)
        else:
            ok = True
        if node.orelse is not None:
            ok = ok or suite_falls_through(node.orelse.body)
        return ok
    if isinstance(node, cst.Match):
        return any(suite_falls_through(c.body) for c in node.cases) or not node.cases
    return True


def suite_falls_through(suite: Any):
    stmts = suite_stmts(suite)
    if not stmts:
        return True
    return stmt_falls_through(stmts[-1])


def _is_raise_stmt(node: cst.CSTNode) -> bool:
    if isinstance(node, cst.Raise):
        return True
    return isinstance(node, cst.SimpleStatementLine) and bool(node.body) and isinstance(node.body[-1], cst.Raise)


def always_raises(suite: Any):
    stmts = suite_stmts(suite)
    if not stmts or len(stmts) > ALWAYS_RAISES_MAX_STMTS:
        return False
    last = stmts[-1]
    if _is_raise_stmt(last):
        return True
    if isinstance(last, cst.If):
        if isinstance(last.orelse, cst.Else):
            return always_raises(last.body) and always_raises(last.orelse.body)
        if isinstance(last.orelse, cst.If):
            return always_raises(last.body) and always_raises_stmt(last.orelse)
        return False
    if isinstance(last, cst.With):
        with_stmts = suite_stmts(last.body)
        return bool(with_stmts) and _is_raise_stmt(with_stmts[-1])
    return False


def always_raises_stmt(stmt: Any):
    if isinstance(stmt.orelse, cst.Else):
        return always_raises(stmt.body) and always_raises(stmt.orelse.body)
    if isinstance(stmt.orelse, cst.If):
        return always_raises(stmt.body) and always_raises_stmt(stmt.orelse)
    return False


def base_return_type(bases: Iterable[Any], name: str) -> str:
    for base in bases:
        if (base, name) in BASE_METHOD_RETURNS:
            return BASE_METHOD_RETURNS[(base, name)]
        if base.endswith(("NodeTransformer", "NodeVisitor")) and name.startswith("visit_"):
            return ""
        if base.endswith("CSTTransformer") and name.startswith("leave_"):
            return "cst.CSTNode"
        if base.endswith(("CSTTransformer", "CSTVisitor")) and name.startswith("visit_"):
            return "bool | None"
        if base.endswith("FileSystemEventHandler") and name.startswith(("on_", "on_any_event")):
            return "None"
    return ""


class _NestedFuncFinder(cst.CSTVisitor):
    def __init__(self, target_name: str) -> None:
        self._target_name = target_name
        self.found = False

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        if node.name.value == self._target_name:
            self.found = True
            return False
        return True


def infer_factory_return(func: Callable[..., Any]) -> str:
    stmts = suite_stmts(func.body)
    if len(stmts) < MIN_FACTORY_BODY_STMTS:
        return ""
    last = stmts[-1]
    ret = None
    if isinstance(last, cst.Return):
        ret = last
    elif isinstance(last, cst.SimpleStatementLine) and last.body and isinstance(last.body[-1], cst.Return):
        ret = last.body[-1]
    if ret is None or not isinstance(ret.value, cst.Name):
        return ""
    name = ret.value.value
    finder = _NestedFuncFinder(name)
    for stmt in stmts[:-1]:
        stmt.visit(finder)
        if finder.found:
            return "Callable[..., Any]"
    return ""


def _yield_inner(ctx: Any, yields: Iterable[Any]):
    inner_types = []
    for y in yields:
        if y.value is None:
            continue
        if isinstance(y.value, cst.From):
            t = infer_expr(ctx, y.value.item)
            m = _YIELD_FROM_CONTAINER_RE.fullmatch(t)
            if m is not None:
                inner_types.append(str(m[1]))
        else:
            inner_types.append(infer_expr(ctx, y.value))
    return join_types(ctx, [t for t in inner_types if t])


def _shaped_tuple(ctx: Any, returns: Iterable[Any]) -> str:
    non_empty = [r for r in returns if r.value is not None]
    shaped = [r.value for r in non_empty if isinstance(r.value, (cst.Tuple, cst.List))]
    if not shaped or len(shaped) != len(non_empty):
        return ""
    arities = {len(seq.elements) for seq in shaped}
    if len(arities) != 1:
        return "tuple[Any, ...]" if arities else ""
    arity_n = next(iter(arities))
    if arity_n == 1:
        return "tuple[Any, ...]"
    if arity_n >= TWO_ARGS_COUNT:
        if any(isinstance(el, cst.StarredElement) for el in shaped[0].elements):
            return "tuple[Any, ...]"
        members = [infer_expr(ctx, elt.value) or "Any" for elt in shaped[0].elements if isinstance(elt, cst.Element)]
        return "tuple[" + ", ".join(members) + "]"
    return ""


def infer_return_type(ctx: Any, func: Callable[..., Any], *, in_class: Any):
    name = func.name.value
    if in_class and ctx.class_bases:
        bt = base_return_type(ctx.class_bases, name)
        if bt:
            return bt
    factory = infer_factory_return(func)
    if factory:
        return factory
    if in_class and name in DUNDER_RETURNS:
        return DUNDER_RETURNS[name]
    rc = ReturnCollector()
    func.body.visit(rc)
    if rc.has_yield:
        inner = _yield_inner(ctx, rc.yields)
        if inner == "tuple[Any]":
            inner = "tuple[Any, ...]"
        if not inner or inner == "Any" or "|" in inner:
            return ""
        return ctx.request(f"Iterator[{inner}]")
    if not rc.returns:
        return "NoReturn" if always_raises(func.body) else "None"
    inferred = []
    unknowns = 0
    for r in rc.returns:
        if r.value is None:
            inferred.append("None")
            continue
        t = infer_expr(ctx, r.value)
        if t:
            inferred.append(t)
        else:
            unknowns += 1
    if unknowns:
        known = {t for t in inferred if t != "None"}
        if len(known) == 1 and not ({"list[Any]", "dict[str, Any]"} & known):
            return ""
        return _shaped_tuple(ctx, rc.returns)
    if "None" in inferred and len(inferred) > 1:
        non_none = [t for t in inferred if t != "None"]
        if len(set(non_none)) >= TWO_ARGS_COUNT and not join_types(ctx, non_none).startswith("tuple["):
            return ""
    typ = join_types(ctx, inferred)
    if typ == "tuple[Any]":
        typ = "tuple[Any, ...]"
    if not typ or typ in ANY_ONLY:
        return ""
    if typ == "bool" and len(rc.returns) > 1:
        flagged = [r for r in rc.returns if r.value is not None and infer_expr(ctx, r.value) == "bool"]
        if len(flagged) < len(rc.returns):
            return ""
    if suite_falls_through(func.body) and typ != "None":
        typ = join_types(ctx, [typ, "None"])
    return typ


def param_annotations(ctx: Any, func: Callable[..., Any], *, in_class: Any):
    types_for_params = {}
    seen = set()
    for param, kind in iter_params(func.params):
        pname = param.name.value
        if pname in seen:
            continue
        seen.add(pname)
        if param.annotation is not None:
            continue
        is_first = len(seen) == 1 and kind == "pos"
        dflt = None if kind in ("vararg", "kwarg") else param.default
        dflt_repr = VARARG if kind == "vararg" else (KWARG if kind == "kwarg" else "")
        typ = infer_param_type(ctx, func, param, dflt, dflt_repr, is_first=is_first, in_class=in_class)
        if typ:
            prefix = "*" if kind == "vararg" else ("**" if kind == "kwarg" else "")
            types_for_params[prefix + pname] = typ
    return types_for_params


def _base_is_risky(ctx: Any, base: Path) -> bool:
    name = node_code(ctx.tree, base.value)
    return any(r in name for r in RISKY_BASES)


class _SelfStoreCounter(cst.CSTVisitor):
    def __init__(self, params: dict[str, Any]) -> None:
        self._params = params
        self.stores = 0
        self.param_stores = 0

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        del node
        return False

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        del node
        return False

    @override
    def visit_Assign(self, node: cst.Assign) -> bool | None:
        for tgt in node.targets:
            target = tgt.target
            if (
                isinstance(target, cst.Attribute)
                and isinstance(target.value, cst.Name)
                and target.value.value == "self"
            ):
                self.stores += 1
                if isinstance(node.value, cst.Name) and node.value.value in self._params:
                    self.param_stores += 1
        return True


def ctor_heavy(ctx: Any, cls_node: None) -> bool:
    if cls_node is None or any(_base_is_risky(ctx, b) for b in cls_node.bases):
        return False
    init = None
    for stmt in suite_stmts(cls_node.body):
        if isinstance(stmt, cst.FunctionDef) and stmt.name.value == "__init__":
            init = stmt
            break
    if init is None:
        return False
    params = {p.name.value for p in (*init.params.posonly_params, *init.params.params, *init.params.kwonly_params)}
    counter = _SelfStoreCounter(params)
    init.body.visit(counter)
    return counter.stores > 0 and counter.param_stores / counter.stores >= MIN_CTOR_STORE_RATIO


class _ClassAttrCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.names = set()

    @override
    def visit_Assign(self, node: cst.Assign) -> bool | None:
        for tgt in node.targets:
            target = tgt.target
            if isinstance(target, cst.Name):
                self.names.add(target.value)
            elif isinstance(target, cst.Attribute):
                self.names.add(target.attr.value)
        return True

    @override
    def visit_AnnAssign(self, node: cst.AnnAssign) -> bool | None:
        target = node.target
        if isinstance(target, cst.Name):
            self.names.add(target.value)
        elif isinstance(target, cst.Attribute):
            self.names.add(target.attr.value)
        return True


def class_annotated_attrs(cls_node: None):
    if cls_node is None:
        return set()
    collector = _ClassAttrCollector()
    cls_node.body.visit(collector)
    return collector.names


def attr_assign_type(ctx: Any, node: cst.CSTNode, annotated: Any) -> None:
    if len(node.targets) != 1:
        return None
    tgt = node.targets[0].target
    if not isinstance(tgt, cst.Attribute) or not isinstance(tgt.value, cst.Name) or tgt.value.value != "self":
        return None
    if tgt.lpar or tgt.rpar or "\n" in node_code(ctx.tree, tgt):
        return None
    attr = tgt.attr.value
    if attr in annotated:
        return None
    typ = infer_expr(ctx, node.value)
    if not typ or typ == "None" or "|" in typ:
        return None
    annotated.add(attr)
    return attr, ctx.request(typ)


def module_assign_type(ctx: Any, node: cst.CSTNode) -> str:
    if len(node.targets) != 1:
        return ""
    tgt = node.targets[0].target
    if not isinstance(tgt, cst.Name) or tgt.lpar or tgt.rpar:
        return ""
    name = tgt.value
    if name.startswith("__") and name.endswith("__") and name not in DUNDER_CONST_OK:
        return ""
    typ = infer_expr(ctx, node.value)
    if not typ or typ == "None" or ("|" in typ and ctx.style != "pep604"):
        return ""
    if isinstance(node.value, cst.Call) and not (
        isinstance(node.value.func, cst.Name) and node.value.func.value == "Path" and ctx.has_name("Path")
    ):
        return ""
    return "tuple[Any, ...]" if typ == "tuple[Any]" else typ


class _LocalTypesCollector(cst.CSTVisitor):
    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx
        self.out = {}

    @override
    def visit_Assign(self, node: cst.Assign) -> bool | None:
        typ = infer_expr(self._ctx, node.value)
        if not typ or typ == "Any":
            return True
        for tgt in node.targets:
            if not isinstance(tgt.target, cst.Name):
                continue
            name = tgt.target.value
            prev = self.out.get(name)
            if prev is None:
                self.out[name] = typ
            elif prev != typ:
                merged = merge_generics(prev, typ)
                if merged is not None:
                    self.out[name] = merged
                elif {prev, typ} <= NUMERIC:
                    self.out[name] = "float"
                else:
                    self.out[name] = "Any"
        return True

    @override
    def visit_AnnAssign(self, node: cst.AnnAssign) -> bool | None:
        if isinstance(node.target, cst.Name):
            self.out[node.target.value] = node_code(self._ctx.tree, node.annotation.annotation)
        return True

    @override
    def visit_For(self, node: cst.For) -> bool | None:
        elem = iterable_element(infer_expr(self._ctx, node.iter))
        if elem:
            for name in _collect_target_names(node.target):
                self.out.setdefault(name, elem)
        return True

    @override
    def visit_With(self, node: cst.With) -> bool | None:
        for item in node.items:
            if item.asname is None:
                continue
            typ = infer_with_item(self._ctx, item.item)
            if typ:
                for name in _collect_target_names(item.asname.name):
                    self.out.setdefault(name, typ)
        return True


def collect_local_types(ctx: Any, func: Callable[..., Any]):
    collector = _LocalTypesCollector(ctx)
    func.body.visit(collector)
    return collector.out


def infer_with_item(ctx: Any, expr: Any) -> str:
    if isinstance(expr, cst.Call):
        if isinstance(expr.func, cst.Name) and expr.func.value == "open":
            return "TextIO"
        if isinstance(expr.func, cst.Attribute) and expr.func.attr.value == "open":
            return "TextIO"
    typ = infer_expr(ctx, expr)
    return "" if typ.startswith(("list", "dict", "set", "tuple")) else typ


class _LocalReturnsCollector(cst.CSTVisitor):
    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx
        self.out = {}

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        if node.returns is None:
            rt = infer_return_type(self._ctx, node, in_class=False)
            if rt:
                self.out.setdefault(node.name.value, rt)
        return True


def infer_local_returns(ctx: Any, func: Callable[..., Any]):
    collector = _LocalReturnsCollector(ctx)
    func.body.visit(collector)
    return collector.out


def set_class_attr_types(ctx: Any, cls_node: None) -> None:
    ctx.class_attr_types = {}
    if cls_node is None:
        return
    for stmt in suite_stmts(cls_node.body):
        if not isinstance(stmt, cst.SimpleStatementLine):
            continue
        for small in stmt.body:
            if isinstance(small, cst.AnnAssign) and isinstance(small.target, cst.Name):
                ctx.class_attr_types[small.target.value] = node_code(ctx.tree, small.annotation.annotation)


def local_method_returns(ctx: Any, cls_node: Any):
    out = {}
    saved_bases, saved_attr = ctx.class_bases, ctx.class_attr_types
    ctx.class_bases = [node_code(ctx.tree, b.value) for b in cls_node.bases]
    set_class_attr_types(ctx, cls_node)
    for stmt in suite_stmts(cls_node.body):
        if isinstance(stmt, cst.FunctionDef):
            if stmt.returns is not None:
                out[stmt.name.value] = node_code(ctx.tree, stmt.returns.annotation)
            else:
                rt = infer_return_type(ctx, stmt, in_class=True)
                if rt:
                    out[stmt.name.value] = rt
    ctx.class_bases, ctx.class_attr_types = saved_bases, saved_attr
    return out


class _ModuleClassesCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.classes = {}

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        methods = {stmt.name.value for stmt in suite_stmts(node.body) if isinstance(stmt, cst.FunctionDef)}
        self.classes.setdefault(node.name.value, set()).update(methods)
        return True


def collect_module_classes(ctx: Any):
    collector = _ModuleClassesCollector()
    ctx.tree.visit(collector)
    return collector.classes


class _AllClassReturnsCollector(cst.CSTVisitor):
    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx
        self.out = {}

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        self.out[node.name.value] = local_method_returns(self._ctx, node)
        return True


def collect_all_class_returns(ctx: Any):
    collector = _AllClassReturnsCollector(ctx)
    ctx.tree.visit(collector)
    return collector.out


class _CommonMethodReturnsCollector(cst.CSTVisitor):
    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx
        self._bases_stack = []
        self.seen = {}

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        self._bases_stack.append(self._ctx.class_bases)
        self._ctx.class_bases = [node_code(self._ctx.tree, b.value) for b in node.bases]
        return True

    @override
    def leave_ClassDef(self, original_node: cst.ClassDef) -> None:
        del original_node
        self._ctx.class_bases = self._bases_stack.pop()

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        if node.returns is None:
            rt = infer_return_type(self._ctx, node, in_class=True)
            if rt and rt not in ("None", "Any"):
                self.seen.setdefault(node.name.value, []).append(rt)
        return True


def collect_method_returns(ctx: Any):
    collector = _CommonMethodReturnsCollector(ctx)
    ctx.tree.visit(collector)
    out = {}
    for name, types in collector.seen.items():
        counts = {}
        for t in types:
            counts[t] = counts.get(t, 0) + 1
        out[name] = max(counts.items(), key=lambda kv: kv[1])[0]
    return out


def _spaced_equal(equal: Any):
    before = (
        cst.SimpleWhitespace(" ")
        if isinstance(equal.whitespace_before, cst.SimpleWhitespace) and not equal.whitespace_before.value
        else equal.whitespace_before
    )
    after = (
        cst.SimpleWhitespace(" ")
        if isinstance(equal.whitespace_after, cst.SimpleWhitespace) and not equal.whitespace_after.value
        else equal.whitespace_after
    )
    return equal.with_changes(whitespace_before=before, whitespace_after=after)


def _assign_to_annassign(ctx: Any, assign: Any, typ: Any):
    tgt = assign.targets[0]
    before = cst.SimpleWhitespace(" ") if not tgt.whitespace_before_equal.value else tgt.whitespace_before_equal
    after = cst.SimpleWhitespace(" ") if not tgt.whitespace_after_equal.value else tgt.whitespace_after_equal
    return cst.AnnAssign(
        target=tgt.target,
        annotation=cst.Annotation(annotation=cst.parse_expression(typ, config=ctx.tree.config_for_parsing)),
        value=assign.value,
        equal=cst.AssignEqual(whitespace_before=before, whitespace_after=after),
        semicolon=assign.semicolon,
    )


class _InitAssignCollector(cst.CSTVisitor):
    def __init__(self, ctx: Any, annotated: Any, out: Path) -> None:
        self._ctx = ctx
        self._annotated = annotated
        self._out = out

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        del node
        return False

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        del node
        return False

    @override
    def visit_Assign(self, node: cst.Assign) -> bool | None:
        res = attr_assign_type(self._ctx, node, self._annotated)
        if res is not None:
            self._out[id(node)] = res
        return True


@dataclass(slots=True)
class _ClassState:
    bases: list[str]
    method_returns: dict[str, str]
    attr_types: dict[str, str]
    cls_node: cst.ClassDef | None
    ctor_heavy: bool


@dataclass(slots=True)
class _FuncState:
    func: cst.FunctionDef | None
    param_types: dict[str, str]
    local_returns: dict[str, str]
    local_types: dict[str, str]
    in_class: bool
    param_annots: dict[str, str]
    return_annot: str


class _AnnotateTransformer(cst.CSTTransformer):
    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.edits = []
        self._module_annots = {}
        self._attr_annots = {}
        self._class_stack = []
        self._func_stack = []
        self._current_cls = None
        self._current_ctor_heavy = False
        self._in_class = False

    @override
    def visit_Module(self, node: cst.Module) -> bool | None:
        for stmt in node.body:
            if not isinstance(stmt, cst.SimpleStatementLine):
                continue
            for small in stmt.body:
                if not isinstance(small, cst.Assign):
                    continue
                typ = module_assign_type(self.ctx, small)
                if not typ:
                    continue
                tgt = small.targets[0].target
                if isinstance(tgt, cst.Name):
                    self._module_annots[id(small)] = (tgt.value, self.ctx.request(typ))
        return True

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        self._class_stack.append(
            _ClassState(
                bases=self.ctx.class_bases,
                method_returns=self.ctx.class_method_returns,
                attr_types=self.ctx.class_attr_types,
                cls_node=self._current_cls,
                ctor_heavy=self._current_ctor_heavy,
            )
        )
        self.ctx.class_bases = [node_code(self.ctx.tree, b.value) for b in node.bases]
        self.ctx.class_method_returns = local_method_returns(self.ctx, node)
        set_class_attr_types(self.ctx, node)
        self._current_cls = node
        self._current_ctor_heavy = ctor_heavy(self.ctx, node)
        self._in_class = True
        return True

    @override
    def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef) -> cst.CSTNode:
        del original_node
        prev = self._class_stack.pop()
        self.ctx.class_bases = prev.bases
        self.ctx.class_method_returns = prev.method_returns
        self.ctx.class_attr_types = prev.attr_types
        self._current_cls = prev.cls_node
        self._current_ctor_heavy = prev.ctor_heavy
        self._in_class = bool(self._class_stack)
        return updated_node

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        self._func_stack.append(
            _FuncState(
                func=self.ctx.func,
                param_types=self.ctx.param_types,
                local_returns=self.ctx.local_returns,
                local_types=self.ctx.local_types,
                in_class=self._in_class,
                param_annots={},
                return_annot="",
            )
        )
        self.ctx.func = node
        self.ctx.param_types = {
            p.name.value: node_code(self.ctx.tree, p.annotation.annotation)
            for p, _ in iter_params(node.params)
            if p.annotation is not None
        }
        self.ctx.local_returns = infer_local_returns(self.ctx, node)
        set_class_attr_types(self.ctx, self._current_cls)
        self.ctx.local_types = collect_local_types(self.ctx, node)
        p_annots = param_annotations(self.ctx, node, in_class=self._in_class)
        r_annot = infer_return_type(self.ctx, node, in_class=self._in_class) if node.returns is None else ""
        self._func_stack[-1].param_annots = p_annots
        self._func_stack[-1].return_annot = r_annot
        if (
            self._current_cls is not None
            and len(self._func_stack) == 1
            and node.name.value == "__init__"
            and self._current_ctor_heavy
        ):
            annotated = class_annotated_attrs(self._current_cls)
            node.body.visit(_InitAssignCollector(self.ctx, annotated, self._attr_annots))
        return True

    def _annotate_param(self, param: Any, key: str, func_name: str, p_annots: dict[str, Any]):
        if param.annotation is not None:
            return param
        typ = p_annots.get(key, "")
        if not typ:
            return param
        ann_expr = cst.parse_expression(self.ctx.request(typ), config=self.ctx.tree.config_for_parsing)
        self.edits.append(Edit("param", f"{func_name}({key}): {typ}"))
        equal = (
            _spaced_equal(param.equal)
            if param.default is not None and isinstance(param.equal, cst.AssignEqual)
            else param.equal
        )
        return param.with_changes(annotation=cst.Annotation(annotation=ann_expr), equal=equal)

    @override
    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.CSTNode:
        state = self._func_stack.pop()
        self.ctx.func = state.func
        self.ctx.param_types = state.param_types
        self.ctx.local_returns = state.local_returns
        self.ctx.local_types = state.local_types
        p_annots = state.param_annots
        fname = original_node.name.value
        params = updated_node.params
        new_posonly = [self._annotate_param(p, p.name.value, fname, p_annots) for p in params.posonly_params]
        new_pos = [self._annotate_param(p, p.name.value, fname, p_annots) for p in params.params]
        new_star_arg = (
            self._annotate_param(params.star_arg, f"*{params.star_arg.name.value}", fname, p_annots)
            if isinstance(params.star_arg, cst.Param)
            else params.star_arg
        )
        new_kwonly = [self._annotate_param(p, p.name.value, fname, p_annots) for p in params.kwonly_params]
        new_star_kwarg = (
            self._annotate_param(params.star_kwarg, f"**{params.star_kwarg.name.value}", fname, p_annots)
            if params.star_kwarg is not None
            else None
        )
        updated_params = params.with_changes(
            posonly_params=new_posonly,
            params=new_pos,
            star_arg=new_star_arg,
            kwonly_params=new_kwonly,
            star_kwarg=new_star_kwarg,
        )
        updated_returns = updated_node.returns
        if original_node.returns is None and state.return_annot:
            ret_expr = cst.parse_expression(
                self.ctx.request(state.return_annot), config=self.ctx.tree.config_for_parsing
            )
            updated_returns = cst.Annotation(annotation=ret_expr)
            self.edits.append(Edit("return", f"{fname} -> {state.return_annot}"))
        return updated_node.with_changes(params=updated_params, returns=updated_returns)

    @override
    def leave_Assign(self, original_node: cst.Assign, updated_node: cst.Assign) -> cst.CSTNode:
        key = id(original_node)
        if key in self._module_annots:
            var_name, typ = self._module_annots[key]
            self.edits.append(Edit("module", f"{var_name}: {typ}"))
            return _assign_to_annassign(self.ctx, updated_node, typ)
        if key in self._attr_annots:
            attr_name, typ = self._attr_annots[key]
            self.edits.append(Edit("attr", f"self.{attr_name}: {typ}"))
            return _assign_to_annassign(self.ctx, updated_node, typ)
        return updated_node


def _apply_needed_imports(
    tree: cst.Module, *, typing_names: Iterable[Any], need_re: Any, need_path: Path, need_future: Any
):

    from libcst.codemod import CodemodContext
    from libcst.codemod.visitors import AddImportsVisitor

    defined = names_defined_in(tree)
    missing_typing = sorted(n for n in typing_names if n and n not in defined)
    add_path = need_path and "Path" not in defined
    add_re = need_re and "re" not in defined
    add_future = need_future and not _has_future_annotations(tree)
    if not (missing_typing or add_path or add_re or add_future):
        return tree, []
    codemod_ctx = CodemodContext()
    added = []
    if add_future:
        AddImportsVisitor.add_needed_import(codemod_ctx, "__future__", "annotations")
        added.append("from __future__ import annotations")
    for name in missing_typing:
        AddImportsVisitor.add_needed_import(codemod_ctx, "typing", name)
    if missing_typing:
        added.append(f"from typing import {', '.join(missing_typing)}")
    if add_re:
        AddImportsVisitor.add_needed_import(codemod_ctx, "re")
        added.append("import re")
    if add_path:
        AddImportsVisitor.add_needed_import(codemod_ctx, "pathlib", "Path")
        added.append("from pathlib import Path")
    updated = tree.visit(AddImportsVisitor(codemod_ctx))
    return updated, added


def _string_names(text: str) -> set[str]:
    return {m.group(0).split(".")[0] for m in _NAME_LEAF_RE.finditer(text)}


class _AnnotationRefCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.used = set()

    @override
    def visit_Attribute(self, node: cst.Attribute) -> bool | None:
        node.value.visit(self)
        return False

    @override
    def visit_Arg(self, node: cst.Arg) -> bool | None:
        node.value.visit(self)
        return False

    @override
    def visit_Name(self, node: cst.Name) -> bool | None:
        self.used.add(node.value)
        return False

    @override
    def visit_SimpleString(self, node: cst.SimpleString) -> bool | None:
        if isinstance(node.evaluated_value, str):
            self.used.update(_string_names(node.evaluated_value))
        return False

    @override
    def visit_ConcatenatedString(self, node: cst.ConcatenatedString) -> bool | None:
        if isinstance(node.evaluated_value, str):
            self.used.update(_string_names(node.evaluated_value))
        return False


class _ModuleAnnotationCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.used = set()
        self._ref = _AnnotationRefCollector()

    @override
    def visit_Param(self, node: cst.Param) -> bool | None:
        if node.annotation is not None:
            node.annotation.annotation.visit(self._ref)
            self.used.update(self._ref.used)
            self._ref.used.clear()
        return True

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        if node.returns is not None:
            node.returns.annotation.visit(self._ref)
            self.used.update(self._ref.used)
            self._ref.used.clear()
        return True

    @override
    def visit_AnnAssign(self, node: cst.AnnAssign) -> bool | None:
        node.annotation.annotation.visit(self._ref)
        self.used.update(self._ref.used)
        self._ref.used.clear()
        return True


def annotations_in(tree: cst.Module):
    collector = _ModuleAnnotationCollector()
    tree.visit(collector)
    return collector.used


def repair_imports(text: str):
    tree = cst.parse_module(text)
    used = annotations_in(tree)
    defined = names_defined_in(tree)
    missing = sorted(n for n in used if n not in defined and n in TYPING_NAMES)
    uses_re = _RE_USAGE_RE.search(text) is not None
    need_path = "Path" in used and "Path" not in defined
    need_re = "re" not in defined and uses_re
    updated, added = _apply_needed_imports(
        tree, typing_names=missing, need_re=need_re, need_path=need_path, need_future=False
    )
    return updated.code, added


def annotate_source(ctx: Any, *, add_future: bool = True):
    transformer = _AnnotateTransformer(ctx)
    updated_tree = ctx.tree.visit(transformer)
    edits = transformer.edits
    need_future = (
        add_future and any("|" in e.detail for e in edits) and not ctx.future_annotations and ctx.style == "pep604"
    )
    final_tree, imports_added = _apply_needed_imports(
        updated_tree,
        typing_names=sorted(ctx.needed),
        need_re=ctx.need_re,
        need_path=ctx.need_path,
        need_future=need_future,
    )
    return final_tree.code, edits, imports_added


def _annotation_driven_class(node: cst.CSTNode) -> bool:
    for dec in node.decorators:
        target = dec.decorator
        callee = target.func if isinstance(target, cst.Call) else target
        name = dotted_name(callee) if isinstance(callee, (cst.Name, cst.Attribute)) else ""
        if name and name.rsplit(".", 1)[-1] in ANNOTATION_DRIVEN_DECORATORS:
            return True
    for base in node.bases:
        name = dotted_name(base.value)
        if name and name.rsplit(".", 1)[-1] in ANNOTATION_DRIVEN_BASES:
            return True
    return False


class _AnnotationRemover(cst.CSTTransformer):
    def __init__(self, module: str) -> None:
        self._module = module
        self.edits = []
        self._func_names = []
        self._sensitive = []

    @override
    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        self._sensitive.append(_annotation_driven_class(node))
        return True

    @override
    def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef) -> cst.CSTNode:
        del original_node
        self._sensitive.pop()
        return updated_node

    @override
    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        self._func_names.append(node.name.value)
        self._sensitive.append(False)
        return True

    @override
    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.CSTNode:
        fname = self._func_names.pop()
        self._sensitive.pop()
        if original_node.returns is not None:
            old = node_code(self._module, original_node.returns.annotation)
            self.edits.append(Edit("strip-return", f"{fname} -> {old}"))
            return updated_node.with_changes(returns=None)
        return updated_node

    @override
    def leave_Param(self, original_node: cst.Param, updated_node: cst.Param) -> cst.CSTNode:
        if original_node.annotation is None:
            return updated_node
        fname = self._func_names[-1] if self._func_names else "<module>"
        pname = original_node.name.value
        old = node_code(self._module, original_node.annotation.annotation)
        self.edits.append(Edit("strip-param", f"{fname}({original_node.star}{pname}): {old}"))
        return updated_node.with_changes(annotation=None)

    @override
    def leave_AnnAssign(self, original_node: cst.AnnAssign, updated_node: cst.AnnAssign) -> cst.CSTNode:
        if self._sensitive and self._sensitive[-1]:
            return updated_node
        name = node_code(self._module, original_node.target)
        old = node_code(self._module, original_node.annotation.annotation)
        self.edits.append(Edit("strip-ann", f"{name}: {old}"))
        if original_node.value is None:
            return updated_node
        return cst.Assign(targets=[cst.AssignTarget(target=original_node.target)], value=original_node.value)


def strip_annotations(text: str):
    tree = cst.parse_module(text)
    remover = _AnnotationRemover(tree)
    new_tree = tree.visit(remover)
    return new_tree.code, remover.edits


def _sha256_bytes(data: Any) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(slots=True)
class CacheEntry:
    src_sha256: str = ""
    out_sha256: str = ""
    status: str = ""
    edits: list[str] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)
    timestamp: float = 0.0
    elapsed: float = 0.0
    error: str = ""
    diff: list[str] = field(default_factory=list)
    added: int = 0
    removed: int = 0


class ResumeCache:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.entries = {}
        self._dirty = False
        self._lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if raw.get("version") != CACHE_VERSION:
            return
        for key, val in (raw.get("entries") or {}).items():
            try:
                self.entries[key] = CacheEntry(
                    src_sha256=val["src_sha256"],
                    out_sha256=val["out_sha256"],
                    status=val["status"],
                    edits=list(val.get("edits", [])),
                    imports=list(val.get("imports", [])),
                    timestamp=float(val.get("timestamp", 0.0)),
                    elapsed=float(val.get("elapsed", 0.0)),
                    error=val.get("error", ""),
                    diff=list(val.get("diff", [])),
                    added=int(val.get("added", 0)),
                    removed=int(val.get("removed", 0)),
                )
            except (KeyError, TypeError, ValueError):
                continue

    def get(self, key: str):
        with self._lock:
            return self.entries.get(key)

    def put(self, key: str, entry: Any) -> None:
        with self._lock:
            self.entries[key] = entry
            self._dirty = True

    def __contains__(self, key: str) -> bool:
        with self._lock:
            return key in self.entries

    def __len__(self) -> int:
        with self._lock:
            return len(self.entries)

    def flush(self, *, force: bool = False) -> None:
        from loguru import logger

        with self._lock:
            if not self._dirty and not force:
                return
            snapshot = dict(self.entries)
            self._dirty = False
        payload = {
            "version": CACHE_VERSION,
            "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "entries": {k: asdict(v) for k, v in snapshot.items()},
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            logger.warning(f"Failed to flush cache to {self.path}: {exc}")


class _AnnotationStripper(cst.CSTTransformer):
    """Strips annotations (and top-level imports) so two trees that differ only
    by annotations compare equal. Used by _normalize_cst for equivalence checks.
    """

    @override
    def leave_Param(self, original_node: cst.Param, updated_node: cst.Param) -> cst.CSTNode:
        del original_node
        return updated_node.with_changes(annotation=None)

    @override
    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.CSTNode:
        del original_node
        return updated_node.with_changes(returns=None)

    @override
    def leave_AnnAssign(self, original_node: cst.AnnAssign, updated_node: cst.AnnAssign) -> cst.CSTNode:
        del original_node
        if updated_node.value is None:
            return cst.RemoveFromParent()
        return cst.Assign(targets=[cst.AssignTarget(target=updated_node.target)], value=updated_node.value)

    @override
    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.CSTNode:
        del original_node
        kept_stmts = []
        for stmt in updated_node.body:
            if isinstance(stmt, cst.SimpleStatementLine):
                kept = [s for s in stmt.body if not isinstance(s, (cst.Import, cst.ImportFrom))]
                if kept:
                    kept_stmts.append(stmt.with_changes(body=kept))
            else:
                kept_stmts.append(stmt)
        return updated_node.with_changes(body=kept_stmts)


def _cst_structure(node: cst.CSTNode) -> cst.CSTNode:
    from libcst.helpers import filter_node_fields

    if isinstance(node, cst.CSTNode):
        fields = filter_node_fields(node, show_defaults=False, show_syntax=False, show_whitespace=False)
        return (
            type(node).__name__,
            tuple((f.name, _cst_structure(cast("object", getattr(node, f.name)))) for f in fields),
        )
    if isinstance(node, (list, tuple)):
        items = cast("list[object] | tuple[object, ...]", node)
        return tuple(_cst_structure(item) for item in items)
    return node


def _normalize_cst(tree: cst.Module):
    stripped = tree.visit(_AnnotationStripper())
    return _cst_structure(stripped)


def check_equivalence(old: str, new_text: str):
    try:
        new_tree = cst.parse_module(new_text)
    except (cst.ParserSyntaxError, SyntaxError) as e:
        return False, f"syntax error after edit: {e}"
    if _normalize_cst(cst.parse_module(old)) != _normalize_cst(new_tree):
        return False, "CST changed beyond annotations"
    return True, ""


class _TypeParamCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.names: set[str] = set()

    @override
    def visit_TypeParameters(self, node: cst.TypeParameters) -> bool | None:
        for tp in node.params:
            self.names.add(tp.param.name.value)
        return True


def type_param_names(tree: cst.Module) -> set[str]:
    collector = _TypeParamCollector()
    tree.visit(collector)
    return collector.names


def introduced_annotation_names(old_tree: cst.Module, new_tree: cst.Module) -> set[str]:
    before = annotations_in(old_tree)
    after = annotations_in(new_tree)
    defined = names_defined_in(new_tree) | type_param_names(new_tree)
    return {name for name in after - before if name not in defined}


def encoding_problem(encoding: str, text: str) -> str:
    try:
        raw = text.encode(encoding)
    except (UnicodeEncodeError, LookupError) as e:
        return f"cannot encode as {encoding}: {e}"
    try:
        decoded = raw.decode(encoding)
    except UnicodeDecodeError as e:
        return f"cannot round-trip {encoding}: {e}"
    if decoded != text:
        return f"encoding round-trip through {encoding} altered the text"
    return ""


def validate_result(old_tree: cst.Module, path: Path, encoding: str, new_text: str) -> tuple[str, str]:
    try:
        tree = cst.parse_module(new_text)
    except (cst.ParserSyntaxError, SyntaxError) as e:
        return "compile-error", f"syntax error after edit: {e}"
    if _normalize_cst(old_tree) != _normalize_cst(tree):
        return "rejected", "CST changed beyond annotations"
    try:
        compile(new_text, str(path), "exec")
    except SyntaxError as e:
        return "compile-error", f"result does not compile: {e}"
    introduced = introduced_annotation_names(old_tree, tree)
    if introduced:
        names_list = ", ".join(sorted(introduced))
        return "undefined-name", f"annotation(s) use undefined name(s): {names_list}"
    problem = encoding_problem(encoding, new_text)
    if problem:
        return "encoding-error", problem
    return "changed", ""


def _diff_lines(old: str, new: str, path: Path):
    old_lines = old.splitlines(keepends=True)
    new_lines = new.splitlines(keepends=True)
    yield from difflib.unified_diff(old_lines, new_lines, fromfile=str(path), tofile=str(path), n=3)


def _annotate_file(path: Path, opts: dict[str, Any], started: Any) -> dict[str, str]:
    raw = path.read_bytes()
    parsed = cst.parse_module(raw)
    original_code = parsed.code
    original_sha = _sha256_bytes(original_code.encode(parsed.encoding))
    src_sha = _sha256_bytes(raw)
    style = opts.get("style", "auto")
    add_future = opts.get("add_future", True)
    max_passes = max(1, int(opts.get("passes", DEFAULT_PASSES)))
    check = opts.get("check", False)
    in_place = opts.get("in_place", False) and not check
    current_text = original_code
    all_edits = []
    all_imports = []
    for _pass in range(max_passes):
        ctx = build_ctx(path, current_text, parsed.encoding, style_override=style)
        new_text, edits, imports = annotate_source(ctx, add_future=add_future)
        if not edits:
            break
        all_edits.extend(e.detail for e in edits)
        all_imports.extend(imports)
        if new_text == current_text:
            break
        current_text = new_text
    try:
        current_text, more_imports = repair_imports(current_text)
        all_imports.extend(more_imports)
    except Exception:
        pass
    out_sha = _sha256_bytes(current_text.encode(parsed.encoding))
    changed = out_sha != original_sha
    result = {
        "file": str(path),
        "status": "changed" if changed else "unchanged",
        "edits": all_edits,
        "imports": all_imports,
        "error": "",
        "src_sha256": src_sha,
        "out_sha256": out_sha,
        "elapsed": time.monotonic() - started,
    }
    if changed:
        status, problem = validate_result(parsed, path, parsed.encoding, current_text)
        if status != "changed":
            result["status"] = status
            result["error"] = problem
            return result
        if opts.get("diff"):
            diff = list(_diff_lines(original_code, current_text, path))
            result["diff"] = diff
            result["added"] = sum(1 for l in diff if l.startswith("+") and not l.startswith("+++"))
            result["removed"] = sum(1 for l in diff if l.startswith("-") and not l.startswith("---"))
        if in_place:
            if opts.get("backup"):
                backup = path.with_suffix(path.suffix + ".bak")
                backup.write_bytes(raw)
                result["backup"] = str(backup)
            path.write_bytes(current_text.encode(parsed.encoding))
            result["status"] = "written"
    return result


def _strip_file(path: Path, opts: dict[str, Any], started: Any):
    raw = path.read_bytes()
    parsed = cst.parse_module(raw)
    original_code = parsed.code
    original_sha = _sha256_bytes(original_code.encode(parsed.encoding))
    src_sha = _sha256_bytes(raw)
    new_text, edits = strip_annotations(original_code)
    out_sha = _sha256_bytes(new_text.encode(parsed.encoding))
    changed = out_sha != original_sha
    result = {
        "file": str(path),
        "status": "changed" if changed else "unchanged",
        "edits": [e.detail for e in edits],
        "imports": [],
        "error": "",
        "src_sha256": src_sha,
        "out_sha256": out_sha,
        "elapsed": time.monotonic() - started,
    }
    if changed:
        try:
            compile(new_text, str(path), "exec")
        except SyntaxError as e:
            result["status"] = "compile-error"
            result["error"] = f"stripped result does not compile: {e}"
            return result
        if opts.get("diff"):
            diff = list(_diff_lines(original_code, new_text, path))
            result["diff"] = diff
            result["added"] = sum(1 for l in diff if l.startswith("+") and not l.startswith("+++"))
            result["removed"] = sum(1 for l in diff if l.startswith("-") and not l.startswith("---"))
        if opts.get("in_place") and not opts.get("check"):
            if opts.get("backup"):
                backup = path.with_suffix(path.suffix + ".bak")
                backup.write_bytes(raw)
                result["backup"] = str(backup)
            path.write_bytes(new_text.encode(parsed.encoding))
            result["status"] = "written"
    return result


def _process_file_worker(path_str: str, opts: dict[str, Any]):
    path = Path(path_str)
    started = time.monotonic()
    try:
        if opts.get("strip"):
            return _strip_file(path, opts, started)
        return _annotate_file(path, opts, started)
    except cst.ParserSyntaxError as exc:
        return {
            "file": str(path),
            "status": "parse-error",
            "edits": [],
            "imports": [],
            "error": f"ParserSyntaxError: {exc}",
            "src_sha256": "",
            "out_sha256": "",
            "elapsed": time.monotonic() - started,
        }
    except Exception as exc:
        return {
            "file": str(path),
            "status": "error",
            "edits": [],
            "imports": [],
            "error": f"{type(exc).__name__}: {exc}",
            "src_sha256": "",
            "out_sha256": "",
            "elapsed": time.monotonic() - started,
        }


class _Interrupt:
    def __init__(self) -> None:
        self.requested = False


def _install_sigint_handler(interrupt: Any, cache: dict[str, Any]) -> None:

    from loguru import logger

    def handler(signum: int, frame: Any) -> None:
        if interrupt.requested:
            logger.warning("Second interrupt — forcing exit.")
            raise SystemExit(130)
        interrupt.requested = True
        logger.warning("Interrupt received — finishing current file and saving cache…")
        if cache is not None:
            with contextlib.suppress(Exception):
                cache.flush(force=True)

    signal.signal(signal.SIGINT, handler)


def _entry_from_result(result: dict[str, Any]) -> CacheEntry:
    return CacheEntry(
        src_sha256=result.get("src_sha256", ""),
        out_sha256=result.get("out_sha256", ""),
        status=result["status"],
        edits=list(result.get("edits", [])),
        imports=list(result.get("imports", [])),
        timestamp=time.time(),
        elapsed=float(result.get("elapsed", 0.0)),
        error=result.get("error", ""),
        diff=list(result.get("diff", [])),
        added=int(result.get("added", 0)),
        removed=int(result.get("removed", 0)),
    )


def _result_from_cache(path: Path, entry: Any):
    return {
        "file": str(path),
        "status": entry.status,
        "edits": list(entry.edits),
        "imports": list(entry.imports),
        "error": entry.error,
        "src_sha256": entry.src_sha256,
        "out_sha256": entry.out_sha256,
        "diff": list(entry.diff),
        "added": entry.added,
        "removed": entry.removed,
        "cached": True,
        "elapsed": 0.0,
    }


def _cache_hit(path: Path, cache: dict[str, Any]) -> bool:
    entry = cache.get(str(path.resolve()))
    if entry is None or entry.status in ERROR_STATUSES:
        return False
    try:
        current_sha = _sha256_bytes(path.read_bytes())
    except OSError:
        return False
    return current_sha == entry.src_sha256


def _process_single(path: Path, opts: Any, cache: dict[str, Any]):
    if cache is not None and opts.get("resume") and _cache_hit(path, cache):
        entry = cache.get(str(path.resolve()))
        assert entry is not None
        return _result_from_cache(path, entry)
    result = _process_file_worker(str(path.resolve()), opts)
    if cache is not None and result.get("src_sha256"):
        cache.put(str(path.resolve()), _entry_from_result(result))
    return result


def _log_result(result: dict[str, Any], *, verbose: bool) -> None:
    from loguru import logger

    status = result["status"]
    file = result["file"]
    if status in ERROR_STATUSES:
        logger.error(f"{file}: {result['error']}")
    elif status in ("changed", "written"):
        n = len(result.get("edits", []))
        logger.info(f"{file}: {status} ({n} edits)")
        if verbose:
            for e in result.get("edits", []):
                logger.debug(f"  {e}")
    elif verbose:
        logger.debug(f"{file}: {status}")
    if result.get("diff"):
        colorize = _color_active()
        for line in result["diff"]:
            if not colorize:
                sys.stderr.write(line)
                continue
            if line.startswith(("+++", "---")):
                color = DIFF_STYLES["file"]
            elif line.startswith("@@"):
                color = DIFF_STYLES["hunk"]
            elif line.startswith("+"):
                color = DIFF_STYLES["add"]
            elif line.startswith("-"):
                color = DIFF_STYLES["del"]
            else:
                color = DIFF_STYLES["ctx"]
            sys.stderr.write(f"{color}{line}{ANSI_RESET}")
        sys.stderr.flush()


def _collect_python_files(paths: list[Path]):
    out = []
    for p in paths:
        p = p.resolve()
        if p.is_file():
            if p.suffix == ".py":
                out.append(p)
        elif p.is_dir():
            for root, dirs, files in os.walk(p):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
                for f in files:
                    if f.endswith(".py"):
                        out.append(Path(root) / f)
    seen = set()
    result = []
    for p in out:
        if p not in seen:
            seen.add(p)
            result.append(p)
    return result


def _run_batch(files: list[Path], opts: dict[str, Any], cache: dict[str, Any], interrupt: Any, *, verbose: bool):
    from concurrent.futures import ProcessPoolExecutor, as_completed

    from loguru import logger

    results = []
    jobs = int(opts.get("jobs", DEFAULT_JOBS))
    if jobs <= 1 or len(files) <= 1:
        for f in files:
            if interrupt.requested:
                break
            result = _process_single(f, opts, cache)
            results.append(result)
            if cache is not None:
                cache.flush()
            if not opts.get("quiet"):
                _log_result(result, verbose=verbose)
        return results
    pool = ProcessPoolExecutor(max_workers=jobs)
    futures = {}
    skipped = 0
    try:
        for f in files:
            if interrupt.requested:
                break
            if cache is not None and opts.get("resume") and _cache_hit(f, cache):
                entry = cache.get(str(f.resolve()))
                assert entry is not None
                results.append(_result_from_cache(f, entry))
                skipped += 1
                if not opts.get("quiet"):
                    _log_result(results[-1], verbose=verbose)
                continue
            futures[pool.submit(_process_file_worker, str(f.resolve()), opts)] = f
        for fut in as_completed(futures):
            if interrupt.requested:
                fut.cancel()
                continue
            try:
                result = fut.result()
            except Exception as exc:
                result = {
                    "file": str(futures[fut]),
                    "status": "error",
                    "edits": [],
                    "imports": [],
                    "error": f"{type(exc).__name__}: {exc}",
                }
            results.append(result)
            if cache is not None and result.get("src_sha256"):
                cache.put(str(Path(result["file"]).resolve()), _entry_from_result(result))
                cache.flush()
            if not opts.get("quiet"):
                _log_result(result, verbose=verbose)
    except KeyboardInterrupt:
        interrupt.requested = True
        if cache is not None:
            cache.flush(force=True)
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    if skipped and not opts.get("quiet"):
        logger.info(f"Skipped {skipped} file(s) already processed (cache hit).")
    return results


def _summarize(results: list[Any], *, check: bool) -> int:
    from loguru import logger

    by_status = {}
    for r in results:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    logger.info("Done: " + ", ".join(f"{k}={v}" for k, v in sorted(by_status.items())))
    if any(r["status"] in ERROR_STATUSES for r in results):
        return 1
    if check and any(r["status"] == "changed" for r in results):
        return 1
    return 0


def main(argv: list[str] | None = None):
    from loguru import logger

    parser = argparse.ArgumentParser(prog="annot", description="Infer and insert type annotations into Python files.")
    parser.add_argument(
        "paths", nargs="*", type=Path, default=[Path()], help="Files or directories to process (default: '.')."
    )
    parser.add_argument(
        "--jobs", "-j", type=int, default=DEFAULT_JOBS, help=f"Parallel worker count (default {DEFAULT_JOBS})."
    )
    parser.add_argument(
        "--passes",
        "-p",
        type=int,
        default=DEFAULT_PASSES,
        help=f"Max annotation passes per file (default {DEFAULT_PASSES}).",
    )
    parser.add_argument(
        "-s", "--style", choices=("auto", "pep604", "optional"), default="auto", help="Union rendering style."
    )
    parser.add_argument("--in-place", "-i", action="store_true", help="Write annotations back to the source files.")
    parser.add_argument("-c", "--check", action="store_true", help="Don't write; exit 1 if any file would change.")
    parser.add_argument("--diff", "-d", action="store_true", help="Print a unified diff of changes.")
    parser.add_argument("-S", "--strip", action="store_true", help="Remove existing annotations instead of adding.")
    parser.add_argument("-b", "--backup", action="store_true", help="Write ``.bak`` backups before modifying files.")
    parser.add_argument(
        "-n", "--no-future", action="store_true", help="Do not add ``from __future__ import annotations``."
    )
    parser.add_argument("-r", "--resume", action="store_true", help="Resume from a previous run using the cache.")
    parser.add_argument("-N", "--no-cache", action="store_true", help="Disable the on-disk cache entirely.")
    parser.add_argument("-C", "--cache-dir", type=Path, default=None, help="Directory to store the cache file.")
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--quiet", "-q", action="store_true")
    args = parser.parse_args(argv)
    logger.remove()
    if not args.quiet:
        logger.add(sys.stderr, level="DEBUG" if args.verbose else "INFO")
    files = _collect_python_files(args.paths)
    if not files:
        logger.warning("No Python files matched.")
        return 0
    cache = None
    if not args.no_cache:
        cache_dir = args.cache_dir or Path.cwd()
        cache = ResumeCache(cache_dir / CACHE_DEFAULT_NAME)
        if args.resume:
            logger.info(f"Resuming with {len(cache)} cached entries from {cache.path}")
    interrupt = _Interrupt()
    if cache is not None:
        _install_sigint_handler(interrupt, cache)
    opts = {
        "resume": args.resume,
        "jobs": args.jobs,
        "passes": args.passes,
        "style": args.style,
        "in_place": args.in_place,
        "check": args.check,
        "diff": args.diff,
        "strip": args.strip,
        "backup": args.backup,
        "add_future": not args.no_future,
        "quiet": args.quiet,
    }
    try:
        results = _run_batch(files, opts, cache, interrupt, verbose=args.verbose)
    finally:
        if cache is not None:
            cache.flush(force=True)
    return _summarize(results, check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
