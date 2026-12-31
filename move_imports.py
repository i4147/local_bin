#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: move_imports.py, a stdlib-only import hoister/lazifier CLI.

PURPOSE & SCOPE
- Implement move_imports.py, a single-file Python 3.11+ CLI (Linux/Termux, stdlib only) that
  rewrites Python files by either hoisting late imports (default) to the top of the module or
  moving top-level imports into the functions that use them (--lazy). Report-only by default;
  changes are applied only with --write or per-file confirmation with -i.
- "from __future__ import annotations" at top; runs main() under the __main__ guard with
  sys.exit(main()) wrapped so KeyboardInterrupt exits 130.

CLI SURFACE (exact argparse)
- description: "Hoist misplaced imports, or lazify top-level ones. Reports only, unless --write
  or -i is given."
- positional files: nargs="*", default=["."], help "files or directories (default: current
  directory, recursive)".
- --lazy: store_true, help "move top imports into functions".
- Mutually exclusive group: -3/--third-party (store_true, help "third-party only") and --stdlib
  (store_true, help "stdlib only").
- --keep: action="append", default=[], metavar="MODULE", help "never move this module
  (repeatable)".
- -i/--interactive (help "confirm each file"); --diff ("show a diff"); --write ("apply
  changes"); --backup ("save FILE.py.bak before writing"); --undo ("restore from FILE.py.bak");
  --check ("exit 1 if changes are possible"); --clip ("copy the diff (Termux)"); -v/--verbose
  ("explain skipped imports"); --no-color (store_true, no help text). All boolean flags are
  store_true.
- Exit codes: 2 when any file errored; 1 when --check and at least one file had possible
  changes; else 0. 130 on Ctrl-C.

CONSTANTS & FILTERS
- NEVER_MOVE = {"os", "sys", "pathlib", "__future__"}; SKIP_DIRS = {".git", ".hg", "__pycache__",
  ".venv", "venv", "node_modules", "site-packages", "build", "dist", ".mypy_cache",
  ".ruff_cache"}; FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef); IMPORTS = (ast.Import,
  ast.ImportFrom); COLOR = False module global.
- make_filter(args, path) returns wanted(node): keep = NEVER_MOVE | set(args.keep); tops =
  roots(node); False when tops & keep; with --stdlib: tops <= sys.stdlib_module_names; with
  --third-party: every top t must satisfy t != "." and t not in sys.stdlib_module_names and
  (path.parent / t).is_dir() is False and (path.parent / t + ".py").is_file() is False; with
  neither: True.
- roots(node): ImportFrom -> {"." if node.level else node.module.split(".")[0]}; Import -> first
  dotted component of each alias name. bound_names(node): [alias.asname or
  alias.name.split(".")[0]].

ANALYSIS HELPERS
- is_docstring(stmt): Expr of a str Constant. first_line(stmt): min of stmt.lineno and all
  decorator linenos. loads(node, name): count of ast.Name Load nodes with id == name in
  ast.walk(node).
- signature_names(tree): collect every annotation, default, kw_default, return annotation and
  decorator expression of every function, plus AnnAssign annotations; return the set of
  ast.Name ids found plus, for str Constants inside those expressions, all identifiers matched
  by re.findall(r"[A-Za-z_]\w*", value).
- rebound_names(tree): names bound by anything other than an import: Name in a non-Load context,
  arg nodes, function/class names, non-None ExceptHandler.name, Global/Nonlocal names,
  MatchAs/MatchStar names, MatchMapping.rest.
- outer_functions(body): generator yielding top-level functions and methods at any statement
  nesting depth but not functions nested inside functions (they see closure variables).

SOURCE MODEL (class Source)
- __init__(self, text: str): ast.parse(text); self.lines = re.split(r"(?<=\n)|(?<=\r)(?!\n)",
  text) with empty strings dropped (keeps original line endings); self.nl = "\r\n" if "\r\n" in
  text else "\n".
- alone(node): statement has its line(s) to itself: nothing but whitespace before its start
  (byte-sliced at col_offset) and nothing but whitespace or a comment after its end.
- alone_start(node): nothing but whitespace before the statement start on its first line.
- indent(lineno): leading whitespace of that line. block(node, indent): the statement's lines
  from lineno-1 through end_lineno, each re-indented: strip the old indent via removeprefix,
  rstrip CRLF, prepend the new indent, append self.nl.
- head() -> (at, head_ids): walk tree.body; collect ids of Import/ImportFrom statements that
  appear consecutively after an optional leading docstring (stop at the first other statement);
  at = end_lineno of the last such statement (0 if none, then first_line(body[0]) - 1 when body
  is non-empty). head_ids = ids of imports already at the top.
- apply(removed, added) -> str: ensure the last line ends with a newline; build replace map from
  removed statements {lineno-1: (end_lineno, [])}; for any body/orelse/finalbody block of any
  non-module parent that would become entirely empty (all statements removed), substitute
  indent + "pass" + nl. Emit lines: before consuming line index i, prepend added.get(i, []);
  when i is in replace, emit the replacement and jump i to end_lineno, skipping the statement's
  lines. Return the joined text.

HOIST PLAN (plan_hoist(src, wanted), default mode)
- Candidates: module-level imports not already in head ids (skipped with reason "follows a
  sys.path/os.environ change" once any earlier non-function/class top-level statement's source
  segment contains "sys.path" or "os.environ"), plus the direct imports at the start level of
  every function body (from ast.walk over FUNCS).
- Build meanings: for every import in the whole tree, per bound name record origin tuple
  (level, module, alias.name if alias.asname or ImportFrom else name).
- Per candidate in lineno order: skip when not wanted(node); skip "shares its line with other
  code" when not src.alone(node); skip "name is also bound to something else" when any bound
  name is in rebound_names(tree) or has more than one distinct origin; else it moves.
- Moves are deduplicated by ast.dump against the existing head imports (dumps of head_ids
  statements seed the seen set); the hoisted block = each unique moved statement via
  src.block(node, "") (dedented). Return (moves, {at: block} or {}, skipped) where at is the
  head insertion index.

LAZY PLAN (plan_lazy(src, wanted), --lazy mode)
- signature = signature_names(tree); rebound = rebound_names(tree); funcs = outer_functions;
  exported = string constants of any top-level Assign/AugAssign/AnnAssign whose unparse contains
  "__all__"; every = all top-level import bound names.
- For each top-level import: skip reasons, in order: "star import" (a "*" alias); "shares its
  line with other code"; "used in a signature, decorator or annotation"; "name is rebound or
  imported twice" (rebound or any bound name appearing more than once in every); "listed in
  __all__"; "no use inside a function (re-export or side effect?)" (no outer function loads any
  name); "used at module or class level" (total loads in the whole tree != loads summed over
  the bodies of user functions); "a function using it is a one-liner" (for some user function
  there is no safe insertion point).
- Safe insertion point per user function f: body = f.body minus a leading docstring; line =
  first_line(body[0]); valid when line > f.lineno and (line != body[0].lineno or
  src.alone_start(body[0])); insert at index line - 1. When valid, extend added[line - 1] with
  src.block(node, src.indent(line)) (import block re-indented to the function body).
- Return (moves, added, skipped).

FILE HANDLING
- collect_files(paths): ordered dedup dict; each path expanduser'd; a file is kept when its
  suffix == ".py"; a directory is os.walk'd with dirs pruned to SKIP_DIRS and sorted, names
  sorted, every *.py collected; anything else prints "Skipping {raw}: not a .py file or
  directory" to stderr. Returns list of resolved Paths.
- read(path): read bytes, tokenize.detect_encoding over io.BytesIO(data).readline, return
  (decoded text, encoding).
- atomic_write(path, data): tempfile.mkstemp(dir=path.parent, suffix=".tmp"), write, then
  shutil.copymode(path, tmp) ignoring OSError (Android shared storage rejects chmod), then
  os.replace; unlink the temp file if it still exists in a finally block.
- backup_path(path): path.with_name(path.name + ".bak").
- diff_text(path, old, new): difflib.unified_diff over splitlines with CRLF normalized to LF,
  fromfile f"a/{path.name}", tofile f"b/{path.name}", lineterm="".
- show_diff(diff): print each line colored: "+++"/"---" prefix -> code "1"; "+" -> "32"; "-" ->
  "31"; "@" -> "36"; other lines plain. paint(text, code) wraps in ESC "[{code}m"...ESC "[0m"
  (ESC = chr(27)) only when COLOR is enabled.
- confirm(path): input("Apply changes to {path.name}? [y/N] "), strip().lower() in ("y",
  "yes"); EOFError -> False.
- clipboard(text): run ["termux-clipboard-set"] with input=text.encode(), check=True,
  timeout=10; on success print "Diff copied to clipboard." to stderr; on OSError or
  SubprocessError print "Clipboard failed ({error}). Install: pkg install termux-api plus the
  Termux:API app." to stderr.

MAIN FLOW (main() -> int)
- COLOR = sys.stdout.isatty() and not args.no_color and "NO_COLOR" not in os.environ.
- Per file: with --undo, if a .bak exists os.replace it over the file and print "Restored
  {path}", then continue; otherwise read, build Source, choose plan_lazy when --lazy else
  plan_hoist, run it with make_filter(args, path).
- --verbose prints "{path}:{node.lineno}: kept, {why}" per skipped import.
- When moves exist: new = src.apply(moves, added); compile(new, str(path), "exec",
  dont_inherit=True) as a safety net (SyntaxError caught below); count the file in found; print
  one line per moved import: "{path}:{node.lineno}: " (bold) + ast.unparse(node) (yellow 33);
  build the diff and collect it; show the diff when --diff or --interactive; when
  (--interactive and confirm(path)) or --write: optionally shutil.copyfile to the .bak with
  --backup, then atomic_write(path, new.encode(encoding)) and print "Updated {path}".
- OSError, SyntaxError, ValueError, LookupError per file: count and print "Error in {path}:
  {error}" to stderr.
- After the loop: --clip with collected diffs calls clipboard("\n".join(diffs) + "\n"); return 2
  if errors else (1 if --check and found else 0).

EDGE CASES & NON-FUNCTIONAL
- Files are never modified without --write or confirmed -i; --undo restores the newest .bak;
  writes are atomic (temp + os.replace) with the original encoding and mode preserved;
  CRLF files keep CRLF (Source.nl); multi-line imports are re-indented wholesale; blocks that
  would become empty receive a pass statement; duplicate imports are not duplicated at the
  destination; sys.path/os.environ-dependent late imports are never hoisted; names used in
  signatures, rebound, star-imported, exported via __all__, or used at module level are never
  lazified.
- Public surface (exact): paint(text: str, code: str) -> str; bound_names(node) -> list[str];
  roots(node) -> set[str]; is_docstring(stmt) -> bool; first_line(stmt) -> int;
  signature_names(tree) -> set[str]; rebound_names(tree) -> set[str]; outer_functions(body);
  loads(node, name: str) -> int; class Source with __init__(self, text: str), alone(self,
  node) -> bool, alone_start(self, node) -> bool, indent(self, lineno: int) -> str,
  block(self, node, indent: str) -> list[str], head(self) -> tuple[int, set], apply(self,
  removed: list, added: dict[int, list[str]]) -> str; plan_hoist(src: Source, wanted);
  plan_lazy(src: Source, wanted); collect_files(paths); read(path: Path) -> tuple[str, str];
  atomic_write(path: Path, data: bytes) -> None; backup_path(path: Path) -> Path;
  make_filter(args, path: Path); diff_text(path: Path, old: str, new: str) -> str;
  show_diff(diff: str) -> None; confirm(path: Path) -> bool; clipboard(text: str) -> None;
  parse_args(); main() -> int."""

from __future__ import annotations
import argparse
import ast
import difflib
import io
import os
from pathlib import Path
import re
import shutil
import sys
import tokenize


NEVER_MOVE = {"os", "sys", "pathlib", "__future__"}
SKIP_DIRS = {
    ".git",
    ".hg",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    "site-packages",
    "build",
    "dist",
    ".mypy_cache",
    ".ruff_cache",
}
FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
IMPORTS = (ast.Import, ast.ImportFrom)
COLOR = False


def paint(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if COLOR else text


# --- Analysis ----------------------------------------------------------------
def bound_names(node) -> list[str]:
    return [a.asname or a.name.split(".")[0] for a in node.names]


def roots(node) -> set[str]:
    if isinstance(node, ast.ImportFrom):
        return {"." if node.level else node.module.split(".")[0]}
    return {a.name.split(".")[0] for a in node.names}


def is_docstring(stmt) -> bool:
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)


def first_line(stmt) -> int:
    return min([stmt.lineno] + [d.lineno for d in getattr(stmt, "decorator_list", [])])


def signature_names(tree) -> set[str]:
    """Names used in annotations, defaults and decorators."""
    exprs = []
    for node in ast.walk(tree):
        if isinstance(node, FUNCS):
            a = node.args
            args = a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg]
            exprs += [x.annotation for x in args if x]
            exprs += [node.returns, *a.defaults, *a.kw_defaults, *node.decorator_list]
        elif isinstance(node, ast.AnnAssign):
            exprs.append(node.annotation)
    names = set()
    for expr in filter(None, exprs):
        for n in ast.walk(expr):
            if isinstance(n, ast.Name):
                names.add(n.id)
            elif isinstance(n, ast.Constant) and isinstance(n.value, str):
                names.update(re.findall(r"[A-Za-z_]\w*", n.value))
    return names


def rebound_names(tree) -> set[str]:
    """Names bound by anything other than an import."""
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
            names.add(n.id)
        elif isinstance(n, ast.arg):
            names.add(n.arg)
        elif isinstance(n, (*FUNCS, ast.ClassDef)):
            names.add(n.name)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            names.add(n.name)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            names.update(n.names)
        elif isinstance(n, (ast.MatchAs, ast.MatchStar)) and n.name:
            names.add(n.name)
        elif isinstance(n, ast.MatchMapping) and n.rest:
            names.add(n.rest)
    return names


def outer_functions(body):
    """Top-level functions and methods (nested ones see their closure)."""
    for stmt in body:
        if isinstance(stmt, FUNCS):
            yield stmt
        else:
            yield from outer_functions(ast.iter_child_nodes(stmt))


def loads(node, name: str) -> int:
    return sum(isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load) for n in ast.walk(node))


class Source:
    def __init__(self, text: str):
        self.text = text
        self.tree = ast.parse(text)
        self.lines = [ln for ln in re.split(r"(?<=\n)|(?<=\r)(?!\n)", text) if ln]
        self.nl = "\r\n" if "\r\n" in text else "\n"

    def alone(self, node) -> bool:
        """True if the statement has its line(s) to itself (comments allowed)."""
        head = self.lines[node.lineno - 1].encode()[: node.col_offset].strip()
        tail = self.lines[node.end_lineno - 1].encode()[node.end_col_offset :].strip()
        return not head and (not tail or tail.startswith(b"#"))

    def alone_start(self, node) -> bool:
        return not self.lines[node.lineno - 1].encode()[: node.col_offset].strip()

    def indent(self, lineno: int) -> str:
        line = self.lines[lineno - 1]
        return line[: len(line) - len(line.lstrip())]

    def block(self, node, indent: str) -> list[str]:
        old = self.indent(node.lineno)
        return [
            indent + ln.removeprefix(old).rstrip("\r\n") + self.nl
            for ln in self.lines[node.lineno - 1 : node.end_lineno]
        ]

    def head(self) -> tuple[int, set]:
        """(line index to insert at, ids of imports already at the top)."""
        body, at, ids = self.tree.body, 0, set()
        for i, stmt in enumerate(body):
            if isinstance(stmt, IMPORTS):
                ids.add(id(stmt))
            elif not (i == 0 and is_docstring(stmt)):
                break
            at = stmt.end_lineno
        if not at and body:
            at = first_line(body[0]) - 1
        return at, ids

    def apply(self, removed: list, added: dict[int, list[str]]) -> str:
        lines = list(self.lines)
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += self.nl
        drop = {id(n) for n in removed}
        replace = {n.lineno - 1: (n.end_lineno, []) for n in removed}
        for parent in ast.walk(self.tree):  # never leave a block empty
            for field in ("body", "orelse", "finalbody"):
                block = getattr(parent, field, None)
                if parent is not self.tree and isinstance(block, list) and block and all(id(s) in drop for s in block):
                    n = block[0]
                    replace[n.lineno - 1] = (n.end_lineno, [self.indent(n.lineno) + "pass" + self.nl])
        out, i = [], 0
        while i <= len(lines):
            out += added.get(i, [])
            if i in replace:
                end, new = replace[i]
                out += new
                i = end
            else:
                out += lines[i : i + 1]
                i += 1
        return "".join(out)


# --- Planning ----------------------------------------------------------------
def plan_hoist(src: Source, wanted):
    tree, (at, head_ids) = src.tree, src.head()
    candidates, skipped = [], []

    path_changed = False
    for stmt in tree.body:  # late module-level imports
        if isinstance(stmt, IMPORTS):
            if id(stmt) not in head_ids:
                if path_changed:
                    skipped.append((stmt, "follows a sys.path/os.environ change"))
                else:
                    candidates.append((stmt, None))
        else:
            seg = ast.get_source_segment(src.text, stmt) or ""
            if not isinstance(stmt, (*FUNCS, ast.ClassDef)):
                path_changed |= "sys.path" in seg or "os.environ" in seg

    for func in (n for n in ast.walk(tree) if isinstance(n, FUNCS)):
        candidates += [(s, func) for s in func.body if isinstance(s, IMPORTS)]

    # A name must mean the same thing everywhere before it can become global.
    meanings: dict[str, set] = {}
    for node in (n for n in ast.walk(tree) if isinstance(n, IMPORTS)):
        for alias, name in zip(node.names, bound_names(node)):
            origin = (
                getattr(node, "level", 0),
                getattr(node, "module", None),
                alias.name if alias.asname or isinstance(node, ast.ImportFrom) else name,
            )
            meanings.setdefault(name, set()).add(origin)

    rebound, moves = rebound_names(tree), []
    for node, _ in sorted(candidates, key=lambda c: c[0].lineno):
        names = bound_names(node)
        if not wanted(node):
            continue
        if not src.alone(node):
            skipped.append((node, "shares its line with other code"))
        elif rebound & set(names) or any(len(meanings[n]) > 1 for n in names):
            skipped.append((node, "name is also bound to something else"))
        else:
            moves.append(node)

    block, seen = [], {ast.dump(s) for s in tree.body if id(s) in head_ids}
    for node in moves:
        key = ast.dump(node)
        if key not in seen:
            block += src.block(node, "")
        seen.add(key)
    return moves, {at: block} if block else {}, skipped


def plan_lazy(src: Source, wanted):
    tree = src.tree
    signature, rebound = signature_names(tree), rebound_names(tree)
    funcs = list(outer_functions(tree.body))
    exported = {
        c.value
        for s in tree.body
        if isinstance(s, (ast.Assign, ast.AugAssign, ast.AnnAssign)) and "__all__" in ast.unparse(s)
        for c in ast.walk(s)
        if isinstance(c, ast.Constant)
    }
    every = [n for s in tree.body if isinstance(s, IMPORTS) for n in bound_names(s)]
    moves, added, skipped = [], {}, []

    for node in (s for s in tree.body if isinstance(s, IMPORTS)):
        if not wanted(node):
            continue
        names = bound_names(node)
        users = [f for f in funcs if any(loads(s, n) for s in f.body for n in names)]
        reason = None
        if "*" in names:
            reason = "star import"
        elif not src.alone(node):
            reason = "shares its line with other code"
        elif signature & set(names):
            reason = "used in a signature, decorator or annotation"
        elif rebound & set(names) or any(every.count(n) > 1 for n in names):
            reason = "name is rebound or imported twice"
        elif exported & set(names):
            reason = "listed in __all__"
        elif not users:
            reason = "no use inside a function (re-export or side effect?)"
        elif any(loads(tree, n) != sum(loads(s, n) for f in users for s in f.body) for n in names):
            reason = "used at module or class level"
        else:
            spots = []
            for f in users:
                body = f.body[1:] if is_docstring(f.body[0]) else f.body
                line = first_line(body[0])
                if line > f.lineno and (line != body[0].lineno or src.alone_start(body[0])):
                    spots.append(line - 1)
                else:
                    reason = "a function using it is a one-liner"
        if reason:
            skipped.append((node, reason))
            continue
        moves.append(node)
        for i in spots:
            added.setdefault(i, []).extend(src.block(node, src.indent(i + 1)))
    return moves, added, skipped


# --- Files -------------------------------------------------------------------
def collect_files(paths):
    files = {}
    for raw in paths:
        path = Path(raw).expanduser()
        if path.is_file() and path.suffix == ".py":
            files[path.resolve()] = None
        elif path.is_dir():
            for root, dirs, names in os.walk(path):  # prunes, unlike rglob
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
                for name in sorted(names):
                    if name.endswith(".py"):
                        files[Path(root, name).resolve()] = None
        else:
            print(f"Skipping {raw}: not a .py file or directory", file=sys.stderr)
    return list(files)


def read(path: Path) -> tuple[str, str]:
    data = path.read_bytes()
    encoding = tokenize.detect_encoding(io.BytesIO(data).readline)[0]
    return data.decode(encoding), encoding


def atomic_write(path: Path, data: bytes) -> None:
    import tempfile

    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        try:
            shutil.copymode(path, tmp)
        except OSError:
            pass  # Android shared storage rejects chmod
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def backup_path(path: Path) -> Path:
    return path.with_name(path.name + ".bak")


def make_filter(args, path: Path):
    keep = NEVER_MOVE | set(args.keep)

    def wanted(node) -> bool:
        tops = roots(node)
        if tops & keep:
            return False
        if args.stdlib:
            return tops <= sys.stdlib_module_names
        if args.third_party:
            return all(
                t != "."
                and t not in sys.stdlib_module_names
                and not (path.parent / t).is_dir()
                and not (path.parent / f"{t}.py").is_file()
                for t in tops
            )
        return True

    return wanted


def diff_text(path: Path, old: str, new: str) -> str:
    def split(text):
        return text.replace("\r\n", "\n").splitlines()

    return "\n".join(difflib.unified_diff(split(old), split(new), f"a/{path.name}", f"b/{path.name}", lineterm=""))


def show_diff(diff: str) -> None:
    codes = {"+": "32", "-": "31", "@": "36"}
    for line in diff.splitlines():
        code = "1" if line.startswith(("+++", "---")) else codes.get(line[:1])
        print(paint(line, code) if code else line)


def confirm(path: Path) -> bool:
    try:
        return input(f"Apply changes to {path.name}? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def clipboard(text: str) -> None:
    import subprocess

    try:
        subprocess.run(["termux-clipboard-set"], input=text.encode(), check=True, timeout=10)
        print("Diff copied to clipboard.", file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"Clipboard failed ({error}). Install: pkg install termux-api plus the Termux:API app.", file=sys.stderr)


# --- CLI ---------------------------------------------------------------------
def parse_args():
    p = argparse.ArgumentParser(
        description="Hoist misplaced imports, or lazify top-level ones. Reports only, unless --write or -i is given."
    )
    p.add_argument(
        "files", nargs="*", default=["."], help="files or directories (default: current directory, recursive)"
    )
    p.add_argument("--lazy", action="store_true", help="move top imports into functions")
    group = p.add_mutually_exclusive_group()
    group.add_argument("-3", "--third-party", action="store_true", help="third-party only")
    group.add_argument("--stdlib", action="store_true", help="stdlib only")
    p.add_argument("--keep", action="append", default=[], metavar="MODULE", help="never move this module (repeatable)")
    p.add_argument("-i", "--interactive", action="store_true", help="confirm each file")
    p.add_argument("--diff", action="store_true", help="show a diff")
    p.add_argument("--write", action="store_true", help="apply changes")
    p.add_argument("--backup", action="store_true", help="save FILE.py.bak before writing")
    p.add_argument("--undo", action="store_true", help="restore from FILE.py.bak")
    p.add_argument("--check", action="store_true", help="exit 1 if changes are possible")
    p.add_argument("--clip", action="store_true", help="copy the diff (Termux)")
    p.add_argument("-v", "--verbose", action="store_true", help="explain skipped imports")
    p.add_argument("--no-color", action="store_true")
    return p.parse_args()


def main() -> int:
    global COLOR
    args = parse_args()
    COLOR = sys.stdout.isatty() and not args.no_color and "NO_COLOR" not in os.environ
    files = collect_files(args.files)
    found, errors, diffs = 0, 0, []

    for path in files:
        try:
            if args.undo:
                if backup_path(path).is_file():
                    os.replace(backup_path(path), path)
                    print(f"Restored {path}")
                continue
            text, encoding = read(path)
            src = Source(text)
            plan = plan_lazy if args.lazy else plan_hoist
            moves, added, skipped = plan(src, make_filter(args, path))
            if args.verbose:
                for node, why in skipped:
                    print(f"{path}:{node.lineno}: kept, {why}")
            if not moves:
                continue
            new = src.apply(moves, added)
            compile(new, str(path), "exec", dont_inherit=True)  # safety net
            found += 1
            for node in moves:
                print(paint(f"{path}:{node.lineno}: ", "1") + paint(ast.unparse(node), "33"))
            diff = diff_text(path, text, new)
            diffs.append(diff)
            if args.diff or args.interactive:
                show_diff(diff)
            if confirm(path) if args.interactive else args.write:
                if args.backup:
                    shutil.copyfile(path, backup_path(path))
                atomic_write(path, new.encode(encoding))
                print(f"Updated {path}")
        except (OSError, SyntaxError, ValueError, LookupError) as error:
            errors += 1
            print(f"Error in {path}: {error}", file=sys.stderr)

    if args.clip and diffs:
        clipboard("\n".join(diffs) + "\n")
    if errors:
        return 2
    return 1 if args.check and found else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
