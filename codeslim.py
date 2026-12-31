#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: codeslim.py -- AutoSlim, a libcst-based python code slimmer CLI.

PURPOSE & SCOPE
- Implement a single-file tool (first line: Termux shebang invoking env python from
  /data/data/com.termux/files/usr/bin) named AutoSlim, VERSION '2.0.0', python 3.11+.
- AutoSlim traces the import graph reachable from entry files (restricted by endpoints), then
  regenerates a smaller, behavior-equivalent copy: imports flattened or relativized, inheritance
  chains merged into leaf classes, one-line functions inlined at call sites, unreachable
  defs/assignments/imports pruned. All transforms are libcst CSTTransformers, so comments and
  formatting survive. It is both a library (AutoSlim facade plus Parser, CodeGenerator, Entry,
  EndPoint classes) and an 'autoslim' CLI with subcommands slim, inspect, graph, verify, demo,
  selftest.
- Deps: libcst (import libcst as cst; from libcst.metadata import MetadataWrapper,
  ParentNodeProvider, PositionProvider) and loguru (at import: logger.remove() then
  logger.add(sys.stderr, level=os.environ.get('LOGURU_LEVEL', 'INFO'), format rendering time
  HH:mm:ss, level name padded to 8, message; never used again).

FUNCTIONAL REQUIREMENTS -- CLI
- Root parser: prog='autoslim', formatter_class=argparse.RawDescriptionHelpFormatter, description
  'Slim a python project with libcst: trace the import graph, flatten imports, merge inheritance
  chains, inline one-liners and drop dead code -- while keeping comments and formatting.'; epilog
  'examples:' plus five indented lines: 'autoslim slim pkg/run.py -o slim/ --merge eliminate
  --prune-methods', 'autoslim verify pkg/run.py -o slim/ --cmd 'python -m pkg.run'', 'autoslim graph
  pkg/run.py --dot graph.dot', 'autoslim inspect pkg/run.py', 'autoslim demo'. '-v/--version' prints
  'autoslim (libcst edition) {VERSION}, libcst {libcst_version()}, python
  {platform.python_version()}'; libcst_version() = importlib.metadata.version('libcst') with
  fallbacks cst._version then 'unknown'. Subparsers: dest='command', metavar='COMMAND'; each wires
  set_defaults(func=cmd_*) and main() returns args.func(args).
- SHARED OPTIONS (_shared_options(sub), on slim/inspect/graph/verify): 'entries' nargs='*'
  default=['.'] metavar='ENTRY'; '-m/--mode' choices ['file','segment'] default 'segment';
  '-M/--merge' choices ['none','eliminate','keepone'] default 'none'; '-l/--layout' choices
  ['flat','mirror'] default 'flat'; '-i/--inline' choices ['never','single','always'] default
  'never'; store_true flags -p/--prune-methods, -P/--prune-decorated, -r/--prune-entry,
  -k/--keep-unused-imports, -K/--keep-external-imports, -e/--keep-empty, -E/--emit-init,
  -n/--no-header, -R/--resolve-installed; '-a/--map' action='append' default=[] metavar='OLD=NEW';
  '--header' default=CODEGEN_PREFIX metavar='TEXT'; '-f/--format-with' default None metavar='CMD';
  '-N/--entry-type' choices ['file','string'] default 'file'; '-d/--endpoint' choices
  ['local','builtin','local+builtin'] default 'local'.
- slim: adds required '-o/--out' plus '-O/--notes', '-j/--json', '-D/--dry-run', '-q/--quiet'. Build
  entry + Parser (resolve_installed_modules from -R), generate. With -j print json.dumps(payload,
  indent=2, default=str), payload = summary dict with 'notes' replaced by the deduped generator
  notes; else unless -q print format_report(summary) and, when -O, each note as '  - {note}'. With
  -D delete every written output afterwards (unlink(missing_ok=True)). Return 0.
- inspect: adds '-J/--json'. Human output: parser.info(). JSON payload: 'entries' (list),
  'endpoints' (repr), 'files' (list of dicts: file, module, imports (name -> {module, level,
  traced}), defs, classes (name -> bases), methods (class -> names), calls, all), 'relations' (file
  basename -> target basenames).
- graph: adds '-t/--dot' metavar 'FILE'. Default: indented tree -- recursive walk from each entry
  file (then unvisited files), two spaces per depth, dotted module name, '*' suffix for entry files,
  '  (see above)' for already-printed nodes; footer blank line then '{N} module(s), * marks an entry
  point'. With --dot: Graphviz digraph, header 'digraph autoslim {' and '  rankdir=LR; node
  [shape=box, style=rounded];', one node per module (entry nodes add ', style="rounded,filled",
  fillcolor="#ffe9a8"'), edges '  "{a}" -> "{b}";'; FILE '-' prints to stdout, else writes the file
  and prints 'wrote {path} ({N} modules, {E} edges)'.
- verify: adds '-o/--out' (default None), required '-c/--cmd', '-C/--cmd-out' (default None),
  '-T/--timeout' (int, default 300), '-I/--ignore-stderr', '-s/--notes', '-q/--quiet'. Slim into out
  (unset: mkdtemp(prefix='autoslim-verify-') announced to stderr as '[autoslim] writing the slimmed
  tree to {dir}'); print the report unless quiet; run the command (shlex.split; first token
  'python', 'python3' or sys.executable becomes sys.executable) via
  subprocess.run(capture_output=True, text=True, timeout=timeout) in cwd=parser.source_root with
  args.cmd, then in cwd=out with args.cmd_out or args.cmd; unless quiet print '$ (cd {cwd} &&
  {command})  -> exit {rc}' then indented stdout-or-stderr prefixed '  | '. Print 'VERIFIED:
  identical behaviour' when returncode, stdout and (unless -I) stderr match, else 'MISMATCH' with
  per-stream diffs; exit 0 when identical else 1.
- demo: '-w/--workdir' (default None), '-q/--quiet'; runs run_demo. selftest: '-W/--workdir',
  '-q/--quiet'; runs SELFTEST checks, printing '  [PASS] ' / '  [FAIL] ' lines with labels padded to
  the widest label, then 'all self tests passed' or '{N} self test(s) FAILED'; exit 1 on any
  failure.
- ENTRY RESOLUTION: _collect_entry_files expands directory ENTRY values recursively to sorted *.py
  files (skipping paths containing '__pycache__') via _scandir_glob; plain files pass through; other
  values stay verbatim and _build_entry raises SystemExit('no such entry file(s): {comma-joined}').
  '-N string': each ENTRY is python source (or the contents of an existing file) wrapped as
  StringEntry snippets entry_0.py, entry_1.py, ... _endpoints_for: root = entry.origin_root or
  common_root of package_root of every entry; 'local' -> [LocalEndPoint(root)], 'builtin' ->
  [BuiltinEndPoint()], 'local+builtin' -> both.
- GENERATOR WIRING (_generator_for): each -a item must contain '=' (else SystemExit('--map expects
  OLD=NEW, got {item!r}')), split at the first '=', both sides stripped. Mode 'file' ->
  FileLevelCodeGenerator else SegmentCodeGenerator; merge maps {'none': None, 'eliminate':
  ClassMerging.Eliminate, 'keepone': ClassMerging.KeepOne}; inline maps {'never': InLine.Never,
  'single': InLine.Single, 'always': InLine.Always}; a merge level with mode file aborts
  SystemExit('--merge needs --mode segment'), a truthy inline with mode file aborts
  SystemExit('--inline needs --mode segment'). kwargs: layout, emit_init=True only when -E else
  None, module_mapper=mapper or None, header='' when -n else args.header, format_with,
  prune_unused_imports=not -k, prune_external_imports=not -K, drop_empty_modules=not -e; segment
  mode adds prune_methods, prune_decorated, prune_entry, inline_level.
- main(argv: Sequence[str] | None = None) -> int: argv defaults to sys.argv[1:]; when the first
  token is neither a COMMANDS name nor a '-...' option, insert 'demo' in front; empty argv becomes
  ['demo']; the __main__ guard raises SystemExit(main()).

PUBLIC INTERFACE
- __all__ (exact, 66 names): CODEGEN_PREFIX, REMOVE_NODE, VERSION, AutoSlim, BuiltinEndPoint,
  CSTFileParser, ClassEntry, ClassMerging, CodeGenerator, CombinePolicy, EndPoint, EndPointManager,
  ExceptEndPoint, FileEntry, FileLevelCodeGenerator, FileReport, FlattenImports, InLine,
  IncludeEndPoint, InlineCandidate, InlinePlan, LocalEndPoint, MergeImportStatements, MergePlan,
  Parser, PruneUnusedDefs, PruneUnusedImports, RelativizeImports, RemovalResult, RenameRefs,
  Rewriter, SegmentCodeGenerator, SegmentEntry, StringEntry, SuperRewriter, TidyModule,
  UnusedRemoval, add_codegen_header, annotate_docstring, apply_transform, assigned_names,
  binding_names, bound_names_of, build_arg_parser, cd, chain_name, chain_root, chain_root_str,
  chain_tail, collect_chains, collect_names, collect_string_identifiers, free_names, get_file_name,
  import_statement_for, insert_imports, is_file_exist, is_simple_expression, main, makedirs,
  mirror_package, name_use_counts, node_code, parse_source, run_demo, scan_module,
  write_demo_package.
- Constants, exact: VERSION='2.0.0'; CODEGEN_PREFIX='# Auto Generated by AutoSlim (libcst edition)';
  SLIM_PREFIX='_slim_'; REMOVE_NODE=cst.RemovalSentinel.REMOVE;
  SIDE_EFFECT_MODULES={'readline','site','this','antigravity','idlelib','__future__'};
  _IDENTIFIER_RE=re.compile(r'[A-Za-z_]\w*');
  _CHAIN_SUFFIX_RE=re.compile(r'(?:\(\)|\[[^\[\]]*\])+$'); _IMPORT_CACHE=['torch','torch.nn'] (never
  used); Hook=Callable[[cst.CSTNode, cst.CSTNode], Any];
  COMMANDS=('slim','inspect','graph','verify','demo','selftest'); DEMO_PACKAGE: OrderedDict[str,
  str].
- Path helpers: cd(target) @contextmanager chdir (expanduser) restoring cwd; makedirs(path) -> str;
  is_file_exist(dir, filename); get_file_name(file_path) -> name minus last dot-suffix;
  common_root(paths) -> Path (longest shared directory prefix of resolved paths; cwd when empty);
  package_root(file_path) -> Path (walk parents while the dir has an __init__.py);
  dotted_module_name(file_path) -> str (relative to package_root; '__init__.py' drops its component,
  others drop '.py'); package_of(file_path) -> str ('' for a top-level module, full dotted name for
  __init__.py); resolve_dotted(file_path, level, module_name) -> str (level<=0 -> module_name or '';
  else drop level-1 trailing components of the owner package, append module_name);
  mirror_package(source_dir, target_dir) -> Path (recurse into dirs holding __init__.py; symlink
  other entries to the resolved source, falling back to copytree(symlinks=True)/copy2 on
  OSError/NotImplementedError; skip existing destinations).
- CST and name helpers (exact names and signatures): parse_source(code, origin='<string>') ->
  cst.Module -- SyntaxError('Cannot parse {origin}: {exc}') from cst.ParserSyntaxError;
  parse_file(filename) -> cst.Module -- .py only (else ValueError('AutoSlim only slims python files,
  got: {filename}')), utf-8; add_codegen_header(module, text=CODEGEN_PREFIX) -- prepend an EmptyLine
  comment with the first line of text unless present; node_code(node) -> str -- render any
  statement/small statement/expression via a synthetic cst.Module; chain_name(node) -- dotted
  Name/Attribute chain, Call appends '()', Subscript renders '[i, j]' with '?' for complex indices,
  ':' for slices; chain_root / chain_root_str / chain_tail -- leftmost identifier of a chain, and
  the attribute after the last dot once trailing ()/[...] suffixes are stripped (None without a
  dot); collect_names(node) -- read Names plus attribute tails, skipping binding positions,
  def/class/param names and imports; name_use_counts, collect_chains, collect_string_identifiers,
  binding_names, contains_node_types, statement_name, is_docstring -- use-count map, chain set,
  string-identifier set, Names inside a binding target, node-type membership, def/class/assignment
  name, raw docstring literal; assigned_names(node) -- names bound by params, assignment targets,
  for/compfor targets, with-as, except-as, walrus and import aliases; bound_names_of(stmt) -- import
  roots or asnames ('*' for star imports), assignment targets, def/class names; free_names(node) --
  reads minus assigned minus dir(builtins), ignoring attribute tails and keyword names;
  apply_transform(node, transformer) -- visit a Module directly, or wrap a statement/expression in a
  synthetic Module and unwrap (empty statement result becomes cst.RemovalSentinel.REMOVE);
  validate_module(module, origin) -- re-parse module.code, RuntimeError('AutoSlim generated invalid
  python for {origin}: {exc}') on failure; insert_imports(module, statements) -- insert after the
  leading run of import-only statements, before the first def/class (leading blank/comment lines
  stripped when inserting mid-module); import_statement_for(record: _ImportNode, source_file: str)
  -- rebuild the record's import resolved against source_file (plain cst.Import for Import nodes,
  else cst.ImportFrom with the resolved dotted module; None when empty); is_simple_expression(node)
  -- names, numeric literals, Ellipsis, strings and containers without Call/Await/Yield/Lambda,
  attributes, unary/binary ops over simple operands, call-free boolean/comparison chains;
  annotate_docstring(stmt, origin) -- prepend comment '# Inlined from {origin} by AutoSlim.';
  scan_module(module) -> FileReport.
- FileReport (dataclass): module; defs: OrderedDict[str, cst.BaseStatement] (module-level functions
  and classes); classes: dict[str, cst.ClassDef]; methods: dict[str, OrderedDict[str,
  cst.FunctionDef]]; imports: dict[str, tuple[small-stmt, str | None, int]] (local name -> (node,
  dotted module, relative level); '*' key for star imports); references, chains, strings,
  annotation_strings (identifiers inside annotations), top_level_references (collect_names over
  non-def, non-import top-level statements): set[str]; all_names: list[str]; statements:
  list[cst.BaseStatement].
- Entry hierarchy: Entry(metaclass=ABCMeta) with attrs entries/asts, classmethod build(*args),
  abstract convert_to_cst(entries) and get_cache(), origin_root property (None default),
  module_for(entry_id) (KeyError when absent), __iter__ yielding (file, module) pairs.
  FileEntry(entry_files: str | Path | Sequence[str | Path]) resolves each path,
  FileNotFoundError('Entry file does not exist: {entry}') when missing. StringEntry(entries: str |
  tuple[str, str] | Sequence[Any], roots: Sequence[str] | None=None) writes snippets (str or (name,
  source) tuples) into mkdtemp(prefix='autoslim-src-') as dedented, newline-terminated files; roots
  pick the entry subset (KeyError 'roots are not part of the snippets: {missing}');
  cleanup()/__del__ rmtree the tempdir; build() returns FileEntry(*args) (the Parser depends on this
  to parse files discovered on disk). SegmentEntry(segments, roots=None, imports=None,
  owner_file=None, keep=False) accepts source strings, (name, source) pairs, cst nodes (rendered via
  node_code, named from node.name.value or 'segment_{i}'), mappings or sequences; writes '{name}.py'
  under mkdtemp(prefix='autoslim-segments-') with the dedented imports block prepended; when
  owner_file is set its package root is mirrored in and segments land beside the owner; root names
  get '.py' appended if missing (KeyError 'roots are not part of the segments: {missing}');
  keep=True preserves the tempdir; origin_root = package_root(owner_file); build() -> FileEntry.
  ClassEntry(class_nodes, owner_file=None, imports=None, preamble_from_owner=True, keep=False) (temp
  prefix 'autoslim-classes-') wraps cst.ClassDef nodes as 'class_{Name}.py' segments,
  ValueError('ClassEntry needs ClassDef nodes or (name, source) segments') when empty; classmethods
  from_file(path, *class_names, preamble_from_owner=True, keep=False) (KeyError '{path.name} does
  not define {missing}'; ValueError('{path} does not define any class')) and from_source(source,
  *class_names, imports=None, keep=False); staticmethod owner_preamble(owner_file, nodes=()) -> str
  (the owner's import-only lines plus 'from . import {names}' for an __init__.py owner or 'from
  .{stem} import {names}' for class free names defined locally in the owner).
- EndPoint hierarchy: EndPoint(metaclass=ABCMeta) with __target__=['file_path'] and abstract
  __call__(**kwargs) -> bool. BuiltinEndPoint (__target__ ['module_name']) is True iff the module's
  root name is NOT in dir(builtins) | sys.builtin_module_names | sys.stdlib_module_names.
  LocalEndPoint(local_dir): True when file_path equals or lies below the resolved local_dir.
  ExceptEndPoint(local_dir, excepts): LocalEndPoint minus excluded modules (full or root name).
  IncludeEndPoint(modules): True when module_name equals an entry or its root equals an entry's
  root. CombinePolicy(Enum): ALL='all', ANY='any'. EndPointManager(endpoints,
  policy=CombinePolicy.ALL) wraps a single endpoint, rejects ANY combinations from
  INCOMPATIBLE=[(LocalEndPoint, ExceptEndPoint)] with ValueError('Incompatible endpoints for ANY
  policy: {pair}'), exposes classmethod add_imcompatible_pair(pair) (exact spelling), and
  check(local: Mapping[str, Any]) -> bool building each endpoint's kwargs from its __target__ keys
  (missing values default to '') and combining with all()/any(); an empty endpoint list passes.
- Rewriter(targets: Mapping[str, Hook] | None=None, pre_hooks=None, post_hooks=None): generic
  CSTTransformer dispatching on type(node).__name__; register(node_type, func) is chainable; a pre
  hook returning False prunes the subtree; leave hooks may return None (keep), REMOVE_NODE (remove)
  or a replacement. RenameRefs(mapping) renames Name values and Attribute attrs.
  SuperRewriter(resolver: Callable[[str], str | None], self_name='self') rewrites 'super().attr'
  into '{self_name}.{resolved}' and 'super().m(args)' into '{self_name}.{resolved}({self_name},
  args)'.
- ClassMerging(parser: Parser, target_file: str, class_name: str, level: int = Eliminate, provided:
  set[str] | None=None) with constants Eliminate=1 (merge the whole chain) and KeepOne=2 (only the
  direct parent); plan() -> MergePlan | None. MergePlan (dataclass): file, class_name, chain,
  new_bases, body, extra_defs, extra_imports, merged, notes, provided; properties merged_classes and
  provided_names (provided plus names bound by extra defs/imports). ClassMergeTransformer(plan)
  applies a plan. RemovalResult (dataclass): module, report, roots, keep, method_keep, used,
  removed, notes.
- UnusedRemoval(externally_used=None, attribute_names=None, is_entry=False, is_init=False,
  prune_methods=False, prune_decorated=False, prune_assignments=True, prune_unused_imports=True,
  prune_external_imports=True, local_modules=None, owner_file='<module>', prune_entry=False) with
  methods used_names(report), roots(report), keep_set(report), method_keep(report) -> dict[str,
  set[str]], remove(module, report=None) -> RemovalResult, remove_once(module, report=None).
- InLine constants Never=0, Single=1, Always=2. InLine(parser: Parser, level: int=Single,
  max_args=8, cross_file=True, remove_inlined=True) with qualifies(node: cst.FunctionDef) ->
  InlineCandidate | None, plan_for(file, module) -> InlinePlan, substitution(file, call, candidate,
  bound) -> (expression | None, extra statements), apply(module, plan), inline(file, module) ->
  (module, plan). InlineCandidate (dataclass): file, name, node, params, defaults, expression.
  InlinePlan (dataclass): file, replacements (id(Call) -> expression), inlined, notes,
  extra_imports; property inlined_names.
- Import transformers: FlattenImports(owner_file: str, generator) and RelativizeImports(owner_file,
  generator); MergeImportStatements(); PruneUnusedImports(used: set[str], is_init: bool,
  prune_external: bool, local_modules: set[str], owner_file: str, notes: list[str] | None=None);
  PruneUnusedDefs(keep: set[str], prune_methods=False, method_keep=None, notes=None, used=None,
  prune_assignments=True); TidyModule().
- CodeGenerator(target_dir: str | Path, parser: Parser, module_mapper=None, custom_rewriter=None,
  class_merge_level: int | None=None, layout=None, emit_init: bool | None=None, header:
  str=CODEGEN_PREFIX, validate=True, prune_unused_imports=True, prune_external_imports=True,
  drop_empty_modules=False, format_with=None) (mapper params typed Mapping[str, str] / Mapping[str,
  Hook]); class attrs layout='flat', max_iterations=8; methods _plan_layout, reexport,
  output_module_for_dotted, file_of_dotted, output_path_of, generate, transform, rewrite_imports,
  after_transform, finalize, stamp, write, generate_init(target_path, force=False),
  copy_file(source_file, target_dir, force=False), format(file_path, command=None), report() ->
  dict, format_report(summary=None). Subclass FileLevelCodeGenerator (layout 'flat'). Subclass
  SegmentCodeGenerator(*args, prune_methods=False, prune_decorated=False, inline_level=InLine.Never,
  inline_cross_file=True, prune_entry=False, **kwargs) overriding _plan_merges, transform,
  after_transform, _resolve_import, removal_for, finalize.
- AutoSlim(entries: Any, target_dir: str | Path, refactor_info: Mapping[str, str] | None=None):
  fluent facade with class aliases FileLevel, SegmentLevel, File, String, Segment, Class, Eliminate,
  KeepOne, Never, Single, Always, Removal=UnusedRemoval, Inliner=InLine; chainable methods mode,
  merge_class, entry_type, endpoints, layout, module_mapper, custom_rewriter,
  prune_methods(flag=True), prune_entry(flag=True), prune_decorated(flag=True), inline(level=None)
  (None means InLine.Single), formatter, options(**kwargs); generate() runs the pipeline and returns
  self; report(notes=False) -> str; print_report(notes=False); generate() prints '[autoslim] option
  {key} ignored by {Mode}' to stderr for options the chosen generator cannot accept.
- Demo helpers: write_demo_package(root) -> Path writes DEMO_PACKAGE under root and returns root /
  'demo_pkg' / 'run.py'; run_demo(workdir=None, verbose=True) -> dict[str, Any]; _run_python(cwd:
  Path, args) -> str (sys.executable + args, capture_output=True, text=True, timeout=120;
  RuntimeError('`{cmd}` failed in {cwd}:...') on nonzero exit).

ARCHITECTURE & ALGORITHMS
- CSTFileParser(module, endpoints: EndPointManager, file_name: str,
  resolve_installed_modules=False): cst.CSTVisitor with METADATA_DEPENDENCIES (ParentNodeProvider,
  PositionProvider); __init__ visits MetadataWrapper(module) and records imports (OrderedDict local
  name -> _ImportNode; star imports go to uncertain_imports with name '*'), module-level defs (via
  ParentNodeProvider), classes with base/decorator chains, per-class method tables, calls (chain ->
  _CallNode), __all__ string elements, references, chains, string identifiers. resolve_imports()
  resolves every record and returns traced paths; get_target_merge_class() keeps only classes with
  at least one import base that resolved to a traced local file (record.bases narrowed to those);
  base_source(base_name) maps an imported base to (file, class name); line_of(node) uses
  PositionProvider (-1 on error); info() renders the labelled lines 'file      : ...', 'imports   :
  ...', 'defs      : ...', 'classes   : ...', 'methods   : ...', 'calls     : ...', '__all__   :
  ...', 'uncertain : ...' (empty -> '-'); print() prints info().
- _ImportNode (dataclass: node, name, module_name, asname=None, level=0, imported_name=None,
  file_path=None, is_target=False, dotted_module='') resolve(): dotted_module via resolve_dotted;
  relative imports walk level-1 parents above the owner file's directory; absolute imports try
  package_root(owner), cwd and each sys.path entry for '{dotted}.py' and '{dotted}/__init__.py'
  (os.sep separators, deduplicated); optional importlib fallback (non-relative only) imports the
  module and uses __file__ or the first __path__ entry's __init__.py; a found candidate passes
  endpoints.check() and only then is_target=True and the path is returned.
- Parser(entry, endpoints=None, parser_type=CSTFileParser, resolve_installed_modules=False,
  policy=CombinePolicy.ALL): worklist loop -- build one parser per unseen file, record
  relations[file] = traced import paths, feed every newly discovered path through
  entry.build(discovered) (FileEntry) and repeat; imported_by is the inverse of relations; default
  endpoint LocalEndPoint(origin_root or common_root of entry files). Accessors: get_parsers(),
  files, parser_of(file), module_of(file), source_root (origin_root or common_root of package
  roots), dotted_index(), file_for_dotted(dotted), names_imported_from(file) (names other traced
  files import from a file, star imports expanding to public_names), public_names(file) (__all__ if
  present else non-underscore defs), attribute_names() (tails of every chain), info()/print()
  (header lines 'entries   : ...', 'traced    : N file(s)', 'endpoints : ...' plus one '----------
  {file} ----------' block per parser).
- ClassMerging.plan(): build the leaf-to-root chain by following each class's first resolvable local
  base (cycle-guarded, capped at the direct parent for KeepOne); a chain shorter than two yields
  None. The merged body starts from the leaf body with every super() reference rewritten
  (SuperRewriter; resolver = nearest lower class defining the method); each ancestor contributes its
  non-docstring statements, with method names already owned nearer the leaf renamed to SLIM_PREFIX +
  '{ancestor class}_{method}' (e.g. '_slim_BaseModel___init__') and their super() calls rewritten;
  an ancestor docstring is injected first (annotated) when the leaf lacks one; the followed leaf
  base is replaced by the root class's bases (deduplicated by chain name/keyword, commas
  normalized); _dependencies() BFS-copies still-free names from the ancestor files into
  extra_imports/extra_defs (import records, module defs, single-name top-level assignments --
  transitively), noting every copy and every unresolved reference. ClassMergeTransformer swaps the
  body of the matching top-level class, splices extra defs before it and extra imports into the
  import block.
- UnusedRemoval semantics: used_names = references | annotation_strings | all_names | chain tails.
  roots = all_names | top_level_references | externally_used, plus decorated defs unless
  prune_decorated, plus every import name when is_init, plus all defs when keep_entry_whole
  ((is_entry or is_init) and not prune_entry). keep_set: transitive closure of roots through kept
  def bodies. method_keep: per class keep dunder methods, decorated methods, names in
  attribute_names or externally_used, names referenced by non-function class-body statements, plus
  the transitive closure through method bodies (names and chain tails); all methods when
  keep_entry_whole. remove() runs remove_once up to max_iterations=4 while something changes;
  remove_once() optionally prunes unused imports first (rescanning after), computes
  keep/method_keep, applies PruneUnusedDefs then TidyModule. PruneUnusedImports keeps star imports,
  '__future__' and anything lexically inside a Try; non-local modules are pruned only when
  prune_external (local = relative import, dotted in local_modules, or an unused stdlib root not in
  SIDE_EFFECT_MODULES); is_init keeps all names; each drop notes "dropped unused import '{bound}'"
  (ImportFrom adds ' (from {module or dots})'). PruneUnusedDefs removes top-level defs/classes not
  in keep, prunes class methods per method_keep, and removes top-level Assign/AnnAssign lines whose
  targets are all plain Names, non-dunder, unused, with values free of Call/Await/Yield. TidyModule
  strips non-comment leading lines of the first statement and keeps only comment footer lines.
- InLine: a candidate is a module-level def with no decorators, not async, only plain positional
  params (no star/kwonly/posonly), at most max_args, whose body is exactly one 'return <expr>' with
  no Yield/Await inside. A name defined as a candidate in more than one traced file is dropped
  (note). A call site (plain Name callee, bound in the target module, resolving to a candidate, same
  file unless cross_file) is inlined when level is Always, or Single with exactly one call site
  overall; substitution maps positional and keyword args onto params (defaults filled; starred args,
  unknown keywords, arity mismatch or missing params abort), refuses when an argument used more than
  once is not a simple expression (side-effect guard), and for cross-file candidates transplants
  missing free names as imports (reusing the source file's import statements or importing from the
  candidate's dotted module); _Substituter replaces names but never inside names assigned within the
  replacement expressions. apply() swaps Call nodes by identity and inserts the extra imports.
- FlattenImports (flat layout): resolve each ImportFrom base (relative levels against the owner);
  when every imported alias is itself a traced submodule the statement becomes a plain cst.Import;
  otherwise the base is replaced by the target output module (relative markers dropped; ImportStar
  kept as-is); a base mapping to a skipped __init__.py is expanded through its reexport table into
  one ImportFrom per target module (cst.FlattenSentinel when several); unresolvable names keep the
  statement and add a note; an untraced relative import in flat layout adds a note recommending
  layout='mirror'. leave_Import rewrites traced dotted module names to their output names,
  synthesizing asname dotted.replace('.', '_') when needed; 'import a.b' without asname whose root
  is still referenced is kept with a note. RelativizeImports (mirror layout): an absolute ImportFrom
  of a traced module is rewritten relative, one Dot per package level up to the shared package plus
  one. MergeImportStatements: every ImportFrom sharing (module, level) merges into its first
  occurrence, deduplicating aliases by (name, asname).
- CodeGenerator._plan_layout: 'mirror' keeps each file's path relative to origin_root (or the
  shallowest package_root) and names modules by dotted name; 'flat' emits '{stem}.py' per file,
  prefixing the parent directory name on stem collisions, naming __init__.py '{parent}__init__',
  emitting __init__.py only when emit_init (defaults to layout == 'mirror'), applying module_mapper
  by dotted name then stem; builds dotted_to_output and reexport tables for skipped __init__.py
  files. generate(): makedirs(target_dir) then, inside cd(target_dir), transform every parsed module
  (rewrite_imports + custom Rewriter); loop after_transform + finalize until no module changes, at
  most max_iterations=8 rounds; write each output: stamp (idempotent header), validate (unless
  disabled), write, optional formatter, record stats {output, module, in_lines, out_lines, notes};
  drop_empty_modules skips empty-bodied modules not in used_modules. format() runs [which(cmd[0]),
  *rest, path] with capture_output, text=True, timeout=180, accepting returncode 0 or 1; problems
  and missing binaries become notes, never errors. report() returns the summary dict with keys
  target_dir, layout, mode (generator class name), files_in, files_out, files_dropped, lines_in,
  lines_out, saved, per_file, dropped, notes. format_report() prints '{mode} -> {target_dir}
  (layout={layout})', 'files: {in} traced, {out} written[, {dropped} dropped]   lines: {a} -> {b}
  ({-saved:+d} lines)' and per file '  {name:<22} {in:>4} -> {out:>4} lines   -> {relative output}'
  plus optional '   merged: ...' / '   removed: ...' suffixes.
- FileLevelCodeGenerator rejects class_merge_level with ValueError('File level code slim does not
  support class merging.'). SegmentCodeGenerator defaults drop_empty_modules to True; when
  merge_level is set it plans a ClassMerging for every mergeable class (per file, notes propagated);
  transform applies each plan's ClassMergeTransformer then InLine.inline when inline_level;
  after_transform rescans reports and computes externally_imported (names other generated modules
  import from a file, star imports expanding to public_names) and used_modules; removal_for(file)
  builds the UnusedRemoval; finalize runs it and records per-file stats removed/kept/merged/inlined
  ('merged' entries render '{leaf}<=<{ancestors joined by <-}'). AutoSlim.generate(): when entries
  is not already an Entry build it with entry_type.build; construct Parser (endpoints from the
  fluent setup); merge the collected options with module_mapper/custom_rewriter/class_merge_level;
  filter kwargs against inspect.signature of the chosen generator's __init__ (generators without
  **kwargs get unsupported options dropped with the stderr warning); run generate() and store
  summary. report() renders format_report plus, with notes=True, a 'notes:' section of '  - {note}'
  lines, or 'AutoSlim has not run yet -- call .generate() first.' before generate().

DEMO PACKAGE AND SELFTEST
- DEMO_PACKAGE: six indented sources (dedented when written) under demo_pkg/: __init__.py re-exports
  ResNet, make_resnet, get_logger (__all__ listed); utils.py defines PI=3.14159, UNUSED_LIMIT=0.5,
  get_logger(name='demo') returning '[{name}]', to_tuple, scale_by (via math.sqrt(PI)),
  never_used_util, Config (with describe), UnusedConfig; base.py defines KIND='base' and BaseModel
  (kind attr, __init__(depth), forward, summary, dead_helper, name property 'base-model'); mid.py
  defines MidModel(BaseModel) (stage attr, __init__(depth, factor=2.0), forward scaling
  super().forward(x) via scale_by, describe); models.py defines ResNet(MidModel) (__init__(depth=4,
  factor=1.0), forward adding self.blocks, never_called), VGG(MidModel), make_resnet(depth=4,
  factor=3.0), dead_helper; run.py main() prints model.forward(10), summary(), name, describe(),
  Config(3).describe(), ResNet(2).forward(5) under a SystemExit(main()) guard.
- run_demo: mkdtemp(prefix='autoslim-demo-') workdir; write the package under {workdir}/src; capture
  expected output from '-m demo_pkg.run'; slim twice with '=' * 78 banners --
  mode(FileLevel).layout('flat') into out_filelevel, then
  mode(SegmentLevel).merge_class(Eliminate).prune_methods(True).layout('flat') into out_segment --
  printing each report with notes and the generated files indented by '  | '; after each slim run
  'run.py' in the output dir and assert identical output; end with 'segment level slimming: {in} ->
  {out} lines ({pct}% smaller), behaviour unchanged' (pct = 100*(in-out)//max(in,1)) and 'everything
  is in: {workdir}'; return {'workdir', 'expected', 'file_level', 'segment', 'ok': True}.
- Selftest: (1) run_demo; (2) inline -- app.py ('from mathx import area' + print(area(2, 3))) and
  mathx.py (area(w, h) = w * h * math.pi); SegmentCodeGenerator(inline_level=InLine.Always) must
  emit out/app.py without 'area(' and with identical runtime output; (3) segment --
  ClassEntry.from_file on the demo models.py selecting 'ResNet' +
  SegmentCodeGenerator(class_merge_level=Eliminate, prune_methods=True) must emit 'class ResNet:'
  and '_slim_BaseModel___init__'; (4) removal -- on a module with USED=1, DEAD=2, keep(), drop() and
  an unused os import, UnusedRemoval(externally_used=['keep']) drops 'def drop', 'DEAD', 'import os'
  and keeps 'def keep', 'USED = 1'.

EDGE CASES & ERROR HANDLING
- Unparseable sources raise SyntaxError; output failing re-validation raises RuntimeError
  (validate_module). Missing entry files: FileNotFoundError from FileEntry, SystemExit('no such
  entry file(s): ...') at CLI level; bad --map values and --merge/--inline without mode segment exit
  via SystemExit messages (printed to stderr, exit status 1). generate_init refuses an existing
  __init__.py (RuntimeError '__init__.py exists!'); copy_file without force refuses an existing
  target (RuntimeError '{source} exists!'). Roots absent from snippets/segments raise KeyError;
  class names absent from a file raise KeyError; a class-free file raises ValueError.
- Never pruned: star imports, '__future__' imports, imports under Try, names re-exported by
  __init__.py, dunder assignments, decorated defs (unless -P), entry files and __init__.py modules
  (unless -r); stdlib roots in SIDE_EFFECT_MODULES survive import pruning. Ambiguous one-liners
  (same name in several traced files), calls with starred or unknown arguments and candidates with
  unresolved dependencies are never inlined; every skipped case adds a note.
- _scandir_glob: NotImplementedError('Non-relative patterns are unsupported') for patterns starting
  with '/', ValueError('Unacceptable pattern: {pattern!r}') for an empty non-recursive pattern,
  ValueError("Invalid pattern: '**' can only be an entire path component") otherwise; OSError during
  walks is swallowed; '**' does not descend into symlinked directories; dotfiles are matched.
- Formatters and subprocesses: a missing formatter binary, an exit status other than 0/1, or an
  OSError only produce notes; timeouts are 180s (formatter), 120s (demo/selftest python runs), 300s
  default per verify command (-T to change). Tempdirs created by StringEntry/SegmentEntry/ClassEntry
  are removed on __del__ with ignore_errors unless keep=True; cleanup tolerates
  partially-initialized objects (getattr defaults). mirror_package degrades from symlinks to copies
  when symlinks are unavailable.

NON-FUNCTIONAL
- Preservation: all rewrites are libcst transformations, so comments, blank lines and formatting
  carry over; every generated module is re-parsed before writing when validate=True (default).
- Determinism: discovery order is kept in OrderedDicts; directory scans are sorted; notes are
  deduplicated with OrderedDict.fromkeys.
- Output: files written utf-8 with parent directories created as needed; dry-run deletes what it
  wrote; reports go to stdout, diagnostics to stderr.
- Exit codes: 0 on success; 1 on verify mismatch or selftest failure; argparse handles usage errors;
  the __main__ guard raises SystemExit(main()).
- Performance: the whole traced graph is held in memory as CST modules; metadata wrappers only where
  parent/position data is required; no concurrency; fixpoint loops capped (UnusedRemoval 4 rounds,
  CodeGenerator 8). Portability: Termux shebang; os.sep path joining; formatter found via
  shutil.which; no GNU-specific tooling."""

from __future__ import annotations
from abc import ABCMeta, abstractmethod
import argparse
import builtins
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from fnmatch import translate
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import sys
import textwrap
from typing import Any

import libcst as cst
from libcst.metadata import MetadataWrapper, ParentNodeProvider, PositionProvider
from loguru import logger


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
__all__: list[str] = [
    "CODEGEN_PREFIX",
    "REMOVE_NODE",
    "VERSION",
    "AutoSlim",
    "BuiltinEndPoint",
    "CSTFileParser",
    "ClassEntry",
    "ClassMerging",
    "CodeGenerator",
    "CombinePolicy",
    "EndPoint",
    "EndPointManager",
    "ExceptEndPoint",
    "FileEntry",
    "FileLevelCodeGenerator",
    "FileReport",
    "FlattenImports",
    "InLine",
    "IncludeEndPoint",
    "InlineCandidate",
    "InlinePlan",
    "LocalEndPoint",
    "MergeImportStatements",
    "MergePlan",
    "Parser",
    "PruneUnusedDefs",
    "PruneUnusedImports",
    "RelativizeImports",
    "RemovalResult",
    "RenameRefs",
    "Rewriter",
    "SegmentCodeGenerator",
    "SegmentEntry",
    "StringEntry",
    "SuperRewriter",
    "TidyModule",
    "UnusedRemoval",
    "add_codegen_header",
    "annotate_docstring",
    "apply_transform",
    "assigned_names",
    "binding_names",
    "bound_names_of",
    "build_arg_parser",
    "cd",
    "chain_name",
    "chain_root",
    "chain_root_str",
    "chain_tail",
    "collect_chains",
    "collect_names",
    "collect_string_identifiers",
    "free_names",
    "get_file_name",
    "import_statement_for",
    "insert_imports",
    "is_file_exist",
    "is_simple_expression",
    "main",
    "makedirs",
    "mirror_package",
    "name_use_counts",
    "node_code",
    "parse_source",
    "run_demo",
    "scan_module",
    "write_demo_package",
]
VERSION: str = "2.0.0"
CODEGEN_PREFIX: str = "# Auto Generated by AutoSlim (libcst edition)"
SLIM_PREFIX: str = "_slim_"
REMOVE_NODE = cst.RemovalSentinel.REMOVE
_IMPORT_CACHE: list[str] = ["torch", "torch.nn"]
_IDENTIFIER_RE = re.compile(r"[A-Za-z_]\w*")
SIDE_EFFECT_MODULES: set[str] = {"readline", "site", "this", "antigravity", "idlelib", "__future__"}


@contextmanager
def cd(target: str | Path) -> Generator[None, None, None]:
    prev = Path.cwd()
    os.chdir(Path(target).expanduser())
    try:
        yield
    finally:
        os.chdir(prev)


def makedirs(path: str | Path) -> str:
    Path(path).mkdir(parents=True, exist_ok=True)
    return str(path)


def is_file_exist(dir: str | Path, filename: str) -> bool:
    return (Path(dir) / filename).exists()


def get_file_name(file_path: str | Path) -> str:
    return ".".join(Path(file_path).name.split(".")[:-1])


def common_root(paths: Iterable[str | Path]) -> Path:
    parts = [Path(p).resolve().parts for p in paths]
    parts = [p for p in parts if p]
    if not parts:
        return Path.cwd()
    shared: list[str] = []
    for chunk in zip(*parts):
        if len(set(chunk)) != 1:
            break
        shared.append(chunk[0])
    root = Path(*shared) if shared else Path(parts[0][0])
    return root if root.is_dir() else root.parent


def package_root(file_path: str | Path) -> Path:
    p = Path(file_path).resolve()
    d = p.parent if p.is_file() or p.suffix else p
    while (d / "__init__.py").is_file() and d != d.parent:
        d = d.parent
    return d


def dotted_module_name(file_path: str | Path) -> str:
    p = Path(file_path).resolve()
    try:
        rel = p.relative_to(package_root(p))
    except ValueError:
        rel = Path(p.name)
    parts = list(rel.parts)
    if parts[-1] == "__init__.py":
        parts = parts[:-1]
    else:
        parts[-1] = parts[-1].removesuffix(".py")
    return ".".join(parts)


def package_of(file_path: str | Path) -> str:
    dotted = dotted_module_name(file_path)
    if Path(file_path).name == "__init__.py":
        return dotted
    return dotted.rsplit(".", 1)[0] if "." in dotted else ""


def resolve_dotted(file_path: str | Path, level: int, module_name: str | None) -> str:
    if level <= 0:
        return module_name or ""
    pkg = package_of(file_path)
    parts = pkg.split(".") if pkg else []
    cut = level - 1
    if cut:
        parts = parts[: len(parts) - cut] if cut <= len(parts) else []
    if module_name:
        parts = parts + module_name.split(".")
    return ".".join(parts)


def parse_source(code: str, origin: str = "<string>") -> cst.Module:
    try:
        return cst.parse_module(code)
    except cst.ParserSyntaxError as exc:
        msg = f"Cannot parse {origin}: {exc}"
        raise SyntaxError(msg) from exc


def add_codegen_header(module: cst.Module, text: str = CODEGEN_PREFIX) -> cst.Module:
    for line in module.header:
        if line.comment is not None and text.splitlines()[0] in line.comment.value:
            return module
    stamp = cst.EmptyLine(indent=False, comment=cst.Comment(text.splitlines()[0]))
    return module.with_changes(header=[stamp, *module.header])


def _asname_str(asname: cst.AsName) -> str:
    return asname.name.value if isinstance(asname.name, cst.Name) else node_code(asname.name)


def node_code(node: cst.CSTNode) -> str:
    if isinstance(node, cst.Module):
        return node.code
    if isinstance(node, (cst.SimpleStatementLine, cst.BaseCompoundStatement)):
        return cst.Module(body=[node]).code
    if isinstance(node, cst.BaseSmallStatement):
        return cst.Module(body=[cst.SimpleStatementLine(body=[node])]).code
    if isinstance(node, cst.BaseExpression):
        return cst.Module(body=[cst.SimpleStatementLine(body=[cst.Expr(value=node)])]).code
    return ""


def chain_name(node: cst.CSTNode | None) -> str | None:
    if node is None:
        return None
    if isinstance(node, cst.Name):
        return node.value
    if isinstance(node, cst.Attribute):
        base = chain_name(node.value)
        return f"{base}.{node.attr.value}" if base is not None else None
    if isinstance(node, cst.Call):
        base = chain_name(node.func)
        return f"{base}()" if base is not None else None
    if isinstance(node, cst.Subscript):
        base = chain_name(node.value)
        if base is None:
            return None
        bits: list[str] = []
        for element in node.slice:
            sl = element.slice
            if isinstance(sl, cst.Index):
                bits.append(chain_name(sl.value) or "?")
            elif isinstance(sl, cst.Slice):
                bits.append(":")
            else:
                bits.append("?")
        return f"{base}[{', '.join(bits)}]"
    return None


_CHAIN_SUFFIX_RE = re.compile(r"(?:\(\)|\[[^\[\]]*\])+$")


def chain_tail(chain: str) -> str | None:
    stripped = _CHAIN_SUFFIX_RE.sub("", chain or "")
    if "." not in stripped:
        return None
    return stripped.rsplit(".", 1)[-1] or None


def chain_root_str(chain: str) -> str | None:
    match = re.match(r"[A-Za-z_]\w*", chain or "")
    return match.group(0) if match else None


def chain_root(node: cst.CSTNode | None) -> str | None:
    while True:
        if isinstance(node, cst.Name):
            return node.value
        if isinstance(node, cst.Attribute):
            node = node.value
        elif isinstance(node, cst.Call):
            node = node.func
        elif isinstance(node, cst.Subscript):
            node = node.value
        else:
            return None


class _NameCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.names: set[str] = set()
        self.chains: set[str] = set()
        self.strings: set[str] = set()
        self._skip: set[int] = set()

    def _bind(self, node: cst.CSTNode) -> None:
        if isinstance(node, cst.Name):
            self._skip.add(id(node))
        elif isinstance(node, (cst.Tuple, cst.List)):
            for element in node.elements:
                self._bind(element.value)
        elif isinstance(node, cst.StarredElement):
            self._bind(node.value)

    def visit_Name(self, node: cst.Name) -> bool | None:
        if id(node) not in self._skip:
            self.names.add(node.value)
        return False

    def visit_Attribute(self, node: cst.Attribute) -> bool | None:
        chain = chain_name(node)
        if chain:
            self.chains.add(chain)
            self.names.add(chain.split(".")[-1].split("(")[0].split("[")[0])
        return True

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        self._skip.add(id(node.name))
        return True

    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        self._skip.add(id(node.name))
        return True

    def visit_Param(self, node: cst.Param) -> bool | None:
        self._skip.add(id(node.name))
        return True

    def visit_Assign(self, node: cst.Assign) -> bool | None:
        for target in node.targets:
            self._bind(target.target)
        return True

    def visit_AnnAssign(self, node: cst.AnnAssign) -> bool | None:
        self._bind(node.target)
        return True

    def visit_AugAssign(self, node: cst.AugAssign) -> bool | None:
        self._bind(node.target)
        return True

    def visit_For(self, node: cst.For) -> bool | None:
        self._bind(node.target)
        return True

    def visit_CompFor(self, node: cst.CompFor) -> bool | None:
        self._bind(node.target)
        return True

    def visit_WithItem(self, node: cst.WithItem) -> bool | None:
        if node.asname is not None:
            self._bind(node.asname.name)
        return True

    def visit_ExceptHandler(self, node: cst.ExceptHandler) -> bool | None:
        if node.name is not None:
            self._bind(node.name)
        return True

    def visit_NamedExpr(self, node: cst.NamedExpr) -> bool | None:
        self._bind(node.target)
        return True

    def visit_Import(self, node: cst.Import) -> bool | None:
        return False

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool | None:
        return False

    def visit_SimpleString(self, node: cst.SimpleString) -> bool | None:
        self.strings.update(_IDENTIFIER_RE.findall(node.value))
        return False

    def visit_FormattedString(self, node: cst.FormattedString) -> bool | None:
        return True

    def visit_ConcatenatedString(self, node: cst.ConcatenatedString) -> bool | None:
        return True


def collect_names(node: cst.CSTNode) -> set[str]:
    collector = _NameCollector()
    node.visit(collector)
    return collector.names


class _UseCounter(_NameCollector):
    def __init__(self) -> None:
        super().__init__()
        self.counts: dict[str, int] = defaultdict(int)

    def visit_Name(self, node: cst.Name) -> bool | None:
        if id(node) not in self._skip:
            self.counts[node.value] += 1
        return False

    def visit_Attribute(self, node: cst.Attribute) -> bool | None:
        tail = node.attr.value
        if id(node.attr) not in self._skip:
            self.counts[tail] += 1
        return True


def name_use_counts(node: cst.CSTNode) -> dict[str, int]:
    counter = _UseCounter()
    node.visit(counter)
    return dict(counter.counts)


def collect_chains(node: cst.CSTNode) -> set[str]:
    collector = _NameCollector()
    node.visit(collector)
    return collector.chains


def collect_string_identifiers(node: cst.CSTNode) -> set[str]:
    collector = _NameCollector()
    node.visit(collector)
    return collector.strings


def is_docstring(stmt: cst.BaseStatement) -> str | None:
    if not isinstance(stmt, cst.SimpleStatementLine) or len(stmt.body) != 1:
        return None
    small = stmt.body[0]
    if not isinstance(small, cst.Expr):
        return None
    value = small.value
    if isinstance(value, (cst.SimpleString, cst.ConcatenatedString, cst.FormattedString)):
        text = getattr(value, "value", None)
        if isinstance(text, str) and text[:1] in ("'", '"'):
            return text
    return None


def statement_name(stmt: cst.BaseStatement) -> str | None:
    if isinstance(stmt, (cst.FunctionDef, cst.ClassDef)):
        return stmt.name.value
    if isinstance(stmt, cst.SimpleStatementLine):
        names: list[str] = []
        for small in stmt.body:
            if isinstance(small, cst.Assign):
                names += [t.target.value for t in small.targets if isinstance(t.target, cst.Name)]
            elif isinstance(small, cst.AnnAssign) and isinstance(small.target, cst.Name):
                names.append(small.target.value)
        return names[0] if len(names) == 1 else None
    return None


def binding_names(node: cst.CSTNode) -> set[str]:
    if isinstance(node, cst.Name):
        return {node.value}
    if isinstance(node, (cst.Tuple, cst.List)):
        found: set[str] = set()
        for element in node.elements:
            found |= binding_names(element.value)
        return found
    if isinstance(node, cst.StarredElement):
        return binding_names(node.value)
    return set()


def bound_names_of(stmt: cst.BaseStatement) -> set[str]:
    names: set[str] = set()
    smalls = stmt.body if isinstance(stmt, cst.SimpleStatementLine) else [stmt]
    for small in smalls:
        if isinstance(small, (cst.Import, cst.ImportFrom)):
            if isinstance(small.names, cst.ImportStar):
                names.add("*")
                continue
            for alias in small.names:
                if alias.asname is not None:
                    names.add(_asname_str(alias.asname))
                else:
                    source = chain_name(alias.name) or ""
                    names.add(source.split(".")[0])
        elif isinstance(small, cst.Assign):
            for target in small.targets:
                names |= binding_names(target.target)
        elif isinstance(small, cst.AnnAssign):
            names |= binding_names(small.target)
    if isinstance(stmt, (cst.FunctionDef, cst.ClassDef)):
        names.add(stmt.name.value)
    return names


def contains_node_types(node: cst.CSTNode, types: tuple[type, ...]) -> bool:

    class _Finder(cst.CSTVisitor):
        def __init__(self) -> None:
            self.found = False

        def on_visit(self, node: cst.CSTNode) -> bool:
            if isinstance(node, types):
                self.found = True
                return False
            return super().on_visit(node)

    finder = _Finder()
    node.visit(finder)
    return finder.found


def assigned_names(node: cst.CSTNode) -> set[str]:

    class _Binder(cst.CSTVisitor):
        def __init__(self) -> None:
            self.bound: set[str] = set()

        def visit_Param(self, node: cst.Param) -> bool | None:
            self.bound.add(node.name.value)
            return True

        def visit_AssignTarget(self, node: cst.AssignTarget) -> bool | None:
            self._pattern(node.target)
            return True

        def visit_AnnAssign(self, node: cst.AnnAssign) -> bool | None:
            self._pattern(node.target)
            return True

        def visit_AugAssign(self, node: cst.AugAssign) -> bool | None:
            self._pattern(node.target)
            return True

        def visit_For(self, node: cst.For) -> bool | None:
            self._pattern(node.target)
            return True

        def visit_CompFor(self, node: cst.CompFor) -> bool | None:
            self._pattern(node.target)
            return True

        def visit_WithItem(self, node: cst.WithItem) -> bool | None:
            if node.asname is not None:
                self._pattern(node.asname.name)
            return True

        def visit_ExceptHandler(self, node: cst.ExceptHandler) -> bool | None:
            if node.name is not None:
                self._pattern(node.name)
            return True

        def visit_NamedExpr(self, node: cst.NamedExpr) -> bool | None:
            self._pattern(node.target)
            return True

        def visit_ImportAlias(self, node: cst.ImportAlias) -> bool | None:
            if node.asname is not None:
                self.bound.add(_asname_str(node.asname))
            elif isinstance(node.name, cst.Name):
                self.bound.add(node.name.value)
            else:
                self.bound.add(chain_root(node.name) or "")
            return True

        def _pattern(self, node: cst.CSTNode) -> None:
            if isinstance(node, cst.Name):
                self.bound.add(node.value)
            elif isinstance(node, (cst.Tuple, cst.List)):
                for element in node.elements:
                    self._pattern(element.value)
            elif isinstance(node, cst.StarredElement):
                self._pattern(node.value)

    binder = _Binder()
    node.visit(binder)
    binder.bound.discard("")
    return binder.bound


class _FreeNameCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.names: set[str] = set()
        self._skip: set[int] = set()

    def _skip_child(self, node: cst.CSTNode | None) -> None:
        if isinstance(node, cst.Name):
            self._skip.add(id(node))

    def visit_Name(self, node: cst.Name) -> bool | None:
        if id(node) not in self._skip:
            self.names.add(node.value)
        return False

    def visit_Attribute(self, node: cst.Attribute) -> bool | None:
        self._skip_child(node.attr)
        return True

    def visit_Arg(self, node: cst.Arg) -> bool | None:
        self._skip_child(node.keyword)
        return True

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        self._skip_child(node.name)
        return True

    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        self._skip_child(node.name)
        return True

    def visit_Import(self, node: cst.Import) -> bool | None:
        return False

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool | None:
        return False


def free_names(node: cst.CSTNode) -> set[str]:
    collector = _FreeNameCollector()
    node.visit(collector)
    return collector.names - assigned_names(node) - set(dir(builtins))


def apply_transform(node: cst.CSTNode, transformer: cst.CSTTransformer) -> cst.CSTNode | cst.RemovalSentinel:
    if isinstance(node, cst.Module):
        return node.visit(transformer)
    if isinstance(node, (cst.SimpleStatementLine, cst.BaseCompoundStatement)):
        module = cst.Module(body=[node]).visit(transformer)
        return module.body[0] if module.body else cst.RemovalSentinel.REMOVE
    if isinstance(node, cst.BaseExpression):
        stmt = cst.SimpleStatementLine(body=[cst.Expr(value=node)])
        module = cst.Module(body=[stmt]).visit(transformer)
        first = module.body[0]
        if isinstance(first, cst.SimpleStatementLine) and isinstance(first.body[0], cst.Expr):
            return first.body[0].value
    return node


def validate_module(module: cst.Module, origin: str) -> None:
    try:
        cst.parse_module(module.code)
    except cst.ParserSyntaxError as exc:
        msg = f"AutoSlim generated invalid python for {origin}: {exc}"
        raise RuntimeError(msg) from exc


class Entry(metaclass=ABCMeta):
    entries: list[str]
    asts: list[cst.Module]

    @classmethod
    def build(cls, *args: Any) -> Entry:
        return cls(*args)

    @abstractmethod
    def convert_to_cst(self, entries: Sequence[Any]) -> list[cst.Module]:
        pass

    @abstractmethod
    def get_cache(self) -> list[str]:
        pass

    @property
    def origin_root(self) -> Path | None:
        return None

    def module_for(self, entry_id: str) -> cst.Module:
        for key, module in zip(self.get_cache(), self.asts):
            if key == entry_id:
                return module
        raise KeyError(entry_id)

    def __iter__(self) -> Iterator[tuple[str, cst.Module]]:
        yield from zip(self.entries, self.asts)


def parse_file(filename: str | Path) -> cst.Module:
    filename = str(filename)
    if not filename.endswith(".py"):
        msg = f"AutoSlim only slims python files, got: {filename}"
        raise ValueError(msg)
    with open(filename, "r", encoding="utf-8") as handle:
        source_code = handle.read()
    return parse_source(source_code, filename)


class FileEntry(Entry):
    def __init__(self, entry_files: str | Path | Sequence[str | Path]) -> None:
        entries = [entry_files] if isinstance(entry_files, (str, Path)) else list(entry_files)
        self.entries: list[str] = [str(Path(i).resolve()) for i in entries]
        for entry in self.entries:
            if not Path(entry).is_file():
                msg = f"Entry file does not exist: {entry}"
                raise FileNotFoundError(msg)
        self.asts: list[cst.Module] = self.convert_to_cst(self.entries)

    def convert_to_cst(self, entries: Sequence[Any]) -> list[cst.Module]:
        return [parse_file(f) for f in entries]

    def get_cache(self) -> list[str]:
        return self.entries


class StringEntry(Entry):
    def __init__(self, entries: str | tuple[str, str] | Sequence[Any], roots: Sequence[str] | None = None) -> None:
        import tempfile

        if isinstance(entries, (str, tuple)):
            entries = [entries]
        self.root = Path(tempfile.mkdtemp(prefix="autoslim-src-"))
        self.files: dict[str, str] = {}
        for index, entry in enumerate(entries):
            name, source = entry if isinstance(entry, tuple) else (f"snippet_{index}.py", entry)
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(textwrap.dedent(source).strip("\n") + "\n", encoding="utf-8")
            self.files[name] = str(path.resolve())
        if roots is None:
            self.entries = list(self.files.values())
        else:
            missing = [r for r in roots if r not in self.files]
            if missing:
                msg = f"roots are not part of the snippets: {missing}"
                raise KeyError(msg)
            self.entries = [self.files[r] for r in roots]
        self.asts = [parse_file(f) for f in self.entries]

    @classmethod
    def build(cls, *args: Any) -> Entry:
        return FileEntry(*args)

    def convert_to_cst(self, entries: Sequence[Any]) -> list[cst.Module]:
        return [parse_file(f) for f in entries]

    def get_cache(self) -> list[str]:
        return self.entries

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def __del__(self) -> None:
        self.cleanup()


def mirror_package(source_dir: str | Path, target_dir: str | Path) -> Path:
    source_dir, target_dir = Path(source_dir), Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    for child in sorted(source_dir.iterdir()):
        destination = target_dir / child.name
        if child.is_dir() and (child / "__init__.py").exists():
            mirror_package(child, destination)
        elif not destination.exists():
            try:
                destination.symlink_to(child.resolve())
            except (OSError, NotImplementedError):
                if child.is_dir():
                    shutil.copytree(child, destination, symlinks=True)
                else:
                    shutil.copy2(child, destination)
    return target_dir


class SegmentEntry(Entry):
    temp_prefix = "autoslim-segments-"

    def __init__(
        self,
        segments: str | tuple[str, str] | Sequence[Any] | Mapping[str, str],
        roots: Sequence[str] | None = None,
        imports: str | None = None,
        owner_file: str | Path | None = None,
        keep: bool = False,
    ) -> None:
        import tempfile

        self.owner_file = str(Path(owner_file).resolve()) if owner_file else None
        self.imports = (textwrap.dedent(imports).strip("\n") + "\n\n") if imports else ""
        self.segments: OrderedDict[str, str] = OrderedDict()
        self.keep = keep
        if isinstance(segments, str):
            segments = [segments]
        elif isinstance(segments, Mapping):
            segments = list(segments.items())
        elif isinstance(segments, tuple):
            segments = [segments]
        self.root = Path(tempfile.mkdtemp(prefix=self.temp_prefix))
        package_dir = self.root
        if self.owner_file is not None:
            real_root = package_root(self.owner_file)
            mirror_package(real_root, self.root)
            rel = Path(self.owner_file).resolve().relative_to(real_root).parent
            package_dir = self.root / rel
            package_dir.mkdir(parents=True, exist_ok=True)
        self.files: OrderedDict[str, str] = OrderedDict()
        for index, segment in enumerate(segments):
            if isinstance(segment, (tuple, list)):
                name, source = segment[0], segment[1]
            elif isinstance(segment, cst.CSTNode):
                label = getattr(getattr(segment, "name", None), "value", f"segment_{index}")
                name, source = f"{label}.py", node_code(segment)
            else:
                name, source = f"segment_{index}.py", segment
            if not str(name).endswith(".py"):
                name = f"{name}.py"
            path = package_dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            body = textwrap.dedent(str(source)).strip("\n")
            path.write_text(self.imports + body + "\n", encoding="utf-8")
            self.segments[name] = body
            self.files[name] = str(path.resolve())
        if roots is None:
            self.entries = list(self.files.values())
        else:
            wanted = [r if str(r).endswith(".py") else f"{r}.py" for r in roots]
            missing = [r for r in wanted if r not in self.files]
            if missing:
                msg = f"roots are not part of the segments: {missing}"
                raise KeyError(msg)
            self.entries = [self.files[r] for r in wanted]
        self.asts: list[cst.Module] = self.convert_to_cst(self.entries)

    @classmethod
    def build(cls, *args: Any) -> Entry:
        return FileEntry(*args)

    def convert_to_cst(self, entries: Sequence[Any]) -> list[cst.Module]:
        return [parse_file(f) for f in entries]

    def get_cache(self) -> list[str]:
        return self.entries

    @property
    def origin_root(self) -> Path | None:
        return package_root(self.owner_file) if self.owner_file else None

    def cleanup(self) -> None:
        root = getattr(self, "root", None)
        if root is not None and not getattr(self, "keep", False):
            shutil.rmtree(root, ignore_errors=True)

    def __del__(self) -> None:
        self.cleanup()

    def __repr__(self) -> str:
        return f"{type(self).__name__}(segments={list(self.segments)}, owner_file={self.owner_file})"


class ClassEntry(SegmentEntry):
    temp_prefix = "autoslim-classes-"

    def __init__(
        self,
        class_nodes: cst.ClassDef | Sequence[Any] | Mapping[str, str],
        owner_file: str | Path | None = None,
        imports: str | None = None,
        preamble_from_owner: bool = True,
        keep: bool = False,
    ) -> None:
        nodes = [class_nodes] if isinstance(class_nodes, cst.ClassDef) else class_nodes
        self.nodes: list[cst.ClassDef] = [n for n in nodes if isinstance(n, cst.ClassDef)]
        self.names: list[str] = [n.name.value for n in self.nodes]
        if preamble_from_owner and imports is None and owner_file is not None:
            imports = self.owner_preamble(owner_file, self.nodes)
        segments = [(f"class_{n.name.value}.py", node_code(n)) for n in self.nodes]
        if not segments and isinstance(nodes, (Mapping, list, tuple)):
            segments = list(nodes)
        if not segments:
            msg = "ClassEntry needs ClassDef nodes or (name, source) segments"
            raise ValueError(msg)
        super().__init__(segments, imports=imports, owner_file=owner_file, keep=keep)

    @classmethod
    def from_file(
        cls, path: str | Path, *class_names: str, preamble_from_owner: bool = True, keep: bool = False
    ) -> ClassEntry:
        path = Path(path).resolve()
        module = parse_file(path)
        found = [stmt for stmt in module.body if isinstance(stmt, cst.ClassDef)]
        if class_names:
            wanted = list(class_names)
            by_name = {node.name.value: node for node in found}
            missing = [name for name in wanted if name not in by_name]
            if missing:
                msg = f"{path.name} does not define {missing}"
                raise KeyError(msg)
            found = [by_name[name] for name in wanted]
        if not found:
            msg = f"{path} does not define any class"
            raise ValueError(msg)
        return cls(found, owner_file=path, preamble_from_owner=preamble_from_owner, keep=keep)

    @classmethod
    def from_source(cls, source: str, *class_names: str, imports: str | None = None, keep: bool = False) -> ClassEntry:
        module = parse_source(textwrap.dedent(source))
        found = [stmt for stmt in module.body if isinstance(stmt, cst.ClassDef)]
        if class_names:
            by_name = {node.name.value: node for node in found}
            found = [by_name[name] for name in class_names]
        return cls(found, imports=imports, preamble_from_owner=False, keep=keep)

    @staticmethod
    def owner_preamble(owner_file: str | Path, nodes: Sequence[cst.ClassDef] = ()) -> str:
        module = parse_file(owner_file)
        lines: list[str] = []
        imported: set[str] = set()
        local: set[str] = set()
        for stmt in module.body:
            if _is_import_only(stmt):
                lines.append(node_code(stmt).rstrip("\n"))
                imported |= bound_names_of(stmt)
            else:
                local |= bound_names_of(stmt)
        lifted = {node.name.value for node in nodes}
        needed: set[str] = set()
        for node in nodes:
            needed |= free_names(node)
        missing = sorted((needed & local) - imported - lifted)
        if missing:
            stem = Path(owner_file).stem
            names = ", ".join(missing)
            lines.append("from . import " + names if stem == "__init__" else f"from .{stem} import {names}")
        return "\n".join(lines)

    def convert_to_cst(self, entries: Sequence[Any]) -> list[cst.Module]:
        return [parse_file(f) for f in entries]

    def __repr__(self) -> str:
        return f"ClassEntry(classes={self.names}, owner_file={self.owner_file})"


class EndPoint(metaclass=ABCMeta):
    __target__: list[str] = ["file_path"]

    @abstractmethod
    def __call__(self, **kwargs: Any) -> bool:
        pass


class BuiltinEndPoint(EndPoint):
    __target__ = ["module_name"]

    def __init__(self) -> None:
        self.builtins = set(dir(builtins)) | set(sys.builtin_module_names)

    def __call__(self, module_name: str = "", **_: Any) -> bool:
        root = (module_name or "").split(".")[0]
        return not (root in self.builtins or root in sys.stdlib_module_names)


class LocalEndPoint(EndPoint):
    __target__ = ["file_path"]

    def __init__(self, local_dir: str | Path) -> None:
        self.local_dir = Path(local_dir).resolve()

    def __call__(self, file_path: str = "", **_: Any) -> bool:
        if not file_path:
            return False
        candidate = Path(file_path).resolve()
        return candidate == self.local_dir or self.local_dir in candidate.parents


class ExceptEndPoint(LocalEndPoint):
    __target__ = ["file_path", "module_name"]

    def __init__(self, local_dir: str | Path, excepts: str | Sequence[str]) -> None:
        if isinstance(excepts, str):
            excepts = [excepts]
        self.excepts = list(excepts)
        super().__init__(local_dir)

    def __call__(self, file_path: str = "", module_name: str = "", **_: Any) -> bool:
        root = (module_name or "").split(".")[0]
        if module_name in self.excepts or root in self.excepts:
            return False
        return super().__call__(file_path)


class IncludeEndPoint(EndPoint):
    __target__ = ["module_name"]

    def __init__(self, modules: str | Sequence[str]) -> None:
        self.modules = [modules] if isinstance(modules, str) else list(modules)

    def __call__(self, module_name: str = "", **_: Any) -> bool:
        root = (module_name or "").split(".")[0]
        return any(module_name == m or root == m.split(".")[0] for m in self.modules)


class CombinePolicy(Enum):
    ALL = "all"
    ANY = "any"


class EndPointManager:
    INCOMPATIBLE: list[tuple[type[EndPoint], type[EndPoint]]] = [(LocalEndPoint, ExceptEndPoint)]

    def __init__(self, endpoints: EndPoint | Sequence[EndPoint], policy: CombinePolicy = CombinePolicy.ALL) -> None:
        ep_list: list[EndPoint] = [endpoints] if isinstance(endpoints, EndPoint) else list(endpoints)
        self.policy = policy
        if policy is CombinePolicy.ANY:
            types = [type(e) for e in ep_list]
            for pair in EndPointManager.INCOMPATIBLE:
                if pair[0] in types and pair[1] in types:
                    msg = f"Incompatible endpoints for ANY policy: {pair}"
                    raise ValueError(msg)
        self.endpoints = ep_list

    @classmethod
    def add_imcompatible_pair(cls, pair: tuple[type[EndPoint], type[EndPoint]]) -> None:
        assert len(pair) == 2
        cls.INCOMPATIBLE.append(pair)

    def check(self, local: Mapping[str, Any]) -> bool:
        if not self.endpoints:
            return True
        results = []
        for endpoint in self.endpoints:
            kwargs = {key: local.get(key, "") for key in endpoint.__target__}
            results.append(bool(endpoint(**kwargs)))
        return all(results) if self.policy is CombinePolicy.ALL else any(results)

    def __repr__(self) -> str:
        names = ", ".join(type(e).__name__ for e in self.endpoints)
        return f"EndPointManager([{names}], policy={self.policy.value})"


class _DefType(Enum):
    Function = 0
    Class = 1
    Method = 2


@dataclass
class _DefNode:
    node: cst.FunctionDef | cst.ClassDef
    def_type: _DefType
    parent: str | None = None
    bases: list[str] | None = None
    metas: list[str] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.node, (cst.FunctionDef, cst.ClassDef)):
            msg = f"_DefNode expects a FunctionDef/ClassDef, got {type(self.node)}"
            raise TypeError(msg)
        self.name = self.node.name.value
        if self.metas is None:
            self.metas = [chain_name(d.decorator) or "?" for d in self.node.decorators]
        if self.def_type is _DefType.Class and self.bases is None and isinstance(self.node, cst.ClassDef):
            self.bases = [b for a in self.node.bases if a.keyword is None and (b := chain_name(a.value))]

    def __repr__(self) -> str:
        return f"_DefNode(name={self.name}, bases={self.bases}, metas={self.metas})"


@dataclass
class _CallNode:
    name: str
    trace_info: list[str] | None = None
    node: cst.Call | None = None


@dataclass
class _ImportNode:
    node: cst.Import | cst.ImportFrom
    name: str
    module_name: str | None
    asname: str | None = None
    level: int = 0
    imported_name: str | None = None
    file_path: str | None = None
    is_target: bool = False
    dotted_module: str = ""

    def _candidate_files(self, owner_file: str) -> list[Path]:
        candidates: list[Path] = []
        if self.level:
            base = Path(owner_file).resolve().parent
            for _ in range(self.level - 1):
                base = base.parent
            rel = (self.module_name or "").replace(".", os.sep)
            candidates += [
                base / f"{rel}.py" if rel else base / "__init__.py",
                (base / rel / "__init__.py") if rel else base / "__init__.py",
            ]
        else:
            dotted = (self.module_name or "").replace(".", os.sep)
            roots = [package_root(owner_file), Path.cwd(), *[Path(p) for p in sys.path if p]]
            for root in roots:
                if not root:
                    continue
                candidates += [root / f"{dotted}.py", root / dotted / "__init__.py"]
        seen, unique = set(), []
        for cand in candidates:
            key = str(cand)
            if key not in seen:
                seen.add(key)
                unique.append(cand)
        return unique

    def _importlib_lookup(self) -> str | None:
        import importlib

        if not self.module_name:
            return None
        try:
            module = importlib.import_module(self.module_name)
        except BaseException:
            return None
        file_path = getattr(module, "__file__", None)
        if file_path:
            return str(Path(file_path).resolve())
        search = getattr(module, "__path__", None)
        if search:
            init = Path(next(iter(search))) / "__init__.py"
            if init.is_file():
                return str(init.resolve())
        return None

    def resolve(self, endpoints: EndPointManager, owner_file: str, use_importlib: bool = False) -> str | None:
        self.dotted_module = resolve_dotted(owner_file, self.level, self.module_name)
        for candidate in self._candidate_files(owner_file):
            if candidate.is_file():
                self.file_path = str(candidate.resolve())
                break
        if self.file_path is None and use_importlib and not self.level:
            self.file_path = self._importlib_lookup()
        if self.file_path is None:
            return None
        local = {"file_path": self.file_path, "module_name": self.dotted_module}
        if endpoints.check(local):
            self.is_target = True
            return self.file_path
        return None


class CSTFileParser(cst.CSTVisitor):
    METADATA_DEPENDENCIES = (ParentNodeProvider, PositionProvider)

    def __init__(
        self, module: cst.Module, endpoints: EndPointManager, file_name: str, resolve_installed_modules: bool = False
    ) -> None:
        self.endpoints = endpoints
        self.file_name = str(Path(file_name).resolve())
        self.file_path = str(Path(self.file_name).parent)
        self.resolve_installed_modules = resolve_installed_modules
        self.imports: OrderedDict[str, _ImportNode] = OrderedDict()
        self.uncertain_imports: list[_ImportNode] = []
        self.defs: OrderedDict[str, _DefNode] = OrderedDict()
        self.classes: OrderedDict[str, _DefNode] = OrderedDict()
        self.methods: OrderedDict[str, OrderedDict[str, _DefNode]] = OrderedDict()
        self.calls: OrderedDict[str, _CallNode] = OrderedDict()
        self.all_names: list[str] = []
        self._to_merge_classes: OrderedDict[str, list[str]] = OrderedDict()
        self._class_stack: list[str] = []
        self.references: set[str] = set()
        self.chains: set[str] = set()
        self.strings: set[str] = set()
        wrapper = MetadataWrapper(cst.ensure_type(module, cst.Module))
        self.module: cst.Module = wrapper.visit(self)

    def visit_Import(self, node: cst.Import) -> bool | None:
        self._record_import(node)
        return False

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool | None:
        self._record_import(node)
        return False

    def _record_import(self, node: cst.Import | cst.ImportFrom) -> None:
        is_import_from = isinstance(node, cst.ImportFrom)
        level = len(node.relative or ()) if is_import_from else 0
        if isinstance(node.names, cst.ImportStar):
            record = _ImportNode(node, "*", None, None, level)
            self.uncertain_imports.append(record)
            return
        module_name = chain_name(node.module) if is_import_from else None
        for alias in node.names:
            source = chain_name(alias.name) or "?"
            local = _asname_str(alias.asname) if alias.asname is not None else source.split(".")[0]
            record = _ImportNode(
                node=node,
                name=local,
                module_name=source if not is_import_from else module_name,
                asname=_asname_str(alias.asname) if alias.asname is not None else None,
                level=level,
                imported_name=source if is_import_from else None,
            )
            self.imports[local] = record

    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        self._class_stack.append(node.name.value)
        bases = [b for a in node.bases if a.keyword is None and (b := chain_name(a.value))]
        metas = [m for a in node.bases if a.keyword is not None and (m := chain_name(a.value))]
        metas += [chain_name(d.decorator) or "?" for d in node.decorators]
        parent = self._class_stack[-2] if len(self._class_stack) > 1 else None
        record = _DefNode(node, _DefType.Class, parent=parent, bases=bases, metas=metas)
        self.classes[node.name.value] = record
        if parent is None:
            self.defs[node.name.value] = record
        table = self.methods.setdefault(node.name.value, OrderedDict())
        for stmt in node.body.body if isinstance(node.body, cst.IndentedBlock) else []:
            if isinstance(stmt, cst.FunctionDef):
                table[stmt.name.value] = _DefNode(stmt, _DefType.Method, parent=node.name.value)
        return True

    def leave_ClassDef(self, original_node: cst.ClassDef) -> None:
        if self._class_stack and self._class_stack[-1] == original_node.name.value:
            self._class_stack.pop()

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        if not self._class_stack:
            parent = self.get_metadata(ParentNodeProvider, node)
            if isinstance(parent, cst.Module):
                self.defs[node.name.value] = _DefNode(node, _DefType.Function)
        return True

    def visit_Call(self, node: cst.Call) -> bool | None:
        chain = chain_name(node.func)
        if chain:
            self.calls.setdefault(chain, _CallNode(chain, None, node))
        return True

    def visit_Assign(self, node: cst.Assign) -> bool | None:
        for target in node.targets:
            if isinstance(target.target, cst.Name) and target.target.value == "__all__":
                value = node.value
                if isinstance(value, (cst.List, cst.Tuple, cst.Set)):
                    for element in value.elements:
                        literal = getattr(element.value, "evaluated_value", None)
                        if isinstance(literal, str):
                            self.all_names.append(literal)
        return True

    def visit_Name(self, node: cst.Name) -> bool | None:
        self.references.add(node.value)
        return False

    def visit_Attribute(self, node: cst.Attribute) -> bool | None:
        chain = chain_name(node)
        if chain:
            self.chains.add(chain)
            self.references.add(node.attr.value)
        return True

    def visit_SimpleString(self, node: cst.SimpleString) -> bool | None:
        self.strings.update(_IDENTIFIER_RE.findall(node.value))
        return False

    def resolve_imports(self) -> list[str]:
        traced = []
        for record in list(self.imports.values()) + list(self.uncertain_imports):
            found = record.resolve(self.endpoints, self.file_name, self.resolve_installed_modules)
            if found:
                traced.append(found)
        return traced

    def get_import_path(self) -> list[str]:
        return [r.file_path for r in self.imports.values() if r.is_target and r.file_path]

    def get_target_import_names(self) -> list[str]:
        return [name for name, record in self.imports.items() if record.is_target]

    def get_target_merge_class(self) -> OrderedDict[str, list[str]]:
        mergeable: OrderedDict[str, list[str]] = OrderedDict()
        for name, record in self.classes.items():
            if not record.bases:
                continue
            local_bases = [b for b in record.bases if b in self.imports and self.imports[b].is_target]
            record.bases = local_bases or None
            if local_bases:
                mergeable[name] = local_bases
        self._to_merge_classes = mergeable
        return mergeable

    def base_source(self, base_name: str) -> tuple[str, str] | None:
        record = self.imports.get(base_name)
        if record is None or not record.is_target or not record.file_path:
            return None
        source_name = (record.imported_name or base_name).split(".")[-1]
        return record.file_path, source_name

    @property
    def _local_defs(self) -> OrderedDict[str, _DefNode]:
        merged: OrderedDict[str, _DefNode] = OrderedDict(self.defs)
        for table in self.methods.values():
            merged.update(table)
        return merged

    def line_of(self, node: cst.CSTNode) -> int:
        try:
            return self.get_metadata(PositionProvider, node).start.line
        except Exception:
            return -1

    def info(self) -> str:
        lines = [
            f"file      : {self.file_name}",
            "imports   : "
            + (
                ", ".join(
                    f"{n}->{r.dotted_module or r.module_name}{' (traced)' if r.is_target else ''}"
                    for n, r in self.imports.items()
                )
                or "-"
            ),
            "defs      : " + (", ".join(self.defs) or "-"),
            "classes   : " + (", ".join(f"{c}({','.join(r.bases or [])})" for c, r in self.classes.items()) or "-"),
            "methods   : " + (", ".join(f"{c}.{m}" for c, t in self.methods.items() for m in t) or "-"),
            "calls     : " + (", ".join(self.calls) or "-"),
            f"__all__   : {self.all_names or '-'}",
            f"uncertain : {[r.module_name for r in self.uncertain_imports] or '-'}",
        ]
        return "\n".join(lines)

    def print(self) -> None:
        print(self.info())


@dataclass
class FileReport:
    module: cst.Module
    defs: OrderedDict[str, cst.BaseStatement] = field(default_factory=OrderedDict)
    classes: dict[str, cst.ClassDef] = field(default_factory=dict)
    methods: dict[str, OrderedDict[str, cst.FunctionDef]] = field(default_factory=dict)
    imports: dict[str, tuple[cst.BaseSmallStatement, str | None, int]] = field(default_factory=dict)
    references: set[str] = field(default_factory=set)
    chains: set[str] = field(default_factory=set)
    strings: set[str] = field(default_factory=set)
    annotation_strings: set[str] = field(default_factory=set)
    top_level_references: set[str] = field(default_factory=set)
    all_names: list[str] = field(default_factory=list)
    statements: list[cst.BaseStatement] = field(default_factory=list)


class _ReportScanner(cst.CSTVisitor):
    METADATA_DEPENDENCIES = (ParentNodeProvider,)

    def __init__(self) -> None:
        self.report = FileReport(module=cst.Module(body=[]))
        self._class_stack: list[str] = []
        self._bindings: set[int] = set()

    def _mark_binding(self, node: cst.CSTNode) -> None:
        if isinstance(node, cst.Name):
            self._bindings.add(id(node))
        elif isinstance(node, (cst.Tuple, cst.List)):
            for element in node.elements:
                self._mark_binding(element.value)
        elif isinstance(node, cst.StarredElement):
            self._mark_binding(node.value)

    def visit_Assign(self, node: cst.Assign) -> bool | None:
        for target in node.targets:
            self._mark_binding(target.target)
        self._maybe_all(node)
        return True

    def visit_AnnAssign(self, node: cst.AnnAssign) -> bool | None:
        self._mark_binding(node.target)
        return True

    def visit_AugAssign(self, node: cst.AugAssign) -> bool | None:
        self._mark_binding(node.target)
        return True

    def visit_Module(self, node: cst.Module) -> bool | None:
        self.report.module = node
        self.report.statements = list(node.body)
        return True

    def visit_ClassDef(self, node: cst.ClassDef) -> bool | None:
        parent = self.get_metadata(ParentNodeProvider, node)
        if isinstance(parent, cst.Module):
            self.report.defs[node.name.value] = node
            self.report.classes[node.name.value] = node
            self.report.methods[node.name.value] = OrderedDict(
                (s.name.value, s)
                for s in node.body.body
                if isinstance(node.body, cst.IndentedBlock) and isinstance(s, cst.FunctionDef)
            )
            self._class_stack.append(node.name.value)
        return True

    def leave_ClassDef(self, original_node: cst.ClassDef) -> None:
        if self._class_stack and self._class_stack[-1] == original_node.name.value:
            self._class_stack.pop()

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool | None:
        parent = self.get_metadata(ParentNodeProvider, node)
        if isinstance(parent, cst.Module):
            self.report.defs[node.name.value] = node
        return True

    def visit_Import(self, node: cst.Import) -> bool | None:
        self._record(node)
        return False

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool | None:
        self._record(node)
        return False

    def _record(self, node: cst.Import | cst.ImportFrom) -> None:
        module_name = chain_name(node.module) if isinstance(node, cst.ImportFrom) else None
        level = len(node.relative or ()) if isinstance(node, cst.ImportFrom) else 0
        if isinstance(node.names, cst.ImportStar):
            self.report.imports["*"] = (node, module_name, level)
            return
        for alias in node.names:
            source = chain_name(alias.name) or "?"
            local = _asname_str(alias.asname) if alias.asname is not None else source.split(".")[0]
            entry = (node, module_name if isinstance(node, cst.ImportFrom) else source, level)
            self.report.imports[local] = entry

    def _maybe_all(self, node: cst.Assign) -> None:
        for target in node.targets:
            if isinstance(target.target, cst.Name) and target.target.value == "__all__":
                if isinstance(node.value, (cst.List, cst.Tuple, cst.Set)):
                    for element in node.value.elements:
                        literal = getattr(element.value, "evaluated_value", None)
                        if isinstance(literal, str):
                            self.report.all_names.append(literal)

    def visit_Name(self, node: cst.Name) -> bool | None:
        if id(node) not in self._bindings:
            self.report.references.add(node.value)
        return False

    def visit_Attribute(self, node: cst.Attribute) -> bool | None:
        chain = chain_name(node)
        if chain:
            self.report.chains.add(chain)
            self.report.references.add(node.attr.value)
        return True

    def visit_SimpleString(self, node: cst.SimpleString) -> bool | None:
        self.report.strings.update(_IDENTIFIER_RE.findall(node.value))
        return False

    def visit_Annotation(self, node: cst.Annotation) -> bool | None:
        collector = _StringCollector()
        node.visit(collector)
        self.report.annotation_strings |= collector.strings
        return True


class _StringCollector(cst.CSTVisitor):
    def __init__(self) -> None:
        self.strings: set[str] = set()

    def visit_SimpleString(self, node: cst.SimpleString) -> bool | None:
        self.strings.update(_IDENTIFIER_RE.findall(node.value))
        return False


def scan_module(module: cst.Module) -> FileReport:
    scanner = _ReportScanner()
    scanner.report.module = MetadataWrapper(module).visit(scanner)
    report = scanner.report
    report.module = scanner.report.module
    for stmt in report.statements:
        if isinstance(stmt, (cst.FunctionDef, cst.ClassDef)):
            continue
        if _is_import_only(stmt):
            continue
        report.top_level_references |= collect_names(stmt)
    return report


def _is_import_only(stmt: cst.BaseStatement) -> bool:
    return isinstance(stmt, cst.SimpleStatementLine) and all(
        isinstance(small, (cst.Import, cst.ImportFrom)) for small in stmt.body
    )


class Parser:
    def __init__(
        self,
        entry: Entry,
        endpoints: EndPoint | Sequence[EndPoint] | None = None,
        parser_type: type[CSTFileParser] = CSTFileParser,
        resolve_installed_modules: bool = False,
        policy: CombinePolicy = CombinePolicy.ALL,
    ) -> None:
        self.entry = entry
        self.entry_files: list[str] = list(entry.get_cache())
        self.cache: set[str] = set(self.entry_files)
        self.parser_type = parser_type
        self.resolve_installed_modules = resolve_installed_modules
        self.origin_root: Path | None = entry.origin_root
        if endpoints is None:
            endpoints = LocalEndPoint(self.origin_root or common_root(self.entry_files))
        self.endpoints = EndPointManager(endpoints, policy=policy)
        self.ast_parsers: OrderedDict[str, CSTFileParser] = OrderedDict()
        self.relations: dict[str, list[str]] = defaultdict(list)
        self.imported_by: dict[str, list[str]] = defaultdict(list)
        self.parse()
        for file, targets in self.relations.items():
            for target in targets:
                if file not in self.imported_by[target]:
                    self.imported_by[target].append(file)

    def _build_parsers(self, entry: Entry) -> dict[str, CSTFileParser]:
        parsers: dict[str, CSTFileParser] = {}
        for file, module in entry:
            if file in parsers:
                continue
            parsers[file] = self.parser_type(
                module, self.endpoints, file, resolve_installed_modules=self.resolve_installed_modules
            )
        return parsers

    def parse(self) -> None:
        pending: list[Entry] = [self.entry]
        while pending:
            entry = pending.pop(0)
            parsers = self._build_parsers(entry)
            discovered: list[str] = []
            for file, file_parser in parsers.items():
                if file in self.ast_parsers:
                    continue
                self.ast_parsers[file] = file_parser
                traced = file_parser.resolve_imports()
                for path in traced:
                    if path not in self.relations[file]:
                        self.relations[file].append(path)
                for path in traced:
                    if path not in self.cache:
                        self.cache.add(path)
                        discovered.append(path)
            if discovered:
                pending.append(entry.build(discovered))

    def get_parsers(self) -> OrderedDict[str, CSTFileParser]:
        return self.ast_parsers

    @property
    def files(self) -> list[str]:
        return list(self.ast_parsers)

    def parser_of(self, file: str) -> CSTFileParser | None:
        return self.ast_parsers.get(str(Path(file).resolve()))

    def module_of(self, file: str) -> cst.Module | None:
        file_parser = self.parser_of(file)
        return file_parser.module if file_parser else None

    @property
    def source_root(self) -> Path:
        if self.origin_root is not None:
            return self.origin_root
        return common_root([package_root(f) for f in self.entry_files])

    def dotted_index(self) -> dict[str, str]:
        return {dotted_module_name(f): f for f in self.ast_parsers}

    def file_for_dotted(self, dotted: str) -> str | None:
        return self.dotted_index().get(dotted)

    def names_imported_from(self, file: str) -> set[str]:
        target = str(Path(file).resolve())
        names: set[str] = set()
        for other, other_parser in self.ast_parsers.items():
            if other == target:
                continue
            for record in other_parser.imports.values():
                if record.is_target and record.file_path == target:
                    names.add(record.imported_name or record.name)
            for record in other_parser.uncertain_imports:
                if record.is_target and record.file_path == target:
                    names.update(self.public_names(target))
        return names

    def public_names(self, file: str) -> set[str]:
        file_parser = self.parser_of(file)
        if file_parser is None:
            return set()
        if file_parser.all_names:
            return set(file_parser.all_names)
        return {name for name in file_parser.defs if not name.startswith("_")}

    def attribute_names(self) -> set[str]:
        tails: set[str] = set()
        for file_parser in self.ast_parsers.values():
            for chain in file_parser.chains:
                tail = chain_tail(chain)
                if tail:
                    tails.add(tail)
        return tails

    def info(self) -> str:
        blocks = [f"---------- {file} ----------\n{fp.info()}" for file, fp in self.ast_parsers.items()]
        header = (
            f"entries   : {self.entry_files}\n"
            f"traced    : {len(self.ast_parsers)} file(s)\n"
            f"endpoints : {self.endpoints!r}\n"
        )
        return header + "\n".join(blocks)

    def print(self) -> None:
        print(self.info())


Hook = Callable[[cst.CSTNode, cst.CSTNode], Any]


class Rewriter(cst.CSTTransformer):
    def __init__(
        self,
        targets: Mapping[str, Hook] | None = None,
        pre_hooks: Mapping[str, Callable[[cst.CSTNode], Any]] | None = None,
        post_hooks: Mapping[str, Hook] | None = None,
    ) -> None:
        self.targets: dict[str, Hook] = dict(targets or {})
        self.pre_hooks = dict(pre_hooks or {})
        self.post_hooks: dict[str, Hook] = dict(post_hooks or {})

    def register(self, node_type: str, func: Hook) -> Rewriter:
        self.targets[node_type] = func
        return self

    def on_visit(self, node: cst.CSTNode) -> bool:
        hook = self.pre_hooks.get(type(node).__name__)
        if hook is not None and hook(node) is False:
            return False
        return super().on_visit(node)

    def on_leave(
        self, original_node: cst.CSTNode, updated_node: cst.CSTNode
    ) -> cst.CSTNode | cst.RemovalSentinel | cst.FlattenSentinel:
        name = type(original_node).__name__
        current: cst.CSTNode = updated_node
        handler = self.targets.get(name)
        if handler is not None:
            res = self._apply(handler, original_node, current)
            if isinstance(res, cst.RemovalSentinel):
                return res
            current = res
        hook = self.post_hooks.get(name)
        if hook is not None:
            return self._apply(hook, original_node, current)
        return current

    @staticmethod
    def _apply(func: Hook, original_node: cst.CSTNode, updated_node: cst.CSTNode) -> cst.CSTNode | cst.RemovalSentinel:
        result = func(original_node, updated_node)
        if result is None:
            return updated_node
        if result is REMOVE_NODE:
            return cst.RemovalSentinel.REMOVE
        return result


class RenameRefs(cst.CSTTransformer):
    def __init__(self, mapping: Mapping[str, str]) -> None:
        self.mapping = dict(mapping)

    def leave_Name(self, original_node: cst.Name, updated_node: cst.Name) -> cst.Name:
        return updated_node.with_changes(value=self.mapping.get(updated_node.value, updated_node.value))

    def leave_Attribute(self, original_node: cst.Attribute, updated_node: cst.Attribute) -> cst.Attribute:
        if updated_node.attr.value in self.mapping:
            return updated_node.with_changes(attr=cst.Name(self.mapping[updated_node.attr.value]))
        return updated_node


class SuperRewriter(cst.CSTTransformer):
    def __init__(self, resolver: Callable[[str], str | None], self_name: str = "self") -> None:
        self.resolver = resolver
        self.self_name = self_name

    @staticmethod
    def _is_super(node: cst.CSTNode) -> bool:
        return isinstance(node, cst.Call) and isinstance(node.func, cst.Name) and node.func.value == "super"

    def leave_Attribute(self, original_node: cst.Attribute, updated_node: cst.Attribute) -> cst.Attribute:
        if self._is_super(updated_node.value):
            replacement = self.resolver(updated_node.attr.value)
            if replacement is not None:
                return updated_node.with_changes(value=cst.Name(self.self_name), attr=cst.Name(replacement))
        return updated_node

    def leave_Call(self, original_node: cst.Call, updated_node: cst.Call) -> cst.Call:
        func = updated_node.func
        if isinstance(func, cst.Attribute) and self._is_super(func.value):
            replacement = self.resolver(func.attr.value)
            if replacement is None:
                return updated_node
            args = [cst.Arg(value=cst.Name(self.self_name)), *updated_node.args]
            return updated_node.with_changes(
                func=cst.Attribute(value=cst.Name(self.self_name), attr=cst.Name(replacement)), args=args
            )
        return updated_node


@dataclass
class _ClassInfo:
    file: str
    name: str
    node: cst.ClassDef
    body: list[cst.BaseStatement]
    methods: OrderedDict[str, cst.FunctionDef]
    attributes: list[tuple[str, cst.BaseStatement]]
    docstring: cst.SimpleStatementLine | None
    other_statements: list[cst.BaseStatement]
    merged_bases: list[str]
    kept_bases: list[cst.Arg]

    @property
    def bound_names(self) -> set[str]:
        names = set(self.methods) | {n for n, _ in self.attributes}
        return names


def _first_param_name(func: cst.FunctionDef) -> str:
    params = func.params
    for group in (params.params, [params.star_arg] if isinstance(params.star_arg, cst.Param) else []):
        for param in group:
            if isinstance(param, cst.Param):
                return param.name.value
    return "self"


def _strip_leading(stmt: cst.BaseStatement) -> cst.BaseStatement:
    if hasattr(stmt, "leading_lines"):
        return stmt.with_changes(leading_lines=[])
    return stmt


def annotate_docstring(stmt: cst.BaseStatement, origin: str) -> cst.BaseStatement:
    if not isinstance(stmt, cst.SimpleStatementLine):
        return stmt
    note = cst.EmptyLine(comment=cst.Comment(f"# Inlined from {origin} by AutoSlim."))
    return stmt.with_changes(leading_lines=[note, *stmt.leading_lines])


def _blank_before(stmt: cst.BaseStatement) -> cst.BaseStatement:
    if hasattr(stmt, "leading_lines"):
        return stmt.with_changes(leading_lines=[cst.EmptyLine(indent=False)])
    return stmt


class ClassMerging:
    Eliminate = 1
    KeepOne = 2

    def __init__(
        self,
        parser: Parser,
        target_file: str,
        class_name: str,
        level: int = Eliminate,
        provided: set[str] | None = None,
    ) -> None:
        self.parser = parser
        self.parsers = parser.get_parsers()
        self.target_file = str(Path(target_file).resolve())
        self.class_name = class_name
        self.level = level
        self.provided: set[str] = set(provided or ())
        self.notes: list[str] = []

    def class_info(self, file: str, name: str) -> _ClassInfo | None:
        file_parser = self.parsers.get(str(Path(file).resolve()))
        if file_parser is None or name not in file_parser.classes:
            return None
        node = file_parser.classes[name].node
        if not isinstance(node, cst.ClassDef):
            return None
        body = list(node.body.body) if isinstance(node.body, cst.IndentedBlock) else []
        methods: OrderedDict[str, cst.FunctionDef] = OrderedDict()
        attributes: list[tuple[str, cst.BaseStatement]] = []
        docstring: cst.SimpleStatementLine | None = None
        other: list[cst.BaseStatement] = []
        for index, stmt in enumerate(body):
            if isinstance(stmt, cst.FunctionDef):
                methods[stmt.name.value] = stmt
            elif index == 0 and isinstance(stmt, cst.SimpleStatementLine) and is_docstring(stmt):
                docstring = stmt
            elif isinstance(stmt, cst.SimpleStatementLine) and (attr_name := statement_name(stmt)):
                attributes.append((attr_name, stmt))
            else:
                other.append(stmt)
        merged_bases: list[str] = []
        kept_bases: list[cst.Arg] = []
        for arg in node.bases:
            base = chain_name(arg.value)
            resolved = self._resolve_base(file_parser, base) if arg.keyword is None else None
            if resolved is not None:
                merged_bases.append(base or "?")
            else:
                kept_bases.append(arg)
        return _ClassInfo(
            file=str(Path(file).resolve()),
            name=name,
            node=node,
            body=body,
            methods=methods,
            attributes=attributes,
            docstring=docstring,
            other_statements=other,
            merged_bases=merged_bases,
            kept_bases=kept_bases,
        )

    def _resolve_base(self, file_parser: CSTFileParser, base: str | None) -> tuple[str, str] | None:
        if not base:
            return None
        head, _, tail = base.partition(".")
        record = file_parser.imports.get(head)
        if record is None or not record.is_target or not record.file_path:
            return None
        other = self.parsers.get(record.file_path)
        if other is None:
            return None
        if tail:
            name = tail.split(".")[-1]
        else:
            name = (record.imported_name or head).split(".")[-1]
        return (record.file_path, name) if name in other.classes else None

    def chain(self) -> list[_ClassInfo]:
        leaf = self.class_info(self.target_file, self.class_name)
        if leaf is None:
            return []
        chain = [leaf]
        seen = {(leaf.file, leaf.name)}
        current = leaf
        while True:
            if not current.merged_bases:
                break
            resolved = self._resolve_base(self.parsers[current.file], current.merged_bases[0])
            if resolved is None or resolved in seen:
                break
            parent = self.class_info(*resolved)
            if parent is None:
                break
            chain.append(parent)
            seen.add(resolved)
            current = parent
            if self.level == ClassMerging.KeepOne:
                break
        return chain

    def plan(self) -> MergePlan | None:
        chain = self.chain()
        if len(chain) < 2:
            return None
        leaf = chain[0]
        owner: dict[str, int] = {}
        for index, info in enumerate(chain):
            for name in info.methods:
                owner.setdefault(name, index)

        def final_name(index: int, name: str) -> str:
            if owner[name] == index:
                return name
            return f"{SLIM_PREFIX}{chain[index].name}_{name}"

        def resolver_for(index: int) -> Callable[[str], str | None]:

            def resolve(method: str) -> str | None:
                for below in range(index + 1, len(chain)):
                    if method in chain[below].methods:
                        return final_name(below, method)
                return None

            return resolve

        body: list[cst.BaseStatement] = []
        attributes: set[str] = set()
        leaf_docstring = leaf.docstring
        leaf_resolver = resolver_for(0)
        for stmt in leaf.body:
            if isinstance(stmt, cst.FunctionDef):
                transformed = apply_transform(stmt, SuperRewriter(leaf_resolver, _first_param_name(stmt)))
                assert isinstance(transformed, cst.BaseStatement)
                stmt = transformed
            body.append(stmt)
            name = statement_name(stmt)
            if name:
                attributes.add(name)
        if leaf_docstring is not None:
            attributes.add("__doc__")
        injected: list[cst.BaseStatement] = []
        for index in range(1, len(chain)):
            info = chain[index]
            resolve = resolver_for(index)
            if index == 1 and leaf_docstring is None and info.docstring is not None:
                body.insert(0, annotate_docstring(_strip_leading(info.docstring), info.name))
                if len(body) > 1:
                    body[1] = _blank_before(body[1])
            for stmt in info.body:
                if isinstance(stmt, cst.FunctionDef):
                    name = stmt.name.value
                    new_name = final_name(index, name)
                    renamed = new_name != name
                    moved = apply_transform(stmt, SuperRewriter(resolve, _first_param_name(stmt)))
                    assert isinstance(moved, cst.FunctionDef)
                    if renamed:
                        moved = moved.with_changes(name=cst.Name(new_name))
                        self.notes.append(
                            f"{info.name}.{name} inlined as {new_name} (overridden by {chain[owner[name]].name})"
                        )
                    else:
                        self.notes.append(f"{info.name}.{name} inlined")
                    injected.append(_blank_before(moved))
                    continue
                if stmt is info.docstring:
                    continue
                name = statement_name(stmt)
                if name and name in attributes:
                    continue
                if name:
                    attributes.add(name)
                injected.append(_blank_before(stmt))
        body += injected
        top = chain[-1]
        leaf_parser = self.parsers[leaf.file]
        new_bases: list[cst.Arg] = []
        replaced = False
        for arg in leaf.node.bases:
            followed = (
                not replaced
                and arg.keyword is None
                and self._resolve_base(leaf_parser, chain_name(arg.value)) == (chain[1].file, chain[1].name)
            )
            if followed:
                new_bases.extend(top.node.bases)
                replaced = True
            else:
                new_bases.append(arg)
        if not replaced:
            new_bases = [*leaf.kept_bases, *top.node.bases]
        unique: list[cst.Arg] = []
        seen_bases: set[str | None] = set()
        seen_keywords: set[str] = set()
        for arg in new_bases:
            if arg.keyword is not None:
                if arg.keyword.value in seen_keywords:
                    continue
                seen_keywords.add(arg.keyword.value)
            else:
                name = chain_name(arg.value)
                if name in seen_bases:
                    continue
                seen_bases.add(name)
            unique.append(arg)
        new_bases = [arg.with_changes(comma=cst.MaybeSentinel.DEFAULT, star="") for arg in unique]
        extras, extra_imports = self._dependencies(chain, body, new_bases)
        merged = [(info.file, info.name) for info in chain[1:]]
        return MergePlan(
            file=leaf.file,
            class_name=leaf.name,
            chain=chain,
            new_bases=new_bases,
            body=body,
            extra_defs=extras,
            extra_imports=extra_imports,
            merged=merged,
            notes=list(self.notes),
            provided=self.provided,
        )

    def _dependencies(
        self, chain: list[_ClassInfo], body: Sequence[cst.BaseStatement], new_bases: Sequence[cst.Arg]
    ) -> tuple[list[cst.BaseStatement], list[cst.BaseStatement]]:
        target = self.parsers[self.target_file]
        bound: set[str] = set(target.imports) | set(target.defs) | set(dir(builtins))
        for stmt in target.module.body:
            bound |= bound_names_of(stmt)
        bound |= self.provided
        sources = [info.file for info in chain[1:]]
        needed: set[str] = set()
        for node in list(body) + list(new_bases):
            node_ = node.value if isinstance(node, cst.Arg) else node
            needed |= free_names(node_)
        extra_imports: list[cst.BaseStatement] = []
        extra_defs: list[cst.BaseStatement] = []
        emitted: set[str] = set()
        queue = sorted(needed - bound)
        seen: set[tuple[str, str]] = set()
        while queue:
            name = queue.pop(0)
            if name in bound or name in emitted:
                continue
            for source in sources:
                file_parser = self.parsers.get(source)
                if file_parser is None or (source, name) in seen:
                    continue
                seen.add((source, name))
                record = file_parser.imports.get(name)
                if record is not None:
                    stmt = self._import_statement(record, source)
                    if stmt is not None:
                        extra_imports.append(stmt)
                        emitted.add(name)
                        self.notes.append(f"import of '{name}' copied from {Path(source).name}")
                        break
                def_node = file_parser.defs.get(name)
                if def_node is not None:
                    extra_defs.append(_blank_before(def_node.node))
                    emitted.add(name)
                    self.notes.append(f"'{name}' copied from {Path(source).name}")
                    queue += sorted(free_names(def_node.node) - bound - emitted)
                    break
                assign = self._assignment_of(file_parser, name)
                if assign is not None:
                    extra_defs.append(_blank_before(assign))
                    emitted.add(name)
                    self.notes.append(f"'{name}' copied from {Path(source).name}")
                    queue += sorted(free_names(assign) - bound - emitted)
                    break
            else:
                if name not in bound and name not in emitted:
                    self.notes.append(f"unresolved reference '{name}' (not defined in the merged chain)")
        return extra_defs, extra_imports

    @staticmethod
    def _assignment_of(file_parser: CSTFileParser, name: str) -> cst.BaseStatement | None:
        for stmt in file_parser.module.body:
            if isinstance(stmt, cst.SimpleStatementLine) and statement_name(stmt) == name:
                return _strip_leading(stmt)
        return None

    @staticmethod
    def _import_statement(record: _ImportNode, source_file: str) -> cst.BaseStatement | None:
        return import_statement_for(record, source_file)
        dotted = resolve_dotted(source_file, record.level, record.module_name)
        if isinstance(record.node, cst.Import):
            module_node = _dotted_node(record.module_name or dotted)
            alias = cst.ImportAlias(
                name=module_node, asname=cst.AsName(name=cst.Name(record.asname)) if record.asname else None
            )
            return cst.SimpleStatementLine(body=[cst.Import(names=[alias])])
        if not dotted:
            return None
        alias = cst.ImportAlias(
            name=cst.Name(record.imported_name or record.name),
            asname=cst.AsName(name=cst.Name(record.asname or record.name)) if record.asname else None,
        )
        return cst.SimpleStatementLine(body=[cst.ImportFrom(module=_dotted_node(dotted), relative=[], names=[alias])])


def import_statement_for(record: _ImportNode, source_file: str) -> cst.BaseStatement | None:
    dotted = resolve_dotted(source_file, record.level, record.module_name)
    if isinstance(record.node, cst.Import):
        module_node = _dotted_node(record.module_name or dotted)
        alias = cst.ImportAlias(
            name=module_node, asname=cst.AsName(name=cst.Name(record.asname)) if record.asname else None
        )
        return cst.SimpleStatementLine(body=[cst.Import(names=[alias])])
    if not dotted:
        return None
    alias = cst.ImportAlias(
        name=cst.Name(record.imported_name or record.name),
        asname=cst.AsName(name=cst.Name(record.asname or record.name)) if record.asname else None,
    )
    return cst.SimpleStatementLine(body=[cst.ImportFrom(module=_dotted_node(dotted), relative=[], names=[alias])])


def insert_imports(module: cst.Module, statements: Sequence[cst.BaseStatement]) -> cst.Module:
    if not statements:
        return module
    body = list(module.body)
    insert_at = 0
    for index, stmt in enumerate(body):
        if isinstance(stmt, cst.SimpleStatementLine) and any(
            isinstance(small, (cst.Import, cst.ImportFrom)) for small in stmt.body
        ):
            insert_at = index + 1
        elif isinstance(stmt, (cst.ClassDef, cst.FunctionDef)):
            break
    new_lines: list[cst.SimpleStatementLine | cst.BaseCompoundStatement] = [
        s
        for raw in statements
        if isinstance(
            (s := _strip_leading(raw) if insert_at else raw), (cst.SimpleStatementLine, cst.BaseCompoundStatement)
        )
    ]
    body[insert_at:insert_at] = new_lines
    return module.with_changes(body=body)


def _dotted_node(dotted: str) -> cst.Name | cst.Attribute:
    parts = dotted.split(".")
    node: cst.Name | cst.Attribute = cst.Name(parts[0])
    for part in parts[1:]:
        node = cst.Attribute(value=node, attr=cst.Name(part))
    return node


@dataclass
class MergePlan:
    file: str
    class_name: str
    chain: list[_ClassInfo]
    new_bases: list[cst.Arg]
    body: list[cst.BaseStatement]
    extra_defs: list[cst.BaseStatement] = field(default_factory=list)
    extra_imports: list[cst.BaseStatement] = field(default_factory=list)
    merged: list[tuple[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    provided: set[str] = field(default_factory=set)

    @property
    def merged_classes(self) -> set[str]:
        return {name for _, name in self.merged}

    @property
    def provided_names(self) -> set[str]:
        names = set(self.provided)
        for stmt in list(self.extra_defs) + list(self.extra_imports):
            names |= bound_names_of(stmt)
        return names


class ClassMergeTransformer(cst.CSTTransformer):
    METADATA_DEPENDENCIES = (ParentNodeProvider,)

    def __init__(self, plan: MergePlan) -> None:
        self.plan = plan

    def leave_ClassDef(self, original_node: cst.ClassDef, updated_node: cst.ClassDef) -> cst.ClassDef:
        plan = self.plan
        if original_node.name.value != plan.class_name:
            return updated_node
        parent = self.get_metadata(ParentNodeProvider, original_node)
        if not isinstance(parent, cst.Module):
            return updated_node
        body = list(plan.body)
        if isinstance(original_node.body, cst.IndentedBlock) and isinstance(updated_node.body, cst.IndentedBlock):
            if len(original_node.body.body) == len(updated_node.body.body):
                swapped = {id(old): new for old, new in zip(original_node.body.body, updated_node.body.body)}
                body = [swapped.get(id(stmt), stmt) for stmt in body]
            new_body = updated_node.body.with_changes(body=body)
        else:
            new_body = cst.IndentedBlock(body=body)
        changes: dict[str, Any] = {"bases": plan.new_bases, "body": new_body}
        if not plan.new_bases:
            changes.update(lpar=cst.MaybeSentinel.DEFAULT, rpar=cst.MaybeSentinel.DEFAULT)
        return updated_node.with_changes(**changes)

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        plan = self.plan
        if not plan.extra_defs and not plan.extra_imports:
            return updated_node
        body = list(updated_node.body)
        class_index = next(
            (i for i, stmt in enumerate(body) if isinstance(stmt, cst.ClassDef) and stmt.name.value == plan.class_name),
            len(body),
        )
        if plan.extra_defs:
            extra_top = [
                s for s in plan.extra_defs if isinstance(s, (cst.SimpleStatementLine, cst.BaseCompoundStatement))
            ]
            body[class_index:class_index] = extra_top
            class_index += len(extra_top)
        module = updated_node.with_changes(body=body)
        return insert_imports(module, plan.extra_imports)


@dataclass
class RemovalResult:
    module: cst.Module
    report: FileReport
    roots: set[str] = field(default_factory=set)
    keep: set[str] = field(default_factory=set)
    method_keep: dict[str, set[str]] = field(default_factory=dict)
    used: set[str] = field(default_factory=set)
    removed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class UnusedRemoval:
    def __init__(
        self,
        externally_used: Iterable[str] | None = None,
        attribute_names: Iterable[str] | None = None,
        is_entry: bool = False,
        is_init: bool = False,
        prune_methods: bool = False,
        prune_decorated: bool = False,
        prune_assignments: bool = True,
        prune_unused_imports: bool = True,
        prune_external_imports: bool = True,
        local_modules: Iterable[str] | None = None,
        owner_file: str = "<module>",
        prune_entry: bool = False,
    ) -> None:
        self.externally_used = set(externally_used or ())
        self.attribute_names = set(attribute_names or ())
        self.is_entry = is_entry
        self.is_init = is_init
        self.prune_methods = prune_methods
        self.prune_decorated = prune_decorated
        self.prune_assignments = prune_assignments
        self.prune_unused_imports = prune_unused_imports
        self.prune_external_imports = prune_external_imports
        self.local_modules = set(local_modules or ())
        self.owner_file = owner_file
        self.prune_entry = prune_entry
        self.keep_entry_whole = (self.is_entry or self.is_init) and not prune_entry

    def used_names(self, report: FileReport) -> set[str]:
        used = report.references | report.annotation_strings | set(report.all_names)
        used |= {tail for tail in (chain_tail(c) for c in report.chains) if tail}
        return used

    def roots(self, report: FileReport) -> set[str]:
        roots = set(report.all_names)
        roots |= report.top_level_references
        roots |= self.externally_used
        if not self.prune_decorated:
            for name, node in report.defs.items():
                if isinstance(node, (cst.FunctionDef, cst.ClassDef)) and node.decorators:
                    roots.add(name)
        if self.is_init:
            roots |= set(report.imports)
        if self.keep_entry_whole:
            roots |= set(report.defs)
        return roots

    def keep_set(self, report: FileReport) -> set[str]:
        keep: set[str] = set()
        queue = sorted(self.roots(report))
        while queue:
            name = queue.pop()
            if name in keep:
                continue
            keep.add(name)
            node = report.defs.get(name)
            if node is None:
                continue
            queue += [ref for ref in collect_names(node) if ref not in keep]
        return keep

    def method_keep(self, report: FileReport) -> dict[str, set[str]]:
        result: dict[str, set[str]] = {}
        for class_name, methods in report.methods.items():
            node = report.classes[class_name]
            roots = set(methods) if self.keep_entry_whole else set()
            for name, func in methods.items():
                if (
                    (name.startswith("__") and name.endswith("__"))
                    or func.decorators
                    or name in self.attribute_names
                    or name in self.externally_used
                ):
                    roots.add(name)
            body = node.body.body if isinstance(node.body, cst.IndentedBlock) else []
            for stmt in body:
                if not isinstance(stmt, cst.FunctionDef):
                    roots |= collect_names(stmt) & set(methods)
            keep: set[str] = set()
            queue = sorted(roots)
            while queue:
                name = queue.pop()
                if name in keep or name not in methods:
                    continue
                keep.add(name)
                refs = collect_names(methods[name])
                refs |= {t for t in (chain_tail(c) for c in collect_chains(methods[name])) if t}
                queue += [r for r in refs if r in methods and r not in keep]
            result[class_name] = keep
        return result

    max_iterations = 4

    def remove(self, module: cst.Module, report: FileReport | None = None) -> RemovalResult:
        result = self.remove_once(module, report)
        for _ in range(self.max_iterations - 1):
            again = self.remove_once(result.module, result.report)
            if not again.removed and again.module.code == result.module.code:
                again.removed = list(result.removed)
                again.notes = list(OrderedDict.fromkeys([*result.notes, *again.notes]))
                result = again
                break
            again.removed = list(OrderedDict.fromkeys([*result.removed, *again.removed]))
            again.notes = list(OrderedDict.fromkeys([*result.notes, *again.notes]))
            result = again
        return result

    def remove_once(self, module: cst.Module, report: FileReport | None = None) -> RemovalResult:
        report = report or scan_module(module)
        notes: list[str] = []
        used = self.used_names(report)
        if self.prune_unused_imports:
            module = MetadataWrapper(module).visit(
                PruneUnusedImports(
                    used=used,
                    is_init=self.is_init,
                    prune_external=self.prune_external_imports,
                    local_modules=self.local_modules,
                    owner_file=self.owner_file,
                    notes=notes,
                )
            )
            report = scan_module(module)
            used = self.used_names(report)
        roots = self.roots(report)
        keep = self.keep_set(report)
        method_keep = self.method_keep(report) if self.prune_methods else {}
        pruner = PruneUnusedDefs(
            keep=keep,
            prune_methods=self.prune_methods,
            method_keep=method_keep,
            notes=notes,
            used=used | self.externally_used,
            prune_assignments=self.prune_assignments,
        )
        module = MetadataWrapper(module).visit(pruner)
        module = module.visit(TidyModule())
        return RemovalResult(
            module=module,
            report=scan_module(module),
            roots=roots,
            keep=keep,
            method_keep=method_keep,
            used=used,
            removed=list(pruner.removed),
            notes=notes,
        )


class _Substituter(cst.CSTTransformer):
    def __init__(self, mapping: Mapping[str, cst.BaseExpression]) -> None:
        self.mapping = dict(mapping)
        self.shadowed: set[str] = set()
        for expression in self.mapping.values():
            self.shadowed |= assigned_names(expression)

    def leave_Name(self, original_node: cst.Name, updated_node: cst.Name) -> cst.BaseExpression:
        if updated_node.value in self.shadowed:
            return updated_node
        return self.mapping.get(updated_node.value, updated_node)


def is_simple_expression(node: cst.BaseExpression) -> bool:
    if isinstance(node, (cst.Name, cst.Integer, cst.Float, cst.Imaginary, cst.Ellipsis)):
        return True
    if isinstance(node, (cst.SimpleString, cst.FormattedString, cst.ConcatenatedString)):
        return not contains_node_types(node, (cst.Call, cst.Await, cst.Yield, cst.Lambda))
    if isinstance(node, (cst.Tuple, cst.List, cst.Set)):
        return all(is_simple_expression(e.value) for e in node.elements)
    if isinstance(node, cst.Dict):
        return all(
            is_simple_expression(e.value) and (not isinstance(e, cst.DictElement) or is_simple_expression(e.key))
            for e in node.elements
        )
    if isinstance(node, cst.Attribute):
        return is_simple_expression(node.value)
    if isinstance(node, cst.UnaryOperation):
        return is_simple_expression(node.expression)
    if isinstance(node, cst.BinaryOperation):
        return is_simple_expression(node.left) and is_simple_expression(node.right)
    if isinstance(node, (cst.BooleanOperation, cst.Comparison)):
        return not contains_node_types(node, (cst.Call, cst.Await, cst.Yield))
    return False


@dataclass
class InlineCandidate:
    file: str
    name: str
    node: cst.FunctionDef
    params: list[str]
    defaults: dict[str, cst.BaseExpression]
    expression: cst.BaseExpression


@dataclass
class InlinePlan:
    file: str
    replacements: dict[int, cst.BaseExpression] = field(default_factory=dict)
    inlined: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    extra_imports: list[cst.BaseStatement] = field(default_factory=list)

    @property
    def inlined_names(self) -> set[str]:
        return set(self.inlined)


class InLine:
    Never = 0
    Single = 1
    Always = 2

    def __init__(
        self,
        parser: Parser,
        level: int = Single,
        max_args: int = 8,
        cross_file: bool = True,
        remove_inlined: bool = True,
    ) -> None:
        self.parser = parser
        self.level = level
        self.max_args = max_args
        self.cross_file = cross_file
        self.remove_inlined = remove_inlined
        self.candidates: dict[str, InlineCandidate] = {}
        self.call_sites: dict[str, list[tuple[str, cst.Call]]] = defaultdict(list)
        self.notes: list[str] = []
        if level:
            self._collect()

    def qualifies(self, node: cst.FunctionDef) -> InlineCandidate | None:
        if node.decorators or node.asynchronous is not None:
            return None
        params = node.params
        if (
            isinstance(params.star_arg, (cst.Param, cst.StarredElement))
            or isinstance(params.star_kwarg, cst.Param)
            or params.kwonly_params
            or params.posonly_params
            or params.posonly_ind is not cst.MaybeSentinel.DEFAULT
        ):
            return None
        names = [p.name.value for p in params.params]
        if len(names) > self.max_args:
            return None
        body = node.body
        if not isinstance(body, cst.IndentedBlock) or len(body.body) != 1:
            return None
        stmt = body.body[0]
        if not isinstance(stmt, cst.SimpleStatementLine) or len(stmt.body) != 1:
            return None
        small = stmt.body[0]
        if not isinstance(small, cst.Return) or small.value is None:
            return None
        expression = small.value
        if contains_node_types(expression, (cst.Yield, cst.Await)):
            return None
        defaults = {p.name.value: p.default for p in params.params if p.default is not None}
        return InlineCandidate(
            file="", name=node.name.value, node=node, params=names, defaults=defaults, expression=expression
        )

    def _collect(self) -> None:
        ambiguous: set[str] = set()
        for file, file_parser in self.parser.get_parsers().items():
            for name, node in scan_module(file_parser.module).defs.items():
                if not isinstance(node, cst.FunctionDef):
                    continue
                candidate = self.qualifies(node)
                if candidate is None:
                    continue
                if name in self.candidates or name in ambiguous:
                    ambiguous.add(name)
                    self.candidates.pop(name, None)
                    self.notes.append(f"'{name}' is defined more than once; not inlining it")
                    continue
                candidate.file = file
                self.candidates[name] = candidate
        for file, file_parser in self.parser.get_parsers().items():
            for chain, call in file_parser.calls.items():
                head = chain_root_str(chain)
                if head in self.candidates and call.node is not None:
                    self.call_sites[head].append((file, call.node))

    def plan_for(self, file: str, module: cst.Module) -> InlinePlan:
        plan = InlinePlan(file=file)
        if not self.level or not self.candidates:
            return plan
        report = scan_module(module)
        bound = set(dir(builtins))
        for stmt in report.statements:
            bound |= bound_names_of(stmt)
        resolvable: dict[str, InlineCandidate] = {name: c for name, c in self.candidates.items() if name in bound}
        inliner = self

        class _Planner(cst.CSTVisitor):
            def visit_Call(self, node: cst.Call) -> bool | None:
                name = node.func.value if isinstance(node.func, cst.Name) else None
                candidate = resolvable.get(name) if name else None
                if name is None or candidate is None:
                    return True
                if not inliner.cross_file and candidate.file != file:
                    return True
                sites = inliner.call_sites.get(name, ())
                if inliner.level == InLine.Single and len(sites) != 1:
                    return True
                replacement, extra = inliner.substitution(file, node, candidate, bound)
                if replacement is None:
                    return True
                plan.extra_imports += [
                    s for s in extra if node_code(s) not in {node_code(e) for e in plan.extra_imports}
                ]
                for statement in extra:
                    bound.update(bound_names_of(statement))
                plan.replacements[id(node)] = replacement
                plan.inlined.append(name)
                return False

        module.visit(_Planner())
        if plan.inlined:
            counts: dict[str, int] = {}
            for name in plan.inlined:
                counts[name] = counts.get(name, 0) + 1
            for name, count in sorted(counts.items()):
                plan.notes.append(f"inlined '{name}' at {count} call site(s)")
        return plan

    def substitution(
        self, file: str, call: cst.Call, candidate: InlineCandidate, bound: set[str]
    ) -> tuple[cst.BaseExpression | None, list[cst.BaseStatement]]:
        if any(arg.star for arg in call.args):
            return None, []
        mapping: dict[str, cst.BaseExpression] = {}
        positional = candidate.params
        for index, arg in enumerate(call.args):
            if arg.keyword is not None:
                key = arg.keyword.value
                if key not in candidate.params:
                    return None, []
                mapping[key] = arg.value
            else:
                if index >= len(positional):
                    return None, []
                mapping[positional[index]] = arg.value
        for name, default in candidate.defaults.items():
            mapping.setdefault(name, default)
        if len(mapping) != len(candidate.params):
            return None, []
        uses = name_use_counts(candidate.expression)
        for name, arg in mapping.items():
            if uses.get(name, 0) > 1 and not is_simple_expression(arg):
                self.notes.append(
                    f"cannot inline '{candidate.name}': the argument for "
                    f"'{name}' may have side effects and is used twice"
                )
                return None, []
        needs = free_names(candidate.expression) - set(mapping)
        extra: list[cst.BaseStatement] = []
        missing = {name for name in needs if name not in bound}
        if missing and candidate.file != file:
            source = self.parser.parser_of(candidate.file)
            dotted = dotted_module_name(candidate.file)
            for name in sorted(missing):
                statement = self._transplant(source, name, dotted) if source else None
                if statement is None:
                    self.notes.append(
                        f"cannot inline '{candidate.name}' into {Path(file).name}: "
                        f"'{name}' is not something that module can import"
                    )
                    return None, []
                extra.append(statement)
        elif missing:
            self.notes.append(f"cannot inline '{candidate.name}': needs {sorted(missing)}")
            return None, []
        expression = apply_transform(candidate.expression, _Substituter(mapping))
        if not isinstance(expression, cst.BaseExpression):
            return None, []
        return expression, extra

    @staticmethod
    def _transplant(source: CSTFileParser, name: str, dotted: str) -> cst.BaseStatement | None:
        record = source.imports.get(name)
        if record is not None:
            return import_statement_for(record, source.file_name)
        if name in source.defs or any(name in bound_names_of(stmt) for stmt in source.module.body):
            return cst.SimpleStatementLine(
                body=[
                    cst.ImportFrom(
                        module=_dotted_node(dotted), relative=[], names=[cst.ImportAlias(name=cst.Name(name))]
                    )
                ]
            )
        return None

    def apply(self, module: cst.Module, plan: InlinePlan) -> cst.Module:
        if not plan.replacements:
            return module

        class _Replacer(cst.CSTTransformer):
            def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.CSTNode:
                return insert_imports(updated_node, plan.extra_imports)

            def leave_Call(self, original_node: cst.Call, updated_node: cst.Call) -> cst.CSTNode:
                replacement = plan.replacements.get(id(original_node))
                return updated_node if replacement is None else replacement

        return module.visit(_Replacer())

    def inline(self, file: str, module: cst.Module) -> tuple[cst.Module, InlinePlan]:
        plan = self.plan_for(file, module)
        return self.apply(module, plan), plan


class FlattenImports(cst.CSTTransformer):
    def __init__(self, owner_file: str, generator: CodeGenerator) -> None:
        self.owner_file = owner_file
        self.gen = generator
        self.notes: list[str] = []

    def _target_module(self, dotted: str) -> str | None:
        return self.gen.output_module_for_dotted(dotted)

    def _alias_name(self, alias: cst.ImportAlias) -> str:
        return chain_name(alias.name) or ""

    def leave_ImportFrom(
        self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom
    ) -> cst.BaseSmallStatement | cst.RemovalSentinel | cst.FlattenSentinel:
        gen = self.gen
        level = len(updated_node.relative or ())
        base = resolve_dotted(self.owner_file, level, chain_name(updated_node.module))
        if isinstance(updated_node.names, (list, tuple)):
            submodules = []
            for alias in updated_node.names:
                candidate = f"{base}.{self._alias_name(alias)}" if base else self._alias_name(alias)
                if candidate in gen.dotted_to_output:
                    submodules.append((alias, candidate))
            if submodules and len(submodules) == len(updated_node.names):
                aliases = []
                for alias, candidate in submodules:
                    new_name = gen.dotted_to_output[candidate]
                    local = _asname_str(alias.asname) if alias.asname else self._alias_name(alias)
                    aliases.append(
                        cst.ImportAlias(
                            name=_dotted_node(new_name),
                            asname=cst.AsName(name=cst.Name(local)) if alias.asname or "." in new_name else None,
                        )
                    )
                return cst.Import(names=aliases)
        target = self._target_module(base)
        if target is None:
            remapped = gen.reexport(base)
            if not remapped:
                if level and gen.layout == "flat":
                    self.notes.append(
                        f"'{(original_node.module and chain_name(original_node.module)) or '.'}'"
                        f" is not traced, so the relative import stays as it is and will "
                        f"not resolve in a flat layout (trace it, or use layout='mirror')"
                    )
                return updated_node
            groups: OrderedDict[str, list[cst.ImportAlias]] = OrderedDict()
            if isinstance(updated_node.names, cst.ImportStar):
                return updated_node
            for alias in updated_node.names:
                name = self._alias_name(alias)
                module = remapped.get(name)
                if module is None:
                    self.notes.append(f"cannot flatten '{name}' from {base}")
                    return updated_node
                groups.setdefault(module, []).append(alias.with_changes(comma=cst.MaybeSentinel.DEFAULT))
            statements = [
                cst.ImportFrom(module=_dotted_node(module), relative=[], names=aliases)
                for module, aliases in groups.items()
            ]
            return statements[0] if len(statements) == 1 else cst.FlattenSentinel(statements)
        if isinstance(updated_node.names, cst.ImportStar):
            return updated_node.with_changes(module=_dotted_node(target), relative=[])
        return updated_node.with_changes(module=_dotted_node(target), relative=[])

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import) -> cst.Import:
        gen = self.gen
        aliases = []
        changed = False
        for alias in updated_node.names:
            dotted = chain_name(alias.name) or ""
            target = gen.dotted_to_output.get(dotted)
            if target and target != dotted:
                if "." in dotted and alias.asname is None:
                    self.notes.append(
                        f"'import {dotted}' kept: attribute access '{dotted.split('.')[0]}.*' cannot be flattened"
                    )
                    aliases.append(alias)
                    continue
                aliases.append(
                    cst.ImportAlias(
                        name=_dotted_node(target),
                        asname=alias.asname
                        or (cst.AsName(name=cst.Name(dotted.replace(".", "_"))) if "." in target else None),
                        comma=cst.MaybeSentinel.DEFAULT,
                    )
                )
                changed = True
            else:
                aliases.append(alias)
        return updated_node.with_changes(names=aliases) if changed else updated_node


class RelativizeImports(cst.CSTTransformer):
    def __init__(self, owner_file: str, generator: CodeGenerator) -> None:
        self.owner_file = owner_file
        self.gen = generator

    def leave_ImportFrom(self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom) -> cst.ImportFrom:
        if updated_node.relative:
            return updated_node
        dotted = chain_name(updated_node.module)
        if not dotted or dotted not in self.gen.dotted_to_output:
            return updated_node
        target_file = self.gen.file_of_dotted(dotted)
        if target_file is None:
            return updated_node
        own_pkg = package_of(self.owner_file).split(".") if package_of(self.owner_file) else []
        target_pkg = package_of(target_file).split(".") if package_of(target_file) else []
        shared = 0
        while shared < len(own_pkg) and shared < len(target_pkg) and own_pkg[shared] == target_pkg[shared]:
            shared += 1
        ups = len(own_pkg) - shared
        remainder = (
            target_pkg[shared:] + [dotted.rsplit(".", 1)[-1]] if dotted != ".".join(target_pkg) else target_pkg[shared:]
        )
        module = ".".join(remainder)
        return updated_node.with_changes(
            relative=[cst.Dot() for _ in range(ups + 1)], module=_dotted_node(module) if module else None
        )


class MergeImportStatements(cst.CSTTransformer):
    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        groups: OrderedDict[tuple[str | None, int], list[int]] = OrderedDict()
        for index, stmt in enumerate(updated_node.body):
            small = self._single_import(stmt)
            if small is None or isinstance(small.names, cst.ImportStar):
                continue
            key = (chain_name(small.module), len(small.relative or ()))
            groups.setdefault(key, []).append(index)
        body = list(updated_node.body)
        drop: set[int] = set()
        for indexes in groups.values():
            if len(indexes) < 2:
                continue
            first = indexes[0]
            target = self._single_import(body[first])
            assert target is not None
            aliases: list[cst.ImportAlias] = []
            seen: set[tuple[str, str | None]] = set()
            for index in indexes:
                node = self._single_import(body[index])
                assert node is not None
                assert not isinstance(node.names, cst.ImportStar)
                for alias in node.names:
                    key = (chain_name(alias.name) or "", _asname_str(alias.asname) if alias.asname else None)
                    if key in seen:
                        continue
                    seen.add(key)
                    aliases.append(alias.with_changes(comma=cst.MaybeSentinel.DEFAULT))
                if index != first:
                    drop.add(index)
            line = body[first]
            assert isinstance(line, cst.SimpleStatementLine)
            body[first] = line.with_changes(body=[target.with_changes(names=aliases)])
        if not drop:
            return updated_node
        return updated_node.with_changes(body=[stmt for i, stmt in enumerate(body) if i not in drop])

    @staticmethod
    def _single_import(stmt: cst.BaseStatement) -> cst.ImportFrom | None:
        if not isinstance(stmt, cst.SimpleStatementLine) or len(stmt.body) != 1:
            return None
        small = stmt.body[0]
        return small if isinstance(small, cst.ImportFrom) else None


class PruneUnusedImports(cst.CSTTransformer):
    METADATA_DEPENDENCIES = (ParentNodeProvider,)

    def __init__(
        self,
        used: set[str],
        is_init: bool,
        prune_external: bool,
        local_modules: set[str],
        owner_file: str,
        notes: list[str] | None = None,
    ) -> None:
        self.used = used
        self.is_init = is_init
        self.prune_external = prune_external
        self.local_modules = local_modules
        self.owner_file = owner_file
        self.notes = notes if notes is not None else []

    def _protected(self, node: cst.CSTNode, module_name: str | None) -> bool:
        if module_name == "__future__":
            return True
        parent = self.get_metadata(ParentNodeProvider, node)
        while parent is not None:
            if isinstance(parent, cst.Try):
                return True
            parent = self.get_metadata(ParentNodeProvider, parent) if not isinstance(parent, cst.Module) else None
        return False

    def _is_local(self, module_name: str | None, level: int) -> bool:
        if level:
            return True
        dotted = resolve_dotted(self.owner_file, level, module_name)
        return dotted in self.local_modules or (module_name or "") in self.local_modules

    def leave_ImportFrom(
        self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom
    ) -> cst.ImportFrom | cst.RemovalSentinel:
        module_name = chain_name(updated_node.module)
        level = len(updated_node.relative or ())
        if isinstance(updated_node.names, cst.ImportStar):
            return updated_node
        if self._protected(original_node, module_name):
            return updated_node
        local = self._is_local(module_name, level)
        if not local and not self.prune_external:
            return updated_node
        kept = []
        for alias in updated_node.names:
            source = chain_name(alias.name) or ""
            bound = _asname_str(alias.asname) if alias.asname else source.split(".")[0]
            if self.is_init or bound in self.used:
                kept.append(alias)
            else:
                self.notes.append(f"dropped unused import '{bound}' (from {module_name or '.' * level})")
        if not kept:
            return cst.RemovalSentinel.REMOVE
        kept = [a.with_changes(comma=cst.MaybeSentinel.DEFAULT) for a in kept]
        return updated_node.with_changes(names=kept)

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import) -> cst.Import | cst.RemovalSentinel:
        kept = []
        for alias in updated_node.names:
            dotted = chain_name(alias.name) or ""
            bound = _asname_str(alias.asname) if alias.asname else dotted.split(".")[0]
            root = dotted.split(".")[0]
            droppable = dotted in self.local_modules or (
                self.prune_external and root in sys.stdlib_module_names and root not in SIDE_EFFECT_MODULES
            )
            if self._protected(original_node, dotted) or not droppable or bound in self.used or self.is_init:
                kept.append(alias)
            else:
                self.notes.append(f"dropped unused import '{bound}'")
        if not kept:
            return cst.RemovalSentinel.REMOVE
        if len(kept) == len(updated_node.names):
            return updated_node
        kept = [a.with_changes(comma=cst.MaybeSentinel.DEFAULT) for a in kept]
        return updated_node.with_changes(names=kept)


class PruneUnusedDefs(cst.CSTTransformer):
    METADATA_DEPENDENCIES = (ParentNodeProvider,)

    def __init__(
        self,
        keep: set[str],
        prune_methods: bool = False,
        method_keep: Mapping[str, set[str]] | None = None,
        notes: list[str] | None = None,
        used: set[str] | None = None,
        prune_assignments: bool = True,
    ) -> None:
        self.keep = keep
        self.prune_methods = prune_methods
        self.method_keep = dict(method_keep or {})
        self.notes = notes if notes is not None else []
        self.removed: list[str] = []
        self.used = set(used or ())
        self.prune_assignments = prune_assignments

    def leave_SimpleStatementLine(
        self, original_node: cst.SimpleStatementLine, updated_node: cst.SimpleStatementLine
    ) -> cst.SimpleStatementLine | cst.RemovalSentinel:
        if not self.prune_assignments or not self._is_top_level(original_node):
            return updated_node
        if len(updated_node.body) != 1:
            return updated_node
        small = updated_node.body[0]
        value: cst.BaseExpression | None = None
        targets: Sequence[cst.BaseExpression] = ()
        if isinstance(small, cst.Assign):
            targets = [t.target for t in small.targets]
            value = small.value
        elif isinstance(small, cst.AnnAssign):
            targets, value = [small.target], small.value
        else:
            return updated_node
        names = [t.value for t in targets if isinstance(t, cst.Name)]
        if len(names) != len(targets) or not names:
            return updated_node
        if any(name.startswith("__") and name.endswith("__") for name in names):
            return updated_node
        if any(name in self.used for name in names):
            return updated_node
        if value is not None and contains_node_types(value, (cst.Call, cst.Await, cst.Yield)):
            return updated_node
        for name in names:
            self.removed.append(name)
            self.notes.append(f"removed unused assignment '{name}'")
        return cst.RemovalSentinel.REMOVE

    def _is_top_level(self, node: cst.CSTNode) -> bool:
        return isinstance(self.get_metadata(ParentNodeProvider, node), cst.Module)

    def leave_FunctionDef(
        self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef
    ) -> cst.FunctionDef | cst.RemovalSentinel:
        if self._is_top_level(original_node) and original_node.name.value not in self.keep:
            self.removed.append(original_node.name.value)
            self.notes.append(f"removed unused def '{original_node.name.value}'")
            return cst.RemovalSentinel.REMOVE
        return updated_node

    def leave_ClassDef(
        self, original_node: cst.ClassDef, updated_node: cst.ClassDef
    ) -> cst.ClassDef | cst.RemovalSentinel:
        name = original_node.name.value
        if not self._is_top_level(original_node):
            return updated_node
        if name not in self.keep:
            self.removed.append(name)
            self.notes.append(f"removed unused class '{name}'")
            return cst.RemovalSentinel.REMOVE
        if self.prune_methods and name in self.method_keep and isinstance(updated_node.body, cst.IndentedBlock):
            allowed = self.method_keep[name]
            body: list[cst.BaseStatement] = []
            dropped: list[str] = []
            for stmt in updated_node.body.body:
                if isinstance(stmt, cst.FunctionDef) and stmt.name.value not in allowed:
                    dropped.append(stmt.name.value)
                    continue
                body.append(stmt)
            if not body or not dropped:
                return updated_node
            for method in dropped:
                self.notes.append(f"removed unused method '{name}.{method}'")
                self.removed.append(f"{name}.{method}")
            return updated_node.with_changes(body=updated_node.body.with_changes(body=body))
        return updated_node


class TidyModule(cst.CSTTransformer):
    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        body = list(updated_node.body)
        if body:
            first = body[0]
            leading = getattr(first, "leading_lines", None)
            if leading:
                kept = [line for line in leading if line.comment is not None]
                if len(kept) != len(leading):
                    body[0] = first.with_changes(leading_lines=kept)
        footer = [line for line in updated_node.footer if line.comment is not None]
        if body == list(updated_node.body) and footer == list(updated_node.footer):
            return updated_node
        return updated_node.with_changes(body=body, footer=footer)


class CodeGenerator:
    layout = "flat"

    def __init__(
        self,
        target_dir: str | Path,
        parser: Parser,
        module_mapper: Mapping[str, str] | None = None,
        custom_rewriter: Mapping[str, Hook] | None = None,
        class_merge_level: int | None = None,
        layout: str | None = None,
        emit_init: bool | None = None,
        header: str = CODEGEN_PREFIX,
        validate: bool = True,
        prune_unused_imports: bool = True,
        prune_external_imports: bool = True,
        drop_empty_modules: bool = False,
        format_with: str | None = None,
    ) -> None:
        self.parser = parser
        self.parsers = parser.get_parsers()
        self.target_dir = str(Path(target_dir))
        self.module_mapper = dict(module_mapper or {})
        self.custom_rewriter = dict(custom_rewriter or {})
        self.merge_level = class_merge_level
        self.layout = layout or self.layout
        self.header = header
        self.validate = validate
        self.prune_unused_imports = prune_unused_imports
        self.prune_external_imports = prune_external_imports
        self.drop_empty_modules = drop_empty_modules
        self.format_with = format_with
        self.used_modules: set[str] = set()
        if self.__class__.__name__ == "FileLevelCodeGenerator" and class_merge_level:
            msg = "File level code slim does not support class merging."
            raise ValueError(msg)
        self.outputs: dict[str, Path] = {}
        self.module_names: dict[str, str] = {}
        self.dotted_to_output: dict[str, str] = {}
        self.reports: dict[str, FileReport] = {}
        self.stats: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self.notes: list[str] = []
        self.emit_init = (self.layout == "mirror") if emit_init is None else emit_init
        self.origin_root: Path | None = getattr(parser, "origin_root", None)
        self._plan_layout()

    def _plan_layout(self) -> None:
        files = list(self.parsers)
        if self.layout == "mirror":
            root = self.origin_root
            if root is None:
                roots = sorted({package_root(f) for f in files}, key=lambda p: len(p.parts))
                root = roots[0] if roots else common_root(files)
            for file in files:
                path = Path(file)
                try:
                    rel = path.relative_to(root)
                except ValueError:
                    rel = Path(path.name)
                self.outputs[file] = Path(self.target_dir) / rel
                self.module_names[file] = dotted_module_name(file)
        else:
            stems: dict[str, list[str]] = defaultdict(list)
            for file in files:
                stems[Path(file).stem].append(file)
            for file in files:
                name = Path(file).name
                if name == "__init__.py" and not self.emit_init:
                    continue
                stem = Path(file).stem
                if len(stems[stem]) > 1:
                    stem = f"{Path(file).parent.name}_{stem}"
                if name == "__init__.py":
                    stem = f"{Path(file).parent.name}__init__"
                stem = self.module_mapper.get(dotted_module_name(file), self.module_mapper.get(stem, stem))
                self.outputs[file] = Path(self.target_dir) / f"{stem}.py"
                self.module_names[file] = stem
        for file, module_name in self.module_names.items():
            self.dotted_to_output[dotted_module_name(file)] = module_name
        self._reexports: dict[str, dict[str, str]] = {}
        for file, file_parser in self.parsers.items():
            if Path(file).name != "__init__.py" or file in self.outputs:
                continue
            table: dict[str, str] = {}
            for record in file_parser.imports.values():
                if record.is_target and record.file_path and record.file_path in self.module_names:
                    table[record.name] = self.module_names[record.file_path]
            self._reexports[dotted_module_name(file)] = table

    def reexport(self, dotted: str) -> dict[str, str]:
        return self._reexports.get(dotted, {})

    def output_module_for_dotted(self, dotted: str) -> str | None:
        if dotted in self.module_mapper:
            return self.module_mapper[dotted]
        return self.dotted_to_output.get(dotted)

    def file_of_dotted(self, dotted: str) -> str | None:
        for file in self.parsers:
            if dotted_module_name(file) == dotted:
                return file
        return None

    def output_path_of(self, file: str) -> Path | None:
        return self.outputs.get(file)

    max_iterations = 8

    def generate(self) -> dict[str, Any]:
        makedirs(self.target_dir)
        modules: OrderedDict[str, cst.Module] = OrderedDict()
        with cd(self.target_dir):
            for file, file_parser in self.parsers.items():
                modules[file] = self.transform(file, file_parser.module)
            for file in self.parsers:
                if file not in self.outputs:
                    self.notes.append(f"skipped {Path(file).name} (not emitted in '{self.layout}' layout)")
            for _ in range(self.max_iterations):
                self.after_transform(modules)
                changed = False
                for file, module in modules.items():
                    pruned = self.finalize(file, module)
                    if pruned.code != module.code:
                        modules[file] = pruned
                        changed = True
                if not changed:
                    break
            for file, module in modules.items():
                out_path = self.outputs.get(file)
                if out_path is None:
                    continue
                if self.drop_empty_modules and not module.body and file not in self.used_modules:
                    self.notes.append(f"dropped {Path(file).name}: nothing left to emit")
                    continue
                self.write(out_path, self.stamp(module), file)
        return self.report()

    def transform(self, file: str, module: cst.Module) -> cst.Module:
        module = self.rewrite_imports(file, module)
        if self.custom_rewriter:
            module = MetadataWrapper(module).visit(Rewriter(self.custom_rewriter))
        return module

    def rewrite_imports(self, file: str, module: cst.Module) -> cst.Module:
        if self.layout == "mirror":
            module = module.visit(RelativizeImports(file, self))
            return module.visit(MergeImportStatements())
        flattener = FlattenImports(file, self)
        module = MetadataWrapper(module).visit(flattener)
        self._add_notes(file, flattener.notes)
        return module.visit(MergeImportStatements())

    def after_transform(self, modules: Mapping[str, cst.Module]) -> None:
        for file, module in modules.items():
            self.reports[file] = scan_module(module)

    def finalize(self, file: str, module: cst.Module) -> cst.Module:
        return module

    def stamp(self, module: cst.Module) -> cst.Module:
        return add_codegen_header(module, self.header) if self.header else module

    def write(self, out_path: str | Path, module: cst.Module, source_file: str) -> None:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if self.validate:
            validate_module(module, source_file)
        out_path.write_text(module.code, encoding="utf-8")
        self.format(out_path)
        original = Path(source_file).read_text(encoding="utf-8") if Path(source_file).is_file() else ""
        stat = self.stats.setdefault(source_file, {})
        stat.update({
            "output": str(out_path),
            "module": self.module_names.get(source_file, out_path.stem),
            "in_lines": len(original.splitlines()),
            "out_lines": len(module.code.splitlines()),
            "notes": [n for n in self.notes if Path(source_file).name in n],
        })

    def _add_notes(self, file: str, notes: Sequence[str]) -> None:
        for note in notes:
            line = f"[{Path(file).name}] {note}"
            if line not in self.notes:
                self.notes.append(line)

    def _generate_from_str(self, filename: str | Path, contents: Sequence[str] | None = None) -> None:
        filename = Path(filename)
        filename.parent.mkdir(parents=True, exist_ok=True)
        with open(filename, "w", encoding="utf-8") as handle:
            handle.write(self.header + "\n" if self.header else "")
            handle.writelines(contents or [])

    def _generate_from_cst(self, filename: str | Path, module: cst.Module) -> None:
        self.write(filename, self.stamp(module), str(filename))

    def generate_init(self, target_path: str | Path, force: bool = False) -> None:
        target_path = Path(target_path)
        if not force and is_file_exist(target_path, "__init__.py"):
            msg = "__init__.py exists!"
            raise RuntimeError(msg)
        self._generate_from_str(target_path / "__init__.py")

    def copy_file(self, source_file: str | Path, target_dir: str | Path, force: bool = False) -> None:
        source_file, target_dir = Path(source_file), Path(target_dir)
        if not force and is_file_exist(target_dir, source_file.name):
            msg = f"{source_file} exists!"
            raise RuntimeError(msg)
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy(str(source_file), str(target_dir))

    def makedirs(self, path: str | Path) -> str:
        return makedirs(path)

    def format(self, file_path: str | Path, command: str | None = None) -> None:
        import subprocess

        command = command or self.format_with
        if not command:
            return
        parts = command.split()
        executable = shutil.which(parts[0])
        if executable is None:
            note = f"formatter '{parts[0]}' is not installed; {Path(file_path).name} not formatted"
            if note not in self.notes:
                self.notes.append(note)
            return
        try:
            proc = subprocess.run([executable, *parts[1:], str(file_path)], capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.SubprocessError) as exc:
            self.notes.append(f"formatter failed on {Path(file_path).name}: {exc}")
            return
        if proc.returncode not in (0, 1):
            self.notes.append(
                f"formatter failed on {Path(file_path).name}: {(proc.stderr or proc.stdout).strip()[:200]}"
            )

    def report(self) -> dict[str, Any]:
        written = OrderedDict((f, s) for f, s in self.stats.items() if "in_lines" in s)
        dropped = [f for f, s in self.stats.items() if "in_lines" not in s]
        total_in = sum(len(Path(f).read_text(encoding="utf-8").splitlines()) for f in self.parsers if Path(f).is_file())
        total_out = sum(s["out_lines"] for s in written.values())
        summary = {
            "target_dir": self.target_dir,
            "layout": self.layout,
            "mode": type(self).__name__,
            "files_in": len(self.parsers),
            "files_out": len(written),
            "files_dropped": len(dropped),
            "lines_in": total_in,
            "lines_out": total_out,
            "saved": total_in - total_out,
            "per_file": written,
            "dropped": dropped,
            "notes": self.notes,
        }
        self.summary = summary
        return summary

    def format_report(self, summary: dict[str, Any] | None = None) -> str:
        summary = summary or getattr(self, "summary", self.report())
        dropped = summary.get("files_dropped", 0)
        lines = [
            f"{summary['mode']} -> {summary['target_dir']} (layout={summary['layout']})",
            f"files: {summary['files_in']} traced, {summary['files_out']} written"
            + (f", {dropped} dropped" if dropped else "")
            + f"   lines: {summary['lines_in']} -> {summary['lines_out']} "
            f"({-summary['saved']:+d} lines)",
        ]
        for file, stat in summary["per_file"].items():
            extra = ""
            if stat.get("merged"):
                extra = f"   merged: {', '.join(stat['merged'])}"
            if stat.get("removed"):
                extra += f"   removed: {', '.join(stat['removed'])}"
            try:
                written = str(Path(stat["output"]).relative_to(summary["target_dir"]))
            except ValueError:
                written = stat["output"]
            lines.append(
                f"  {Path(file).name:<22} {stat['in_lines']:>4} -> {stat['out_lines']:>4} lines   -> {written}{extra}"
            )
        return "\n".join(lines)


class FileLevelCodeGenerator(CodeGenerator):
    layout = "flat"


class SegmentCodeGenerator(CodeGenerator):
    layout = "flat"

    def __init__(
        self,
        *args: Any,
        prune_methods: bool = False,
        prune_decorated: bool = False,
        inline_level: int = InLine.Never,
        inline_cross_file: bool = True,
        prune_entry: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.prune_methods = prune_methods
        self.prune_decorated = prune_decorated
        self.inline_level = inline_level
        self.prune_entry = prune_entry
        self.drop_empty_modules = kwargs.get("drop_empty_modules", True)
        self.plans: dict[str, list[MergePlan]] = {}
        self.provided: dict[str, set[str]] = {}
        self.roots: dict[str, set[str]] = {}
        self.keep: dict[str, set[str]] = {}
        self.method_keep: dict[str, dict[str, set[str]]] = {}
        self.inlined: dict[str, list[str]] = {}
        self.externally_imported: dict[str, set[str]] = defaultdict(set)
        self.used_modules: set[str] = set()
        self.inliner = InLine(self.parser, level=inline_level, cross_file=inline_cross_file)
        if self.inliner.notes:
            self._add_notes("<inline>", self.inliner.notes)
        if self.merge_level:
            for file_parser in self.parsers.values():
                file_parser.get_target_merge_class()
            self._plan_merges()

    def _plan_merges(self) -> None:
        assert self.merge_level is not None
        for file, file_parser in self.parsers.items():
            mergeable = file_parser.get_target_merge_class()
            provided = self.provided.setdefault(file, set())
            for class_name in mergeable:
                merger = ClassMerging(self.parser, file, class_name, level=self.merge_level, provided=provided)
                plan = merger.plan()
                if plan is None:
                    continue
                provided |= plan.provided_names
                self.plans.setdefault(file, []).append(plan)
                self._add_notes(file, plan.notes)

    def transform(self, file: str, module: cst.Module) -> cst.Module:
        for plan in self.plans.get(file, []):
            module = MetadataWrapper(module).visit(ClassMergeTransformer(plan))
        if self.inline_level:
            module, plan = self.inliner.inline(file, module)
            self._add_notes(file, plan.notes)
            self.inlined[file] = plan.inlined
        return super().transform(file, module)

    def after_transform(self, modules: Mapping[str, cst.Module]) -> None:
        super().after_transform(modules)
        self.externally_imported = defaultdict(set)
        self.used_modules = set()
        for file, report in self.reports.items():
            for bound, (node, module_name, level) in report.imports.items():
                target = self._resolve_import(file, module_name, level, bound)
                if target is None:
                    continue
                self.used_modules.add(target)
                if isinstance(node, cst.ImportFrom) and not isinstance(node.names, cst.ImportStar):
                    for alias in node.names:
                        source = chain_name(alias.name)
                        if source:
                            self.externally_imported[target].add(source.split(".")[-1])
                else:
                    self.externally_imported[target] |= self.parser.public_names(target)

    def _resolve_import(self, file: str, module_name: str | None, level: int, bound: str) -> str | None:
        candidates = []
        if module_name:
            candidates.append(module_name)
            candidates.append(resolve_dotted(file, level, module_name))
        if level and not module_name:
            candidates.append(resolve_dotted(file, level, None) + "." + bound)
        for candidate in candidates:
            if not candidate:
                continue
            for other in self.parsers:
                if self.module_names.get(other) == candidate or dotted_module_name(other) == candidate:
                    return other
        return None

    def removal_for(self, file: str) -> UnusedRemoval:
        return UnusedRemoval(
            externally_used=self.externally_imported.get(file, set()),
            attribute_names=self.parser.attribute_names(),
            is_entry=file in self.parser.entry_files,
            is_init=Path(file).name == "__init__.py",
            prune_methods=self.prune_methods,
            prune_decorated=self.prune_decorated,
            prune_unused_imports=self.prune_unused_imports,
            prune_external_imports=self.prune_external_imports,
            local_modules=set(self.dotted_to_output),
            owner_file=file,
            prune_entry=self.prune_entry,
        )

    def finalize(self, file: str, module: cst.Module) -> cst.Module:
        result = self.removal_for(file).remove(module, self.reports[file])
        self.reports[file] = result.report
        self.roots[file] = result.roots
        self.keep[file] = result.keep
        self.method_keep[file] = result.method_keep
        self._add_notes(file, result.notes)
        stat = self.stats.setdefault(file, {})
        stat["removed"] = list(OrderedDict.fromkeys([*stat.get("removed", []), *result.removed]))
        stat["kept"] = sorted(name for name in result.keep if name in result.report.defs)
        stat["merged"] = [
            f"{p.chain[0].name}<={'<-'.join(c.name for c in p.chain[1:])}" for p in self.plans.get(file, [])
        ]
        stat["inlined"] = self.inlined.get(file, [])
        return result.module


class AutoSlim:
    FileLevel = FileLevelCodeGenerator
    SegmentLevel = SegmentCodeGenerator
    File = FileEntry
    String = StringEntry
    Segment = SegmentEntry
    Class = ClassEntry
    Eliminate = ClassMerging.Eliminate
    KeepOne = ClassMerging.KeepOne
    Never = InLine.Never
    Single = InLine.Single
    Always = InLine.Always
    Removal = UnusedRemoval
    Inliner = InLine

    def __init__(self, entries: Any, target_dir: str | Path, refactor_info: Mapping[str, str] | None = None) -> None:
        self.entries = entries
        self.target_dir = str(target_dir)
        self._refactor_info: dict[str, str] = dict(refactor_info or {})
        self._mode: type[CodeGenerator] = AutoSlim.FileLevel
        self._merge_class: int | None = None
        self._entry_type: type[Entry] = FileEntry
        self._endpoints: EndPoint | Sequence[EndPoint] | None = None
        self._custom_rewriter: dict[str, Hook] = {}
        self._options: dict[str, Any] = {}
        self.parser: Parser | None = None
        self.codegen: CodeGenerator | None = None
        self.summary: dict[str, Any] | None = None

    def mode(self, mode: type[CodeGenerator]) -> AutoSlim:
        self._mode = mode
        return self

    def merge_class(self, merge_level: int | None) -> AutoSlim:
        self._merge_class = merge_level
        return self

    def entry_type(self, entry_type: type[Entry]) -> AutoSlim:
        self._entry_type = entry_type
        return self

    def endpoints(self, endpoints: EndPoint | Sequence[EndPoint]) -> AutoSlim:
        self._endpoints = endpoints
        return self

    def layout(self, layout: str) -> AutoSlim:
        self._options["layout"] = layout
        return self

    def module_mapper(self, mapper: Mapping[str, str]) -> AutoSlim:
        self._refactor_info.update(mapper)
        return self

    def custom_rewriter(self, rewriter: Mapping[str, Hook]) -> AutoSlim:
        self._custom_rewriter.update(rewriter)
        return self

    def prune_methods(self, flag: bool = True) -> AutoSlim:
        self._options["prune_methods"] = flag
        return self

    def prune_entry(self, flag: bool = True) -> AutoSlim:
        self._options["prune_entry"] = flag
        return self

    def prune_decorated(self, flag: bool = True) -> AutoSlim:
        self._options["prune_decorated"] = flag
        return self

    def inline(self, level: int | None = None) -> AutoSlim:
        self._options["inline_level"] = InLine.Single if level is None else level
        return self

    def formatter(self, command: str | None) -> AutoSlim:
        self._options["format_with"] = command
        return self

    def options(self, **kwargs: Any) -> AutoSlim:
        self._options.update(kwargs)
        return self

    def generate(self) -> AutoSlim:
        import inspect

        entry = self.entries if isinstance(self.entries, Entry) else self._entry_type.build(self.entries)
        self.parser = Parser(entry, endpoints=self._endpoints)
        kwargs = dict(self._options)
        kwargs.update(
            module_mapper=self._refactor_info or None,
            custom_rewriter=self._custom_rewriter or None,
            class_merge_level=self._merge_class,
        )
        signature = inspect.signature(self._mode.__init__)
        accepts_anything = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values())
        allowed = set(kwargs) if accepts_anything else set(signature.parameters)
        ignored = [k for k in kwargs if k not in allowed]
        for key in ignored:
            kwargs.pop(key)
            self._warn(f"option '{key}' ignored by {self._mode.__name__}")
        self.codegen = self._mode(self.target_dir, self.parser, **kwargs)
        self.summary = self.codegen.generate()
        return self

    @staticmethod
    def _warn(message: str) -> None:
        print(f"[autoslim] {message}", file=sys.stderr)

    def report(self, notes: bool = False) -> str:
        if self.codegen is None:
            return "AutoSlim has not run yet -- call .generate() first."
        text = self.codegen.format_report(self.summary)
        unique = list(OrderedDict.fromkeys(self.codegen.notes))
        if notes and unique:
            text += "\nnotes:\n" + "\n".join(f"  - {n}" for n in unique)
        return text

    def print_report(self, notes: bool = False) -> AutoSlim:
        print(self.report(notes=notes))
        return self

    def __repr__(self) -> str:
        return (
            f"AutoSlim(entries={self.entries!r}, target_dir={self.target_dir!r}, "
            f"mode={self._mode.__name__}, merge={self._merge_class})"
        )


DEMO_PACKAGE: OrderedDict[str, str] = OrderedDict([
    (
        "demo_pkg/__init__.py",
        '''
        """Demo package used by `python autoslim.py demo`."""
        from .models import ResNet, make_resnet
        from .utils import get_logger

        __all__ = ["ResNet", "make_resnet", "get_logger"]
    ''',
    ),
    (
        "demo_pkg/utils.py",
        '''
        import math
        import json

        PI = 3.14159
        UNUSED_LIMIT = 0.5


        def get_logger(name="demo"):
            return "[{}]".format(name)


        def to_tuple(value, n=2):
            """Only used by BaseModel.dead_helper -- which is never called."""
            if isinstance(value, (list, tuple)):
                return tuple(value[:n])
            return (value,) * n


        def scale_by(value, factor):
            return round(value * factor * math.sqrt(PI), 4)


        def never_used_util():
            return json.dumps({"dead": True})


        class Config:
            def __init__(self, depth):
                self.depth = depth

            def describe(self):
                return "Config(depth={})".format(self.depth)


        class UnusedConfig:
            def __init__(self):
                self.nothing = None
    ''',
    ),
    (
        "demo_pkg/base.py",
        '''
        from .utils import get_logger, to_tuple

        KIND = "base"


        class BaseModel:
            """Shared behaviour of every demo model."""

            kind = KIND

            def __init__(self, depth):
                self.depth = depth
                self.log = get_logger(self.__class__.__name__)

            def forward(self, x):
                return x

            def summary(self):
                return "{}(depth={}, kind={})".format(self.log, self.depth, self.kind)

            def dead_helper(self):
                return to_tuple(self.depth)

            @property
            def name(self):
                return "base-model"
    ''',
    ),
    (
        "demo_pkg/mid.py",
        '''
        from .base import BaseModel
        from .utils import scale_by


        class MidModel(BaseModel):
            """Adds one scaling stage on top of BaseModel."""

            stage = "mid"

            def __init__(self, depth, factor=2.0):
                super().__init__(depth)
                self.factor = factor

            def forward(self, x):
                return scale_by(super().forward(x), self.factor)

            def describe(self):
                return self.summary() + "/" + self.stage
    ''',
    ),
    (
        "demo_pkg/models.py",
        """
        from .mid import MidModel
        from .utils import get_logger


        class ResNet(MidModel):
            def __init__(self, depth=4, factor=1.0):
                super().__init__(depth, factor)
                self.blocks = depth

            def forward(self, x):
                return super().forward(x) + self.blocks

            def never_called(self):
                return get_logger("dead")


        class VGG(MidModel):
            def forward(self, x):
                return x


        def make_resnet(depth=4, factor=3.0):
            return ResNet(depth, factor)


        def dead_helper():
            return VGG()
    """,
    ),
    (
        "demo_pkg/run.py",
        """
        from .models import ResNet, make_resnet
        from .utils import Config


        def main():
            model = make_resnet(depth=4, factor=2.0)
            print(model.forward(10))
            print(model.summary())
            print(model.name)
            print(model.describe())
            print(Config(3).describe())
            print(ResNet(2).forward(5))


        if __name__ == "__main__":
            raise SystemExit(main())
    """,
    ),
])


def _indent(text: str, prefix: str = "  | ") -> str:
    return "".join(prefix + line + "\n" for line in text.rstrip("\n").split("\n"))


def write_demo_package(root: str | Path) -> Path:
    root = Path(root)
    for name, source in DEMO_PACKAGE.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source).lstrip("\n"), encoding="utf-8")
    return root / "demo_pkg" / "run.py"


def _run_python(cwd: Path, args: Sequence[str]) -> str:
    import subprocess

    proc = subprocess.run([sys.executable, *args], cwd=str(cwd), capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        msg = f"`{' '.join(args)}` failed in {cwd}:\n{proc.stdout}\n{proc.stderr}"
        raise RuntimeError(msg)
    return proc.stdout


def run_demo(workdir: str | Path | None = None, verbose: bool = True) -> dict[str, Any]:
    import tempfile

    tmp = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="autoslim-demo-"))
    tmp.mkdir(parents=True, exist_ok=True)
    src_root = tmp / "src"
    entry = write_demo_package(src_root)

    def say(*args: Any) -> None:
        if verbose:
            print(*args)

    say("=" * 78)
    say("AutoSlim demo -- source package")
    say("=" * 78)
    for name, source in DEMO_PACKAGE.items():
        lines = len(textwrap.dedent(source).strip().splitlines())
        say(f"  {name:<26} {lines:>4} lines")
    expected = _run_python(src_root, ["-m", "demo_pkg.run"])
    say("\noriginal program output:")
    say(_indent(expected))
    results: dict[str, Any] = {"workdir": str(tmp), "expected": expected}
    file_level_dir = tmp / "out_filelevel"
    file_level = AutoSlim(str(entry), file_level_dir).mode(AutoSlim.FileLevel).layout("flat").generate()
    say("\n" + "=" * 78)
    say("1) FileLevelCodeGenerator -- copy every traced file, flatten local imports")
    say("=" * 78)
    say(file_level.report(notes=True))
    got = _run_python(file_level_dir, ["run.py"])
    assert got == expected, f"file level output differs:\n{got}\n!=\n{expected}"
    say("\nruntime check: `python run.py` in the generated folder -> identical output [OK]")
    say("\ngenerated models.py:")
    say(_indent((file_level_dir / "models.py").read_text()))
    results["file_level"] = file_level.summary
    segment_dir = tmp / "out_segment"
    segment = (
        AutoSlim(str(entry), segment_dir)
        .mode(AutoSlim.SegmentLevel)
        .merge_class(AutoSlim.Eliminate)
        .prune_methods(True)
        .layout("flat")
        .generate()
    )
    say("\n" + "=" * 78)
    say("2) SegmentCodeGenerator -- merge the inheritance chain, drop dead code")
    say("=" * 78)
    say(segment.report(notes=True))
    got = _run_python(segment_dir, ["run.py"])
    assert got == expected, f"segment level output differs:\n{got}\n!=\n{expected}"
    say("\nruntime check: `python run.py` in the generated folder -> identical output [OK]")
    say("\ngenerated models.py (ResNet absorbed MidModel + BaseModel):")
    say(_indent((segment_dir / "models.py").read_text()))
    for name in ("base.py", "mid.py", "utils.py"):
        say(f"\ngenerated {name}:")
        generated = segment_dir / name
        say(
            _indent(generated.read_text())
            if generated.is_file()
            else "  | <not emitted -- everything was inlined into models.py>"
        )
    results["segment"] = segment.summary
    results["ok"] = True
    say("\n" + "=" * 78)
    assert segment.summary is not None
    total_in = segment.summary["lines_in"]
    total_out = segment.summary["lines_out"]
    say(
        f"segment level slimming: {total_in} -> {total_out} lines "
        f"({100 * (total_in - total_out) // max(total_in, 1)}% smaller), behaviour unchanged"
    )
    say(f"everything is in: {tmp}")
    say("=" * 78)
    return results


def _shared_options(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "entries",
        nargs="*",
        default=["."],
        metavar="ENTRY",
        help="entry python file(s) or module sources (directories are scanned recursively for *.py; "
        "default: current directory)",
    )
    sub.add_argument(
        "-m",
        "--mode",
        choices=["file", "segment"],
        default="segment",
        help="file = copy + flatten imports, segment = also slim (default)",
    )
    sub.add_argument(
        "-M",
        "--merge",
        choices=["none", "eliminate", "keepone"],
        default="none",
        help="inline inheritance chains into the leaf class",
    )
    sub.add_argument(
        "-l",
        "--layout",
        choices=["flat", "mirror"],
        default="flat",
        help="flat = one directory (default), mirror = keep the package tree",
    )
    sub.add_argument(
        "-i",
        "--inline",
        choices=["never", "single", "always"],
        default="never",
        help="fold one-line functions into their call sites",
    )
    sub.add_argument("-p", "--prune-methods", action="store_true", help="also drop methods nothing can reach")
    sub.add_argument(
        "-P", "--prune-decorated", action="store_true", help="drop unused defs even when decorated (unsafe)"
    )
    sub.add_argument(
        "-r", "--prune-entry", action="store_true", help="slim the entry file itself too (by default it is kept whole)"
    )
    sub.add_argument("-k", "--keep-unused-imports", action="store_true", help="do not drop imports that became unused")
    sub.add_argument(
        "-K", "--keep-external-imports", action="store_true", help="only drop unused imports of traced local modules"
    )
    sub.add_argument("-e", "--keep-empty", action="store_true", help="write modules that ended up empty")
    sub.add_argument(
        "-E", "--emit-init", action="store_true", help="also emit __init__.py files (default: only in mirror layout)"
    )
    sub.add_argument(
        "-a", "--map", action="append", default=[], metavar="OLD=NEW", help="rename a generated module (repeatable)"
    )
    sub.add_argument(
        "--header", default=CODEGEN_PREFIX, metavar="TEXT", help="comment written on top of generated files"
    )
    sub.add_argument("-n", "--no-header", action="store_true", help="write no header comment")
    sub.add_argument(
        "-f",
        "--format-with",
        default=None,
        metavar="CMD",
        help='run a formatter over the output, e.g. "black" or "ruff format"',
    )
    sub.add_argument(
        "-N",
        "--entry-type",
        choices=["file", "string"],
        default="file",
        help="treat ENTRY as a file path (default) or as python source",
    )
    sub.add_argument(
        "-R",
        "--resolve-installed",
        action="store_true",
        help="fall back to importlib for imports that are not on disk (executes third party code)",
    )
    sub.add_argument(
        "-d",
        "--endpoint",
        choices=["local", "builtin", "local+builtin"],
        default="local",
        help="which imports are worth tracing",
    )


def _collect_entry_files(paths) -> list:
    """Expand directory entries recursively to *.py files; keep explicit files and source strings as-is."""
    out = []
    seen = set()
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            cands = sorted(
                q for q in _scandir_glob(p, "*.py", recursive=True) if q.is_file() and "__pycache__" not in q.parts
            )
        elif p.is_file():
            cands = [p]
        else:
            cands = []
        if not cands:
            out.append(raw)
            continue
        for q in cands:
            resolved = str(q.resolve())
            if resolved not in seen:
                seen.add(resolved)
                out.append(resolved)
    return out


def _build_entry(args: argparse.Namespace) -> Entry:
    if getattr(args, "entry_type", "file") == "string":
        return StringEntry([
            (f"entry_{i}.py", Path(e).read_text() if Path(e).is_file() else e) for i, e in enumerate(args.entries)
        ])
    entries = _collect_entry_files(args.entries)
    missing = [e for e in entries if not Path(e).is_file()]
    if missing:
        msg = f"no such entry file(s): {', '.join(missing)}"
        raise SystemExit(msg)
    return FileEntry(entries)


def _endpoints_for(args: argparse.Namespace, entry: Entry) -> list[EndPoint]:
    root = entry.origin_root or common_root([package_root(f) for f in entry.get_cache()])
    if args.endpoint == "builtin":
        return [BuiltinEndPoint()]
    if args.endpoint == "local+builtin":
        return [LocalEndPoint(root), BuiltinEndPoint()]
    return [LocalEndPoint(root)]


def _generator_for(args: argparse.Namespace, out: str | Path, parser: Parser) -> CodeGenerator:
    mapper: dict[str, str] = {}
    for item in getattr(args, "map", []):
        if "=" not in item:
            msg = f"--map expects OLD=NEW, got {item!r}"
            raise SystemExit(msg)
        old, new = item.split("=", 1)
        mapper[old.strip()] = new.strip()
    mode = FileLevelCodeGenerator if args.mode == "file" else SegmentCodeGenerator
    merge = {"none": None, "eliminate": ClassMerging.Eliminate, "keepone": ClassMerging.KeepOne}[args.merge]
    if merge and mode is FileLevelCodeGenerator:
        msg = "--merge needs --mode segment"
        raise SystemExit(msg)
    inline = {"never": InLine.Never, "single": InLine.Single, "always": InLine.Always}[args.inline]
    kwargs: dict[str, Any] = {
        "layout": args.layout,
        "emit_init": True if args.emit_init else None,
        "module_mapper": mapper or None,
        "header": "" if args.no_header else args.header,
        "format_with": args.format_with,
        "prune_unused_imports": not args.keep_unused_imports,
        "prune_external_imports": not args.keep_external_imports,
        "drop_empty_modules": not args.keep_empty,
    }
    if mode is SegmentCodeGenerator:
        kwargs.update(
            prune_methods=args.prune_methods,
            prune_decorated=args.prune_decorated,
            prune_entry=args.prune_entry,
            inline_level=inline,
        )
    elif inline:
        msg = "--inline needs --mode segment"
        raise SystemExit(msg)
    return mode(str(out), parser, class_merge_level=merge, **kwargs)


def cmd_slim(args: argparse.Namespace) -> int:
    entry = _build_entry(args)
    parser = Parser(entry, endpoints=_endpoints_for(args, entry), resolve_installed_modules=args.resolve_installed)
    codegen = _generator_for(args, args.out, parser)
    summary = codegen.generate()
    if args.json:
        payload = {key: value for key, value in summary.items() if key != "notes"}
        payload["notes"] = list(OrderedDict.fromkeys(codegen.notes))
        print(json.dumps(payload, indent=2, default=str))
    elif not args.quiet:
        print(codegen.format_report(summary))
        if args.notes:
            for note in OrderedDict.fromkeys(codegen.notes):
                print(f"  - {note}")
    if args.dry_run:
        for path in summary["per_file"].values():
            Path(path["output"]).unlink(missing_ok=True)
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    entry = _build_entry(args)
    parser = Parser(entry, endpoints=_endpoints_for(args, entry), resolve_installed_modules=args.resolve_installed)
    if args.json:
        payload = {
            "entries": parser.entry_files,
            "endpoints": repr(parser.endpoints),
            "files": [
                {
                    "file": file,
                    "module": dotted_module_name(file),
                    "imports": {
                        name: {"module": r.dotted_module or r.module_name, "level": r.level, "traced": r.is_target}
                        for name, r in fp.imports.items()
                    },
                    "defs": list(fp.defs),
                    "classes": {name: r.bases or [] for name, r in fp.classes.items()},
                    "methods": {name: list(table) for name, table in fp.methods.items()},
                    "calls": list(fp.calls),
                    "all": fp.all_names,
                }
                for file, fp in parser.get_parsers().items()
            ],
            "relations": {Path(f).name: [Path(t).name for t in targets] for f, targets in parser.relations.items()},
        }
        print(json.dumps(payload, indent=2, default=str))
    else:
        print(parser.info())
    return 0


def cmd_graph(args: argparse.Namespace) -> int:
    entry = _build_entry(args)
    parser = Parser(entry, endpoints=_endpoints_for(args, entry))
    nodes = {file: dotted_module_name(file) for file in parser.files}
    if args.dot:
        lines = ["digraph autoslim {", "  rankdir=LR; node [shape=box, style=rounded];"]
        for file, name in nodes.items():
            entry_point = file in parser.entry_files
            lines.append(
                f'  "{name}" [label="{name}"'
                + (', style="rounded,filled", fillcolor="#ffe9a8"' if entry_point else "")
                + "];"
            )
        for file, targets in parser.relations.items():
            for target in targets:
                lines.append(f'  "{nodes[file]}" -> "{nodes.get(target, target)}";')
        lines.append("}")
        text = "\n".join(lines) + "\n"
        if str(args.dot) == "-":
            print(text)
        else:
            Path(args.dot).write_text(text, encoding="utf-8")
            print(f"wrote {args.dot} ({len(nodes)} modules, {sum(len(t) for t in parser.relations.values())} edges)")
        return 0
    printed: set[str] = set()

    def walk(file: str, depth: int) -> None:
        name = nodes[file]
        marker = "*" if file in parser.entry_files else ""
        shown = file in printed
        suffix = "  (see above)" if shown else ""
        print(f"{'  ' * depth}{name}{marker}{suffix}")
        if shown:
            return
        printed.add(file)
        for target in parser.relations.get(file, []):
            walk(target, depth + 1)

    for file in parser.entry_files:
        if file in nodes:
            walk(file, 0)
    for file in parser.files:
        if file not in printed:
            walk(file, 0)
    print(f"\n{len(nodes)} module(s), * marks an entry point")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    import subprocess

    entry = _build_entry(args)
    parser = Parser(entry, endpoints=_endpoints_for(args, entry))
    out = Path(args.out)
    codegen = _generator_for(args, out, parser)
    summary = codegen.generate()
    if not args.quiet:
        print(codegen.format_report(summary))
    source_root = parser.source_root
    commands = [(source_root, args.cmd), (out, args.cmd_out or args.cmd)]
    results = []
    for cwd, command in commands:
        argv_cmd = shlex.split(command)
        if argv_cmd and argv_cmd[0] in ("python", "python3", sys.executable):
            argv_cmd[0] = sys.executable
        proc = subprocess.run(argv_cmd, cwd=str(cwd), capture_output=True, text=True, timeout=args.timeout)
        results.append((cwd, command, proc))
        if not args.quiet:
            print(f"\n$ (cd {cwd} && {command})  -> exit {proc.returncode}")
            print(textwrap.indent((proc.stdout or proc.stderr).rstrip() or "<no output>", "  | "))
    (_cwd_a, _cmd_a, proc_a), (_cwd_b, _cmd_b, proc_b) = results
    same = (
        proc_a.returncode == proc_b.returncode
        and proc_a.stdout == proc_b.stdout
        and (args.ignore_stderr or proc_a.stderr == proc_b.stderr)
    )
    print("\n" + ("VERIFIED: identical behaviour" if same else "MISMATCH"))
    if not same:
        if proc_a.returncode != proc_b.returncode:
            print(f"  exit codes differ: {proc_a.returncode} vs {proc_b.returncode}")
        if proc_a.stdout != proc_b.stdout:
            print(
                "  --- before ---\n"
                + textwrap.indent(proc_a.stdout.rstrip(), "  ")
                + "\n  --- after ---\n"
                + textwrap.indent(proc_b.stdout.rstrip(), "  ")
            )
        if not args.ignore_stderr and proc_a.stderr != proc_b.stderr:
            print(
                "  --- stderr before ---\n"
                + textwrap.indent(proc_a.stderr.rstrip(), "  ")
                + "\n  --- stderr after ---\n"
                + textwrap.indent(proc_b.stderr.rstrip(), "  ")
            )
    return 0 if same else 1


def cmd_selftest(args: argparse.Namespace) -> int:
    import tempfile

    results: list[tuple[str, bool, str]] = []

    def record(label: str, func: Callable[[], str]) -> None:
        try:
            detail = func() or ""
            results.append((label, True, detail))
        except Exception as exc:
            results.append((label, False, f"{type(exc).__name__}: {exc}"))

    def _demo_check() -> str:
        run_demo(workdir=args.workdir, verbose=not args.quiet)
        return ""

    record("demo (file level + segment level + runtime check)", _demo_check)

    def _inline_check() -> str:
        tmp = Path(tempfile.mkdtemp(prefix="autoslim-selftest-inline-"))
        (tmp / "app.py").write_text("from mathx import area\n\nprint(area(2, 3))\n", encoding="utf-8")
        (tmp / "mathx.py").write_text("import math\n\ndef area(w, h):\n    return w * h * math.pi\n", encoding="utf-8")
        parser = Parser(FileEntry(str(tmp / "app.py")))
        codegen = SegmentCodeGenerator(tmp / "out", parser, inline_level=InLine.Always)
        codegen.generate()
        generated = (tmp / "out" / "app.py").read_text()
        expected = _run_python(tmp, ["app.py"])
        got = _run_python(tmp / "out", ["app.py"])
        shutil.rmtree(tmp, ignore_errors=True)
        if expected != got:
            msg = f"{expected!r} != {got!r}"
            raise AssertionError(msg)
        if "area(" in generated:
            msg = f"area() was not inlined:\n{generated}"
            raise AssertionError(msg)
        return "call site became `2 * 3 * math.pi`"

    record("InLine folds a one-line function into its call site", _inline_check)

    def _segment_check() -> str:
        tmp = Path(tempfile.mkdtemp(prefix="autoslim-selftest-segment-"))
        write_demo_package(tmp / "src")
        entry_file = tmp / "src" / "demo_pkg" / "models.py"
        class_entry = ClassEntry.from_file(entry_file, "ResNet")
        parser = Parser(class_entry)
        codegen = SegmentCodeGenerator(
            tmp / "out", parser, class_merge_level=ClassMerging.Eliminate, prune_methods=True
        )
        summary = codegen.generate()
        generated = Path(summary["per_file"][class_entry.entries[0]]["output"]).read_text()
        shutil.rmtree(tmp, ignore_errors=True)
        if "class ResNet:" not in generated or "_slim_BaseModel___init__" not in generated:
            msg = f"ResNet was not merged:\n{generated}"
            raise AssertionError(msg)
        return f"{summary['files_in']} files traced from one class, {summary['files_out']} written"

    record("ClassEntry lifts one class out of a file and traces its chain", _segment_check)

    def _removal_check() -> str:
        module = parse_source(
            "import os\n\nUSED = 1\nDEAD = 2\n\n\ndef keep():\n"
            "    return USED\n\n\ndef drop():\n    return os.getcwd()\n"
        )
        result = UnusedRemoval(externally_used=["keep"]).remove(module)
        code = result.module.code
        for gone in ("def drop", "DEAD", "import os"):
            if gone in code:
                msg = f"{gone!r} survived:\n{code}"
                raise AssertionError(msg)
        for kept in ("def keep", "USED = 1"):
            if kept not in code:
                msg = f"{kept!r} was removed:\n{code}"
                raise AssertionError(msg)
        return "removed " + ", ".join(result.removed)

    record("UnusedRemoval drops unreachable defs and assignments", _removal_check)
    width = max(len(label) for label, _, _ in results)
    failures = 0
    print()
    for label, ok, detail in results:
        failures += 0 if ok else 1
        print(f"  [{'PASS' if ok else 'FAIL'}] {label:<{width}}  {detail if ok else ''}")
        if not ok:
            print(textwrap.indent(detail, "         "))
    print("\n" + ("all self tests passed" if not failures else f"{failures} self test(s) FAILED"))
    return 1 if failures else 0


def libcst_version() -> str:
    from importlib.metadata import version as _pkg_version

    try:
        return _pkg_version("libcst")
    except Exception:
        return getattr(cst, "_version", "unknown")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autoslim",
        description="Slim a python project with libcst: trace the import graph, flatten "
        "imports, merge inheritance chains, inline one-liners and drop dead "
        "code -- while keeping comments and formatting.",
        epilog="examples:\n"
        "  autoslim slim pkg/run.py -o slim/ --merge eliminate --prune-methods\n"
        "  autoslim verify pkg/run.py -o slim/ --cmd 'python -m pkg.run'\n"
        "  autoslim graph pkg/run.py --dot graph.dot\n"
        "  autoslim inspect pkg/run.py\n"
        "  autoslim demo",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"autoslim (libcst edition) {VERSION}, libcst {libcst_version()}, python {platform.python_version()}",
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    slim = sub.add_parser("slim", help="slim ENTRY files into -o OUT")
    _shared_options(slim)
    slim.add_argument("-o", "--out", required=True, help="output directory")
    slim.add_argument("-O", "--notes", action="store_true", help="print every rewrite note")
    slim.add_argument("-j", "--json", action="store_true", help="print the report as JSON")
    slim.add_argument(
        "-D", "--dry-run", action="store_true", help="report what would be written, then delete the files"
    )
    slim.add_argument("-q", "--quiet", action="store_true")
    slim.set_defaults(func=cmd_slim)
    inspect_cmd = sub.add_parser("inspect", help="print the import graph + symbol tables")
    _shared_options(inspect_cmd)
    inspect_cmd.add_argument("-J", "--json", action="store_true")
    inspect_cmd.set_defaults(func=cmd_inspect)
    graph = sub.add_parser("graph", help="print the import graph as a tree or DOT file")
    _shared_options(graph)
    graph.add_argument("-t", "--dot", metavar="FILE", help="write Graphviz DOT (FILE=- for stdout)")
    graph.set_defaults(func=cmd_graph)
    verify = sub.add_parser("verify", help="slim, then run a command in both trees and diff it")
    _shared_options(verify)
    verify.add_argument("-o", "--out", default=None, help="output directory (default: a temp dir)")
    verify.add_argument(
        "-c", "--cmd", required=True, help="command to run in the source tree, e.g. 'python -m pkg.run'"
    )
    verify.add_argument("-C", "--cmd-out", default=None, help="command for the generated tree (default: the same one)")
    verify.add_argument("-T", "--timeout", type=int, default=300, help="seconds per command")
    verify.add_argument("-I", "--ignore-stderr", action="store_true")
    verify.add_argument("-s", "--notes", action="store_true")
    verify.add_argument("-q", "--quiet", action="store_true")
    verify.set_defaults(func=cmd_verify)
    demo = sub.add_parser("demo", help="build a tiny package, slim it two ways, run both")
    demo.add_argument("-w", "--workdir", default=None, help="where to put the demo (default: tempdir)")
    demo.add_argument("-q", "--quiet", action="store_true")
    demo.set_defaults(func=cmd_demo)
    selftest = sub.add_parser("selftest", help="run the built-in checks (demo + passes)")
    selftest.add_argument("-W", "--workdir", default=None)
    selftest.add_argument("-q", "--quiet", action="store_true")
    selftest.set_defaults(func=cmd_selftest)
    return parser


def cmd_demo(args: argparse.Namespace) -> int:
    run_demo(workdir=args.workdir, verbose=not args.quiet)
    return 0


COMMANDS: tuple[str, ...] = ("slim", "inspect", "graph", "verify", "demo", "selftest")


def main(argv: Sequence[str] | None = None) -> int:
    import tempfile

    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in COMMANDS and not argv[0].startswith("-"):
        argv.insert(0, "demo")
    if not argv:
        argv = ["demo"]
    args = build_arg_parser().parse_args(argv)
    if getattr(args, "command", None) == "verify" and not args.out:
        args.out = tempfile.mkdtemp(prefix="autoslim-verify-")
        print(f"[autoslim] writing the slimmed tree to {args.out}", file=sys.stderr)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
