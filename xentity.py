#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: xentity.py, a CLI that extracts top-level
constants, classes, functions and import/try-import blocks from Python files
(LibCST-based) and writes them, grouped by source folder, under ./output/.

PURPOSE & SCOPE
- Termux/Linux script with shebang '#!/data/data/com.termux/files/usr/bin/env
  python' for harvesting entity definitions from a codebase.
- Deps: libcst (parsing plus libcst.metadata positions), rich, and the
  external shared module dh providing SKIP_DIRS (names of directories to
  prune) and atomic_write(path, text).

FUNCTIONAL REQUIREMENTS
- CLI (argparse, no description): positional 'paths' (nargs='*', type=Path,
  default [Path()]); store_true flags '--const', '--class' (dest='classes'),
  '--function', '--import' (dest='imports'). Selected kinds form the
  extraction set; none selected means all of ALL_KINDS.
- File discovery: skip symlinked inputs and files; prune directories in
  dh.SKIP_DIRS or starting with '.'; a file is Python when its suffix is
  '.py', or it has no suffix and its first 200 bytes start with b'#!' and
  contain b'python'; never emit anything under the resolved output dir;
  de-duplicate by resolved path.
- Entity extraction: top-level statements whose kind is wanted are emitted as
  (kind, module.code_for_node(stmt).rstrip()). Kinds: ClassDef -> 'class';
  FunctionDef/AsyncFunctionDef -> 'function'; Assign (any Name target) or
  AnnAssign (Name target) with a constant-style name -> 'const'.
- Import extraction (when 'import' wanted): collect every Import/ImportFrom
  and Try node with its ancestor stack; keep Try nodes containing an import
  below them, reduce to the outermost such Trys, and add all imports not
  below any of those Trys; for each kept node slice the original source lines
  from PositionProvider start.line through end.line (end.line - 1 when
  end.column == 0) and textwrap.dedent the slice.
- Output: per source folder (resolved parent relative to cwd, else
  '_external/<parent-name>'), write OUT_DIR/<folder>/<out_name>; out_name is
  'const.py'/'classes.py'/'funcs.py'/'imports.py' for a single selected kind,
  'extracted.py' otherwise; one file's texts join with a blank line, files in
  a folder likewise; written via dh.atomic_write.
- Progress: one stdout line per file '[i/n] <name> c1|c2|...' with per-kind
  counts (green when > 0, dim when 0) in ORDER; final line 'Done! Processed
  <n> file(s) [kinds=[...]] in <elapsed>.2f s'.

PUBLIC INTERFACE
- OUT_DIR: Path = Path('output'), created at import time via
  mkdir(exist_ok=True) (module-level side effect, no parents=True).
- ALL_KINDS: set[str] = {'class', 'function', 'const', 'import'}; ORDER:
  tuple[str, str, str, str] = ('const', 'class', 'function', 'import').
- _FILENAME_MAP: dict[frozenset[str], str] = single-kind sets to 'const.py',
  'classes.py', 'funcs.py', 'imports.py'.
- _is_const_name(name: str) -> bool: non-empty, .isupper(), and
  name.replace('_', '').isalnum().
- _filter_trys_and_imports(import_nodes: list[tuple[cst.CSTNode,
  tuple[cst.CSTNode, ...]]], try_nodes: list[tuple[cst.CSTNode,
  tuple[cst.CSTNode, ...]]]) -> list[cst.CSTNode]: id()-based; outermost
  import-containing Trys plus imports outside those Trys.
- _cst_classify(node: cst.CSTNode) -> str | None.
- _extract_libcst(src: str, want: set[str]) -> list[tuple[str, str]].
- _is_python_file(path: Path) -> bool; _walk_dir(root: Path) ->
  Iterator[Path] (os.walk, followlinks=False); walk_py_files(inputs:
  list[Path]) -> Iterator[Path].
- _select_kinds(args: argparse.Namespace) -> set[str]: flag union or
  set(ALL_KINDS).
- _output_filename(want: set[str]) -> str: _FILENAME_MAP lookup with
  frozenset(want), fallback 'extracted.py'.
- _worker(task: tuple[str, list[str]]) -> tuple[str, dict[str, int],
  list[str]]: task is (path string, sorted kinds); OSError or
  UnicodeDecodeError on read, or any Exception from extraction, returns
  (path, all-zero counts, no texts).
- _truncate(s: str, w: int) -> str: s when it fits; s[:w] when w <= 1; else
  s[:w - 1] + chr(0x2026) (single-char ellipsis).
- _display(i: int, n: int, path_str: str, counts: dict[str, int],
  want: set[str], console: Console) -> None: rich Text with cyan '[i/n] ',
  file name truncated and ljust-ed to max(console.width - len('[i/n]') -
  digits_and_separators_width - 3, 8), then counts separated by '|';
  printed with highlight=False, soft_wrap=True.
- _rel_folder(py: Path) -> Path.
- main() -> None; __main__ guard: raise SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- LibCST code_for_node preserves decorators, comments and formatting; import
  ranges come from MetadataWrapper + PositionProvider.
- _ImportTryVisitor(cst.CSTVisitor) keeps a node stack; on_visit records
  Import/ImportFrom and Try nodes with tuple(stack) (node pushed after being
  recorded); on_leave pops.
- More than one discovered file -> multiprocessing.Pool(4) with
  imap_unordered(_worker, tasks), results displayed as they arrive and
  collected; a single file is processed inline.

EDGE CASES & ERROR HANDLING
- Unreadable or unparseable files count as processed with zero counts and no
  text; they never abort the run.
- Symlinks never followed; output dir excluded from its own walks; zero files
  -> 'No Python files found.' (yellow) and normal exit.

NON-FUNCTIONAL
- Atomic writes via dh.atomic_write; output subdirs created with
  parents=True, exist_ok=True; elapsed time via time.perf_counter()."""

from __future__ import annotations
import argparse
from collections import defaultdict
import os
from pathlib import Path
import textwrap
import time
from typing import TYPE_CHECKING

from dh import SKIP_DIRS, atomic_write
import libcst as cst
from rich.console import Console


if TYPE_CHECKING:
    from collections.abc import Iterator


OUT_DIR: Path = Path("output")
OUT_DIR.mkdir(exist_ok=True)

ALL_KINDS: set[str] = {"class", "function", "const", "import"}
ORDER: tuple[str, str, str, str] = ("const", "class", "function", "import")

_FILENAME_MAP: dict[frozenset[str], str] = {
    frozenset({"const"}): "const.py",
    frozenset({"class"}): "classes.py",
    frozenset({"function"}): "funcs.py",
    frozenset({"import"}): "imports.py",
}


def _is_const_name(name: str) -> bool:
    return bool(name) and name.isupper() and name.replace("_", "").isalnum()


def _filter_trys_and_imports(
    import_nodes: list[tuple[cst.CSTNode, tuple[cst.CSTNode, ...]]],
    try_nodes: list[tuple[cst.CSTNode, tuple[cst.CSTNode, ...]]],
) -> list[cst.CSTNode]:
    try_ids_with_imports: set[int] = set()
    for _imp, anc in import_nodes:
        for a in anc:
            try_ids_with_imports.add(id(a))

    candidate_trys = [(t, anc) for t, anc in try_nodes if id(t) in try_ids_with_imports]
    candidate_ids = {id(t) for t, _ in candidate_trys}
    outermost_trys = [t for t, anc in candidate_trys if not any(id(a) in candidate_ids for a in anc)]

    try_ids = {id(t) for t in outermost_trys}
    individual_imports = [imp for imp, anc in import_nodes if not any(id(a) in try_ids for a in anc)]
    return outermost_trys + individual_imports


def _cst_classify(node: cst.CSTNode) -> str | None:
    if isinstance(node, cst.ClassDef):
        return "class"
    if isinstance(node, (cst.FunctionDef, cst.AsyncFunctionDef)):
        return "function"
    if isinstance(node, cst.Assign):
        for target in node.targets:
            inner = target.target
            if isinstance(inner, cst.Name) and _is_const_name(inner.value):
                return "const"
    if isinstance(node, cst.AnnAssign) and isinstance(node.target, cst.Name) and _is_const_name(node.target.value):
        return "const"
    return None


class _ImportTryVisitor(cst.CSTVisitor):
    def __init__(self) -> None:
        self.stack: list[cst.CSTNode] = []
        self.imports: list[tuple[cst.CSTNode, tuple[cst.CSTNode, ...]]] = []
        self.trys: list[tuple[cst.CSTNode, tuple[cst.CSTNode, ...]]] = []

    def on_visit(self, node: cst.CSTNode) -> bool:
        if isinstance(node, (cst.Import, cst.ImportFrom)):
            self.imports.append((node, tuple(self.stack)))
        elif isinstance(node, cst.Try):
            self.trys.append((node, tuple(self.stack)))
        self.stack.append(node)
        return True

    def on_leave(self, original_node: cst.CSTNode) -> None:
        self.stack.pop()


def _extract_libcst(src: str, want: set[str]) -> list[tuple[str, str]]:

    from libcst.metadata import MetadataWrapper, PositionProvider

    module = cst.parse_module(src)
    out: list[tuple[str, str]] = []

    for stmt in module.body:
        kind = _cst_classify(stmt)
        if kind in want:
            # code_for_node preserves decorators, comments, and original formatting
            out.append((kind, module.code_for_node(stmt).rstrip()))

    if "import" in want:
        wrapper = MetadataWrapper(module)
        positions = wrapper.resolve(PositionProvider)
        visitor = _ImportTryVisitor()
        wrapper.module.visit(visitor)
        result = _filter_trys_and_imports(visitor.imports, visitor.trys)
        lines = src.splitlines()
        for node in result:
            pos = positions[node]
            start_line = pos.start.line
            end_line = pos.end.line if pos.end.column > 0 else pos.end.line - 1
            text = "\n".join(lines[start_line - 1 : end_line])
            out.append(("import", textwrap.dedent(text)))

    return out


def _is_python_file(path: Path) -> bool:
    if path.is_symlink():
        return False
    if path.suffix == ".py":
        return True
    if path.suffix:
        return False
    try:
        with open(path, "rb") as f:
            first = f.readline(200)
    except OSError:
        return False
    return first.startswith(b"#!") and b"python" in first


def _walk_dir(root: Path) -> Iterator[Path]:

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        base = Path(dirpath)
        for fn in filenames:
            p = base / fn
            if p.is_symlink():
                continue
            if _is_python_file(p):
                yield p


def walk_py_files(inputs: list[Path]) -> Iterator[Path]:
    seen: set[Path] = set()
    out_resolved = OUT_DIR.resolve()
    for inp in inputs:
        if inp.is_symlink():
            continue
        if inp.is_file():
            if _is_python_file(inp):
                rp = inp.resolve()
                if rp not in seen and out_resolved not in rp.parents:
                    seen.add(rp)
                    yield inp
        elif inp.is_dir():
            for p in _walk_dir(inp):
                rp = p.resolve()
                if rp in seen or out_resolved in rp.parents:
                    continue
                seen.add(rp)
                yield p


def _select_kinds(args: argparse.Namespace) -> set[str]:
    want: set[str] = set()
    if args.const:
        want.add("const")
    if args.classes:
        want.add("class")
    if args.function:
        want.add("function")
    if args.imports:
        want.add("import")
    return want or set(ALL_KINDS)


def _output_filename(want: set[str]) -> str:
    return _FILENAME_MAP.get(frozenset(want), "extracted.py")


def _worker(task: tuple[str, list[str]]) -> tuple[str, dict[str, int], list[str]]:
    path_str, want_list = task
    want = set(want_list)
    path = Path(path_str)
    try:
        src_str = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return path_str, dict.fromkeys(want, 0), []

    try:
        items = _extract_libcst(src_str, want)
    except Exception:
        return path_str, dict.fromkeys(want, 0), []

    counts: dict[str, int] = dict.fromkeys(want, 0)
    texts: list[str] = []
    for kind, text in items:
        counts[kind] = counts.get(kind, 0) + 1
        texts.append(text)
    return path_str, counts, texts


def _truncate(s: str, w: int) -> str:
    if len(s) <= w:
        return s
    if w <= 1:
        return s[:w]
    return s[: w - 1] + "…"


def _display(i: int, n: int, path_str: str, counts: dict[str, int], want: set[str], console: Console) -> None:

    from rich.text import Text

    ordered = [k for k in ORDER if k in want]
    pairs: list[tuple[int, str]] = []
    for k in ordered:
        v = counts.get(k, 0)
        pairs.append((v, "green" if v > 0 else "dim"))

    counts_len = sum(len(str(v)) for v, _ in pairs) + max(0, len(pairs) - 1)
    idx = f"[{i}/{n}]"
    fname = Path(path_str).name
    width = console.width or 80
    fname_w = max(width - len(idx) - counts_len - 3, 8)
    fname_disp = _truncate(fname, fname_w).ljust(fname_w)

    text = Text()
    text.append(idx + " ", style="cyan")
    text.append(fname_disp)
    text.append(" ")
    for j, (v, color) in enumerate(pairs):
        if j > 0:
            text.append("|")
        text.append(str(v), style=color)
    console.print(text, highlight=False, soft_wrap=True)


def _rel_folder(py: Path) -> Path:
    try:
        return py.resolve().parent.relative_to(Path.cwd().resolve())
    except ValueError:
        return Path("_external") / py.resolve().parent.name


def main() -> None:

    import multiprocessing as mp

    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*", type=Path)
    ap.add_argument("--const", action="store_true")
    ap.add_argument("--class", dest="classes", action="store_true")
    ap.add_argument("--function", action="store_true")
    ap.add_argument("--import", dest="imports", action="store_true")
    args = ap.parse_args()

    want = _select_kinds(args)
    inputs = args.paths or [Path()]
    console = Console()

    start = time.perf_counter()
    files = list(walk_py_files(inputs))
    n = len(files)

    if n == 0:
        console.print("[yellow]No Python files found.[/yellow]")
        return

    tasks = [(str(f), sorted(want)) for f in files]
    results: list[tuple[str, dict[str, int], list[str]]] = []

    if n > 1:
        with mp.Pool(4) as pool:
            for i, res in enumerate(pool.imap_unordered(_worker, tasks), 1):
                results.append(res)
                _display(i, n, res[0], res[1], want, console)
    else:
        for i, task in enumerate(tasks, 1):
            res = _worker(task)
            results.append(res)
            _display(i, n, res[0], res[1], want, console)

    out_name = _output_filename(want)
    folder_items: defaultdict[Path, list[str]] = defaultdict(list)
    for path_str, _counts, texts in results:
        if texts:
            folder_items[_rel_folder(Path(path_str))].append("\n\n".join(texts))

    for folder, contents in folder_items.items():
        if not contents:
            continue
        out_file = OUT_DIR / folder / out_name
        out_file.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(out_file, "\n\n".join(contents))

    elapsed = time.perf_counter() - start
    console.print(f"[bold]Done![/bold] Processed {n} file(s) [kinds={sorted(want)}] in {elapsed:.2f}s")


if __name__ == "__main__":
    raise SystemExit(main())
