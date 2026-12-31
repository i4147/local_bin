#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: reformatter.py -- a python indentation/newline autofixer CLI.

PURPOSE & SCOPE
- Implement a single-file tool (first line: Termux shebang invoking env python from
  /data/data/com.termux/files/usr/bin), python 3.11+, whose job is to reconstruct missing newlines
  and 4-space indentation in broken Python files -- e.g. sources whose line breaks and leading
  whitespace were collapsed or destroyed, and code accidentally swallowed by '#' comments.
- The pipeline is: normalize newlines -> validity check -> isolate embedded shell heredoc bridges as
  comments -> string-aware lexical splitting into physical lines -> token/AST-validated segmentation
  into logical chunks (decorators, compound headers, simple statements; optionally recovering code
  hidden after '#' comments) -> per-chunk static AST/dataflow analysis -> beam search over 4-space
  indent levels guided by grammar legality and dataflow scoring -> render -> re-validate by
  parse+compile -> atomic in-place write.
- Doubles as a library: reformat_source/reformat_file/reformat_paths plus the
  segmentation/analysis/search internals, and an argparse CLI that scans files or directories and
  prints a table report or JSON.
- Deps: stdlib only (argparse, ast, builtins, dataclasses asdict/dataclass/replace, functools, io,
  json, os, pathlib, re, sys, time, tokenize; typing.TYPE_CHECKING gating collections.abc.Sequence),
  plus two external imports: from dh import atomic_write (shared sibling helper module, NOT part of
  this file; contract: atomic_write(path, text, encoding='utf-8') writes via temp file + flush +
  fsync + os.replace, preserving the existing file mode and removing the temp file on failure) and
  loguru (at import: logger.remove() then logger.add(sys.stderr,
  level=os.environ.get('LOGURU_LEVEL', 'INFO'), format '<green>{time:HH:mm:ss}</green> |
  <level>{level: <8}</level> | <level>{message}</level>'); the logger is never used again).

FUNCTIONAL REQUIREMENTS -- CLI
- build_arg_parser(): argparse.ArgumentParser(description='Reconstruct missing newlines and 4-space
  indentation in broken Python files.') with: 'paths' nargs='*' type=pathlib.Path help 'Python files
  or directories; defaults to a recursive scan of the current directory.'; '--dry-run' / '--check'
  (aliases, action='store_true') help 'Analyze and report changes without writing files.'; '--force'
  (store_true) help 'Re-infer indentation even when a file already compiles.'; '--beam-width'
  type=_positive_int default=64 metavar='N' help 'Beam width for dataflow-guided indentation search
  (default: 64).'; '--json' dest='json_output' store_true help 'Output batch statistics as JSON.'; a
  mutually exclusive group '--indent-hints' (dest='indent_hints', store_true,
  default=argparse.SUPPRESS, help 'Use retained source indentation as a weak search hint.') and
  '--no-indent-hints' (store_false, default=argparse.SUPPRESS, help 'Ignore retained source
  indentation during inference.') followed by parser.set_defaults(indent_hints=True);
  '--exclude-dir' action='append' default=[] metavar='NAME' help 'Also skip this directory name
  during recursive scans; may be repeated.'
- _positive_int(value: str) -> int is the argparse type: int(value) or raise
  argparse.ArgumentTypeError('must be an integer'); values < 1 raise
  argparse.ArgumentTypeError('must be at least 1').
- main(argv: Sequence[str] | None = None) -> int: parse args. With explicit paths: every path must
  exist; each missing one prints 'error: path does not exist: {path}' to stderr and the function
  returns 2. Without paths: discover_python_files([Path()]); when that finds nothing print 'No paths
  specified and no Python files found in current directory.' to stderr and return 2. excluded_dirs =
  EXCLUDED_SCAN_DIRS | frozenset(args.exclude_dir). Run reformat_paths(target_paths, in_place=not
  args.dry_run, force=args.force, beam_width=args.beam_width, indent_hints=args.indent_hints,
  excluded_dirs=excluded_dirs). With --json print json.dumps(asdict(stats), indent=2); else print
  format_stats_report(stats, dry_run=args.dry_run). Return 1 if stats.failed_files else 0. Module
  guard: raise SystemExit(main()).
- Report format (format_stats_report(stats, dry_run=False)) is fixed-width text: first line 'Python
  Indentation Autofixer Report [DRY-RUN (no files written)]' when dry_run else '...[IN-PLACE]', then
  a line of 92 '='; column header exactly: File left-padded 18, Status 10, Lines right 11, Bytes
  right 15, Stmts right 6, Cmts right 5, MaxInd right 6, AST right 6, Time(ms) right 9; then 92 '-'.
  One row per file: name (truncated to first 14 chars + '...' when longer than 17), status,
  'orig->fixed' line and byte counts, logical statements, comments preserved, max indent, AST nodes,
  elapsed ms with 2 decimals; a failed file adds an extra line '  ERROR: {error}'. Then 92 '-', a
  TOTAL row whose Status column is '{fixed}/{total} fixed', then 92 '=', then one summary line:
  'Summary: files={total} (fixed={fixed}, unchanged={unchanged}, failed={failed}),
  inline_comments_recovered={n}, shell_bridges_commented={n}, functions={n}, classes={n}, loops={n},
  conditionals={n}, try_blocks={n}'.
- Dry-run never writes files (in_place=False); the normal mode writes only files whose repaired
  source differs from the original, via atomic_write.

PUBLIC INTERFACE
- Module constants, exact: BUILTIN_NAMES=frozenset(dir(builtins));
  STRING_PREFIXES=frozenset({'r','u','f','b','fr','rf','br','rb'});
  ALWAYS_COMPOUND_KEYWORDS=frozenset({'def', 'class', 'elif', 'try', 'except', 'finally', 'while',
  'with', 'async', 'for'}); METHOD_DECORATOR_NAMES=frozenset({'staticmethod', 'classmethod',
  'property', 'cached_property', 'abstractmethod', 'overload'}); HEREDOC_BRIDGE_RE = a compiled
  regex matching (PY|EOF|HEREDOC|END_PY|END_PYTHON) then whitespace then any chars then the word
  python3 or python then any chars then a heredoc operator <<-? followed by an optional quoted bare
  identifier marker; EXCLUDED_SCAN_DIRS=frozenset({'.git', '__pycache__', '.pytest_cache',
  '.mypy_cache', '.ruff_cache', '.venv', 'venv', 'node_modules', 'build', 'dist', 'result',
  'tests'}).
- class ReformatterError(ValueError): raised when a source cannot be reconstructed into valid
  Python.
- Frozen dataclasses (field lists exact): StructuralCounts(ast_nodes, statements, functions,
  classes, loops, conditionals, try_blocks); FileStats(path, status, changed, was_valid_before,
  is_valid_after, original_lines, fixed_lines, original_bytes, fixed_bytes, logical_statements,
  comments_preserved, inline_comments_split, shell_bridges_commented, max_indent_level, functions,
  classes, loops, conditionals, try_blocks, ast_nodes, elapsed_ms, error='');
  BatchStats(total_files, fixed_files, unchanged_files, failed_files, original_total_lines,
  fixed_total_lines, original_total_bytes, fixed_total_bytes, total_logical_statements,
  total_comments_preserved, total_inline_comments_split, total_shell_bridges_commented,
  max_indent_observed, total_functions, total_classes, total_loops, total_conditionals,
  total_try_blocks, total_ast_nodes, total_elapsed_ms, files: tuple[FileStats, ...]);
  LogicalChunk(code, inline_comment='', blank_lines_before=0, source_indent: int | None=None);
  ParsedLine(text, inline_comment, kind, subkind, defined_name='',
  reads/attr_reads/calls/writes/frame_bound/cond_vars/isinstance_vars/hasattr_pairs as frozensets,
  cond_sig: tuple[str, str] | None=None, global_decl=frozenset(), plus bool flags is_terminal,
  is_return_or_raise, needs_func, needs_nonlocal, is_global_stmt, needs_async, needs_loop,
  is_method_def, is_method_decorator, is_main_guard, is_valueless_ann, is_ann_assign, is_docstring,
  is_import all default False, blank_lines_before=0); BlockFrame(kind, clause='body',
  had_except=False, name='', params / bound_vars / cond_vars / local_vars / shared_vars /
  unread_writes / global_vars / isinstance_vars / hasattr_pairs (frozensets) as frozensets,
  cond_sig=None, stmt_count=0, only_docstring=False, has_methods=False, terminal=False);
  SearchState(stack: tuple[BlockFrame, ...], module_vars, module_unread, pending_dec: int | None,
  pending_method_dec: bool, score: float, indents: tuple[int, ...]); ReformatResult(source,
  was_valid_before, changed, logical_statements, comments_preserved, inline_comments_split,
  shell_bridges_commented, max_indent_level, counts: StructuralCounts).
- Stage 0 functions: is_compilable_python(source: str, filename: str='<source>') -> bool (ast.parse
  + compile, False on SyntaxError/ValueError); collect_structural_counts(tree: ast.AST) ->
  StructuralCounts (counts every AST node, every ast.stmt, FunctionDef+AsyncFunctionDef, ClassDef,
  For+AsyncFor+While, If+Match, Try plus TryStar when the running python has it);
  count_physical_lines(text: str) -> int (0 for empty else len(text.splitlines())).
- Stage 1 functions: _match_string_literal(s: str, i: int, *, require_closed: bool=True) -> int |
  None (end index of a prefixed single/triple-quoted literal starting at s[i]; None when preceded by
  an identifier character, bad prefix, or unterminated with require_closed);
  isolate_shell_heredoc_bridges(raw: str) -> tuple[str, int] (rewrites heredoc bridge matches
  outside strings into a newline + '# [shell] {match with internal newlines collapsed to single
  spaces}' + newline; passes existing '# [shell]' lines and string literals through verbatim;
  returns the new text and bridge count); split_top_level_physical_lines(source: str) -> list[str]
  (splits on newlines that are outside strings, outside '#' comments, at bracket depth 0, and not
  preceded by a backslash continuation -- backslash+\n and backslash+\r+\n both consumed; chunks
  exclude the newline); _find_hashes_outside_strings(line: str, *, final_line_only: bool=False) ->
  list[int] (offsets of '#' outside string literals; with final_line_only only those on the last
  physical line at depth 0, skipping earlier comment spans to their newline).
- Stage 2 functions: _tokenize_clean(code) -> list[tokenize.TokenInfo] | None (significant tokens
  only; drops NL, NEWLINE, INDENT, DEDENT, ENCODING, ENDMARKER, COMMENT; None on ERRORTOKEN or
  tokenize.TokenError/IndentationError/SyntaxError); _reconstruct_slice(code, toks, start_idx,
  end_idx, *, lines=None) -> str (exact stripped source substring spanning the token range);
  _compute_depths(toks) -> (before, after) bracket-depth lists; _find_lambda_colons(toks, before) ->
  set[int]; _is_statement_if(toks, before, lam_colons, idx) -> int | None (suite-colon index for a
  statement-level 'if', accounting for nested if/else balancing); _find_header_colon(toks, before,
  lam_colons, start) -> int | None (first depth-0 non-lambda ':' after start);
  _indent_probe_block(header_src, spaces) -> str; _parse_header_probe(header_src) -> ast.Module |
  None (functools.lru_cache maxsize 2048; validates a compound header by synthesizing a probe module
  per leading keyword: try appends a finally suite, elif/else are prefixed with 'if True:',
  except/finally are prefixed with 'try:', case is nested under 'match _subj:', match gets 'case
  _:', async is wrapped in 'async def _w():', anything else gets a plain 'pass' suite; None when it
  does not parse); _is_valid_simple_line(stmt_src, *, is_split=False, from_comment=False) -> bool
  (functools.lru_cache maxsize 8192; parses stmt_src directly, falling back to parsing it as the
  body of 'async def _w():'; every statement must be Assign, AugAssign, AnnAssign, Expr, Import,
  ImportFrom, Return, Raise, Assert, Delete, Pass, Break, Continue, Global, Nonlocal or a node whose
  type name is 'TypeAlias'; with from_comment a valueless AnnAssign is rejected; with is_split or
  from_comment an Expr is only allowed when its value is a Call/Await/Yield/YieldFrom, or -- only
  when not from_comment -- a Constant string or Ellipsis); _segment_simple_run(code, toks, after,
  start, end, *, from_comment=False) -> list[str] | None (memoized DP that splits toks[start:end]
  into the fewest valid simple statements, trying the whole slice first, only breaking at depth 0,
  never placing a segment start on an operator token other than '~', '*', '...' and never breaking
  right before '(' or '['; each candidate validated by _is_valid_simple_line with is_split
  reflecting whether the run was actually split and from_comment applying only to the first piece);
  segment_code_chunk(code: str, *, from_comment=False) -> list[str] | None (tokenize + depth check
  -- unbalanced brackets return None; walk depth-0 tokens: decorators are recognized by an '@'
  followed (at depth 0) by another '@', def, async or class, distinguished from matrix
  multiplication by a space check plus an ast.parse probe of 'decorator\ndef _f():\n    pass\n';
  compound headers are found for ALWAYS_COMPOUND_KEYWORDS via _find_header_colon, for 'else:'
  directly, for statement 'if' via _is_statement_if, and for the soft keywords 'match'/'case' via
  _find_header_colon plus _parse_header_probe plus flush_simple_possible on the pending simple run;
  every header is validated by _parse_header_probe; pending simple runs are flushed with
  _segment_simple_run; None when anything fails); flush_simple_possible(code, toks, after, start,
  upto, from_comment) -> bool.
- extract_logical_chunks(source_after_bridges: str, *, split_inline_comments: bool) ->
  tuple[list[LogicalChunk], int] | None: splits into physical lines; per line computes source_indent
  as len(leading whitespace expanded with expandtabs(8)) // 4 (None when 0), counts pending blank
  lines; '# [shell]' lines pass through as chunks; '#' positions come from
  _find_hashes_outside_strings (final-line-only for multi-line chunks when not splitting); hash-free
  lines are segmented by segment_code_chunk; with split_inline_comments=False the code prefix is
  segmented and the whole '#' tail is attached as inline_comment to the last segment; with
  split_inline_comments=True (recovery mode) each comment span is scanned for a whitespace split
  point whose remainder parses as code (segment_code_chunk with from_comment=True) -- the comment is
  emitted as its own chunk followed by the recovered code and the split counter increments; adjacent
  '#' spans with no recoverable code merge into one comment chunk; returns None when any
  segmentation fails.
- Stage 3 analysis: _extract_expr_reads_and_attrs(roots) -> (loads, attrs, calls) (outer-scope
  variable loads, (var, attr) attribute reads and direct Name calls, with lambda parameters and
  comprehension targets treated as local so they do not count, and builtins excluded);
  _extract_target_stores(target, stores, expr_roots) (Names and tuple/list/starred targets add to
  stores; Attribute/Subscript targets contribute their receiver/slice expressions as read roots);
  _analyze_condition(test) -> (isinstance_vars, hasattr_pairs, cond_sig, is_main) (collects
  isinstance(x, ...) names, hasattr(x, 'attr') pairs, a condition signature ('isinstance', name) /
  ('hasattr', name) / ('truthy', name) / ('attr', name), and detects '__name__ == "__main__"' in
  either operand order); analyze_chunk(chunk: LogicalChunk) -> ParsedLine (kind 'comment' for '#'
  chunks; kind 'decorator' parsed as a decorator of a synthetic def, flagged is_method_decorator
  when the decorator head is in METHOD_DECORATOR_NAMES or its attribute is setter/deleter/getter;
  kind 'clause' for elif/else/except/finally/case and 'except*' headers; kind 'primary' for
  def/class/for/while/if/with/match/try/async-for/async-with/async-def headers -- recording
  defined_name, writes, frame-bound names (params, for/with targets, except name, match case
  captures), reads from annotations/defaults/bases/iter/test/context expressions, while cond_vars,
  isinstance/hasattr narrowing, the __main__ guard flag and needs_async; kind 'simple' for
  everything else, parsed directly or as the body of a synthetic 'async def _w():', recording stores
  (assignments, imports by their bound local name, walrus targets), reads, needs_func for
  return/yield, needs_nonlocal, needs_async for await, needs_loop for break/continue,
  global/nonlocal declarations, is_terminal / is_return_or_raise from the last statement,
  is_docstring, is_import, is_valueless_ann, is_ann_assign).
- Scope helpers (exact semantics): _has_enclosing_func (innermost def/async_def/class scope is a
  function), _has_enclosing_nonlocal_func (any def/async_def frame), _has_enclosing_async_func
  (innermost scope is async_def), _has_enclosing_loop (loop body frame without an intervening
  def/class), _loop_has_guard (an if/try/case frame sits inside the innermost loop; True when no
  loop), _can_pop_frame (stmt_count > 0 and not a try in body clause), _pop_frames_with_try_lift
  (pop to a target depth, merging popped try frames' local_vars and shared_vars into the parent
  frame's local_vars or, at module level, into module_vars), _clear_read_vars (drop reads from every
  frame's unread_writes), _same_lexical_scope_vars (names visible in the same python lexical scope
  above a frame: the def/class frame's params+bound vars, else accumulated ancestor vars up to the
  enclosing scope plus module vars), _outer_defined_vars (module vars plus bound/local/shared vars
  of every non-class frame below an index).
- Rendering: render_chunk_at_indent(chunk, indent_level) -> str (4 spaces per level; single-line
  chunks are base + code + two spaces + inline comment when present; multi-line chunks re-indent
  only continuation lines outside string literals and comments -- newlines inside literals are
  preserved byte-for-byte, other continuation lines drop their old leading whitespace and get base
  indent when the next character closes a bracket ')' ']' '}' else base + 4 spaces);
  render_chunks(chunks, indents) -> str ('\n'.join per chunk plus trailing '\n'; '' for no chunks).
- _build_lookahead_requirements(parsed, code_indices) -> five bool lists (req_func, req_async,
  req_loop, req_try, req_match) computed by a backward pass: a line needing a function/async/loop
  scope, or an except/finally clause, or a case clause, forces the corresponding frame to still be
  open at every earlier step until the matching def/async def/loop/try/match header is seen.
- infer_indents(chunks: Sequence[LogicalChunk], *, beam_width: int=64, filename:
  str='<reconstructed>', indent_hints: bool=True) -> list[int] | None: raises ValueError('beam_width
  must be at least 1') for beam_width < 1; all-comment input returns all zeros; beam search over the
  code chunks (comments skipped) where each state is a SearchState and successors are
  pruned/registered per equivalent stack signature (frame kind, clause, had_except, name,
  stmt_count>0, only_docstring, has_methods, terminal, bound_vars, local_vars, shared_vars,
  unread_writes, isinstance_vars, cond_sig, pending_dec, pending_method_dec) keeping only the
  highest-scoring state per signature.
- reformat_source(source: str, *, filename: str='<source>', force: bool=False, beam_width: int=64,
  indent_hints: bool=True) -> ReformatResult: normalize \r\n and \r to \n; was_valid =
  is_compilable_python; when the input is valid, not forced, and consists of exactly one non-blank
  physical line containing a '#' outside strings, probe extract_logical_chunks(line,
  split_inline_comments=True) -- when it recovers at least one code split the file is treated as
  invalid (code swallowed by a comment); valid-and-not-swallowed inputs return an unchanged result
  (counts from the AST, comments counted as lines starting with '#', max indent as the largest count
  of leading spaces // 4); otherwise isolate heredoc bridges, then try (extract_logical_chunks,
  infer_indents) with split_inline_comments=False followed by True when the input had more than
  one physical line, else True followed by False; the first mode whose chunks and indents both
  succeed wins;
  total failure raises ReformatterError(f'Unable to reconstruct valid Python syntax for
  {filename}.'); the rendered result is re-parsed and compiled before being returned, with
  comments_preserved counted as chunks that are comments or carry an inline comment,
  max_indent_level as max(indents), changed as repaired != original source, and was_valid_before
  False for swallowed-comment files.
- reformat_file(path: pathlib.Path, *, in_place: bool=True, force: bool=False, beam_width: int=64,
  indent_hints: bool=True) -> FileStats: reads utf-8; a ReformatterError yields status 'failed' with
  is_valid_after False, zeroed counters and error text; otherwise writes atomically when in_place
  and changed, status 'fixed' when changed else 'unchanged'.
- _natural_sort_key(path) -> tuple (digit-aware ordering so broken2.py precedes broken10.py);
  discover_python_files(targets, *, excluded_dirs=EXCLUDED_SCAN_DIRS) -> list[pathlib.Path] (files
  pass through; directories are walked with os.walk(followlinks=False) pruning excluded directory
  names and collecting *.py; results deduplicated by resolve() and naturally sorted);
  reformat_paths(targets, *, in_place=True, force=False, beam_width=64, indent_hints=True,
  excluded_dirs=EXCLUDED_SCAN_DIRS) -> BatchStats (maps reformat_file over the discovered files and
  aggregates every FileStats field into BatchStats sums/maximums).

ARCHITECTURE & ALGORITHMS
- Beam-search state transitions (infer_indents): with a pending decorator, only another decorator
  (+5.0) or a def/async def/class header is allowed (base +10.0, plus +35.0 when the header sits
  inside a class frame and is a method def or follows a method decorator, minus 30.0 otherwise); the
  new frame opens at the decorator's depth. Directly after a 'match' header with an empty body, only
  a 'case' clause may follow (+20.0). Continuation clauses pop to a compatible target frame and
  replace it: 'elif' on an if in body/elif clause (+55.0 when the condition signatures match, else
  -10.0 per unclosed inner if); 'else' on if (+20.0), for/while body (+2.0) or try-after-except
  (+5.0), always -22.0 per unclosed inner if; 'except' on try body/except (+30.0, sets had_except);
  'finally' on try body/except/else (+30.0); 'case' on a match (+15.0). Popping is subject to
  _can_pop_frame, applies try-lift via _pop_frames_with_try_lift, skips targets with stmt_count ==
  0, and scores -55.0 per popped docstring-only def/class frame.
- Hard grammar gates for decorator/primary/simple lines at candidate depth d (from the innermost
  non-poppable frame to the current depth): needs_func requires an enclosing function scope;
  needs_nonlocal any def frame; needs_async an innermost async def; needs_loop an enclosing loop
  body; a line may not sit directly inside a match frame (only inside a case); the backward
  lookahead requirements from _build_lookahead_requirements additionally discard states whose stack
  cannot satisfy the remaining code's needs.
- Score model (additive deltas on top of the transitions above; the load-bearing weights): a
  statement after a terminal (return/raise/break/continue) frame -500.0; '__name__ == "__main__"'
  guard +80.0 at depth 0 else -80.0; >= 2 preceding blank lines at depth 0 +6.0; a global statement
  +40.0 inside a function else -60.0; a docstring as the first statement of a def/class +30.0;
  break/continue +35.0 when the innermost loop contains a guard frame else -35.0, and return/raise
  inside an unguarded loop -45.0; method decorators and method defs +50.0 inside a class else -50.0;
  a non-method def directly in a class -42.0; a valueless annotation in a class +25.0; ALL_CAPS (len
  >= 2, isupper) writes +18.0 at module or class scope, -12.0 inside a function; dead stores (pure
  writes other than '_' and ALL_CAPS) -25.0 when overwriting an unread module variable, -35.0 an
  unread frame variable, +22.0 when mutating a condition flag inside an if/try/case; binding a
  for-loop variable that an open for already binds -45.0; reading a class's own name inside its body
  without an intervening def -120.0; calling a def/class name with no intervening if/try/case frame
  -120.0 (or -60.0 when the callee takes parameters but the line reads none of them/its locals);
  writing a def's parameter without reading it -45.0.
- Dataflow violations and rewards: reading a variable bound only in a popped (closed) frame costs
  -90.0 (popped def/class) or -45.0 (other frames); reading one of its local/shared vars -80.0 /
  -35.0; reading an isinstance-narrowed var of a popped frame -30.0 unless this line is a parallel
  isinstance-if with the same signature; an attribute read matching a popped frame's hasattr pair
  -30.0; writing a popped while's condition var -18.0. Reading a variable bound in a still-open
  frame earns +26.0 (breaking at the try-export exception: a var in both shared_vars and local_vars
  of a non-body try clause); crossing a function boundary to a def parameter +18.0;
  isinstance-narrowed reads +22.0 (unless parallel same-signature if); hasattr matches +22.0;
  writing a while's condition vars +24.0, or +28.0 when this line is an if header whose next line
  writes them.
- Skipping frames (choosing a depth deeper than a variable's defining frame) is penalized per
  skipped frame: loop -15.0; if -18.0 for compound headers else -10.0; with -8.0; try -22.0 for
  def/class headers else -6.0 (body) / -12.0 (handler); case -10.0; class -18.0 for a nested class,
  -20.0 for a non-writing non-docstring line after methods, -10.0 otherwise; def +10.0 when the line
  is global/nonlocal/needs a function, -12.0 for nested defs or parameter writes without reads, else
  +4.0. Indent hints (when enabled) add max(-2.0, 2.0 - 0.75 * abs(depth - source_indent)) per line.
- State updates: a decorator line records pending_dec; a primary header pushes a new BlockFrame
  (kind = subkind, name, params = frame_bound for defs, bound_vars = frame_bound,
  cond/isinstance/hasattr metadata for while/if); a simple line updates the parent frame (local_vars
  gains writes not already in the enclosing lexical scope or global-declared, unread_writes gains
  pure writes, global_vars gains global declarations, stmt_count increments, only_docstring set when
  the first statement is a docstring, terminal set from the last statement); module_vars gains
  writes at depth 0 and module_unread tracks unread pure writes at depth 0; every transition clears
  the line's reads from unread_writes.
- Beam pruning each step: rank states by score descending; when there are more than beam_width keep
  the top beam_width - reserve states by score (reserve = min(16, beam_width // 4)) plus the best
  unseen representative of each (stack depth, def-frame count) bucket, then fill by rank up to
  beam_width.
- Finalization: only states with no pending decorator and all frames poppable are candidates; each
  candidate's indents are expanded to all chunks (comment chunks take the indent of the next code
  chunk via a backward scan); candidates are rendered in score order and the first whose rendering
  passes is_compilable_python is returned; None when none compiles.

EDGE CASES & ERROR HANDLING
- Empty input, empty chunks, or all-comment input: reformat_source on an empty-ish source still
  round-trips through the pipeline; infer_indents returns all-zero indents for all-comment chunk
  lists; render_chunks returns '' for no chunks.
- Files that already compile are returned unchanged (status 'unchanged') unless --force; a
  single-line valid file whose '#' comment swallowed code is reprocessed despite compiling.
- Unrecoverable sources raise ReformatterError with 'Unable to reconstruct valid Python syntax for
  {filename}.'; reformat_file converts that into a 'failed' FileStats with the error message and
  never writes the file.
- CLI exit codes: 0 success; 1 when any file failed; 2 for nonexistent explicit paths or no Python
  files found in the default scan; argparse handles usage errors.
- Newline normalization (\r\n, \r) happens before analysis; multi-line string literals and comment
  spans keep their embedded newlines byte-for-byte during re-indentation; backslash continuations
  are consumed during physical splitting; unterminated single-quoted strings ending at a newline are
  tolerated during splitting (require_closed=False) but not during comment detection.
- Shell heredoc bridges (lines like 'PY ... python3 <<EOF') are converted to '# [shell] ...' comment
  chunks outside string literals so the reconstruction does not parse them as python; '# [shell]'
  chunks pass through the pipeline untouched.
- Caches: _parse_header_probe (lru_cache 2048) and _is_valid_simple_line (lru_cache 8192) plus
  per-call functools.cache inside the segmentation DP; they key on source text only.
- discover_python_files never follows symlinks, prunes excluded directory names in-place during the
  walk, and dedupes by resolved path; missing/non-file/non-dir targets are skipped silently in
  discovery mode.
- Tokenization or bracket imbalance in a chunk makes segment_code_chunk return None, which
  propagates to the next attempt mode and finally to ReformatterError.

NON-FUNCTIONAL
- Determinism: pure functions over immutable frozen dataclasses; beam states compared by score with
  stable signature-keyed dedup; natural-sorted file discovery; identical inputs produce identical
  outputs.
- Safety: files are only written when the rendered result differs, through the atomic_write helper
  (temp file + fsync + os.replace), never leaving partial files; --dry-run/--check guarantees no
  writes.
- Correctness guarantee: every returned repaired source is re-parsed and compiled before being
  reported or written; per-file stats include before/after validity.
- Performance: O(chunks * depth * beam) search with signature dedup bounding state explosion; lru
  caches for header probes and simple-line validation; no concurrency; large files are handled in
  memory (whole-file read).
- Portability: Termux shebang; no GNU-specific tools; ast.TryStar used only when the running
  interpreter provides it; utf-8 everywhere."""

from __future__ import annotations
import argparse
import ast
import builtins
from dataclasses import asdict, dataclass, replace
import functools
import io
import json
import os
import pathlib
import re
import sys
import time
import tokenize
from typing import TYPE_CHECKING

from dh import atomic_write
from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Sequence


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

BUILTIN_NAMES: frozenset[str] = frozenset(dir(builtins))

STRING_PREFIXES: frozenset[str] = frozenset({"r", "u", "f", "b", "fr", "rf", "br", "rb"})

ALWAYS_COMPOUND_KEYWORDS: frozenset[str] = frozenset({
    "def",
    "class",
    "elif",
    "try",
    "except",
    "finally",
    "while",
    "with",
    "async",
    "for",
})

METHOD_DECORATOR_NAMES: frozenset[str] = frozenset({
    "staticmethod",
    "classmethod",
    "property",
    "cached_property",
    "abstractmethod",
    "overload",
})

HEREDOC_BRIDGE_RE: re.Pattern[str] = re.compile(
    r"(PY|EOF|HEREDOC|END_PY|END_PYTHON)\s+[^\n]*?\bpython3?\b[^\n]*?"
    r"<<-?\s*(?:'[A-Za-z_]\w*'|\"[A-Za-z_]\w*\"|[A-Za-z_]\w*)"
)

EXCLUDED_SCAN_DIRS: frozenset[str] = frozenset({
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    "node_modules",
    "build",
    "dist",
    "result",
    "tests",
})


class ReformatterError(ValueError):
    """Raised when a source file cannot be reconstructed into valid Python."""


@dataclass(frozen=True)
class StructuralCounts:
    """AST structural counts collected from a valid Python module."""

    ast_nodes: int
    statements: int
    functions: int
    classes: int
    loops: int
    conditionals: int
    try_blocks: int


@dataclass(frozen=True)
class FileStats:
    """Detailed statistics for a single processed Python file."""

    path: str
    status: str
    changed: bool
    was_valid_before: bool
    is_valid_after: bool
    original_lines: int
    fixed_lines: int
    original_bytes: int
    fixed_bytes: int
    logical_statements: int
    comments_preserved: int
    inline_comments_split: int
    shell_bridges_commented: int
    max_indent_level: int
    functions: int
    classes: int
    loops: int
    conditionals: int
    try_blocks: int
    ast_nodes: int
    elapsed_ms: float
    error: str = ""


@dataclass(frozen=True)
class BatchStats:
    """Aggregate statistics across a batch of processed Python files."""

    total_files: int
    fixed_files: int
    unchanged_files: int
    failed_files: int
    original_total_lines: int
    fixed_total_lines: int
    original_total_bytes: int
    fixed_total_bytes: int
    total_logical_statements: int
    total_comments_preserved: int
    total_inline_comments_split: int
    total_shell_bridges_commented: int
    max_indent_observed: int
    total_functions: int
    total_classes: int
    total_loops: int
    total_conditionals: int
    total_try_blocks: int
    total_ast_nodes: int
    total_elapsed_ms: float
    files: tuple[FileStats, ...]


@dataclass(frozen=True)
class LogicalChunk:
    """A reconstructed logical line with optional comment and source-indent hint."""

    code: str
    inline_comment: str = ""
    blank_lines_before: int = 0
    source_indent: int | None = None


@dataclass(frozen=True)
class ParsedLine:
    """Static AST & dataflow summary for one logical line."""

    text: str
    inline_comment: str
    kind: str
    subkind: str
    defined_name: str = ""
    reads: frozenset[str] = frozenset()
    attr_reads: frozenset[tuple[str, str]] = frozenset()
    calls: frozenset[str] = frozenset()
    writes: frozenset[str] = frozenset()
    frame_bound: frozenset[str] = frozenset()
    cond_vars: frozenset[str] = frozenset()
    isinstance_vars: frozenset[str] = frozenset()
    hasattr_pairs: frozenset[tuple[str, str]] = frozenset()
    cond_sig: tuple[str, str] | None = None
    global_decl: frozenset[str] = frozenset()
    is_terminal: bool = False
    is_return_or_raise: bool = False
    needs_func: bool = False
    needs_nonlocal: bool = False
    is_global_stmt: bool = False
    needs_async: bool = False
    needs_loop: bool = False
    is_method_def: bool = False
    is_method_decorator: bool = False
    is_main_guard: bool = False
    is_valueless_ann: bool = False
    is_ann_assign: bool = False
    is_docstring: bool = False
    is_import: bool = False
    blank_lines_before: int = 0


@dataclass(frozen=True)
class BlockFrame:
    """Immutable representation of an open compound block on the indent stack."""

    kind: str
    clause: str = "body"
    had_except: bool = False
    name: str = ""
    params: frozenset[str] = frozenset()
    bound_vars: frozenset[str] = frozenset()
    cond_vars: frozenset[str] = frozenset()
    local_vars: frozenset[str] = frozenset()
    shared_vars: frozenset[str] = frozenset()
    unread_writes: frozenset[str] = frozenset()
    global_vars: frozenset[str] = frozenset()
    isinstance_vars: frozenset[str] = frozenset()
    hasattr_pairs: frozenset[tuple[str, str]] = frozenset()
    cond_sig: tuple[str, str] | None = None
    stmt_count: int = 0
    only_docstring: bool = False
    has_methods: bool = False
    terminal: bool = False


@dataclass(frozen=True)
class SearchState:
    """Beam-search state tracking open block frames, scope bindings, and score."""

    stack: tuple[BlockFrame, ...]
    module_vars: frozenset[str]
    module_unread: frozenset[str]
    pending_dec: int | None
    pending_method_dec: bool
    score: float
    indents: tuple[int, ...]


@dataclass(frozen=True)
class ReformatResult:
    """Result of reconstructing a Python source string in memory."""

    source: str
    was_valid_before: bool
    changed: bool
    logical_statements: int
    comments_preserved: int
    inline_comments_split: int
    shell_bridges_commented: int
    max_indent_level: int
    counts: StructuralCounts


# ---------------------------------------------------------------------------
# Stage 0: Compilation & AST Structural Inspection Helpers
# ---------------------------------------------------------------------------


def is_compilable_python(source: str, filename: str = "<source>") -> bool:
    """Return ``True`` if ``source`` both parses and compiles cleanly."""
    try:
        tree = ast.parse(source, filename=filename)
        compile(tree, filename=filename, mode="exec")
        return True
    except (SyntaxError, ValueError):
        return False


def collect_structural_counts(tree: ast.AST) -> StructuralCounts:
    """Count AST nodes, statements, definitions, loops, conditionals, and try blocks."""
    ast_nodes = 0
    statements = 0
    functions = 0
    classes = 0
    loops = 0
    conditionals = 0
    try_blocks = 0

    try_types: tuple[type[ast.AST], ...] = (ast.Try, ast.TryStar) if hasattr(ast, "TryStar") else (ast.Try,)

    for node in ast.walk(tree):
        ast_nodes += 1
        if isinstance(node, ast.stmt):
            statements += 1
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions += 1
        elif isinstance(node, ast.ClassDef):
            classes += 1
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            loops += 1
        elif isinstance(node, (ast.If, ast.Match)):
            conditionals += 1
        elif isinstance(node, try_types):
            try_blocks += 1

    return StructuralCounts(
        ast_nodes=ast_nodes,
        statements=statements,
        functions=functions,
        classes=classes,
        loops=loops,
        conditionals=conditionals,
        try_blocks=try_blocks,
    )


def count_physical_lines(text: str) -> int:
    """Return the number of physical lines in ``text``."""
    if not text:
        return 0
    return len(text.splitlines())


# ---------------------------------------------------------------------------
# Stage 1: String-Aware Lexical Pre-Segmentation
# ---------------------------------------------------------------------------


def _match_string_literal(s: str, i: int, *, require_closed: bool = True) -> int | None:
    """Return the end index of a Python string literal starting at ``s[i]``, or ``None``."""
    n = len(s)
    if i > 0 and (s[i - 1].isalnum() or s[i - 1] == "_"):
        return None

    p_end = i
    while p_end < n and p_end - i < 2 and s[p_end].isalpha():
        p_end += 1
    prefix = s[i:p_end].lower()
    if prefix and prefix not in STRING_PREFIXES:
        return None
    if p_end >= n or s[p_end] not in ("'", '"'):
        return None

    quote = s[p_end : p_end + 3] if s[p_end : p_end + 3] in ("'''", '"""') else s[p_end]
    j = p_end + len(quote)
    while j < n:
        if s[j] == "\\":
            j += 2
            continue
        if len(quote) == 1 and s[j] == "\n":
            return None if require_closed else j
        if s.startswith(quote, j):
            return j + len(quote)
        j += 1
    return None if require_closed else n


def isolate_shell_heredoc_bridges(raw: str) -> tuple[str, int]:
    """Turn embedded shell heredoc transitions outside Python strings into comments."""
    i = 0
    n = len(raw)
    buf: list[str] = []
    bridges = 0

    while i < n:
        if raw.startswith("# [shell]", i):
            nl = raw.find("\n", i)
            end = n if nl == -1 else nl + 1
            buf.append(raw[i:end])
            i = end
            continue

        str_end = _match_string_literal(raw, i, require_closed=True)
        if str_end is not None:
            buf.append(raw[i:str_end])
            i = str_end
            continue

        if i == 0 or raw[i - 1].isspace():
            m = HEREDOC_BRIDGE_RE.match(raw, i)
            if m is not None:
                bridge_text = " ".join(m.group(0).strip().splitlines())
                buf.append(f"\n# [shell] {bridge_text}\n")
                i = m.end()
                bridges += 1
                continue

        buf.append(raw[i])
        i += 1

    return "".join(buf), bridges


def split_top_level_physical_lines(source: str) -> list[str]:
    """Split ``source`` on physical newlines outside strings, brackets, and ``\\`` continuations."""
    n = len(source)
    chunks: list[str] = []
    start = 0
    depth = 0
    in_comment = False
    i = 0

    while i < n:
        if in_comment:
            if source[i] == "\n":
                in_comment = False
                if depth == 0:
                    chunks.append(source[start:i])
                    start = i + 1
            i += 1
            continue

        str_end = _match_string_literal(source, i, require_closed=False)
        if str_end is not None:
            i = str_end
            continue

        ch = source[i]
        if ch == "#":
            in_comment = True
            i += 1
            continue
        if ch in ("(", "[", "{"):
            depth += 1
        elif ch in (")", "]", "}"):
            depth = max(0, depth - 1)
        elif ch == "\\" and i + 1 < n and source[i + 1] == "\n":
            i += 2
            continue
        elif ch == "\\" and i + 2 < n and source[i + 1] == "\r" and source[i + 2] == "\n":
            i += 3
            continue
        elif ch == "\n" and depth == 0:
            chunks.append(source[start:i])
            start = i + 1
        i += 1

    if start < n:
        chunks.append(source[start:])
    return chunks


def _find_hashes_outside_strings(line: str, *, final_line_only: bool = False) -> list[int]:
    """Return character offsets of top-level ``#`` outside string literals in ``line``."""
    positions: list[int] = []
    last_nl = line.rfind("\n") if final_line_only else -1
    depth = 0
    i = 0
    n = len(line)
    while i < n:
        str_end = _match_string_literal(line, i, require_closed=True)
        if str_end is not None:
            i = str_end
            continue
        ch = line[i]
        if ch in ("(", "[", "{"):
            depth += 1
        elif ch in (")", "]", "}"):
            depth = max(0, depth - 1)
        elif ch == "#":
            if final_line_only:
                if i > last_nl and depth == 0:
                    positions.append(i)
                else:
                    nl = line.find("\n", i)
                    i = n if nl == -1 else nl + 1
                    continue
            else:
                positions.append(i)
        i += 1
    return positions


# ---------------------------------------------------------------------------
# Stage 2: Token & AST-Validated Statement / Header Segmentation
# ---------------------------------------------------------------------------


def _tokenize_clean(code: str) -> list[tokenize.TokenInfo] | None:
    """Tokenize ``code`` into significant lexical tokens, returning ``None`` on lexical error."""
    try:
        toks: list[tokenize.TokenInfo] = []
        for tok in tokenize.generate_tokens(io.StringIO(code).readline):
            if tok.type == tokenize.ERRORTOKEN:
                return None
            if tok.type in (
                tokenize.NL,
                tokenize.NEWLINE,
                tokenize.INDENT,
                tokenize.DEDENT,
                tokenize.ENCODING,
                tokenize.ENDMARKER,
                tokenize.COMMENT,
            ):
                continue
            toks.append(tok)
        return toks
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None


def _reconstruct_slice(
    code: str, toks: Sequence[tokenize.TokenInfo], start_idx: int, end_idx: int, *, lines: Sequence[str] | None = None
) -> str:
    """Extract exact source substring spanning ``toks[start_idx : end_idx]``."""
    if lines is None:
        lines = code.splitlines(keepends=True)
    if not lines:
        return ""
    s_row, s_col = toks[start_idx].start
    e_row, e_col = toks[end_idx - 1].end
    if s_row == e_row:
        return lines[s_row - 1][s_col:e_col].strip()
    parts = [lines[s_row - 1][s_col:]]
    for row in range(s_row, e_row - 1):
        parts.append(lines[row])
    parts.append(lines[e_row - 1][:e_col])
    return "".join(parts).strip()


def _compute_depths(toks: Sequence[tokenize.TokenInfo]) -> tuple[list[int], list[int]]:
    """Compute bracket depth immediately before and immediately after each token."""
    before: list[int] = []
    after: list[int] = []
    depth = 0
    for tok in toks:
        before.append(depth)
        if tok.type == tokenize.OP and tok.string in ("(", "[", "{"):
            depth += 1
        elif tok.type == tokenize.OP and tok.string in (")", "]", "}"):
            depth -= 1
        after.append(depth)
    return before, after


def _find_lambda_colons(toks: Sequence[tokenize.TokenInfo], before: Sequence[int]) -> set[int]:
    """Return token indices of ``:`` that terminate ``lambda`` parameter lists."""
    colons: set[int] = set()
    n = len(toks)
    for i, tok in enumerate(toks):
        if tok.type == tokenize.NAME and tok.string == "lambda":
            lam_depth = before[i]
            for j in range(i + 1, n):
                if before[j] < lam_depth:
                    break
                if before[j] == lam_depth and toks[j].type == tokenize.OP and toks[j].string == ":":
                    colons.add(j)
                    break
    return colons


def _is_statement_if(
    toks: Sequence[tokenize.TokenInfo], before: Sequence[int], lam_colons: set[int], idx: int
) -> int | None:
    """Return the suite ``:`` index if ``toks[idx]`` is a statement ``if``, else ``None``."""
    balance = 1
    n = len(toks)
    for j in range(idx + 1, n):
        if before[j] != 0:
            continue
        tj = toks[j]
        if tj.type == tokenize.NAME and tj.string == "if":
            balance += 1
        elif tj.type == tokenize.NAME and tj.string == "else":
            is_else_suite = (
                j + 1 < n and before[j + 1] == 0 and toks[j + 1].type == tokenize.OP and toks[j + 1].string == ":"
            )
            if is_else_suite:
                return None
            balance -= 1
            if balance == 0:
                return None
        elif tj.type == tokenize.OP and tj.string == ":" and j not in lam_colons:
            return j
    return None


def _find_header_colon(
    toks: Sequence[tokenize.TokenInfo], before: Sequence[int], lam_colons: set[int], start: int
) -> int | None:
    """Return the index of the first depth-0 non-lambda ``:`` after ``start``."""
    n = len(toks)
    for j in range(start + 1, n):
        if before[j] == 0 and toks[j].type == tokenize.OP and toks[j].string == ":" and j not in lam_colons:
            return j
    return None


def _indent_probe_block(header_src: str, spaces: int) -> str:
    """Indent all lines of ``header_src`` by ``spaces`` spaces for synthetic AST probing."""
    pad = " " * spaces
    return "\n".join(pad + ln for ln in header_src.splitlines())


@functools.lru_cache(maxsize=2048)
def _parse_header_probe(header_src: str) -> ast.Module | None:
    """Validate and parse a candidate compound header string by attaching a dummy suite."""
    m = re.match(r"^[A-Za-z_]\w*", header_src)
    if m is None:
        return None
    kw = m.group(0)
    if kw == "try":
        probe = f"{header_src}\n    pass\nfinally:\n    pass\n"
    elif kw in ("elif", "else"):
        probe = f"if True:\n    pass\n{header_src}\n    pass\n"
    elif kw in ("except", "finally"):
        probe = f"try:\n    pass\n{header_src}\n    pass\n"
    elif kw == "case":
        indented = _indent_probe_block(header_src, 4)
        probe = f"match _subj:\n{indented}\n        pass\n"
    elif kw == "match":
        probe = f"{header_src}\n    case _:\n        pass\n"
    elif kw == "async":
        indented = _indent_probe_block(header_src, 4)
        probe = f"async def _w():\n{indented}\n        pass\n"
    else:
        probe = f"{header_src}\n    pass\n"

    try:
        return ast.parse(probe)
    except SyntaxError:
        return None


@functools.lru_cache(maxsize=8192)
def _is_valid_simple_line(stmt_src: str, *, is_split: bool = False, from_comment: bool = False) -> bool:
    """Return ``True`` if ``stmt_src`` parses as one or more valid simple statements."""
    if not stmt_src:
        return False
    try:
        tree = ast.parse(stmt_src)
        body = tree.body
    except SyntaxError:
        try:
            indented = _indent_probe_block(stmt_src, 4)
            wrapper = ast.parse(f"async def _w():\n{indented}\n")
            fn = wrapper.body[0]
            if not isinstance(fn, ast.AsyncFunctionDef):
                return False
            body = fn.body
        except SyntaxError:
            return False

    if not body:
        return False

    for node in body:
        if (
            not isinstance(
                node,
                (
                    ast.Assign,
                    ast.AugAssign,
                    ast.AnnAssign,
                    ast.Expr,
                    ast.Import,
                    ast.ImportFrom,
                    ast.Return,
                    ast.Raise,
                    ast.Assert,
                    ast.Delete,
                    ast.Pass,
                    ast.Break,
                    ast.Continue,
                    ast.Global,
                    ast.Nonlocal,
                ),
            )
            and type(node).__name__ != "TypeAlias"
        ):
            return False

        if from_comment and isinstance(node, ast.AnnAssign) and node.value is None:
            return False

        if (is_split or from_comment) and isinstance(node, ast.Expr):
            val = node.value
            if isinstance(val, (ast.Call, ast.Await, ast.Yield, ast.YieldFrom)):
                continue
            if (
                not from_comment
                and isinstance(val, ast.Constant)
                and (isinstance(val.value, str) or val.value is Ellipsis)
            ):
                continue
            return False

    return True


def _segment_simple_run(
    code: str,
    toks: Sequence[tokenize.TokenInfo],
    after: Sequence[int],
    start: int,
    end: int,
    *,
    from_comment: bool = False,
) -> list[str] | None:
    """Segment ``toks[start:end]`` into simple statements via DP backed by ``ast.parse``."""
    if start >= end:
        return []
    source_lines = code.splitlines(keepends=True)
    if not from_comment:
        whole = _reconstruct_slice(code, toks, start, end, lines=source_lines)
        if _is_valid_simple_line(whole, is_split=False, from_comment=False):
            return [whole]

    @functools.cache
    def solve(i: int, first_piece: bool) -> tuple[int, tuple[str, ...]] | None:
        """Return ``(count, segments)`` for ``toks[i:end]``, or ``None``."""
        if i == end:
            return (0, ())
        ti = toks[i]
        if i > start and ti.type == tokenize.OP and ti.string not in ("~", "*", "..."):
            return None

        for j in range(end, i, -1):
            if after[j - 1] != 0:
                continue
            if j < end and toks[j].type == tokenize.OP and toks[j].string in ("(", "["):
                continue
            src_ij = _reconstruct_slice(code, toks, i, j, lines=source_lines)
            splitting = (i > start) or (j < end)
            if not _is_valid_simple_line(src_ij, is_split=splitting, from_comment=(from_comment and first_piece)):
                continue
            rest = solve(j, False)
            if rest is not None:
                return (1 + rest[0], (src_ij,) + rest[1])
        return None

    ans = solve(start, True)
    return list(ans[1]) if ans is not None else None


def segment_code_chunk(code: str, *, from_comment: bool = False) -> list[str] | None:
    """Segment a comment-free Python chunk into decorators, headers, and simple statements."""
    if not code.strip():
        return []
    toks = _tokenize_clean(code)
    if toks is None:
        return None
    if not toks:
        return []

    before, after = _compute_depths(toks)
    if after[-1] != 0 or any(d < 0 for d in after):
        return None

    lam_colons = _find_lambda_colons(toks, before)
    n = len(toks)
    out: list[str] = []
    simple_start = 0
    i = 0

    def flush_simple(upto: int) -> bool:
        """Segment and append any pending simple-statement tokens before ``upto``."""
        if simple_start < upto:
            segs = _segment_simple_run(code, toks, after, simple_start, upto, from_comment=(from_comment and not out))
            if segs is None:
                return False
            out.extend(segs)
        return True

    while i < n:
        if before[i] != 0:
            i += 1
            continue
        tok = toks[i]

        # Distinguish `@decorator` from binary matrix multiplication `A @ B`
        if tok.type == tokenize.OP and tok.string == "@":
            dec_end: int | None = None
            for j in range(i + 1, n):
                if before[j] != 0:
                    continue
                if (toks[j].type == tokenize.OP and toks[j].string == "@") or (
                    toks[j].type == tokenize.NAME and toks[j].string in ("def", "async", "class")
                ):
                    dec_end = j
                    break

            # Standalone decorator on its own physical line (e.g. `@property\ndef f(self):`)
            if dec_end is None and i == 0:
                dec_end = n

            if dec_end is not None and dec_end > i + 1:
                has_space_after_at = tok.end != toks[i + 1].start
                is_matmult = False
                if i > simple_start and has_space_after_at:
                    mat_candidate = _reconstruct_slice(code, toks, simple_start, dec_end)
                    if _is_valid_simple_line(mat_candidate):
                        is_matmult = True

                if not is_matmult:
                    dec_src = _reconstruct_slice(code, toks, i, dec_end)
                    try:
                        ast.parse(f"{dec_src}\ndef _f():\n    pass\n")
                        valid_dec = True
                    except SyntaxError:
                        valid_dec = False
                    if valid_dec:
                        if not flush_simple(i):
                            return None
                        out.append(dec_src)
                        i = dec_end
                        simple_start = i
                        continue

        header_colon: int | None = None
        if tok.type == tokenize.NAME:
            kw = tok.string
            if kw in ALWAYS_COMPOUND_KEYWORDS:
                header_colon = _find_header_colon(toks, before, lam_colons, i)
            elif kw == "else":
                if i + 1 < n and before[i + 1] == 0 and toks[i + 1].type == tokenize.OP and toks[i + 1].string == ":":
                    header_colon = i + 1
            elif kw == "if":
                header_colon = _is_statement_if(toks, before, lam_colons, i)
            elif kw in ("match", "case"):
                # Soft keywords `match` and `case`: check if valid compound header
                c = _find_header_colon(toks, before, lam_colons, i)
                if c is not None:
                    hdr_candidate = _reconstruct_slice(code, toks, i, c + 1)
                    if _parse_header_probe(hdr_candidate) is not None:
                        if kw == "case":
                            if i == simple_start or flush_simple_possible(
                                code, toks, after, simple_start, i, from_comment and not out
                            ):
                                header_colon = c
                        elif (
                            (c + 1 < n and toks[c + 1].type == tokenize.NAME and toks[c + 1].string == "case")
                            or c == n - 1
                        ) and (
                            i == simple_start
                            or flush_simple_possible(code, toks, after, simple_start, i, from_comment and not out)
                        ):
                            header_colon = c

        if header_colon is not None:
            if not flush_simple(i):
                return None
            hdr_src = _reconstruct_slice(code, toks, i, header_colon + 1)
            if _parse_header_probe(hdr_src) is None:
                return None
            out.append(hdr_src)
            i = header_colon + 1
            simple_start = i
            continue

        i += 1

    if not flush_simple(n):
        return None
    return out


def flush_simple_possible(
    code: str, toks: Sequence[tokenize.TokenInfo], after: Sequence[int], start: int, upto: int, from_comment: bool
) -> bool:
    """Return ``True`` if ``toks[start:upto]`` can be segmented into valid simple statements."""
    return _segment_simple_run(code, toks, after, start, upto, from_comment=from_comment) is not None


def extract_logical_chunks(
    source_after_bridges: str, *, split_inline_comments: bool
) -> tuple[list[LogicalChunk], int] | None:
    """Segment pre-processed source into logical chunks.

    Args:
        source_after_bridges: Source text with shell heredoc bridges already isolated.
        split_inline_comments: If ``True``, recover Python statements collapsed onto
            the end of ``# ...`` comments; if ``False``, treat ``# ...`` to end-of-line
            as intact comments.

    Returns:
        Tuple ``(chunks, inline_comments_split_count)`` on success, or ``None`` if
        any code segment cannot be lexed/parsed into valid statements.
    """
    phys_lines = split_top_level_physical_lines(source_after_bridges)
    chunks: list[LogicalChunk] = []
    comments_split = 0
    pending_blanks = 0

    for phys in phys_lines:
        leading_chars = len(phys) - len(phys.lstrip(" \t"))
        indent_hint = len(phys[:leading_chars].expandtabs(8)) // 4
        if indent_hint == 0:
            indent_hint = None

        def emit(
            code: str, inline_comment: str = "", blank_lines_before: int = 0, _indent_hint: int | None = indent_hint
        ) -> None:
            chunks.append(
                LogicalChunk(
                    code=code,
                    inline_comment=inline_comment,
                    blank_lines_before=blank_lines_before,
                    source_indent=_indent_hint,
                )
            )

        stripped = phys.strip()
        if not stripped:
            pending_blanks += 1
            continue
        blanks = pending_blanks
        pending_blanks = 0

        if stripped.startswith("# [shell]"):
            emit(stripped, blank_lines_before=blanks)
            continue

        is_multiline_chunk = "\n" in stripped
        hashes = _find_hashes_outside_strings(
            stripped, final_line_only=(is_multiline_chunk and not split_inline_comments)
        )
        if not hashes:
            segs = segment_code_chunk(stripped)
            if segs is None:
                return None
            for idx_s, s in enumerate(segs):
                emit(s, blank_lines_before=(blanks if idx_s == 0 else 0))
            continue

        if not split_inline_comments:
            prefix = stripped[: hashes[0]].strip()
            comment_tail = stripped[hashes[0] :].strip()
            if not prefix:
                emit(comment_tail, blank_lines_before=blanks)
            else:
                segs = segment_code_chunk(prefix)
                if segs is None or not segs:
                    return None
                for idx_s, s in enumerate(segs[:-1]):
                    emit(s, blank_lines_before=(blanks if idx_s == 0 else 0))
                emit(segs[-1], inline_comment=comment_tail, blank_lines_before=(blanks if len(segs) == 1 else 0))
            continue

        # Collapsed-comment recovery mode
        prefix = stripped[: hashes[0]].strip()
        if prefix:
            segs = segment_code_chunk(prefix)
            if segs is None:
                return None
            for segment in segs:
                emit(segment)

        h_idx = 0
        span_start = hashes[0]
        while h_idx < len(hashes):
            span_end = hashes[h_idx + 1] if h_idx + 1 < len(hashes) else len(stripped)
            span = stripped[span_start:span_end]

            split_ok = False
            for m_ws in re.finditer(r"\s+", span):
                comment_part = span[: m_ws.start()].strip()
                if comment_part == "#":
                    continue
                code_part = span[m_ws.end() :].strip()
                if not code_part:
                    continue
                segs = segment_code_chunk(code_part, from_comment=True)
                if segs is not None and segs:
                    emit(comment_part)
                    for segment in segs:
                        emit(segment)
                    comments_split += 1
                    split_ok = True
                    break

            if split_ok:
                h_idx += 1
                if h_idx < len(hashes):
                    span_start = hashes[h_idx]
            # If another `#` follows on the same physical line without valid code
            # in between (e.g. `# issue #42: fix bug x = 1`), merge into one span.
            elif h_idx + 1 < len(hashes):
                h_idx += 1
            else:
                emit(span.strip())
                h_idx += 1

    return chunks, comments_split


# ---------------------------------------------------------------------------
# Stage 3: AST Dataflow Analysis & Beam Search Indentation Reconstruction
# ---------------------------------------------------------------------------


def _extract_expr_reads_and_attrs(
    roots: Sequence[ast.AST],
) -> tuple[frozenset[str], frozenset[tuple[str, str]], frozenset[str]]:
    """Extract outer variable loads, ``(var, attr)`` reads, and direct ``fn(...)`` calls."""
    loads: set[str] = set()
    attrs: set[tuple[str, str]] = set()
    calls: set[str] = set()

    def collect_targets(target: ast.AST, out: set[str]) -> None:
        """Collect identifier names bound by an assignment or comprehension target."""
        if isinstance(target, ast.Name):
            out.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                collect_targets(elt, out)
        elif isinstance(target, ast.Starred):
            collect_targets(target.value, out)

    def visit(node: ast.AST, local_bound: frozenset[str]) -> None:
        """Recursively collect outer loads, attribute accesses, and direct calls."""
        if isinstance(node, ast.Lambda):
            args = node.args
            lbound = set(local_bound)
            for p in args.posonlyargs + args.args + args.kwonlyargs:
                lbound.add(p.arg)
            if args.vararg:
                lbound.add(args.vararg.arg)
            if args.kwarg:
                lbound.add(args.kwarg.arg)
            for def_val in args.defaults:
                visit(def_val, local_bound)
            for kw_def in args.kw_defaults:
                if kw_def is not None:
                    visit(kw_def, local_bound)
            visit(node.body, frozenset(lbound))
            return

        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            cur = set(local_bound)
            for gen in node.generators:
                visit(gen.iter, frozenset(cur))
                collect_targets(gen.target, cur)
                for cond in gen.ifs:
                    visit(cond, frozenset(cur))
            if isinstance(node, ast.DictComp):
                visit(node.key, frozenset(cur))
                visit(node.value, frozenset(cur))
            else:
                visit(node.elt, frozenset(cur))
            return

        if isinstance(node, ast.NamedExpr):
            visit(node.value, local_bound)
            return

        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id not in local_bound and node.id not in BUILTIN_NAMES:
                loads.add(node.id)
            return

        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, ast.Load)
            and (
                isinstance(node.value, ast.Name)
                and node.value.id not in local_bound
                and node.value.id not in BUILTIN_NAMES
            )
        ):
            attrs.add((node.value.id, node.attr))

        if isinstance(node, ast.Call) and (
            isinstance(node.func, ast.Name) and node.func.id not in local_bound and node.func.id not in BUILTIN_NAMES
        ):
            calls.add(node.func.id)

        for child in ast.iter_child_nodes(node):
            visit(child, local_bound)

    for root in roots:
        visit(root, frozenset())

    return frozenset(loads), frozenset(attrs), frozenset(calls)


def _extract_target_stores(target: ast.AST, stores: set[str], expr_roots: list[ast.expr]) -> None:
    """Record stored names in ``stores`` and receiver expressions in ``expr_roots``."""
    if isinstance(target, ast.Name):
        stores.add(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            _extract_target_stores(elt, stores, expr_roots)
    elif isinstance(target, ast.Starred):
        _extract_target_stores(target.value, stores, expr_roots)
    elif isinstance(target, ast.Attribute):
        expr_roots.append(target.value)
    elif isinstance(target, ast.Subscript):
        expr_roots.append(target.value)
        expr_roots.append(target.slice)


def _analyze_condition(
    test: ast.AST,
) -> tuple[frozenset[str], frozenset[tuple[str, str]], tuple[str, str] | None, bool]:
    """Analyze an ``if``/``elif``/``while`` test for type narrowing and ``__main__`` guard."""
    isinst: set[str] = set()
    hasat: set[tuple[str, str]] = set()
    sig: tuple[str, str] | None = None
    is_main = False

    if (
        isinstance(test, ast.Compare)
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Eq)
        and len(test.comparators) == 1
    ):
        left, right = test.left, test.comparators[0]
        if (
            isinstance(left, ast.Name)
            and left.id == "__name__"
            and isinstance(right, ast.Constant)
            and right.value == "__main__"
        ) or (
            isinstance(right, ast.Name)
            and right.id == "__name__"
            and isinstance(left, ast.Constant)
            and left.value == "__main__"
        ):
            is_main = True

    for node in ast.walk(test):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "isinstance" and len(node.args) >= 2 and isinstance(node.args[0], ast.Name):
                isinst.add(node.args[0].id)
                if sig is None:
                    sig = ("isinstance", node.args[0].id)
            elif (
                node.func.id == "hasattr"
                and len(node.args) >= 2
                and isinstance(node.args[0], ast.Name)
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
            ):
                hasat.add((node.args[0].id, node.args[1].value))
                if sig is None:
                    sig = ("hasattr", node.args[0].id)

    if sig is None:
        if isinstance(test, ast.Name):
            sig = ("truthy", test.id)
        elif isinstance(test, ast.Attribute) and isinstance(test.value, ast.Name):
            sig = ("attr", test.value.id)

    return frozenset(isinst), frozenset(hasat), sig, is_main


def analyze_chunk(chunk: LogicalChunk) -> ParsedLine:
    """Build a :class:`ParsedLine` descriptor for a segmented :class:`LogicalChunk`."""
    text = chunk.code
    inline_comment = chunk.inline_comment

    if text.startswith("#"):
        return ParsedLine(
            text=text,
            inline_comment=inline_comment,
            kind="comment",
            subkind="comment",
            blank_lines_before=chunk.blank_lines_before,
        )

    if text.startswith("@"):
        tree = ast.parse(f"{text}\ndef _d():\n    pass\n")
        fn = tree.body[0]
        assert isinstance(fn, ast.FunctionDef)
        dec_expr = fn.decorator_list[0]
        if isinstance(dec_expr, ast.Call):
            dec_head = dec_expr.func
        else:
            dec_head = dec_expr
        is_method_dec = False
        if (isinstance(dec_head, ast.Name) and dec_head.id in METHOD_DECORATOR_NAMES) or (
            isinstance(dec_head, ast.Attribute)
            and (dec_head.attr in METHOD_DECORATOR_NAMES or dec_head.attr in ("setter", "deleter", "getter"))
        ):
            is_method_dec = True
        loads, attrs, calls = _extract_expr_reads_and_attrs(list(fn.decorator_list))
        return ParsedLine(
            text=text,
            inline_comment=inline_comment,
            kind="decorator",
            subkind="decorator",
            reads=loads,
            attr_reads=attrs,
            calls=calls,
            is_method_decorator=is_method_dec,
            blank_lines_before=chunk.blank_lines_before,
        )

    if text.endswith(":"):
        m_kw = re.match(r"^[A-Za-z_]\w*", text)
        kw = m_kw.group(0) if m_kw is not None else ""
        probe = _parse_header_probe(text)
        if probe is not None and (kw in ("elif", "else", "except", "finally", "case") or text.startswith("except*")):
            expr_roots: list[ast.AST] = []
            frame_bound: set[str] = set()
            isinst: frozenset[str] = frozenset()
            hasat: frozenset[tuple[str, str]] = frozenset()
            sig: tuple[str, str] | None = None

            if kw == "elif":
                if_node = probe.body[0]
                assert isinstance(if_node, ast.If)
                elif_node = if_node.orelse[0]
                assert isinstance(elif_node, ast.If)
                expr_roots.append(elif_node.test)
                isinst, hasat, sig, _ = _analyze_condition(elif_node.test)
                for sub_w in ast.walk(elif_node.test):
                    if isinstance(sub_w, ast.NamedExpr) and isinstance(sub_w.target, ast.Name):
                        frame_bound.add(sub_w.target.id)
            elif kw == "except":
                try_node = probe.body[0]
                if isinstance(try_node, ast.Try) or (hasattr(ast, "TryStar") and isinstance(try_node, ast.TryStar)):
                    handler = try_node.handlers[0]
                else:
                    msg = "except probe did not produce a try statement"
                    raise AssertionError(msg)
                if handler.type is not None:
                    expr_roots.append(handler.type)
                if handler.name:
                    frame_bound.add(handler.name)
            elif kw == "case":
                match_node = probe.body[0]
                assert isinstance(match_node, ast.Match)
                case_node = match_node.cases[0]
                if case_node.guard is not None:
                    expr_roots.append(case_node.guard)
                for pat_sub in ast.walk(case_node.pattern):
                    if (isinstance(pat_sub, ast.MatchAs) and pat_sub.name) or (
                        isinstance(pat_sub, ast.MatchStar) and pat_sub.name
                    ):
                        frame_bound.add(pat_sub.name)
                    elif isinstance(pat_sub, ast.MatchMapping) and pat_sub.rest:
                        frame_bound.add(pat_sub.rest)

            loads, attrs, calls = _extract_expr_reads_and_attrs(expr_roots)
            return ParsedLine(
                text=text,
                inline_comment=inline_comment,
                kind="clause",
                subkind=kw,
                reads=loads,
                attr_reads=attrs,
                calls=calls,
                frame_bound=frozenset(frame_bound),
                isinstance_vars=isinst,
                hasattr_pairs=hasat,
                cond_sig=sig,
                blank_lines_before=chunk.blank_lines_before,
            )

        if probe is not None:
            stmt: ast.AST = probe.body[0]
            needs_async = False
            if kw == "async":
                assert isinstance(stmt, ast.AsyncFunctionDef)
                if text.startswith(("async def ", "async def\n")):
                    subkind = "async_def"
                else:
                    stmt = stmt.body[0]
                    needs_async = True
                    subkind = "async_for" if isinstance(stmt, ast.AsyncFor) else "async_with"
            else:
                subkind = kw

            expr_roots = []
            stores: set[str] = set()
            frame_bound = set()
            defined_name = ""
            is_method = False
            isinst = frozenset()
            hasat = frozenset()
            sig = None
            is_main = False

            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defined_name = stmt.name
                stores.add(stmt.name)
                args = stmt.args
                pos_params = args.posonlyargs + args.args
                if pos_params and pos_params[0].arg in ("self", "cls", "mcls", "mcs"):
                    is_method = True
                for param in pos_params + args.kwonlyargs:
                    frame_bound.add(param.arg)
                    if param.annotation is not None:
                        expr_roots.append(param.annotation)
                if args.vararg is not None:
                    frame_bound.add(args.vararg.arg)
                    if args.vararg.annotation is not None:
                        expr_roots.append(args.vararg.annotation)
                if args.kwarg is not None:
                    frame_bound.add(args.kwarg.arg)
                    if args.kwarg.annotation is not None:
                        expr_roots.append(args.kwarg.annotation)
                expr_roots.extend(args.defaults)
                for kwd in args.kw_defaults:
                    if kwd is not None:
                        expr_roots.append(kwd)
                if stmt.returns is not None:
                    expr_roots.append(stmt.returns)
            elif isinstance(stmt, ast.ClassDef):
                defined_name = stmt.name
                stores.add(stmt.name)
                expr_roots.extend(stmt.bases)
                for kw_node in stmt.keywords:
                    expr_roots.append(kw_node.value)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                expr_roots.append(stmt.iter)
                _extract_target_stores(stmt.target, frame_bound, expr_roots)
            elif isinstance(stmt, ast.While):
                expr_roots.append(stmt.test)
                isinst, hasat, sig, _ = _analyze_condition(stmt.test)
                for sub_w in ast.walk(stmt.test):
                    if isinstance(sub_w, ast.NamedExpr) and isinstance(sub_w.target, ast.Name):
                        frame_bound.add(sub_w.target.id)
            elif isinstance(stmt, ast.If):
                expr_roots.append(stmt.test)
                isinst, hasat, sig, is_main = _analyze_condition(stmt.test)
                for sub_w in ast.walk(stmt.test):
                    if isinstance(sub_w, ast.NamedExpr) and isinstance(sub_w.target, ast.Name):
                        frame_bound.add(sub_w.target.id)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    expr_roots.append(item.context_expr)
                    if item.optional_vars is not None:
                        _extract_target_stores(item.optional_vars, frame_bound, expr_roots)
            elif isinstance(stmt, ast.Match):
                expr_roots.append(stmt.subject)

            loads, attrs, calls = _extract_expr_reads_and_attrs(expr_roots)
            cond_vars = loads if subkind == "while" else frozenset()
            return ParsedLine(
                text=text,
                inline_comment=inline_comment,
                kind="primary",
                subkind=subkind,
                defined_name=defined_name,
                reads=loads,
                attr_reads=attrs,
                calls=calls,
                writes=frozenset(stores),
                frame_bound=frozenset(frame_bound),
                cond_vars=cond_vars,
                isinstance_vars=isinst,
                hasattr_pairs=hasat,
                cond_sig=sig,
                needs_async=needs_async,
                is_method_def=is_method,
                is_main_guard=is_main,
                blank_lines_before=chunk.blank_lines_before,
            )

    # Simple statement(s)
    try:
        mod = ast.parse(text)
        body = mod.body
    except SyntaxError:
        indented = _indent_probe_block(text, 4)
        wrapper = ast.parse(f"async def _w():\n{indented}\n")
        fn_wrap = wrapper.body[0]
        assert isinstance(fn_wrap, ast.AsyncFunctionDef)
        body = fn_wrap.body

    expr_roots = []
    stores = set()
    g_decl: set[str] = set()
    needs_func = False
    needs_nonlocal = False
    is_global_stmt = False
    needs_async = False
    needs_loop = False
    is_valueless_ann = False
    is_ann_assign = False
    is_docstring = (
        len(body) == 1
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    )
    is_import = bool(body) and all(isinstance(s, (ast.Import, ast.ImportFrom)) for s in body)

    for st in body:
        if isinstance(st, ast.Assign):
            expr_roots.append(st.value)
            for tgt in st.targets:
                _extract_target_stores(tgt, stores, expr_roots)
        elif isinstance(st, ast.AugAssign):
            expr_roots.append(st.value)
            expr_roots.append(st.target)
            if isinstance(st.target, ast.Name):
                stores.add(st.target.id)
                expr_roots.append(ast.Name(id=st.target.id, ctx=ast.Load()))
        elif isinstance(st, ast.AnnAssign):
            is_ann_assign = True
            expr_roots.append(st.annotation)
            if st.value is not None:
                expr_roots.append(st.value)
            else:
                is_valueless_ann = True
            _extract_target_stores(st.target, stores, expr_roots)
        elif isinstance(st, ast.Expr):
            expr_roots.append(st.value)
        elif isinstance(st, ast.Return):
            needs_func = True
            if st.value is not None:
                expr_roots.append(st.value)
        elif isinstance(st, ast.Raise):
            if st.exc is not None:
                expr_roots.append(st.exc)
            if st.cause is not None:
                expr_roots.append(st.cause)
        elif isinstance(st, ast.Assert):
            expr_roots.append(st.test)
            if st.msg is not None:
                expr_roots.append(st.msg)
        elif isinstance(st, ast.Delete):
            expr_roots.extend(st.targets)
        elif isinstance(st, ast.Import):
            for alias in st.names:
                stores.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(st, ast.ImportFrom):
            for alias in st.names:
                if alias.name != "*":
                    stores.add(alias.asname or alias.name)
        elif isinstance(st, (ast.Break, ast.Continue)):
            needs_loop = True
        elif isinstance(st, ast.Global):
            is_global_stmt = True
            g_decl.update(st.names)
        elif isinstance(st, ast.Nonlocal):
            needs_nonlocal = True
            g_decl.update(st.names)

        for sub in ast.walk(st):
            if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                stores.add(sub.target.id)
            elif isinstance(sub, (ast.Yield, ast.YieldFrom)):
                needs_func = True
            elif isinstance(sub, ast.Await):
                needs_async = True
                needs_func = True

    last_st = body[-1]
    is_terminal = isinstance(last_st, (ast.Return, ast.Raise, ast.Break, ast.Continue))
    is_return_or_raise = isinstance(last_st, (ast.Return, ast.Raise))
    loads, attrs, calls = _extract_expr_reads_and_attrs(expr_roots)

    return ParsedLine(
        text=text,
        inline_comment=inline_comment,
        kind="simple",
        subkind="simple",
        reads=loads,
        attr_reads=attrs,
        calls=calls,
        writes=frozenset(stores),
        global_decl=frozenset(g_decl),
        is_terminal=is_terminal,
        is_return_or_raise=is_return_or_raise,
        needs_func=needs_func,
        needs_nonlocal=needs_nonlocal,
        is_global_stmt=is_global_stmt,
        needs_async=needs_async,
        needs_loop=needs_loop,
        is_valueless_ann=is_valueless_ann,
        is_ann_assign=is_ann_assign,
        is_docstring=is_docstring,
        is_import=is_import,
        blank_lines_before=chunk.blank_lines_before,
    )


def _has_enclosing_func(stack: Sequence[BlockFrame]) -> bool:
    """Return ``True`` if the innermost function/class scope in ``stack`` is a function."""
    for frame in reversed(stack):
        if frame.kind in ("def", "async_def"):
            return True
        if frame.kind == "class":
            return False
    return False


def _has_enclosing_nonlocal_func(stack: Sequence[BlockFrame]) -> bool:
    """Return ``True`` if any outer frame in ``stack`` is a ``def`` or ``async def``."""
    return any(f.kind in ("def", "async_def") for f in stack)


def _has_enclosing_async_func(stack: Sequence[BlockFrame]) -> bool:
    """Return ``True`` if the innermost function/class scope in ``stack`` is ``async def``."""
    for frame in reversed(stack):
        if frame.kind == "async_def":
            return True
        if frame.kind in ("def", "class"):
            return False
    return False


def _has_enclosing_loop(stack: Sequence[BlockFrame]) -> bool:
    """Return ``True`` if ``stack`` has an active loop body without an intervening ``def`` or ``class``."""
    for frame in reversed(stack):
        if frame.kind in ("for", "async_for", "while") and frame.clause == "body":
            return True
        if frame.kind in ("def", "async_def", "class"):
            return False
    return False


def _loop_has_guard(stack: Sequence[BlockFrame]) -> bool:
    """Return ``True`` if a conditional/try/case guard sits inside the innermost loop."""
    for frame in reversed(stack):
        if frame.kind in ("if", "try", "case"):
            return True
        if frame.kind in ("for", "async_for", "while"):
            return False
    return True


def _can_pop_frame(frame: BlockFrame) -> bool:
    """Return ``True`` if ``frame`` can legally close at the current point."""
    if frame.stmt_count == 0:
        return False
    return not (frame.kind == "try" and frame.clause == "body")


def _pop_frames_with_try_lift(
    module_vars: frozenset[str], stack: tuple[BlockFrame, ...], target_depth: int
) -> tuple[frozenset[str], tuple[BlockFrame, ...]]:
    """Pop frames down to ``target_depth``, lifting ``try`` variables to their parent frame."""
    cur_list = list(stack)
    mod_set = set(module_vars)
    while len(cur_list) > target_depth:
        top = cur_list.pop()
        if top.kind == "try":
            lifted = top.local_vars | top.shared_vars
            if cur_list:
                pf = cur_list[-1]
                outer = _same_lexical_scope_vars(frozenset(mod_set), cur_list, len(cur_list) - 1)
                cur_list[-1] = replace(pf, local_vars=pf.local_vars | (lifted - outer - pf.global_vars))
            else:
                mod_set.update(lifted)
    return frozenset(mod_set), tuple(cur_list)


def _clear_read_vars(stack: Sequence[BlockFrame], reads: frozenset[str]) -> list[BlockFrame]:
    """Remove variables in ``reads`` from ``unread_writes`` across ``stack`` frames."""
    if not reads:
        return list(stack)
    return [replace(f, unread_writes=f.unread_writes - reads) if (f.unread_writes & reads) else f for f in stack]


def _same_lexical_scope_vars(module_vars: frozenset[str], stack: Sequence[BlockFrame], frame_idx: int) -> set[str]:
    """Return variables already defined in the same Python lexical scope above ``stack[frame_idx]``."""
    pf = stack[frame_idx]
    if pf.kind in ("def", "async_def", "class"):
        return set(pf.params | pf.bound_vars)

    res: set[str] = set()
    for idx in range(frame_idx - 1, -1, -1):
        anc = stack[idx]
        res.update(anc.params | anc.bound_vars | anc.local_vars | anc.shared_vars)
        if anc.kind in ("def", "async_def", "class"):
            return res

    res.update(module_vars)
    return res


def _outer_defined_vars(module_vars: frozenset[str], stack: Sequence[BlockFrame], upto: int) -> set[str]:
    """Collect all variable names accessible in module + ``stack[:upto]``."""
    res = set(module_vars)
    for idx in range(upto):
        if stack[idx].kind != "class":
            res.update(stack[idx].bound_vars)
            res.update(stack[idx].local_vars)
            res.update(stack[idx].shared_vars)
    return res


def render_chunk_at_indent(chunk: LogicalChunk, indent_level: int) -> str:
    """Render ``chunk`` at ``indent_level`` (4 spaces per level) without altering string contents."""
    base = "    " * indent_level
    code = chunk.code
    if "\n" not in code:
        line = base + code
        if chunk.inline_comment:
            line += "  " + chunk.inline_comment
        return line

    # Multi-line expression or multi-line string: protect newlines inside string literals!
    protected_newlines: set[int] = set()
    i = 0
    n = len(code)
    while i < n:
        if code[i] == "#":
            nl = code.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        se = _match_string_literal(code, i, require_closed=False)
        if se is not None:
            for pos in range(i, se):
                if code[pos] == "\n":
                    protected_newlines.add(pos)
            i = se
            continue
        i += 1

    out_parts: list[str] = [base]
    i = 0
    while i < n:
        if code[i] == "\n":
            out_parts.append("\n")
            if i in protected_newlines:
                i += 1
                continue
            # Continuation line outside strings: strip old leading spaces and re-indent
            i += 1
            while i < n and code[i] in (" ", "\t"):
                i += 1
            if i < n and code[i] in (")", "]", "}"):
                out_parts.append(base)
            elif i < n:
                out_parts.append(base + "    ")
            continue
        out_parts.append(code[i])
        i += 1

    rendered = "".join(out_parts)
    if chunk.inline_comment:
        rendered += "  " + chunk.inline_comment
    return rendered


def render_chunks(chunks: Sequence[LogicalChunk], indents: Sequence[int]) -> str:
    """Render all logical chunks with their inferred indentation levels."""
    if not chunks:
        return ""
    return "\n".join(render_chunk_at_indent(chunks[i], indents[i]) for i in range(len(chunks))) + "\n"


def _build_lookahead_requirements(
    parsed: Sequence[ParsedLine], code_indices: Sequence[int]
) -> tuple[list[bool], list[bool], list[bool], list[bool], list[bool]]:
    """Compute exact backward grammar-legality lookahead flags for each code step."""
    k_len = len(code_indices)
    req_func = [False] * k_len
    req_async = [False] * k_len
    req_loop = [False] * k_len
    req_try = [False] * k_len
    req_match = [False] * k_len

    f_fn = False
    f_as = False
    f_lp = False
    f_tr = False
    f_ma = False

    for step in range(k_len - 1, -1, -1):
        req_func[step] = f_fn
        req_async[step] = f_as
        req_loop[step] = f_lp
        req_try[step] = f_tr
        req_match[step] = f_ma

        cpl = parsed[code_indices[step]]
        if cpl.kind == "primary" and cpl.subkind in ("def", "async_def"):
            f_fn = cpl.needs_func or cpl.needs_nonlocal
        elif cpl.needs_func or cpl.needs_nonlocal:
            f_fn = True

        if cpl.kind == "primary" and cpl.subkind == "async_def":
            f_as = cpl.needs_async
        elif cpl.needs_async:
            f_as = True

        if cpl.kind == "primary" and cpl.subkind in ("for", "async_for", "while"):
            f_lp = cpl.needs_loop
        elif cpl.needs_loop:
            f_lp = True

        if cpl.kind == "primary" and cpl.subkind == "try":
            f_tr = False
        elif cpl.kind == "clause" and cpl.subkind in ("except", "finally"):
            f_tr = True

        if cpl.kind == "primary" and cpl.subkind == "match":
            f_ma = False
        elif cpl.kind == "clause" and cpl.subkind == "case":
            f_ma = True

    return req_func, req_async, req_loop, req_try, req_match


def infer_indents(
    chunks: Sequence[LogicalChunk],
    *,
    beam_width: int = 64,
    filename: str = "<reconstructed>",
    indent_hints: bool = True,
) -> list[int] | None:
    """Infer optimal 4-space indentation levels for ``chunks`` via beam search."""
    if beam_width < 1:
        msg = "beam_width must be at least 1"
        raise ValueError(msg)
    parsed = [analyze_chunk(c) for c in chunks]
    code_indices = [i for i, p in enumerate(parsed) if p.kind != "comment"]
    if not code_indices:
        return [0] * len(chunks)

    fut_func, fut_async, fut_loop, fut_try, fut_match = _build_lookahead_requirements(parsed, code_indices)

    init = SearchState(
        stack=(),
        module_vars=frozenset(),
        module_unread=frozenset(),
        pending_dec=None,
        pending_method_dec=False,
        score=0.0,
        indents=(),
    )
    beam: list[SearchState] = [init]

    for step_idx, line_idx in enumerate(code_indices):
        pl = parsed[line_idx]
        need_fn_after = fut_func[step_idx]
        need_as_after = fut_async[step_idx]
        need_lp_after = fut_loop[step_idx]
        need_tr_after = fut_try[step_idx]
        need_ma_after = fut_match[step_idx]
        next_pl = parsed[code_indices[step_idx + 1]] if step_idx + 1 < len(code_indices) else None

        next_states: dict[tuple[object, ...], SearchState] = {}

        def register(
            st: SearchState,
            *,
            need_fn_after: bool = need_fn_after,
            need_as_after: bool = need_as_after,
            need_lp_after: bool = need_lp_after,
            need_tr_after: bool = need_tr_after,
            need_ma_after: bool = need_ma_after,
            next_states: dict[tuple[object, ...], SearchState] = next_states,
        ) -> None:
            """Keep the highest-scoring state per equivalent stack signature."""
            stk = st.stack
            if need_fn_after and not any(f.kind in ("def", "async_def") for f in stk):
                return
            if need_as_after and not any(f.kind == "async_def" for f in stk):
                return
            if need_lp_after and not any(f.kind in ("for", "async_for", "while") and f.clause == "body" for f in stk):
                return
            if need_tr_after and not any(f.kind == "try" for f in stk):
                return
            if need_ma_after and not any(f.kind == "match" for f in stk):
                return

            sig = (
                tuple(
                    (
                        f.kind,
                        f.clause,
                        f.had_except,
                        f.name,
                        f.stmt_count > 0,
                        f.only_docstring,
                        f.has_methods,
                        f.terminal,
                        f.bound_vars,
                        f.local_vars,
                        f.shared_vars,
                        f.unread_writes,
                        f.isinstance_vars,
                        f.cond_sig,
                    )
                    for f in stk
                ),
                st.pending_dec,
                st.pending_method_dec,
            )
            prev = next_states.get(sig)
            if prev is None or st.score > prev.score:
                next_states[sig] = st

        for st in beam:
            depth = len(st.stack)

            # Case 1: Immediately following a `@decorator` at `d_dec`
            if st.pending_dec is not None:
                d_dec = st.pending_dec
                if pl.kind == "decorator":
                    register(
                        replace(
                            st,
                            module_unread=st.module_unread - pl.reads,
                            pending_method_dec=(st.pending_method_dec or pl.is_method_decorator),
                            score=st.score + 5.0,
                            indents=st.indents + (d_dec,),
                        )
                    )
                elif pl.kind == "primary" and pl.subkind in ("def", "async_def", "class"):
                    dec_bonus = 10.0
                    if pl.subkind in ("def", "async_def") and d_dec > 0 and st.stack[d_dec - 1].kind == "class":
                        if pl.is_method_def or st.pending_method_dec:
                            dec_bonus += 35.0
                        else:
                            dec_bonus -= 30.0
                    new_mod = st.module_vars | (pl.writes if d_dec == 0 else frozenset())
                    new_mod_unread = st.module_unread - pl.reads
                    new_stack_list = [replace(f, unread_writes=f.unread_writes - pl.reads) for f in st.stack]
                    if d_dec > 0:
                        pf = new_stack_list[d_dec - 1]
                        outer = _same_lexical_scope_vars(new_mod, st.stack, d_dec - 1)
                        added_local = pl.writes - outer - pf.global_vars
                        new_stack_list[d_dec - 1] = replace(
                            pf,
                            local_vars=pf.local_vars | added_local,
                            stmt_count=pf.stmt_count + 1,
                            only_docstring=False,
                            has_methods=(pf.has_methods or pl.subkind in ("def", "async_def")),
                            terminal=False,
                        )
                    new_frame = BlockFrame(
                        kind=pl.subkind,
                        name=pl.defined_name,
                        params=(pl.frame_bound if pl.subkind in ("def", "async_def") else frozenset()),
                        bound_vars=pl.frame_bound,
                    )
                    new_stack_list.append(new_frame)
                    register(
                        SearchState(
                            stack=tuple(new_stack_list),
                            module_vars=new_mod,
                            module_unread=new_mod_unread,
                            pending_dec=None,
                            pending_method_dec=False,
                            score=st.score + dec_bonus,
                            indents=st.indents + (d_dec,),
                        )
                    )
                continue

            min_d = 0
            for m in range(depth - 1, -1, -1):
                if not _can_pop_frame(st.stack[m]):
                    min_d = m + 1
                    break

            # Directly after `match ...:`, Python requires `case ...:` at `depth`
            if depth > 0 and st.stack[-1].kind == "match" and st.stack[-1].stmt_count == 0:
                if pl.kind == "clause" and pl.subkind == "case":
                    cleaned = tuple(replace(f, unread_writes=f.unread_writes - pl.reads) for f in st.stack[:-1])
                    mf = replace(st.stack[-1], unread_writes=st.stack[-1].unread_writes - pl.reads, stmt_count=1)
                    cf = BlockFrame(kind="case", clause="case", bound_vars=pl.frame_bound)
                    register(
                        replace(
                            st,
                            module_unread=st.module_unread - pl.reads,
                            stack=cleaned + (mf, cf),
                            score=st.score + 20.0,
                            indents=st.indents + (depth,),
                        )
                    )
                continue

            # Case 2: Continuation clauses (`elif`, `else`, `except`, `finally`, `case`)
            if pl.kind == "clause":
                kw = pl.subkind
                for d in range(depth - 1, -1, -1):
                    if d + 1 < min_d:
                        break
                    mod_after_pop, stack_upto_target = _pop_frames_with_try_lift(st.module_vars, st.stack, d + 1)
                    target = stack_upto_target[d]
                    popped_clauses = st.stack[d + 1 :]

                    if kw == "case":
                        if (
                            target.kind == "match"
                            and d + 1 <= depth
                            and all(_can_pop_frame(st.stack[m]) for m in range(d + 1, depth))
                        ):
                            cleaned_anc = tuple(
                                replace(f, unread_writes=f.unread_writes - pl.reads) for f in stack_upto_target[:d]
                            )
                            mf = replace(
                                target, unread_writes=target.unread_writes - pl.reads, stmt_count=target.stmt_count + 1
                            )
                            cf = BlockFrame(kind="case", clause="case", bound_vars=pl.frame_bound)
                            register(
                                replace(
                                    st,
                                    module_vars=mod_after_pop,
                                    module_unread=st.module_unread - pl.reads,
                                    stack=cleaned_anc + (mf, cf),
                                    score=st.score + 15.0,
                                    indents=st.indents + (d + 1,),
                                )
                            )
                        continue

                    if target.stmt_count == 0:
                        continue

                    compatible = False
                    new_clause = kw
                    new_had_exc = target.had_except
                    bonus = 0.0
                    unclosed_inner_ifs = sum(
                        1 for pf in popped_clauses if pf.kind == "if" and pf.clause in ("body", "elif")
                    )

                    for pf in popped_clauses:
                        if pf.only_docstring and pf.kind in ("def", "async_def", "class"):
                            bonus -= 55.0

                    if kw == "elif":
                        if target.kind == "if" and target.clause in ("body", "elif"):
                            compatible = True
                            if (
                                target.cond_sig is not None
                                and pl.cond_sig is not None
                                and target.cond_sig == pl.cond_sig
                            ):
                                bonus += 55.0
                            else:
                                bonus -= 10.0 * unclosed_inner_ifs
                    elif kw == "else":
                        if target.kind == "if" and target.clause in ("body", "elif"):
                            compatible = True
                            bonus += 20.0 - 22.0 * unclosed_inner_ifs
                        elif target.kind in ("for", "async_for", "while") and target.clause == "body":
                            compatible = True
                            bonus += 2.0 - 22.0 * unclosed_inner_ifs
                        elif target.kind == "try" and target.clause == "except" and target.had_except:
                            compatible = True
                            bonus += 5.0 - 22.0 * unclosed_inner_ifs
                    elif kw == "except":
                        if target.kind == "try" and target.clause in ("body", "except"):
                            compatible = True
                            new_had_exc = True
                            bonus += 30.0
                    elif kw == "finally" and target.kind == "try" and target.clause in ("body", "except", "else"):
                        compatible = True
                        bonus += 30.0

                    if not compatible:
                        continue

                    carried_shared = target.shared_vars | (target.local_vars if target.kind == "try" else frozenset())
                    cleaned_anc = tuple(
                        replace(f, unread_writes=f.unread_writes - pl.reads) for f in stack_upto_target[:d]
                    )
                    updated = BlockFrame(
                        kind=target.kind,
                        clause=new_clause,
                        had_except=new_had_exc,
                        name=target.name,
                        params=target.params,
                        bound_vars=pl.frame_bound,
                        cond_vars=target.cond_vars,
                        local_vars=frozenset(),
                        shared_vars=carried_shared,
                        unread_writes=frozenset(),
                        global_vars=target.global_vars,
                        isinstance_vars=pl.isinstance_vars,
                        hasattr_pairs=pl.hasattr_pairs,
                        cond_sig=pl.cond_sig or target.cond_sig,
                        stmt_count=0,
                        only_docstring=False,
                        has_methods=target.has_methods,
                        terminal=False,
                    )
                    register(
                        replace(
                            st,
                            module_vars=mod_after_pop,
                            module_unread=st.module_unread - pl.reads,
                            stack=cleaned_anc + (updated,),
                            score=st.score + bonus,
                            indents=st.indents + (d,),
                        )
                    )
                continue

            # Case 3: Decorator, Primary Header, or Simple Statement
            for d in range(min_d, depth + 1):
                mod_at_d, kept = _pop_frames_with_try_lift(st.module_vars, st.stack, d)
                popped = st.stack[d:]

                if pl.needs_func and not _has_enclosing_func(kept):
                    continue
                if pl.needs_nonlocal and not _has_enclosing_nonlocal_func(kept):
                    continue
                if pl.needs_async and not _has_enclosing_async_func(kept):
                    continue
                if pl.needs_loop and not _has_enclosing_loop(kept):
                    continue
                if d > 0 and kept[-1].kind == "match":
                    continue

                delta = 0.0
                source_indent = chunks[line_idx].source_indent
                if indent_hints and source_indent is not None:
                    delta += max(-2.0, 2.0 - 0.75 * abs(d - source_indent))

                if d > 0 and kept[-1].terminal:
                    delta -= 500.0

                if pl.is_main_guard:
                    delta += 80.0 if d == 0 else -80.0

                if pl.blank_lines_before >= 2 and d == 0:
                    delta += 6.0

                if pl.is_global_stmt:
                    delta += 40.0 if _has_enclosing_func(kept) else -60.0

                if (
                    pl.is_docstring
                    and d > 0
                    and kept[-1].stmt_count == 0
                    and kept[-1].kind in ("def", "async_def", "class")
                ):
                    delta += 30.0

                if pl.needs_loop:
                    delta += 35.0 if _loop_has_guard(kept) else -35.0
                elif pl.is_return_or_raise and _has_enclosing_loop(kept) and not _loop_has_guard(kept):
                    delta -= 45.0

                if pl.kind == "decorator" and pl.is_method_decorator:
                    delta += 50.0 if (d > 0 and kept[-1].kind == "class") else -50.0

                if pl.kind == "primary" and pl.subkind in ("def", "async_def"):
                    if pl.is_method_def:
                        delta += 50.0 if (d > 0 and kept[-1].kind == "class") else -50.0
                    elif d > 0 and kept[-1].kind == "class":
                        delta -= 42.0

                if pl.is_valueless_ann and d > 0 and kept[-1].kind == "class":
                    delta += 25.0

                # PEP-8 ALL_CAPS constant assignments strongly belong at module/class scope
                if (
                    pl.kind == "simple"
                    and pl.writes
                    and not pl.is_import
                    and all(len(w) >= 2 and w.isupper() for w in pl.writes)
                ):
                    if d == 0 or (d > 0 and kept[-1].kind == "class"):
                        delta += 18.0
                    elif _has_enclosing_func(kept):
                        delta -= 12.0

                # Pure overwrite vs dead-store / conditional flag-mutation scoring
                pure_writes = (pl.writes - pl.reads) if (pl.kind == "simple" and not pl.is_import) else frozenset()
                for vw in pure_writes:
                    if vw == "_" or vw.isupper():
                        continue
                    if d == 0 and vw in st.module_unread:
                        delta -= 25.0
                    elif d > 0 and vw in kept[d - 1].unread_writes:
                        delta -= 35.0
                    elif (
                        d > 0
                        and kept[d - 1].kind in ("if", "try", "case")
                        and (vw in st.module_unread or any(vw in kept[anc].unread_writes for anc in range(d - 1)))
                    ):
                        delta += 22.0

                if pl.kind == "primary" and pl.subkind in ("for", "async_for") and pl.frame_bound:
                    for kf in kept:
                        if kf.kind in ("for", "async_for") and (pl.frame_bound & kf.bound_vars):
                            delta -= 45.0

                for m, kf in enumerate(kept):
                    # Class name does not exist directly inside its own class body!
                    if (
                        kf.kind == "class"
                        and kf.name
                        and kf.name in pl.reads
                        and not pl.is_ann_assign
                        and all(inner.kind not in ("def", "async_def") for inner in kept[m + 1 :])
                    ):
                        delta -= 120.0

                    if kf.kind in ("def", "async_def", "class") and kf.name and kf.name in pl.calls:
                        if all(inner.kind not in ("if", "try", "case") for inner in kept[m + 1 :]):
                            delta -= 120.0
                        elif kf.params and not (pl.reads & (kf.params | kf.local_vars)):
                            delta -= 60.0
                    if (
                        kf.kind in ("def", "async_def")
                        and kf.params
                        and kf.stmt_count >= 1
                        and (pl.writes & kf.params)
                        and not (pl.reads & (kf.params | kf.local_vars))
                    ):
                        delta -= 45.0

                outer_at_d = _outer_defined_vars(mod_at_d, kept, d)
                is_def_or_class_or_dec = pl.kind == "decorator" or (
                    pl.kind == "primary" and pl.subkind in ("def", "async_def", "class")
                )

                for pf in popped:
                    if pf.only_docstring and pf.kind in ("def", "async_def", "class") and not is_def_or_class_or_dec:
                        delta -= 55.0
                    if pf.kind == "while" and (pl.writes & pf.cond_vars):
                        delta -= 18.0
                    is_parallel_isinst = (
                        pl.kind == "primary"
                        and pl.subkind == "if"
                        and pl.cond_sig is not None
                        and pl.cond_sig[0] == "isinstance"
                        and pl.cond_sig == pf.cond_sig
                    )
                    for v in pl.reads:
                        if v in pf.bound_vars and v not in outer_at_d:
                            delta -= 90.0 if pf.kind in ("def", "async_def") else 45.0
                        elif (v in pf.local_vars or v in pf.shared_vars) and v not in outer_at_d:
                            delta -= 80.0 if pf.kind in ("def", "async_def") else 35.0
                        elif v in pf.isinstance_vars and not is_parallel_isinst:
                            delta -= 30.0
                    for pair in pl.attr_reads:
                        if pair in pf.hasattr_pairs:
                            delta -= 30.0

                next_pl = parsed[code_indices[step_idx + 1]] if step_idx + 1 < len(code_indices) else None
                active_frame_indices: set[int] = set()
                for m in range(d - 1, -1, -1):
                    if kept[m].kind == "while":
                        if pl.writes & kept[m].cond_vars:
                            active_frame_indices.add(m)
                            delta += 24.0
                            break
                        if (
                            pl.kind == "primary"
                            and pl.subkind == "if"
                            and next_pl is not None
                            and (next_pl.writes & kept[m].cond_vars)
                        ):
                            active_frame_indices.add(m)
                            delta += 28.0
                            break

                for v in pl.reads:
                    crossed_func = False
                    for m in range(d - 1, -1, -1):
                        kf = kept[m]
                        if crossed_func:
                            if kf.kind in ("def", "async_def") and v in kf.params:
                                active_frame_indices.add(m)
                                delta += 18.0
                                break
                            continue
                        if v in kf.bound_vars:
                            active_frame_indices.add(m)
                            delta += 26.0
                            break
                        if v in kf.local_vars or v in kf.shared_vars:
                            # `try: import x except: import x` exports `x` on pop too
                            if kf.kind == "try" and kf.clause != "body" and v in kf.shared_vars and v in kf.local_vars:
                                break
                            active_frame_indices.add(m)
                            delta += 26.0
                            break
                        if kf.kind in ("def", "async_def"):
                            crossed_func = True
                    for m in range(d - 1, -1, -1):
                        kf = kept[m]
                        is_parallel = (
                            pl.kind == "primary"
                            and pl.subkind == "if"
                            and pl.cond_sig is not None
                            and pl.cond_sig == kf.cond_sig
                        )
                        if v in kf.isinstance_vars and not is_parallel:
                            active_frame_indices.add(m)
                            delta += 22.0
                            break

                for pair in pl.attr_reads:
                    for m in range(d - 1, -1, -1):
                        if pair in kept[m].hasattr_pairs:
                            active_frame_indices.add(m)
                            delta += 22.0
                            break

                req_depth = (max(active_frame_indices) + 1) if active_frame_indices else 0

                for m in range(max(req_depth, min_d), d):
                    kf = kept[m]
                    if kf.kind in ("for", "async_for", "while"):
                        delta -= 15.0
                    elif kf.kind == "if":
                        if pl.kind == "primary" and pl.subkind in ("if", "for", "async_for", "while", "def", "class"):
                            delta -= 18.0
                        else:
                            delta -= 10.0
                    elif kf.kind in ("with", "async_with"):
                        delta -= 8.0
                    elif kf.kind == "try":
                        if pl.kind == "primary" and pl.subkind in ("def", "async_def", "class"):
                            delta -= 22.0
                        elif kf.clause == "body":
                            delta -= 6.0
                        else:
                            delta -= 12.0
                    elif kf.kind == "case":
                        delta -= 10.0
                    elif kf.kind == "class":
                        if pl.kind == "primary" and pl.subkind == "class":
                            delta -= 18.0
                        elif kf.has_methods and not pl.writes and not pl.is_docstring:
                            delta -= 20.0
                        elif (
                            not pl.writes
                            and not pl.is_docstring
                            and not (
                                pl.kind == "decorator" or (pl.kind == "primary" and pl.subkind in ("def", "async_def"))
                            )
                        ):
                            delta -= 10.0
                    elif kf.kind in ("def", "async_def"):
                        if pl.is_global_stmt or pl.needs_func or pl.needs_nonlocal:
                            delta += 10.0
                        elif is_def_or_class_or_dec or (kf.params and not (pl.reads & (kf.params | kf.local_vars))):
                            delta -= 12.0
                        else:
                            delta += 4.0

                cleaned_kept = _clear_read_vars(kept, pl.reads)
                new_mod_unread = st.module_unread - pl.reads

                if pl.kind == "decorator":
                    register(
                        SearchState(
                            stack=tuple(cleaned_kept),
                            module_vars=mod_at_d,
                            module_unread=new_mod_unread,
                            pending_dec=d,
                            pending_method_dec=pl.is_method_decorator,
                            score=st.score + delta,
                            indents=st.indents + (d,),
                        )
                    )
                elif pl.kind == "primary":
                    new_mod = mod_at_d | (pl.writes if d == 0 else frozenset())
                    if d == 0 and not pl.is_import:
                        new_mod_unread = new_mod_unread | (pl.writes - pl.reads)
                    if d > 0:
                        pf = cleaned_kept[d - 1]
                        outer_p = _same_lexical_scope_vars(new_mod, kept, d - 1)
                        added_local = pl.writes - outer_p - pf.global_vars
                        cleaned_kept[d - 1] = replace(
                            pf,
                            local_vars=pf.local_vars | added_local,
                            stmt_count=pf.stmt_count + 1,
                            only_docstring=False,
                            has_methods=(pf.has_methods or pl.subkind in ("def", "async_def")),
                            terminal=False,
                        )
                    new_frame = BlockFrame(
                        kind=pl.subkind,
                        name=pl.defined_name,
                        params=(pl.frame_bound if pl.subkind in ("def", "async_def") else frozenset()),
                        bound_vars=pl.frame_bound,
                        cond_vars=pl.cond_vars,
                        isinstance_vars=pl.isinstance_vars,
                        hasattr_pairs=pl.hasattr_pairs,
                        cond_sig=pl.cond_sig,
                    )
                    cleaned_kept.append(new_frame)
                    register(
                        SearchState(
                            stack=tuple(cleaned_kept),
                            module_vars=new_mod,
                            module_unread=new_mod_unread,
                            pending_dec=None,
                            pending_method_dec=False,
                            score=st.score + delta,
                            indents=st.indents + (d,),
                        )
                    )
                else:
                    new_mod = mod_at_d | (pl.writes if d == 0 else frozenset())
                    if d == 0 and not pl.is_import:
                        new_mod_unread = new_mod_unread | pure_writes
                    if d > 0:
                        pf = cleaned_kept[d - 1]
                        new_globals = pf.global_vars | pl.global_decl
                        if pl.global_decl:
                            new_mod = new_mod | pl.global_decl
                        outer_p = _same_lexical_scope_vars(new_mod, kept, d - 1)
                        added_local = pl.writes - outer_p - new_globals
                        added_unread = (pure_writes - new_globals) if not pl.is_import else frozenset()
                        cleaned_kept[d - 1] = replace(
                            pf,
                            local_vars=pf.local_vars | added_local,
                            unread_writes=pf.unread_writes | added_unread,
                            global_vars=new_globals,
                            stmt_count=pf.stmt_count + 1,
                            only_docstring=(pf.stmt_count == 0 and pl.is_docstring),
                            terminal=pl.is_terminal,
                        )
                    register(
                        SearchState(
                            stack=tuple(cleaned_kept),
                            module_vars=new_mod,
                            module_unread=new_mod_unread,
                            pending_dec=None,
                            pending_method_dec=False,
                            score=st.score + delta,
                            indents=st.indents + (d,),
                        )
                    )

        if not next_states:
            return None

        ranked = sorted(next_states.values(), key=lambda s: s.score, reverse=True)
        if len(ranked) <= beam_width:
            beam = ranked
        else:
            # Stratified beam: keep top global states + top representative per depth bucket
            reserve = min(16, beam_width // 4)
            core_limit = beam_width - reserve
            selected: list[SearchState] = ranked[:core_limit]
            seen_ids = {id(s) for s in selected}
            seen_buckets: set[tuple[int, int]] = {
                (len(s.stack), sum(1 for f in s.stack if f.kind in ("def", "async_def"))) for s in selected
            }
            for cand in ranked[core_limit:]:
                bkt = (len(cand.stack), sum(1 for f in cand.stack if f.kind in ("def", "async_def")))
                if bkt not in seen_buckets:
                    seen_buckets.add(bkt)
                    seen_ids.add(id(cand))
                    selected.append(cand)
                    if len(selected) >= beam_width:
                        break
            if len(selected) < beam_width:
                for cand in ranked[core_limit:]:
                    if id(cand) not in seen_ids:
                        selected.append(cand)
                        if len(selected) >= beam_width:
                            break
            beam = selected

    valid_final = [st for st in beam if st.pending_dec is None and all(_can_pop_frame(f) for f in st.stack)]
    if not valid_final:
        return None

    for candidate in valid_final:
        full_indents = [0] * len(chunks)
        for idx_c, ind_val in zip(code_indices, candidate.indents):
            full_indents[idx_c] = ind_val
        next_ind = 0
        for idx_all in range(len(chunks) - 1, -1, -1):
            if parsed[idx_all].kind != "comment":
                next_ind = full_indents[idx_all]
            else:
                full_indents[idx_all] = next_ind

        rendered = render_chunks(chunks, full_indents)
        if is_compilable_python(rendered, filename=filename):
            return full_indents

    return None


# ---------------------------------------------------------------------------
# Public Source & File Reformatting API
# ---------------------------------------------------------------------------


def reformat_source(
    source: str, *, filename: str = "<source>", force: bool = False, beam_width: int = 64, indent_hints: bool = True
) -> ReformatResult:
    """Reconstruct newlines and 4-space indentations for a Python source string.

    Args:
        source: Raw (potentially collapsed or unindented) Python source text.
        filename: Virtual filename used in compiler diagnostics.
        force: Re-run segmentation and indentation inference even if ``source``
            already compiles cleanly.
        beam_width: Beam width for the indentation search.

    Returns:
        A :class:`ReformatResult` containing the repaired source and metrics.

    Raises:
        ReformatterError: If ``source`` cannot be reconstructed into valid Python.
    """
    normalized_source = source.replace("\r\n", "\n").replace("\r", "\n")
    orig_top_lines = [ln for ln in split_top_level_physical_lines(normalized_source) if ln.strip()]
    was_valid = is_compilable_python(normalized_source, filename=filename)

    # Guard against single-line files like `import a # comment code...` where `#`
    # accidentally swallowed the rest of the collapsed program into a comment.
    swallowed_code_in_comment = False
    if was_valid and not force and len(orig_top_lines) == 1 and bool(_find_hashes_outside_strings(orig_top_lines[0])):
        probe_extract = extract_logical_chunks(orig_top_lines[0], split_inline_comments=True)
        if probe_extract is not None and probe_extract[1] > 0:
            swallowed_code_in_comment = True

    if was_valid and not force and not swallowed_code_in_comment:
        tree = ast.parse(normalized_source, filename=filename)
        counts = collect_structural_counts(tree)
        comments = 0
        max_indent = 0
        for line in normalized_source.splitlines():
            stripped = line.lstrip(" ")
            if stripped:
                leading = len(line) - len(stripped)
                max_indent = max(max_indent, leading // 4)
            if stripped.startswith("#"):
                comments += 1
        return ReformatResult(
            source=source,
            was_valid_before=True,
            changed=False,
            logical_statements=counts.statements,
            comments_preserved=comments,
            inline_comments_split=0,
            shell_bridges_commented=0,
            max_indent_level=max_indent,
            counts=counts,
        )

    preprocessed, bridges = isolate_shell_heredoc_bridges(normalized_source)

    # Pass 1: if original input already had multiple physical lines, try without
    # splitting `#` comments first; if single-line collapsed, recover `#` comments first.
    attempt_modes: list[bool] = [False, True] if len(orig_top_lines) > 1 else [True, False]

    chosen_chunks: list[LogicalChunk] | None = None
    chosen_indents: list[int] | None = None
    chosen_split_comments = 0

    for split_comments in attempt_modes:
        extracted = extract_logical_chunks(preprocessed, split_inline_comments=split_comments)
        if extracted is None:
            continue
        chunks, split_cnt = extracted
        indents = infer_indents(chunks, beam_width=beam_width, filename=filename, indent_hints=indent_hints)
        if indents is not None:
            chosen_chunks = chunks
            chosen_indents = indents
            chosen_split_comments = split_cnt
            break

    if chosen_chunks is None or chosen_indents is None:
        msg = f"Unable to reconstruct valid Python syntax for {filename}."
        raise ReformatterError(msg)

    repaired = render_chunks(chosen_chunks, chosen_indents)
    tree = ast.parse(repaired, filename=filename)
    compile(tree, filename=filename, mode="exec")
    counts = collect_structural_counts(tree)

    comments_preserved = sum(1 for ch in chosen_chunks if ch.code.startswith("#") or bool(ch.inline_comment))
    max_ind = max(chosen_indents, default=0)

    return ReformatResult(
        source=repaired,
        was_valid_before=(was_valid and not swallowed_code_in_comment),
        changed=(repaired != source),
        logical_statements=counts.statements,
        comments_preserved=comments_preserved,
        inline_comments_split=chosen_split_comments,
        shell_bridges_commented=bridges,
        max_indent_level=max_ind,
        counts=counts,
    )


def reformat_file(
    path: pathlib.Path, *, in_place: bool = True, force: bool = False, beam_width: int = 64, indent_hints: bool = True
) -> FileStats:
    """Repair a single Python file (in-place by default) and return :class:`FileStats`."""
    t0 = time.perf_counter()
    raw = path.read_text(encoding="utf-8")
    orig_lines = count_physical_lines(raw)
    orig_bytes = len(raw.encode("utf-8"))

    try:
        res = reformat_source(raw, filename=str(path), force=force, beam_width=beam_width, indent_hints=indent_hints)
    except ReformatterError as exc:
        elapsed = (time.perf_counter() - t0) * 1000.0
        return FileStats(
            path=str(path),
            status="failed",
            changed=False,
            was_valid_before=False,
            is_valid_after=False,
            original_lines=orig_lines,
            fixed_lines=orig_lines,
            original_bytes=orig_bytes,
            fixed_bytes=orig_bytes,
            logical_statements=0,
            comments_preserved=0,
            inline_comments_split=0,
            shell_bridges_commented=0,
            max_indent_level=0,
            functions=0,
            classes=0,
            loops=0,
            conditionals=0,
            try_blocks=0,
            ast_nodes=0,
            elapsed_ms=elapsed,
            error=str(exc),
        )

    if in_place and res.changed:
        atomic_write(path, res.source, encoding="utf-8")

    elapsed = (time.perf_counter() - t0) * 1000.0
    fixed_lines = count_physical_lines(res.source)
    fixed_bytes = len(res.source.encode("utf-8"))
    status = "fixed" if res.changed else "unchanged"

    return FileStats(
        path=str(path),
        status=status,
        changed=res.changed,
        was_valid_before=res.was_valid_before,
        is_valid_after=True,
        original_lines=orig_lines,
        fixed_lines=fixed_lines,
        original_bytes=orig_bytes,
        fixed_bytes=fixed_bytes,
        logical_statements=res.logical_statements,
        comments_preserved=res.comments_preserved,
        inline_comments_split=res.inline_comments_split,
        shell_bridges_commented=res.shell_bridges_commented,
        max_indent_level=res.max_indent_level,
        functions=res.counts.functions,
        classes=res.counts.classes,
        loops=res.counts.loops,
        conditionals=res.counts.conditionals,
        try_blocks=res.counts.try_blocks,
        ast_nodes=res.counts.ast_nodes,
        elapsed_ms=elapsed,
    )


def _natural_sort_key(path: pathlib.Path) -> tuple[tuple[int, int | str], ...]:
    """Natural sort key so ``broken2.py`` precedes ``broken10.py``."""
    parts = re.split(r"(\d+)", str(path))
    key: list[tuple[int, int | str]] = []
    for part in parts:
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part))
    return tuple(key)


def discover_python_files(
    targets: Sequence[pathlib.Path], *, excluded_dirs: frozenset[str] = EXCLUDED_SCAN_DIRS
) -> list[pathlib.Path]:
    """Find naturally sorted Python files while pruning excluded subtrees early."""
    found: list[pathlib.Path] = []
    seen: set[pathlib.Path] = set()

    def add_file(path: pathlib.Path) -> None:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            found.append(path)

    for target in targets:
        if target.is_file():
            add_file(target)
            continue
        if not target.is_dir():
            continue

        for root, dirs, names in os.walk(target, followlinks=False):
            dirs[:] = [name for name in dirs if name not in excluded_dirs]
            for name in names:
                if name.endswith(".py"):
                    add_file(pathlib.Path(root) / name)

    found.sort(key=_natural_sort_key)
    return found


def reformat_paths(
    targets: Sequence[pathlib.Path],
    *,
    in_place: bool = True,
    force: bool = False,
    beam_width: int = 64,
    indent_hints: bool = True,
    excluded_dirs: frozenset[str] = EXCLUDED_SCAN_DIRS,
) -> BatchStats:
    """Process multiple files or directories and return aggregate :class:`BatchStats`."""
    files = discover_python_files(targets, excluded_dirs=excluded_dirs)
    file_stats: list[FileStats] = [
        reformat_file(file_path, in_place=in_place, force=force, beam_width=beam_width, indent_hints=indent_hints)
        for file_path in files
    ]

    fixed_files = sum(1 for s in file_stats if s.status == "fixed")
    unchanged_files = sum(1 for s in file_stats if s.status == "unchanged")
    failed_files = sum(1 for s in file_stats if s.status == "failed")

    return BatchStats(
        total_files=len(file_stats),
        fixed_files=fixed_files,
        unchanged_files=unchanged_files,
        failed_files=failed_files,
        original_total_lines=sum(s.original_lines for s in file_stats),
        fixed_total_lines=sum(s.fixed_lines for s in file_stats),
        original_total_bytes=sum(s.original_bytes for s in file_stats),
        fixed_total_bytes=sum(s.fixed_bytes for s in file_stats),
        total_logical_statements=sum(s.logical_statements for s in file_stats),
        total_comments_preserved=sum(s.comments_preserved for s in file_stats),
        total_inline_comments_split=sum(s.inline_comments_split for s in file_stats),
        total_shell_bridges_commented=sum(s.shell_bridges_commented for s in file_stats),
        max_indent_observed=max((s.max_indent_level for s in file_stats), default=0),
        total_functions=sum(s.functions for s in file_stats),
        total_classes=sum(s.classes for s in file_stats),
        total_loops=sum(s.loops for s in file_stats),
        total_conditionals=sum(s.conditionals for s in file_stats),
        total_try_blocks=sum(s.try_blocks for s in file_stats),
        total_ast_nodes=sum(s.ast_nodes for s in file_stats),
        total_elapsed_ms=sum(s.elapsed_ms for s in file_stats),
        files=tuple(file_stats),
    )


def format_stats_report(stats: BatchStats, *, dry_run: bool = False) -> str:
    """Format a human-readable summary table and aggregate statistics report."""
    mode_label = "DRY-RUN (no files written)" if dry_run else "IN-PLACE"
    header = (
        f"Python Indentation Autofixer Report [{mode_label}]\n"
        + "=" * 92
        + "\n"
        + f"{'File':<18} {'Status':<10} {'Lines':>11} {'Bytes':>15} "
        + f"{'Stmts':>6} {'Cmts':>5} {'MaxInd':>6} {'AST':>6} {'Time(ms)':>9}\n"
        + "-" * 92
    )
    rows: list[str] = [header]

    for fs in stats.files:
        name = pathlib.Path(fs.path).name
        if len(name) > 17:
            name = name[:14] + "..."
        lines_col = f"{fs.original_lines}->{fs.fixed_lines}"
        bytes_col = f"{fs.original_bytes}->{fs.fixed_bytes}"
        rows.append(
            f"{name:<18} {fs.status:<10} {lines_col:>11} {bytes_col:>15} "
            f"{fs.logical_statements:>6} {fs.comments_preserved:>5} "
            f"{fs.max_indent_level:>6} {fs.ast_nodes:>6} {fs.elapsed_ms:>9.2f}"
        )
        if fs.error:
            rows.append(f"  ERROR: {fs.error}")

    rows.append("-" * 92)
    tot_lines = f"{stats.original_total_lines}->{stats.fixed_total_lines}"
    tot_bytes = f"{stats.original_total_bytes}->{stats.fixed_total_bytes}"
    rows.append(
        f"{'TOTAL':<18} {f'{stats.fixed_files}/{stats.total_files} fixed':<10} "
        f"{tot_lines:>11} {tot_bytes:>15} "
        f"{stats.total_logical_statements:>6} {stats.total_comments_preserved:>5} "
        f"{stats.max_indent_observed:>6} {stats.total_ast_nodes:>6} "
        f"{stats.total_elapsed_ms:>9.2f}"
    )
    rows.append("=" * 92)
    rows.append(
        "Summary: "
        f"files={stats.total_files} (fixed={stats.fixed_files}, "
        f"unchanged={stats.unchanged_files}, failed={stats.failed_files}), "
        f"inline_comments_recovered={stats.total_inline_comments_split}, "
        f"shell_bridges_commented={stats.total_shell_bridges_commented}, "
        f"functions={stats.total_functions}, classes={stats.total_classes}, "
        f"loops={stats.total_loops}, conditionals={stats.total_conditionals}, "
        f"try_blocks={stats.total_try_blocks}"
    )
    return "\n".join(rows)


def _positive_int(value: str) -> int:
    """Parse a positive integer argument for bounded beam-search width."""
    try:
        number = int(value)
    except ValueError as exc:
        msg = "must be an integer"
        raise argparse.ArgumentTypeError(msg) from exc
    if number < 1:
        msg = "must be at least 1"
        raise argparse.ArgumentTypeError(msg)
    return number


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the standard-library argparse command-line interface."""
    parser = argparse.ArgumentParser(
        description=("Reconstruct missing newlines and 4-space indentation in broken Python files.")
    )
    parser.add_argument(
        "paths",
        nargs="*",
        type=pathlib.Path,
        help="Python files or directories; defaults to a recursive scan of the current directory.",
    )
    parser.add_argument(
        "--dry-run", "--check", action="store_true", help="Analyze and report changes without writing files."
    )
    parser.add_argument("--force", action="store_true", help="Re-infer indentation even when a file already compiles.")
    parser.add_argument(
        "--beam-width",
        type=_positive_int,
        default=64,
        metavar="N",
        help="Beam width for dataflow-guided indentation search (default: 64).",
    )
    parser.add_argument("--json", dest="json_output", action="store_true", help="Output batch statistics as JSON.")
    hint_group = parser.add_mutually_exclusive_group()
    hint_group.add_argument(
        "--indent-hints",
        dest="indent_hints",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Use retained source indentation as a weak search hint.",
    )
    hint_group.add_argument(
        "--no-indent-hints",
        dest="indent_hints",
        action="store_false",
        default=argparse.SUPPRESS,
        help="Ignore retained source indentation during inference.",
    )
    parser.set_defaults(indent_hints=True)
    parser.add_argument(
        "--exclude-dir",
        action="append",
        default=[],
        metavar="NAME",
        help="Also skip this directory name during recursive scans; may be repeated.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the argparse CLI and return a process exit status."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    target_paths: list[pathlib.Path] = args.paths
    if target_paths:
        missing = [path for path in target_paths if not path.exists()]
        if missing:
            for missing_path in missing:
                print(f"error: path does not exist: {missing_path}", file=sys.stderr)
            return 2
    else:
        target_paths = discover_python_files([pathlib.Path()])
        if not target_paths:
            print("No paths specified and no Python files found in current directory.", file=sys.stderr)
            return 2

    excluded_dirs = EXCLUDED_SCAN_DIRS | frozenset(args.exclude_dir)
    stats = reformat_paths(
        target_paths,
        in_place=not args.dry_run,
        force=args.force,
        beam_width=args.beam_width,
        indent_hints=args.indent_hints,
        excluded_dirs=excluded_dirs,
    )
    if args.json_output:
        print(json.dumps(asdict(stats), indent=2))
    else:
        print(format_stats_report(stats, dry_run=args.dry_run))
    return 1 if stats.failed_files else 0


if __name__ == "__main__":
    raise SystemExit(main())
