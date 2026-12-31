#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: fml.py, a LibCST-based formatter CLI that flattens
multi-line print calls, function signatures, and collection literals onto single lines, with
colored diff preview, in-place writes, and a content-addressed undo cache.

PURPOSE & SCOPE
- Single-file Termux-friendly tool. For each given .py file (or each .py file found
  recursively under a given directory), rewrite multi-line constructs onto one line: print
  calls, function definition signatures, and list/dict/set/tuple literals. Constructs that
  contain comments anywhere inside are left untouched. Default mode prints a colored unified
  diff; -w rewrites in place (backing up to a cache for --undo); -o writes the flattened
  result to a chosen file.
- Dependencies: libcst (hard). Stdlib only otherwise: argparse, dataclasses, difflib,
  hashlib, os, sys, pathlib.Path, typing (List, Optional, Set).
- Shebang (first line above the docstring): the Termux env path
  /data/data/com.termux/files/usr/bin/env followed by "python".

PUBLIC INTERFACE (exact top-level names)
- RED = "\033[31m"; GREEN = "\033[32m"; RESET = "\033[0m" (ANSI color escapes as octal).
- CACHE_DIR = Path.home() / ".cache" / "fml".
- EPILOG: exact string used as the argparse epilog. First line "examples:", then nine
  two-space-indented lines, each an invocation followed by spaces (aligned to a common
  column) and its description: "%(prog)s" + "flatten all .py files under cwd";
  "%(prog)s script.py" + "show colored diff of flattening"; "%(prog)s script.py -w" +
  "flatten script.py in place"; "%(prog)s script.py -o flat.py" + "write result to flat.py";
  "%(prog)s src/*.py -w" + "flatten all files in directory"; "%(prog)s src -w" +
  "recursively flatten .py files under src/"; "%(prog)s --undo script.py" + "restore
  script.py from cache"; "%(prog)s --undo src" + "restore all cached files under src/";
  "%(prog)s --undo" + "restore all cached files". argparse substitutes %(prog)s.
- def _patch(node, **changes): apply node.with_changes only with the keyword arguments that
  are real dataclass field names of the node (via dataclasses.fields); return the node
  unchanged when none apply. (Guards against libcst node API differences.)
- class CommentFinder(cst.CSTVisitor): __init__ sets found = False; visit_Comment sets
  found = True.
- def check_comment(node): True iff the subtree rooted at node contains any cst.Comment.
- def _drop_trailing_comma(items): when the last element carries an explicit cst.Comma,
  return the sequence with that comma replaced by cst.MaybeSentinel.DEFAULT; else return the
  items unchanged.
- class UniversalFlattener(cst.CSTTransformer): the core transformer (see SEMANTICS).
- def _cache_key(path: Path) -> str: sha256 hexdigest of str(path.resolve()) encoded UTF-8.
- def cache_save(path: Path, original_source: str) -> None: mkdir CACHE_DIR (parents,
  exist_ok); write the original source to f"{key}.orig" and str(path.resolve()) to
  f"{key}.path", both UTF-8.
- def cache_remove(path: Path) -> None: unlink f"{key}.orig" and f"{key}.path" if present.
- def cache_entries(): generator yielding (resolved_path, key) for every "*.path" file in
  CACHE_DIR whose matching ".orig" exists and whose stored path text re-parses; skip broken
  entries; yield nothing when CACHE_DIR does not exist.
- def undo_file(path: Path) -> int / def undo_all() -> int: see CLI BEHAVIOR.
- def expand_paths(paths: List[Path]) -> List[Path]: directories contribute sorted
  p.rglob("*.py") entries that are files; plain files pass through; anything else prints
  f"Warning: {p} not found, skipping." to stderr; dedupe by resolved path, first wins.
- def run_undo(paths: List[Path]) -> int: see CLI BEHAVIOR.
- def print_diff(filename: str, before: str, after: str): difflib.unified_diff over
  splitlines(keepends=True) with fromfile f"a/{filename}" and tofile f"b/{filename}";
  lines starting with "+" are printed wrapped in GREEN/RESET, "-" in RED/RESET, others bare,
  always with end="" so the embedded newlines carry through.
- def process_file(path: Path, output: Optional[Path], write: bool) -> int: see CLI
  BEHAVIOR.
- def main(): builds argparse and exits via sys.exit; __main__ guard calls main() directly.

TRANSFORMATION SEMANTICS (UniversalFlattener)
- Keep a context_stack of tags. visit_Call pushes "call" only when the call's func is the
  Name "print" and its subtree has no comment; visit_FunctionDef pushes "func";
  visit_List/visit_Dict/visit_Set/visit_Tuple push "list"/"dict"/"set"/"tuple", each only
  when the subtree has no comment. The matching leave_* pops the tag when it is on top of
  the stack.
- While the stack is non-empty (inside a flattenable construct), leave_ hooks rewrite
  whitespace: leave_Comma -> no whitespace before, exactly one space after;
  leave_ParenthesizedWhitespace -> one space; leave_Arg -> empty whitespace_after_arg;
  leave_Parameter -> when it has a comma, one space after that comma; left brackets/parens
  (LeftParen, LeftSquare, LeftCurlyBrace) -> empty whitespace_after; right ones ->
  empty whitespace_before; leave_DictElement -> empty before the colon, one space after.
- leave_Call for a print call additionally sets whitespace_after_func and
  whitespace_before_args to empty and drops the argument list's trailing comma.
- leave_List / leave_Dict / leave_Set drop the trailing comma of their elements;
  leave_Tuple drops it only when it holds more than one element (single-element tuples keep
  their comma so semantics are preserved).
- leave_FunctionDef returns _patch(updated_node, params=updated_node.params) (no structural
  change; flattening comes from the whitespace hooks).

CLI SURFACE
- argparse.ArgumentParser(description="Flatten multi-line constructs in Python files.",
  epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter). Positional paths
  (nargs="*", type=Path, help "Files or directories to flatten (default: .)"); -w/--write
  (store_true, help "Update files in place"); -o/--output (type=Path, help "Write output to
  specific file"); --undo (store_true, help "Restore files from cache instead of
  flattening").
- --undo with -o or -w triggers parser.error("--undo cannot be combined with -o") /
  parser.error("--undo cannot be combined with -w"); otherwise exit with run_undo(paths).
- -o with more than one positional path triggers parser.error("-o can only be used with one
  input file").
- No positional paths defaults to [Path(".")]; expand_paths then selects files; empty
  selection prints "No Python files matched." to stderr and exits 1.
- process_file per file: read UTF-8 (any exception -> stderr f"Error reading {path}: {e}",
  rc 1); cst.parse_module then visit with UniversalFlattener (any exception -> stderr
  f"Error parsing {path}: {e}", rc 1); when the new source equals the original print
  f"{path}: No changes needed." (rc 0); without -w and without -o, print_diff(str(path),
  source, new_source) and return 0; otherwise the target is output if given else the file
  itself, and when target.resolve() == path.resolve() first cache_save(path, source);
  with -o write the new source to the output file and print f"Wrote flattened version to
  {output}"; with -w write a sibling temp file named path.name + ".tmp" then os.replace it
  onto path and print f"Updated {path} in place (run with --undo to restore)."; any write
  exception prints f"Error writing {target}: {e}" to stderr and returns 1.
- run_undo: with no paths, undo_all(). With paths: existing files become targets; resolved
  directories additionally pull in every cache entry whose stored path lies under them
  (Path.relative_to succeeds); missing paths print f"Warning: {p} not found." to stderr;
  dedupe targets by resolved path; when empty print "No files to undo." to stderr and
  return 1; otherwise undo_file each, and return 1 if any failed.
- undo_file: missing f"{key}.orig" -> stderr f"{path}: no cached version found." rc 1;
  restore failure -> stderr f"Error restoring {path}: {e}" rc 1; success writes the cached
  text back to the path, removes the cache entry, prints f"Restored {path} from cache.",
  rc 0.
- undo_all: no entries -> print "Cache is empty; nothing to undo." rc 0; each entry writes
  its .orig content back to the stored path, unlinks .orig and .path, prints
  f"Restored {orig_path}"; failures print f"Error restoring {orig_path}: {e}" to stderr;
  rc 0 when at least one restored else 1.
- Overall exit code: 1 when any processed file failed, else 0.

EDGE CASES & NON-FUNCTIONAL
- Constructs with embedded comments are never flattened (both tag pushing and the
  whitespace rules depend on check_comment).
- Empty collections, single-argument calls, and already-flat code are left unchanged
  ("No changes needed." path).
- The cache is keyed by resolved input path only (sha256); -o to a different file creates
  no cache entry, so --undo cannot restore it.
- In-place rewrites are atomic (temp file + os.replace); cache and -o writes are plain
  write_text calls, UTF-8 everywhere.
- Pure deterministic tree transformation: no timestamps, no config files; output identical
  across runs on the same input."""

import argparse
import ast
import dataclasses
import difflib
import hashlib
import os
import sys
from pathlib import Path
from typing import List, Optional, Set

import libcst as cst

# ANSI colors for diff
RED = "\033[31m"
GREEN = "\033[32m"
RESET = "\033[0m"

CACHE_DIR = Path.home() / ".cache" / "fml"

EPILOG = """\
examples:
  %(prog)s                             flatten all .py files under cwd
  %(prog)s script.py                   show colored diff of flattening
  %(prog)s script.py -w                flatten script.py in place
  %(prog)s script.py -o flat.py        write result to flat.py
  %(prog)s src/*.py -w                 flatten all files in directory
  %(prog)s src -w                      recursively flatten .py files under src/
  %(prog)s --undo script.py            restore script.py from cache
  %(prog)s --undo src                  restore all cached files under src/
  %(prog)s --undo                      restore all cached files
"""


def _patch(node, **changes):
    names = {f.name for f in dataclasses.fields(node)}
    usable = {k: v for k, v in changes.items() if k in names}
    return node.with_changes(**usable) if usable else node


class CommentFinder(cst.CSTVisitor):
    def __init__(self):
        self.found = False

    def visit_Comment(self, node):
        self.found = True


def check_comment(node):
    finder = CommentFinder()
    node.visit(finder)
    return finder.found


def _drop_trailing_comma(items):
    if not items:
        return items
    last = items[-1]
    if hasattr(last, "comma") and isinstance(last.comma, cst.Comma):
        return (*items[:-1], _patch(last, comma=cst.MaybeSentinel.DEFAULT))
    return items


class UniversalFlattener(cst.CSTTransformer):
    """Flattens print calls, function signatures, and collection literals."""

    def __init__(self) -> None:
        super().__init__()
        self.context_stack: List[str] = []

    def _is_flattenable_call(self, node: cst.Call) -> bool:
        return isinstance(node.func, cst.Name) and node.func.value == "print"

    def visit_Call(self, node: cst.Call) -> bool:
        if self._is_flattenable_call(node) and not check_comment(node):
            self.context_stack.append("call")
        return True

    def leave_Call(self, original_node: cst.Call, updated_node: cst.Call) -> cst.Call:
        if not self._is_flattenable_call(original_node):
            return updated_node
        if self.context_stack and self.context_stack[-1] == "call":
            self.context_stack.pop()
        return _patch(
            updated_node,
            whitespace_after_func=cst.SimpleWhitespace(""),
            whitespace_before_args=cst.SimpleWhitespace(""),
            args=_drop_trailing_comma(updated_node.args),
        )

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        if not check_comment(node):
            self.context_stack.append("func")
        return True

    def leave_FunctionDef(self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef) -> cst.FunctionDef:
        if self.context_stack and self.context_stack[-1] == "func":
            self.context_stack.pop()
        return _patch(updated_node, params=updated_node.params)

    def visit_List(self, node: cst.List) -> bool:
        if not check_comment(node):
            self.context_stack.append("list")
        return True

    def leave_List(self, original_node: cst.List, updated_node: cst.List) -> cst.List:
        if self.context_stack and self.context_stack[-1] == "list":
            self.context_stack.pop()
        return _patch(updated_node, elements=_drop_trailing_comma(updated_node.elements))

    def visit_Dict(self, node: cst.Dict) -> bool:
        if not check_comment(node):
            self.context_stack.append("dict")
        return True

    def leave_Dict(self, original_node: cst.Dict, updated_node: cst.Dict) -> cst.Dict:
        if self.context_stack and self.context_stack[-1] == "dict":
            self.context_stack.pop()
        return _patch(updated_node, elements=_drop_trailing_comma(updated_node.elements))

    def visit_Set(self, node: cst.Set) -> bool:
        if not check_comment(node):
            self.context_stack.append("set")
        return True

    def leave_Set(self, original_node: cst.Set, updated_node: cst.Set) -> cst.Set:
        if self.context_stack and self.context_stack[-1] == "set":
            self.context_stack.pop()
        return _patch(updated_node, elements=_drop_trailing_comma(updated_node.elements))

    def visit_Tuple(self, node: cst.Tuple) -> bool:
        if not check_comment(node):
            self.context_stack.append("tuple")
        return True

    def leave_Tuple(self, original_node: cst.Tuple, updated_node: cst.Tuple) -> cst.Tuple:
        if self.context_stack and self.context_stack[-1] == "tuple":
            self.context_stack.pop()
        if len(updated_node.elements) > 1:
            return _patch(updated_node, elements=_drop_trailing_comma(updated_node.elements))
        return updated_node

    def leave_ParenthesizedWhitespace(self, original_node, updated_node):
        if not self.context_stack:
            return updated_node
        return cst.SimpleWhitespace(" ")

    def leave_Comma(self, original_node: cst.Comma, updated_node: cst.Comma) -> cst.Comma:
        if not self.context_stack:
            return updated_node
        return _patch(
            updated_node, whitespace_before=cst.SimpleWhitespace(""), whitespace_after=cst.SimpleWhitespace(" ")
        )

    def leave_Arg(self, original_node: cst.Arg, updated_node: cst.Arg) -> cst.Arg:
        if not self.context_stack:
            return updated_node
        return _patch(updated_node, whitespace_after_arg=cst.SimpleWhitespace(""))

    def leave_Parameter(self, original_node: cst.Parameter, updated_node: cst.Parameter) -> cst.Parameter:
        if not self.context_stack:
            return updated_node
        return _patch(
            updated_node,
            comma=_patch(updated_node.comma, whitespace_after=cst.SimpleWhitespace(" "))
            if updated_node.comma
            else None,
        )

    def leave_LeftParen(self, original_node, updated_node):
        if not self.context_stack:
            return updated_node
        return _patch(updated_node, whitespace_after=cst.SimpleWhitespace(""))

    def leave_RightParen(self, original_node, updated_node):
        if not self.context_stack:
            return updated_node
        return _patch(updated_node, whitespace_before=cst.SimpleWhitespace(""))

    def leave_LeftSquare(self, original_node, updated_node):
        if not self.context_stack:
            return updated_node
        return _patch(updated_node, whitespace_after=cst.SimpleWhitespace(""))

    def leave_RightSquare(self, original_node, updated_node):
        if not self.context_stack:
            return updated_node
        return _patch(updated_node, whitespace_before=cst.SimpleWhitespace(""))

    def leave_LeftCurlyBrace(self, original_node, updated_node):
        if not self.context_stack:
            return updated_node
        return _patch(updated_node, whitespace_after=cst.SimpleWhitespace(""))

    def leave_RightCurlyBrace(self, original_node, updated_node):
        if not self.context_stack:
            return updated_node
        return _patch(updated_node, whitespace_before=cst.SimpleWhitespace(""))

    def leave_DictElement(self, original_node, updated_node):
        if not self.context_stack:
            return updated_node
        return _patch(
            updated_node,
            whitespace_before_colon=cst.SimpleWhitespace(""),
            whitespace_after_colon=cst.SimpleWhitespace(" "),
        )


# --- Cache management -------------------------------------------------------


def _cache_key(path: Path) -> str:
    return hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()


def cache_save(path: Path, original_source: str) -> None:
    """Save the pre-flattened content of ``path`` to the cache."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = _cache_key(path)
    (CACHE_DIR / f"{key}.orig").write_text(original_source, encoding="utf-8")
    (CACHE_DIR / f"{key}.path").write_text(str(path.resolve()), encoding="utf-8")


def cache_remove(path: Path) -> None:
    key = _cache_key(path)
    for ext in (".orig", ".path"):
        f = CACHE_DIR / f"{key}{ext}"
        if f.exists():
            f.unlink()


def cache_entries():
    """Yield ``(resolved_path, key)`` for every entry currently in the cache."""
    if not CACHE_DIR.exists():
        return
    for path_file in CACHE_DIR.glob("*.path"):
        key = path_file.stem
        orig = CACHE_DIR / f"{key}.orig"
        if not orig.exists():
            continue
        try:
            resolved = Path(path_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        yield resolved, key


def undo_file(path: Path) -> int:
    key = _cache_key(path)
    orig = CACHE_DIR / f"{key}.orig"
    if not orig.exists():
        print(f"{path}: no cached version found.", file=sys.stderr)
        return 1
    try:
        path.write_text(orig.read_text(encoding="utf-8"), encoding="utf-8")
    except Exception as e:
        print(f"Error restoring {path}: {e}", file=sys.stderr)
        return 1
    cache_remove(path)
    print(f"Restored {path} from cache.")
    return 0


def undo_all() -> int:
    entries = list(cache_entries())
    if not entries:
        print("Cache is empty; nothing to undo.")
        return 0
    count = 0
    for orig_path, key in entries:
        orig_file = CACHE_DIR / f"{key}.orig"
        try:
            orig_path.write_text(orig_file.read_text(encoding="utf-8"), encoding="utf-8")
            orig_file.unlink()
            (CACHE_DIR / f"{key}.path").unlink()
            print(f"Restored {orig_path}")
            count += 1
        except Exception as e:
            print(f"Error restoring {orig_path}: {e}", file=sys.stderr)
    return 0 if count else 1


# --- Path handling ----------------------------------------------------------


def expand_paths(paths: List[Path]) -> List[Path]:
    """Expand directories recursively (``*.py``) and dedupe the result."""
    result: List[Path] = []
    for p in paths:
        if p.is_dir():
            result.extend(f for f in sorted(p.rglob("*.py")) if f.is_file())
        elif p.is_file():
            result.append(p)
        else:
            print(f"Warning: {p} not found, skipping.", file=sys.stderr)
    seen: Set[Path] = set()
    unique: List[Path] = []
    for p in result:
        rp = p.resolve()
        if rp not in seen:
            seen.add(rp)
            unique.append(p)
    return unique


def run_undo(paths: List[Path]) -> int:
    if not paths:
        return undo_all()

    targets: List[Path] = []
    dirs: List[Path] = []
    for p in paths:
        if p.is_dir():
            dirs.append(p.resolve())
        elif p.is_file():
            targets.append(p)
        else:
            print(f"Warning: {p} not found.", file=sys.stderr)

    # Also include any cached file that lives under a requested directory.
    for orig_path, _key in cache_entries():
        for d in dirs:
            try:
                orig_path.relative_to(d)
                targets.append(orig_path)
                break
            except ValueError:
                continue

    # Deduplicate by resolved path.
    seen: Set[Path] = set()
    unique: List[Path] = []
    for p in targets:
        rp = p.resolve()
        if rp not in seen:
            seen.add(rp)
            unique.append(p)

    if not unique:
        print("No files to undo.", file=sys.stderr)
        return 1

    rc = 0
    for p in unique:
        if undo_file(p) != 0:
            rc = 1
    return rc


# --- File processing --------------------------------------------------------


def print_diff(filename: str, before: str, after: str):
    diff = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f"a/{filename}",
        tofile=f"b/{filename}",
    )
    for line in diff:
        if line.startswith("+"):
            print(f"{GREEN}{line}{RESET}", end="")
        elif line.startswith("-"):
            print(f"{RED}{line}{RESET}", end="")
        else:
            print(line, end="")


def process_file(path: Path, output: Optional[Path], write: bool) -> int:
    try:
        source = path.read_text(encoding="utf-8")
    except Exception as e:
        print(f"Error reading {path}: {e}", file=sys.stderr)
        return 1

    try:
        module = cst.parse_module(source)
        new_module = module.visit(UniversalFlattener())
        new_source = new_module.code
    except Exception as e:
        print(f"Error parsing {path}: {e}", file=sys.stderr)
        return 1

    if source == new_source:
        print(f"{path}: No changes needed.")
        return 0

    if not write and not output:
        print_diff(str(path), source, new_source)
        return 0

    # We are going to overwrite something.
    target = output if output else path
    if target.resolve() == path.resolve():
        cache_save(path, source)

    try:
        if output:
            output.write_text(new_source, encoding="utf-8")
            print(f"Wrote flattened version to {output}")
        else:
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(new_source, encoding="utf-8")
            os.replace(tmp, path)
            print(f"Updated {path} in place (run with --undo to restore).")
    except Exception as e:
        print(f"Error writing {target}: {e}", file=sys.stderr)
        return 1

    return 0


# --- CLI --------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(
        description="Flatten multi-line constructs in Python files.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("paths", nargs="*", type=Path, help="Files or directories to flatten (default: .)")
    parser.add_argument("-w", "--write", action="store_true", help="Update files in place")
    parser.add_argument("-o", "--output", type=Path, help="Write output to specific file")
    parser.add_argument("--undo", action="store_true", help="Restore files from cache instead of flattening")
    args = parser.parse_args()

    if args.undo:
        if args.output:
            parser.error("--undo cannot be combined with -o")
        if args.write:
            parser.error("--undo cannot be combined with -w")
        sys.exit(run_undo(args.paths))

    if args.output and len(args.paths) > 1:
        parser.error("-o can only be used with one input file")

    # No input → recurse the current directory.
    paths = args.paths or [Path(".")]
    files = expand_paths(paths)
    if not files:
        print("No Python files matched.", file=sys.stderr)
        sys.exit(1)

    rc = 0
    for p in files:
        if process_file(p, args.output, args.write) != 0:
            rc = 1
    sys.exit(rc)


if __name__ == "__main__":
    main()
