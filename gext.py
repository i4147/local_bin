#!/data/data/com.termux/files/usr/bin/env python
import os
import sys
import multiprocessing as mp
from concurrent.futures import ThreadPoolExecutor, as_completed

try:
    import libcst as cst
except ImportError:
    print("libcst is required. Install with: pip install libcst")
    raise SystemExit(1)

OUTPUT_DIR = "output"
CLASSES_DIR = os.path.join(OUTPUT_DIR, "classes")
FUNCTIONS_DIR = os.path.join(OUTPUT_DIR, "functions")
CONST_DIR = os.path.join(OUTPUT_DIR, "const")
EXCLUDE_DIRS = {"test", "tests", "examples", "output"}
WORKERS = os.cpu_count() or 8


def is_python_script(path: str) -> bool:
    if path.endswith(".py"):
        return True
    try:
        with open(path, "rb") as f:
            line = f.readline(200)
        return line.startswith(b"#!") and b"python" in line.lower()
    except Exception:
        return False


def collect_files(inputs: list[str]) -> list[str]:
    files: list[str] = []
    for inp in inputs:
        if os.path.isfile(inp):
            if is_python_script(inp):
                files.append(inp)
        elif os.path.isdir(inp):
            for root, dirs, fnames in os.walk(inp):
                dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
                for fname in fnames:
                    if fname.endswith(".py"):
                        files.append(os.path.join(root, fname))
                    else:
                        p = os.path.join(root, fname)
                        if is_python_script(p):
                            files.append(p)
    return files


def is_constant_name(name: str) -> bool:
    return name.isupper()


class _Extractor(cst.CSTVisitor):
    """Recursively extracts every class, function/method, and UPPER_CASE constant.

    Qualified names prevent collisions between nested definitions, e.g.:
        Outer                     -> top-level class
        Outer.Inner               -> nested class
        MyClass.method            -> method
        MyClass.method.inner      -> nested function inside method
        MODULE_CONST              -> module-level constant
        MyClass.MAX_RETRIES       -> class-level constant
    """

    def __init__(self, module: cst.Module):
        self.module = module
        self.names: list[str] = []          # ancestor ClassDef / FunctionDef names
        self.classes: dict[str, str] = {}
        self.funcs: dict[str, str] = {}
        self.consts: dict[str, str] = {}

    def _qualified(self, name: str) -> str:
        return ".".join((*self.names, name)) if self.names else name

    def on_visit(self, node):
        if isinstance(node, cst.ClassDef):
            self.classes[self._qualified(node.name.value)] = self.module.code_for_node(node)
            self.names.append(node.name.value)

        elif isinstance(node, cst.FunctionDef):
            self.funcs[self._qualified(node.name.value)] = self.module.code_for_node(node)
            self.names.append(node.name.value)

        elif isinstance(node, (cst.Assign, cst.AnnAssign)):
            if isinstance(node, cst.Assign):
                for target in node.targets:
                    t = target.target
                    if isinstance(t, cst.Name) and is_constant_name(t.value):
                        self.consts[self._qualified(t.value)] = self.module.code_for_node(node)
                        break
            else:  # AnnAssign
                t = node.target
                if isinstance(t, cst.Name) and is_constant_name(t.value):
                    self.consts[self._qualified(t.value)] = self.module.code_for_node(node)

        return True

    def on_leave(self, node):
        if isinstance(node, (cst.ClassDef, cst.FunctionDef)):
            self.names.pop()
        return True


def extract_from_file(path: str):
    classes: dict[str, str] = {}
    funcs: dict[str, str] = {}
    consts: dict[str, str] = {}

    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            source = f.read()
    except Exception:
        return path, classes, funcs, consts

    try:
        module = cst.parse_module(source)
    except Exception:
        return path, classes, funcs, consts

    try:
        extractor = _Extractor(module)
        module.visit(extractor)
        classes = extractor.classes
        funcs = extractor.funcs
        consts = extractor.consts
    except Exception:
        pass

    return path, classes, funcs, consts


def write_entity(directory: str, name: str, src: str) -> None:
    # Qualified names use "." — flatten directory separators too, just in case.
    safe = name.replace(os.sep, "_").replace("/", "_").replace(".", "__")
    fpath = os.path.join(directory, safe + ".py")
    with open(fpath, "w", encoding="utf-8") as f:
        f.write(src.rstrip() + "\n")


def main():
    from rich.progress import (
        Progress,
        SpinnerColumn,
        BarColumn,
        TextColumn,
        MofNCompleteColumn,
        TimeElapsedColumn,
        TimeRemainingColumn,
    )

    inputs = sys.argv[1:]
    if not inputs:
        inputs = ["."]

    files = collect_files(inputs)
    if not files:
        print("No Python files found.")
        return

    os.makedirs(CLASSES_DIR, exist_ok=True)
    os.makedirs(FUNCTIONS_DIR, exist_ok=True)
    os.makedirs(CONST_DIR, exist_ok=True)

    all_classes: dict[str, str] = {}
    all_funcs: dict[str, str] = {}
    all_consts: dict[str, str] = {}

    workers = min(WORKERS, len(files))
    chunksize = max(1, len(files) // (workers * 4))

    # ── Phase 1: Parse & extract (recursive) ──────────────────
    with Progress(
        SpinnerColumn(),
        TextColumn("[bold blue]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
        transient=False,
    ) as progress:
        task = progress.add_task("Parsing files…", total=len(files))

        with mp.Pool(workers) as pool:
            for _path, classes, funcs, consts in pool.imap_unordered(
                extract_from_file, files, chunksize=chunksize
            ):
                all_classes.update(classes)
                all_funcs.update(funcs)
                all_consts.update(consts)
                progress.advance(task)

    # ── Phase 2: Write extracted entities ─────────────────────
    total_writes = len(all_classes) + len(all_funcs) + len(all_consts)

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold green]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
    ) as progress:
        task = progress.add_task("Writing entities…", total=total_writes)

        with ThreadPoolExecutor(max_workers=16) as executor:
            futures = [
                executor.submit(write_entity, CLASSES_DIR, n, s)
                for n, s in all_classes.items()
            ] + [
                executor.submit(write_entity, FUNCTIONS_DIR, n, s)
                for n, s in all_funcs.items()
            ] + [
                executor.submit(write_entity, CONST_DIR, n, s)
                for n, s in all_consts.items()
            ]
            for _ in as_completed(futures):
                progress.advance(task)

    print(f"Scanned files : {len(files)}")
    print(f"Classes       : {len(all_classes)}")
    print(f"Functions     : {len(all_funcs)}")
    print(f"Constants     : {len(all_consts)}")
    print("Outputs saved to:", OUTPUT_DIR)


if __name__ == "__main__":
    raise SystemExit(main())
