#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: lazify.py moves heavy top-level imports into using functions.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ AST refactoring CLI that, for every root-level *.py
  file in a directory, finds top-level imports of heavy modules (slow stdlib or any
  third-party module) whose every use is deferred inside function/method bodies, and moves
  each import statement to the top of every function that uses it (after the docstring),
  rewriting the file only when safe and verified.
- Hard "never move" rules: any pathlib/typing/typing_extensions/__future__ import; cheap
  stdlib; local sibling modules (other root .py files or packages in the same directory);
  imports used at module level, in class bodies, decorators, default arguments or
  annotations; files using eval/exec/globals()/locals()/dir()/sys.modules[__name__], star
  imports, duplicate top-level bindings, exports listed in __all__, relative imports, or
  lines that cannot be edited cleanly.
- Shebang "#!/data/data/com.termux/files/usr/bin/env python" (Linux/Termux).
- Stdlib only: argparse, ast, io.BytesIO, json, os, sys, tokenize;
  "from __future__ import annotations".

PUBLIC INTERFACE (exact)
- NEVER_ROOTS = {"__future__", "typing", "typing_extensions", "pathlib"}.
- SLOW_STDLIB_PREFIXES: tuple of 16 dotted prefixes considered slow (>= ~10ms import):
  unittest, importlib.metadata, email.mime, urllib.request, http.cookiejar, http.client,
  multiprocessing, concurrent.futures, xml.etree, xml.dom, xml.sax, zipfile, tarfile,
  logging, inspect, dataclasses.
- STDLIB = sys.stdlib_module_names.
- def module_is_slow(path: str) -> bool: path equals a prefix or starts with prefix + ".".
- class ImportBinding with __init__(self, stmt, kind, root, full, names): stmt is the AST
  node; kind is "import" or "from"; root is the first dotted segment; full is the full
  module path (for plain imports, the first alias's dotted name); names is a list of
  (local_name, imported_name) pairs.
- def classify_import(stmt): ast.Import -> (ImportBinding, None) with local names
  asname-or-first-segment and root/full from the first alias; ast.ImportFrom with a
  level -> (None, "relative"); otherwise (ImportBinding(kind="from", root=module's first
  segment, full=module or "", names=asname-or-name pairs), None).
- class Usage with __slots__ ("class_body", "deferred", "func", "node") and __init__(self,
  node, deferred, func, class_body): node is the ast.Name; deferred True only inside a
  function body; func is the outermost enclosing top-level function (None at module
  level); class_body True inside a class body.
- def collect_uses(tree, name) -> list[Usage]: custom recursive walk starting at each
  top-level statement with deferred=False, empty function stack, in_class=False. Name
  nodes matching `name` record a Usage with the current context and are not descended.
  FunctionDef/AsyncFunctionDef: decorators, arguments (annotations + defaults), returns
  annotation, and type_params are walked in the ENCLOSING context; each body statement is
  walked with deferred=True, the function pushed onto the stack, in_class=False. Lambda:
  args and body walk in the current context (not deferred by itself). ClassDef:
  decorators, bases, keywords, type_params in the current context; body statements with
  in_class=True (deferred unchanged). ast.arguments: posonly/arg/kwonly annotations,
  vararg/kwarg annotations, defaults, and kw_defaults walk in the current context. All
  other nodes: children inherit the context.
- def func_scope_conflict(func, name) -> bool: True when, inside func but not in nested
  function/lambda/class scopes, `name` is bound by a Store/Del Name, mentioned in a
  Global/Nonlocal statement, bound by an Import/ImportFrom alias (local alias = asname,
  or first segment for plain imports, or the imported name for from-imports), an
  except-as target, or when any star import appears anywhere inside func. Nested
  function/lambda/class bodies are scanned with the "own scope" flag off.
- def get_all_names(tree) -> set[str]: string constants of a top-level __all__ assignment
  (Assign targets or AnnAssign target) whose value is a List/Tuple/Set.
- class FileResult with __init__(self, path): attributes path, status ("clean"),
  moved (list), reasons (list), blocked (list), new_src (None).
- def analyze(path, local_modules, apply_edit) -> tuple[FileResult, str | None, str]:
  full analysis/rewrite pipeline (below); returns (result, new source or None, encoding).
- def main(): CLI wiring; entry guard "main()" with no SystemExit.

ANALYSIS PIPELINE (analyze)
- Read the file in binary; detect the encoding via tokenize.detect_encoding on
  BytesIO(raw).readline; decode. ast.parse failures set status "skipped" with reason
  "parse-error: {e}".
- Skip whole file (status "skipped") when the text contains any of "eval(", "exec(",
  "globals(", "locals()", "dir()" (reason "dynamic name access
  (eval/exec/globals/locals/dir)") or "sys.modules[__name__]" (reason
  "sys.modules[__name__]").
- lines = text.splitlines(keepends=True); nl is "\r\n" when any line ends with CRLF
  else "\n".
- Collect top-level Import/ImportFrom statements. Imports nested in top-level Try/If
  blocks are never moved and produce informational reasons
  "conditional import kept: L{lineno}".
- Compute __all__ exports and duplicate top-level binding names (same local name bound
  by more than one top-level import).
- Candidate filtering per top-level import: relative imports -> reason "L{lineno}:
  relative import kept"; NEVER_ROOTS roots are silently never moved; stdlib roots are
  only candidates when the full module path (for from-imports also each full +
  "." + imported name, excluding "*") passes module_is_slow; roots that are local
  sibling modules are skipped; from-imports with a "*" alias -> "L{lineno}: star import
  kept"; any local name exported via __all__ -> "L{lineno}: exported via __all__ kept";
  any local name duplicated -> "L{lineno}: duplicate binding kept".
- For surviving candidates, gather all Name uses of every bound local name. Unused
  imports are left untouched. Any use that is not deferred, or sits in a class body, or
  has no enclosing top-level function marks the import blocked (blocked entry
  "{first line of import source} (module-level/class-body use)"). Otherwise, when any
  target function binds that name in its own scope (func_scope_conflict), record reason
  "L{lineno}: name '{local}' bound in function '{func}' {emdash} kept" (emdash is
  chr(0x2014)) and keep the import. Remaining imports go into the moves map:
  stmt -> (ImportBinding, set of target functions).
- No moves -> status stays "clean". With moves and apply_edit False -> status "changed"
  with no rewrite (dry-run). res.moved records (import source segment, sorted target
  function names).

EDIT PIPELINE (apply_edit True)
- Deletion spans: each moved import must own its whole lines: nothing but whitespace
  before it on its first line, and after its last line only whitespace or a comment;
  otherwise the whole file is skipped with "L{lineno}: import shares its line with other
  code {chr(0x2014)} file skipped".
- Insertion text: the import's source segment (a trailing same-line comment is appended
  with two spaces), split into lines (empty interior lines dropped). Insertion point per
  target function: after a leading string-constant docstring expression when present
  (and the body has more statements), else before the first statement; when that anchor
  statement starts on the same line as the def itself the file is skipped with
  "one-line function '{name}' {chr(0x2014)} file skipped". Lines are re-indented to the
  anchor's indentation (blank lines stay empty); all imports targeting the same
  insertion line form one block followed by a single blank separator line.
- Apply edits back-to-front (descending position): deleting an import span also removes
  the following blank line when the preceding line is blank or the import was at the top
  of the file, avoiding double blanks; insertions write each block line terminated by nl.
- Ensure the result still ends with a newline when the original did. Re-parse with
  ast.parse (failure -> "post-edit parse failure: {e}"); verify on the new tree that
  every use of each moved local is still deferred with an enclosing function that now
  contains an import binding for that name (asname/root-segment for plain imports,
  imported name for from-imports; a star import satisfies any name); failures add
  reasons "verify: module-level use of '{local}' after edit" or "verify: '{local}'
  unresolved in '{func}'" and skip the file. Finally compile(new_src, path, "exec").
  On success status "changed" and new_src is set.

CLI SURFACE (main)
- argparse with no description: positional "repo"; --apply (store_true); --limit
  (type=int, default=0, 0 = no limit); --only (help "comma-separated file names");
  --out-report (default "").
- root_files: sorted *.py regular files directly in the repo directory. local_modules:
  stems of those .py files plus names of subdirectories containing __init__.py.
  --only filters root_files to the comma-separated subset.
- Process files in order, stopping after --limit files (limit counts files visited, not
  changes). With --apply, changed files are rewritten in place using the detected
  encoding and newline="" (line endings preserved).
- Always print one summary line: "files: {n}  changed: {c}  clean: {cl}  skipped: {s}
  imports moved: {m}". Without --out-report, print per-file detail lines: for changed
  files "  {basename}: {first 60 chars of import} -> {sorted function names}"; for
  skipped files "  SKIP {basename}: {first two reasons joined by '; '}".
- With --out-report PATH: write json.dump(..., indent=1) of {"changed": [{"file",
  "moves": [{"import", "functions"}]}], "skipped": [{"file", "reasons"}], "kept_heavy":
  [{"file", "kept"}]} instead of the detail lines.

EDGE CASES & ERROR HANDLING
- Syntax errors, dynamic-name-access patterns, shared lines, one-line functions,
  post-edit parse failures, and verification failures all degrade to "skipped" with the
  file untouched; the run continues.
- Unused imports are never moved. Relative and conditional (try/if) imports are kept.
- Encoding is detected per file (PEP 263) and preserved on rewrite; CRLF files keep CRLF.
- compile() runs as a final gate so a written file is always valid Python for CPython.

NON-FUNCTIONAL
- Pure-stdlib, deterministic, no network. Dry-run by default; only --apply writes.
  Writes are whole-file rewrites (not atomic), one file at a time, after verification.
- Analysis is O(file AST) per import name; the edit applies all changes in a single
  pass over the line list."""

from __future__ import annotations
import argparse
import ast
from io import BytesIO
import json
import os
import sys
import tokenize


NEVER_ROOTS = {"__future__", "typing", "typing_extensions", "pathlib"}

# stdlib modules whose import cost >= ~10ms (measured via -X importtime, py3.12)
SLOW_STDLIB_PREFIXES = (
    "unittest",
    "importlib.metadata",
    "email.mime",
    "urllib.request",
    "http.cookiejar",
    "http.client",
    "multiprocessing",
    "concurrent.futures",
    "xml.etree",
    "xml.dom",
    "xml.sax",
    "zipfile",
    "tarfile",
    "logging",
    "inspect",
    "dataclasses",
)

STDLIB = sys.stdlib_module_names


def module_is_slow(path: str) -> bool:
    return any(path == p or path.startswith(p + ".") for p in SLOW_STDLIB_PREFIXES)


class ImportBinding:
    def __init__(self, stmt, kind, root, full, names):
        self.stmt = stmt
        self.kind = kind  # 'import' | 'from'
        self.root = root  # first segment, e.g. 'requests'
        self.full = full  # full module path
        self.names = names  # [(local_name, imported_name)]


def classify_import(stmt):
    if isinstance(stmt, ast.Import):
        names = [(a.asname or a.name.split(".")[0], a.name) for a in stmt.names]
        root = stmt.names[0].name.split(".")[0]
        return ImportBinding(stmt, "import", root, stmt.names[0].name, names), None
    if stmt.level:
        return None, "relative"
    mod = stmt.module or ""
    names = [(a.asname or a.name, a.name) for a in stmt.names]
    return ImportBinding(stmt, "from", mod.split(".")[0], mod, names), None


class Usage:
    __slots__ = ("class_body", "deferred", "func", "node")

    def __init__(self, node, deferred, func, class_body):
        self.node = node
        self.deferred = deferred
        self.func = func  # outermost enclosing top-level function
        self.class_body = class_body


def collect_uses(tree, name):
    """All Name references to `name` with deferred/blocking context."""
    uses = []

    def walk(node, deferred, fstack, in_class):
        if isinstance(node, ast.Name):
            if node.id == name:
                uses.append(Usage(node, deferred, fstack[0] if fstack else None, in_class))
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # decorators/args/annotations evaluate in the ENCLOSING scope/time
            for e in node.decorator_list:
                walk(e, deferred, fstack, in_class)
            walk(node.args, deferred, fstack, in_class)
            if node.returns:
                walk(node.returns, deferred, fstack, in_class)
            tp = getattr(node, "type_params", None)
            if tp:
                for e in tp:
                    walk(e, deferred, fstack, in_class)
            for s in node.body:
                walk(s, True, fstack + [node], False)
            return
        if isinstance(node, ast.Lambda):
            walk(node.args, deferred, fstack, in_class)
            walk(node.body, deferred, fstack, in_class)
            return
        if isinstance(node, ast.ClassDef):
            for e in node.decorator_list:
                walk(e, deferred, fstack, in_class)
            for e in node.bases:
                walk(e, deferred, fstack, in_class)
            for e in node.keywords:
                walk(e, deferred, fstack, in_class)
            tp = getattr(node, "type_params", None)
            if tp:
                for e in tp:
                    walk(e, deferred, fstack, in_class)
            for s in node.body:
                walk(s, deferred, fstack, True)
            return
        if isinstance(node, ast.arguments):
            for sub in (node.posonlyargs, node.args, node.kwonlyargs):
                for a in sub:
                    if a.annotation:
                        walk(a.annotation, deferred, fstack, in_class)
            for a in (node.vararg, node.kwarg):
                if a is not None and a.annotation:
                    walk(a.annotation, deferred, fstack, in_class)
            for e in node.defaults:
                walk(e, deferred, fstack, in_class)
            for e in node.kw_defaults:
                if e is not None:
                    walk(e, deferred, fstack, in_class)
            return
        for child in ast.iter_child_nodes(node):
            walk(child, deferred, fstack, in_class)

    for s in tree.body:
        walk(s, False, [], False)
    return uses


def func_scope_conflict(func, name):
    """True if `name` is bound in func's own scope (params, assignments,
    imports, except-as) or declared global/nonlocal anywhere inside func."""
    bad = False

    def scan(node, own):
        nonlocal bad
        if isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, (ast.Store, ast.Del)) and own:
            bad = True
        if isinstance(node, (ast.Global, ast.Nonlocal)) and name in node.names:
            bad = True
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.name == "*":
                    bad = True
                local = a.asname or (a.name.split(".")[0] if isinstance(node, ast.Import) else a.name)
                if local == name:
                    bad = True
        if isinstance(node, ast.ExceptHandler) and node.name == name:
            bad = True
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                scan(child, False)  # nested scope bindings shadow only locally
            else:
                scan(child, own)

    scan(func, True)
    return bad


def get_all_names(tree):
    exported = set()
    for s in tree.body:
        targets = s.targets if isinstance(s, ast.Assign) else ([s.target] if isinstance(s, ast.AnnAssign) else [])
        for t in targets:
            if isinstance(t, ast.Name) and t.id == "__all__":
                if isinstance(s.value, (ast.List, ast.Tuple, ast.Set)):
                    for e in s.value.elts:
                        if isinstance(e, ast.Constant) and isinstance(e.value, str):
                            exported.add(e.value)
    return exported


class FileResult:
    def __init__(self, path):
        self.path = path
        self.status = "clean"
        self.moved = []
        self.reasons = []
        self.blocked = []
        self.new_src = None


def analyze(path, local_modules, apply_edit):
    res = FileResult(path)
    with open(path, "rb") as f:
        raw = f.read()
    enc = tokenize.detect_encoding(BytesIO(raw).readline)[0]
    text = raw.decode(enc)
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        res.status = "skipped"
        res.reasons.append(f"parse-error: {e}")
        return res, None, enc

    if any(p in text for p in ("eval(", "exec(", "globals(", "locals()", "dir()")):
        res.status = "skipped"
        res.reasons.append("dynamic name access (eval/exec/globals/locals/dir)")
        return res, None, enc
    if "sys.modules[__name__]" in text:
        res.status = "skipped"
        res.reasons.append("sys.modules[__name__]")
        return res, None, enc

    lines = text.splitlines(keepends=True)
    nl = "\r\n" if any(l.endswith("\r\n") for l in lines) else "\n"

    plain_imports = [s for s in tree.body if isinstance(s, (ast.Import, ast.ImportFrom))]

    # note guarded/conditional imports (kept untouched)
    for s in tree.body:
        if isinstance(s, (ast.Try, ast.If)):
            for sub in ast.walk(s):
                if isinstance(sub, (ast.Import, ast.ImportFrom)):
                    res.reasons.append(f"conditional import kept: L{sub.lineno}")

    exported = get_all_names(tree)

    # duplicate top-level binding guard
    binding_count = {}
    for s in plain_imports:
        ib, _ = classify_import(s)
        if ib is None:
            continue
        for local, _n in ib.names:
            binding_count[local] = binding_count.get(local, 0) + 1
    dup_locals = {k for k, v in binding_count.items() if v > 1}

    moves = {}
    for s in plain_imports:
        ib, _reason = classify_import(s)
        if ib is None:
            res.reasons.append(f"L{s.lineno}: relative import kept")
            continue
        mod_desc = ast.get_source_segment(text, s).strip().split("\n")[0]
        if ib.root in NEVER_ROOTS:
            continue  # never move (rule)
        if ib.root in STDLIB:
            full_paths = [ib.full]
            if ib.kind == "from":
                full_paths += [ib.full + "." + n for _l, n in ib.names if n != "*"]
            if not any(p and module_is_slow(p) for p in full_paths):
                continue  # cheap stdlib
        elif ib.root in local_modules:
            continue  # local sibling module
        if ib.kind == "from" and any(a.name == "*" for a in s.names):
            res.reasons.append(f"L{s.lineno}: star import kept")
            continue
        if any(local in exported for local, _n in ib.names):
            res.reasons.append(f"L{s.lineno}: exported via __all__ kept")
            continue
        if any(local in dup_locals for local, _n in ib.names):
            res.reasons.append(f"L{s.lineno}: duplicate binding kept")
            continue

        all_uses = []
        for local, _n in ib.names:
            all_uses.extend(collect_uses(tree, local))
        if not all_uses:
            continue  # unused import: leave alone
        blocking = [u for u in all_uses if (not u.deferred) or u.class_body or u.func is None]
        if blocking:
            res.blocked.append(f"{mod_desc} (module-level/class-body use)")
            continue
        targets = {u.func for u in all_uses}
        conflict = False
        for f in targets:
            for local, _n in ib.names:
                if func_scope_conflict(f, local):
                    res.reasons.append(f"L{s.lineno}: name '{local}' bound in function '{f.name}' — kept")
                    conflict = True
        if conflict:
            continue
        moves[s] = (ib, targets)

    if not moves:
        return res, None, enc

    for s, (ib, targets) in moves.items():
        res.moved.append((ast.get_source_segment(text, s), sorted(f.name for f in targets)))
    if not apply_edit:
        res.status = "changed"
        return res, None, enc

    # ---------------- perform the edit ----------------
    def seg_lines_of(stmt):
        seg = ast.get_source_segment(text, stmt)
        last = lines[stmt.end_lineno - 1]
        after = last[stmt.end_col_offset :].strip()
        if after.startswith("#"):
            seg = seg + "  " + after
        return [l for l in seg.split("\n") if l != "" or seg.count("\n") == 0], seg

    # deletion spans (must own whole lines)
    del_spans = []
    for s in moves:
        first, last = s.lineno - 1, s.end_lineno - 1
        before = lines[first][: s.col_offset]
        after = lines[last][s.end_col_offset :]
        if before.strip() or (after.strip() and not after.strip().startswith("#")):
            res.status = "skipped"
            res.reasons.append(f"L{s.lineno}: import shares its line with other code — file skipped")
            return res, None, enc
        del_spans.append((first, last, s))

    # insertions grouped by insertion point (one block per function)
    insert_map = {}
    for s, (ib, targets) in sorted(moves.items(), key=lambda kv: kv[0].lineno):
        seg_list, _ = seg_lines_of(s)
        for f in targets:
            stmt0 = f.body[0]
            idx = 0
            if (
                isinstance(stmt0, ast.Expr)
                and isinstance(stmt0.value, ast.Constant)
                and isinstance(stmt0.value.value, str)
                and len(f.body) > 1
            ):
                idx = 1
            anchor = f.body[idx]
            if anchor.lineno == f.lineno:
                res.status = "skipped"
                res.reasons.append(f"one-line function '{f.name}' — file skipped")
                return res, None, enc
            anchorline = lines[anchor.lineno - 1]
            indent = anchorline[: len(anchorline) - len(anchorline.lstrip(" \t"))]
            seg_ind = [indent + l if l.strip() else "" for l in seg_list]
            insert_map.setdefault(anchor.lineno - 1, []).extend(seg_ind)

    inserts = []
    for pos, segs in insert_map.items():
        block = list(segs)
        block.append("")  # single blank separator after the import block
        inserts.append((pos, block))

    out = list(lines)
    events = [(first, "del", (first, last)) for first, last, _s in del_spans]
    events += [(idx, "ins", block) for idx, block in inserts]
    for pos, kind, payload in sorted(events, key=lambda e: -e[0]):
        if kind == "del":
            first, last = payload
            prev_blank = pos > 0 and out[pos - 1].strip() == ""
            nxt_blank = last + 1 < len(out) and out[last + 1].strip() == ""
            del out[first : last + 1]
            if nxt_blank and (prev_blank or first == 0):
                del out[first]
        else:
            block = [l + nl for l in payload]
            out[pos:pos] = block

    new_src = "".join(out)
    if text.endswith("\n") and not new_src.endswith("\n"):
        new_src += "\n" if not nl.endswith("\r\n") else "\r\n"
    try:
        tree2 = ast.parse(new_src)
    except SyntaxError as e:
        res.status = "skipped"
        res.reasons.append(f"post-edit parse failure: {e}")
        return res, None, enc

    # verify: every remaining use of moved names is deferred AND its
    # outermost function now contains an import binding that name
    ok = True
    for s, (ib, _targets) in moves.items():
        for local, _n in ib.names:
            for u in collect_uses(tree2, local):
                if (not u.deferred) or u.class_body or u.func is None:
                    ok = False
                    res.reasons.append(f"verify: module-level use of '{local}' after edit")
                    break
                has_import = False
                for sub in ast.walk(u.func):
                    if isinstance(sub, (ast.Import, ast.ImportFrom)):
                        for a in sub.names:
                            b = a.asname or (a.name.split(".")[0] if isinstance(sub, ast.Import) else a.name)
                            if b == local:
                                has_import = True
                        if isinstance(sub, ast.ImportFrom) and any(a.name == "*" for a in sub.names):
                            has_import = True
                if not has_import:
                    ok = False
                    res.reasons.append(f"verify: '{local}' unresolved in '{u.func.name}'")
    if not ok:
        res.status = "skipped"
        return res, None, enc

    compile(new_src, path, "exec")
    res.status = "changed"
    res.new_src = new_src
    return res, new_src, enc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only", help="comma-separated file names")
    ap.add_argument("--out-report", default="")
    args = ap.parse_args()

    root_files = sorted(
        f for f in os.listdir(args.repo) if f.endswith(".py") and os.path.isfile(os.path.join(args.repo, f))
    )
    local_modules = set()
    for f in os.listdir(args.repo):
        p = os.path.join(args.repo, f)
        if os.path.isfile(p) and f.endswith(".py"):
            local_modules.add(f[:-3])
        elif os.path.isdir(p) and os.path.isfile(os.path.join(p, "__init__.py")):
            local_modules.add(f)

    if args.only:
        keep = set(args.only.split(","))
        root_files = [f for f in root_files if f in keep]

    results = []
    for i, fname in enumerate(root_files):
        if args.limit and i >= args.limit:
            break
        path = os.path.join(args.repo, fname)
        res, new_src, enc = analyze(path, local_modules, apply_edit=args.apply)
        results.append(res)
        if args.apply and res.status == "changed" and new_src is not None:
            with open(path, "w", encoding=enc, newline="") as f:
                f.write(new_src)

    n_changed = sum(1 for r in results if r.status == "changed")
    n_skip = sum(1 for r in results if r.status == "skipped")
    n_clean = sum(1 for r in results if r.status == "clean")
    total_moves = sum(len(r.moved) for r in results)
    print(
        f"files: {len(results)}  changed: {n_changed}  clean: {n_clean}  "
        f"skipped: {n_skip}  imports moved: {total_moves}"
    )

    if args.out_report:
        rep = {
            "changed": [
                {"file": r.path, "moves": [{"import": imp.strip(), "functions": fns} for imp, fns in r.moved]}
                for r in results
                if r.status == "changed"
            ],
            "skipped": [{"file": r.path, "reasons": r.reasons} for r in results if r.status == "skipped"],
            "kept_heavy": [{"file": r.path, "kept": r.blocked} for r in results if r.blocked],
        }
        with open(args.out_report, "w") as f:
            json.dump(rep, f, indent=1)
    else:
        for r in results:
            if r.status == "changed":
                for imp, fns in r.moved:
                    print(f"  {os.path.basename(r.path)}: {imp.strip()[:60]} -> {fns}")
            elif r.status == "skipped":
                print(f"  SKIP {os.path.basename(r.path)}: {'; '.join(r.reasons[:2])}")


if __name__ == "__main__":
    main()
