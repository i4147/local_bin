#!/data/data/com.termux/files/usr/bin/env python
"Generate readable markdown documentation from Python sources using libcst."

from __future__ import annotations

import argparse
import importlib
import inspect
import os
import sys
from dataclasses import dataclass, field
from multiprocessing import get_context
from pathlib import Path
from typing import TYPE_CHECKING

import libcst as cst
from dh import atomic_write, SKIP_DIRS
from loguru import logger

logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

DOC_SUFFIXES: frozenset[str] = frozenset({".py", ".pyi", ".pyx", ".pxd"})
FENCE: str = "```"
FileTask = tuple[str, str, str]
ModuleTask = tuple[str, str]


@dataclass
class FunctionInfo:
    "Store name, signature, decorators, doc."

    name: str
    signature: str
    decorators: tuple[str, ...] = ()
    doc: str = ""


@dataclass
class ClassInfo:
    "Store name, signature, decorators, doc, methods."

    name: str
    signature: str
    decorators: tuple[str, ...] = ()
    doc: str = ""
    methods: list[FunctionInfo] = field(default_factory=list)


@dataclass
class ModuleInfo:
    "Store name, doc, functions, classes."

    name: str = ""
    doc: str = ""
    functions: list[FunctionInfo] = field(default_factory=list)
    classes: list[ClassInfo] = field(default_factory=list)

    def is_empty(self) -> bool:
        "Return whether empty."
        return not (self.doc or self.functions or self.classes)


def _libcst_code(module: cst.Module, node: cst.CSTNode) -> str:
    return module.code_for_node(node).strip().rstrip(",").strip()


def _libcst_suite_statements(body: cst.BaseSuite) -> list[cst.BaseStatement]:
    if isinstance(body, (cst.IndentedBlock, cst.SimpleStatementSuite)):
        return list(body.body)
    return []


def _libcst_parameters(module: cst.Module, params: cst.Parameters) -> str:
    parts: list[str] = []
    posonly = list(params.posonly_params)
    parts.extend(_libcst_code(module, item) for item in posonly)
    if posonly:
        parts.append("/")
    parts.extend(_libcst_code(module, item) for item in params.params)
    star_arg = params.star_arg
    if isinstance(star_arg, cst.Param):
        parts.append(_libcst_code(module, star_arg))
    elif isinstance(star_arg, cst.ParamStar) and params.kwonly_params:
        parts.append("*")
    parts.extend(_libcst_code(module, item) for item in params.kwonly_params)
    if params.star_kwarg is not None:
        parts.append(_libcst_code(module, params.star_kwarg))
    return ", ".join(parts)


def _libcst_function_signature(module: cst.Module, node: cst.FunctionDef) -> str:
    keyword = "async def" if node.asynchronous is not None else "def"
    returns = f" -> {_libcst_code(module, node.returns.annotation)}" if node.returns is not None else ""
    return f"{keyword} {node.name.value}({_libcst_parameters(module, node.params)}){returns}"


def _libcst_class_signature(module: cst.Module, node: cst.ClassDef) -> str:
    items = [_libcst_code(module, base) for base in node.bases]
    items.extend(_libcst_code(module, keyword) for keyword in node.keywords)
    if not items:
        return f"class {node.name.value}"
    return f"class {node.name.value}({', '.join(items)})"


def _libcst_decorators(module: cst.Module, node: cst.FunctionDef | cst.ClassDef) -> tuple[str, ...]:
    return tuple(_libcst_code(module, decorator.decorator) for decorator in node.decorators)


def _libcst_collect(
    statements: Sequence[cst.CSTNode],
    prefix: str,
    functions: list[FunctionInfo],
    classes: list[ClassInfo],
    module: cst.Module,
) -> None:
    for node in statements:
        if isinstance(node, cst.FunctionDef):
            name = prefix + node.name.value
            functions.append(
                FunctionInfo(
                    name,
                    _libcst_function_signature(module, node),
                    _libcst_decorators(module, node),
                    node.get_docstring() or "",
                ))
            _libcst_collect(
                _libcst_suite_statements(node.body),
                f"{name}.",
                functions,
                classes,
                module,
            )
        elif isinstance(node, cst.ClassDef):
            name = prefix + node.name.value
            info = ClassInfo(
                name,
                _libcst_class_signature(module, node),
                _libcst_decorators(module, node),
                node.get_docstring() or "",
            )
            classes.append(info)
            _libcst_collect(
                _libcst_suite_statements(node.body),
                f"{name}.",
                info.methods,
                classes,
                module,
            )


def extract_libcst(source: str) -> ModuleInfo:
    "Extract module structure and docstrings using libcst."
    module = cst.parse_module(source)
    info = ModuleInfo(doc=module.get_docstring() or "")
    _libcst_collect(list(module.body), "", info.functions, info.classes, module)
    return info


def _code_block(lines: Sequence[str]) -> list[str]:
    return [FENCE + "python", *lines, FENCE]


def _signature_lines(decorators: tuple[str, ...], signature: str) -> list[str]:
    lines = [f"@{decorator}" for decorator in decorators]
    lines.append(f"{signature}: ...")
    return lines


def render_markdown(info: ModuleInfo) -> str:
    "Render markdown."
    lines: list[str] = [f"# `{info.name}`", ""]
    if info.doc:
        lines.extend(info.doc.splitlines())
        lines.append("")
    if info.functions:
        lines.extend(("## Functions", ""))
        for function in info.functions:
            lines.extend((f"### `{function.name}()`", ""))
            lines.extend(_code_block(_signature_lines(function.decorators, function.signature)))
            lines.append("")
            if function.doc:
                lines.extend(function.doc.splitlines())
            lines.append("")
    if info.classes:
        lines.extend(("## Classes", ""))
        for klass in info.classes:
            lines.extend((f"### `{klass.name}`", ""))
            lines.extend(_code_block(_signature_lines(klass.decorators, klass.signature)))
            lines.append("")
            if klass.doc:
                lines.extend(klass.doc.splitlines())
            lines.append("")
            for method in klass.methods:
                lines.extend((f"#### `{method.name}()`", ""))
                lines.extend(_code_block(_signature_lines(method.decorators, method.signature)))
                lines.append("")
                if method.doc:
                    lines.extend(method.doc.splitlines())
                lines.append("")
    while lines and lines[-1] == "":
        lines.pop()
    collapsed: list[str] = []
    for line in lines:
        if not line and (not collapsed or collapsed[-1] == ""):
            continue
        collapsed.append(line)
    return "\n".join(collapsed) + "\n"


def unique_path(path: Path) -> Path:
    from itertools import count

    if not path.exists():
        return path
    for index in count(1):
        candidate = path.with_name(f"{path.stem}-{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise AssertionError


def save_markdown(out_dir: Path, parts: Sequence[str], content: str) -> Path:
    "Save markdown."
    target = out_dir.joinpath(*parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    target = unique_path(target)
    atomic_write(target, content, encoding="utf-8")
    return target


def module_display_name(path: Path, root: Path) -> str:
    try:
        relative = path.resolve().relative_to(root.resolve())
    except ValueError:
        return path.stem
    parts = list(relative.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    if not parts:
        return root.resolve().name or path.stem
    return ".".join(parts)


def markdown_parts(path: Path, root: Path) -> list[str]:
    try:
        relative = path.resolve().relative_to(root.resolve())
    except ValueError:
        return [f"{path.stem}.md"]
    return list(relative.with_suffix(".md").parts)


def walk_python_files(directory: Path, out_dir: Path) -> Iterator[Path]:
    "Walk python files."
    stack: list[Path] = [directory]
    while stack:
        current = stack.pop()
        try:
            children = sorted(current.iterdir())
        except OSError:
            continue
        for child in children:
            if child.is_dir():
                if child.name in SKIP_DIRS or child.name.startswith("."):
                    continue
                try:
                    if child.resolve() == out_dir:
                        continue
                except OSError:
                    pass
                stack.append(child)
            elif child.suffix in DOC_SUFFIXES:
                yield child


def expand_files(file_roots: Sequence[tuple[Path, Path]], out_dir: Path) -> list[tuple[Path, Path]]:
    """Expand files."""
    seen: set[Path] = set()
    files: list[tuple[Path, Path]] = []
    for path, root in file_roots:
        candidates: Iterator[Path] = walk_python_files(path, out_dir) if path.is_dir() else iter((path,))
        for candidate in candidates:
            key = candidate.resolve()
            if key in seen:
                continue
            seen.add(key)
            files.append((candidate, root))
    files.sort(key=lambda item: str(item[0]))
    return files


def classify_targets(targets: Sequence[str],) -> tuple[list[tuple[Path, Path]], list[str]]:
    """Classify targets."""
    file_roots: list[tuple[Path, Path]] = []
    module_names: list[str] = []
    for target in targets:
        candidate = Path(target)
        if candidate.exists():
            file_roots.append((candidate, candidate if candidate.is_dir() else candidate.parent))
        elif target and all(part.isidentifier() for part in target.split(".")):
            module_names.append(target)
        else:
            print(f"skipped {target}: not an existing path or importable module name")
    return file_roots, module_names


def process_file_task(task: FileTask) -> bool:
    "Process file task."
    file_str, root_str, out_dir_str = task
    path = Path(file_str)
    root = Path(root_str)
    out_dir = Path(out_dir_str)
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"skipped {path}: {exc}")
        return False
    try:
        info = extract_libcst(source)
    except Exception as exc:
        print(f"skipped {path}: {exc}")
        return False
    if info.is_empty():
        return False
    info.name = module_display_name(path, root)
    output = save_markdown(out_dir, markdown_parts(path, root), render_markdown(info))
    print(f"wrote {output}")
    return True


def process_module_task(task: ModuleTask) -> bool:
    "Process module task."
    module_name, out_dir_str = task
    print(f"processing module {module_name}")
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        print(f"skipped module {module_name}: {exc}")
        return False
    info: ModuleInfo | None = None
    try:
        info = extract_libcst(inspect.getsource(module))
    except Exception:
        info = None
    if info is None:
        info = ModuleInfo(name=module_name, doc=inspect.getdoc(module) or "")
    if info.is_empty():
        return False
    info.name = module_name
    parts = module_name.split(".")
    output = save_markdown(Path(out_dir_str), [*parts[:-1], f"{parts[-1]}.md"], render_markdown(info))
    print(f"wrote {output}")
    return True


def build_parser() -> argparse.ArgumentParser:
    """Build parser."""
    parser = argparse.ArgumentParser(
        description="Generate readable markdown documentation from Python sources using libcst.")
    parser.add_argument("targets",
                        nargs="*",
                        help="files, directories or dotted module names (default: current directory)")
    parser.add_argument("-o", "--out", default=None, help="output directory (default: ./<cwd-name>_doc)")
    parser.add_argument("-j", "--workers", type=int, default=8, help="worker processes (default: 8)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    "Run the command-line interface."
    args = build_parser().parse_args(argv)
    cwd = Path.cwd()
    out_dir = (Path(args.out) if args.out else Path(f"{cwd.name}_doc")).resolve()
    file_roots, module_names = classify_targets(args.targets or [str(cwd)])
    files = expand_files(file_roots, out_dir)
    file_tasks: list[FileTask] = [(str(path), str(root), str(out_dir)) for path, root in files]
    module_tasks: list[ModuleTask] = [(name, str(out_dir)) for name in module_names]
    total = len(file_tasks) + len(module_tasks)
    if total == 0:
        print("nothing to process")
        return 0
    workers = max(1, min(args.workers, total))
    print(f"processing {total} target(s) using {workers} worker(s)")
    documented: int
    if workers == 1:
        documented = sum(process_file_task(task) for task in file_tasks)
        documented += sum(process_module_task(task) for task in module_tasks)
    else:
        with get_context("spawn").Pool(workers) as pool:
            documented = sum(pool.imap_unordered(process_file_task, file_tasks, chunksize=1)) if file_tasks else 0
            documented += (sum(pool.imap_unordered(process_module_task, module_tasks, chunksize=1))
                           if module_tasks else 0)
    print(f"documented {documented}/{total} target(s) into {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
