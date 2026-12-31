#!/data/data/com.termux/files/usr/bin/env python
"""PROMPT: pycompare.py, a CLI that analyzes Python
files in parallel (top-level symbols plus significant-line sets), compares
them for shared definitions and duplicate lines, and writes a JSON report.

PURPOSE & SCOPE
- Termux/Linux script with shebang '#!/data/data/com.termux/files/usr/bin/env
  python'. Detects overlap between Python files: common top-level functions,
  classes and constants, plus counts of identical stripped source lines.
- Deps: rich (Console/Progress, all on stderr). Stdlib: argparse, ast, json,
  os, multiprocessing, datetime, itertools.combinations, pathlib.

FUNCTIONAL REQUIREMENTS
- CLI: positional 'inputs' (nargs='*', default=['.'], help "files or
  directories to scan (default: '.')"); '-o/--output' (default
  'py_compare_report.json', help 'JSON report path (default:
  py_compare_report.json)'); '-j/--jobs' (type=int, default=cpu_count(),
  help 'number of worker processes (default: CPU count)').
- collect_files: a file input is kept only with suffix '.py' (else rich
  warning "[yellow]Warning:[/] skipping non-.py file '<item>'"); a directory
  is os.walk'ed with dirnames pruned to those not starting with '.' and not
  in SKIP_DIRS, collecting '*.py'; a nonexistent input warns "[yellow]
  Warning:[/] '<item>' does not exist". Output: sorted, de-duplicated,
  resolved path strings.
- When any input is a directory, collection runs under console.status
  "Scanning for .py files..." and analysis shows a transient rich progress
  bar; otherwise analysis runs silently.
- Analyze each file: read utf-8, ast.parse; on SyntaxError, UnicodeDecodeError
  or OSError produce {'path', 'error': f'{type(exc).__name__}: {exc}'}; else
  {'path', 'error': None, 'symbols': ..., 'lines': ...}.
- Analysis choice: zero valid files -> {'mode': 'none'}; exactly two valid ->
  compare_pair; otherwise compare_all(valid).
- Report file (json.dump, indent=2, utf-8) at args.output with keys:
  'generated_at' (datetime.now(timezone.utc).isoformat()), 'inputs',
  'files_analyzed' (to_rel of each valid path), 'skipped'
  ([{'path': to_rel, 'error'}]), then the analysis dict merged in.
- Console (stderr): 'Analyzed <N> file(s), skipped <M>.', then print_summary
  when any file is valid, then 'Report saved to <output>' (green path).
- Exit code 1 when no .py files found (rich '[red]Error:[/] no .py files
  found') or when every file failed; else 0.

PUBLIC INTERFACE
- CATEGORIES: tuple[str, str, str] = ('functions', 'classes', 'constants').
- SKIP_DIRS: set[str] = {'__pycache__', 'venv', 'env', 'node_modules',
  'site-packages', 'build', 'dist'}.
- console = Console(stderr=True).
- to_rel(p: Path) -> str: os.path.relpath(p, Path(p).parent.resolve()); with
  resolved inputs this is just the file's base name.
- compare_all(results: list[dict]) -> dict: 'common_entities' maps each
  category to {name: sorted files} for names defined by more than one file;
  'pairwise' has one entry per 2-combination: {'files': [to_rel(a), to_rel(b)],
  <cat>: sorted intersection, 'lines_common': len(a_lines & b_lines)}, and
  with exactly two results also 'only_in_first'/'only_in_second' dicts
  ({<cat>: len difference, 'lines': len difference}); more than two results
  adds 'common_to_all' ({<cat>: sorted intersection over all, 'lines': len}).
- is_constant_name(name: str) -> bool: strip '_' from both ends, non-empty
  and .isupper() (e.g. MAX_SIZE, _DEBUG).
- extract_symbols(tree: ast.Module) -> dict[str, set[str]]: top-level
  FunctionDef/AsyncFunctionDef -> 'functions'; ClassDef -> 'classes';
  Assign and AnnAssign Name targets passing is_constant_name -> 'constants'.
- significant_lines(source: str) -> set[str]: stripped lines, dropping blanks
  and lines starting with '#'.
- analyze_file(path: str) -> dict: worker payload described above.
- collect_files(inputs: list[str]) -> list[str].
- run_analysis(files: list[str], jobs: int, show_progress: bool) ->
  list[dict]: multiprocessing Pool with min(jobs, len(files)) processes;
  pool.map without progress, pool.imap_unordered with Progress (columns:
  SpinnerColumn, TextColumn('[bold blue]Analyzing'), BarColumn,
  MofNCompleteColumn, TaskProgressColumn, TimeElapsedColumn,
  TextColumn('[dim]{task.fields[current]}'); transient=True, console=console,
  field 'current' = current file name); results always sorted by 'path'.
- compare_pair(a: dict, b: dict) -> dict: {'mode': 'pairwise', 'symbols':
  {<cat>: {'common': sorted &, 'only_in_first': sorted -, 'only_in_second':
  sorted -}}, 'lines': {'common': len &, 'only_in_first': len -,
  'only_in_second': len -}}.
- compare_many(results: list[dict]) -> dict: {'mode': 'multi' when more than
  one result else 'single', 'symbols': {<cat>: {'common_to_all': sorted}},
  'lines': {'common_to_all': len}, 'per_file': {path: {<cat>: count,
  'lines': count}}} (public helper; not used by main).
- print_summary(analysis: dict) -> None: per category '<Cat> shared by 2+
  files: <n>' with a bold label, then 'File pairs compared: <n>'.
- main() -> int; __main__ guard: raise SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- CPU-bound parsing is parallelized with a multiprocessing Pool; analyze_file
  must remain a module-level picklable function.
- All human output goes through the rich stderr console; only the JSON report
  is a file on disk.

EDGE CASES & ERROR HANDLING
- Unreadable or unparsable files are reported under 'skipped' and excluded
  from comparisons; they never abort the run.
- Hidden directories and SKIP_DIRS are pruned during directory traversal.

NON-FUNCTIONAL
- Deterministic report: files sorted, symbol lists sorted, results ordered by
  path; wall-clock time appears only in 'generated_at'."""

from __future__ import annotations
import argparse
import ast
from datetime import datetime, timezone
from itertools import combinations
import json
import os
from pathlib import Path

from rich.console import Console


CATEGORIES: tuple[str, str, str] = ("functions", "classes", "constants")
SKIP_DIRS: set[str] = {"__pycache__", "venv", "env", "node_modules", "site-packages", "build", "dist"}
console = Console(stderr=True)


def to_rel(p: Path) -> str:
    base_dir = Path(p).parent.resolve()
    return os.path.relpath(p, base_dir)


def compare_all(results: list[dict]) -> dict:
    # Map each entity name to the files that define it.
    owners = {cat: {} for cat in CATEGORIES}
    for r in results:
        for cat in CATEGORIES:
            for name in r["symbols"][cat]:
                owners[cat].setdefault(name, []).append(to_rel(r["path"]))
    common_entities = {
        cat: {name: sorted(files) for name, files in sorted(owners[cat].items()) if len(files) > 1}
        for cat in CATEGORIES
    }
    # Pairwise comparison for every combination of two files.
    pairwise = []
    for a, b in combinations(results, 2):
        entry = {"files": [to_rel(a["path"]), to_rel(b["path"])]}
        for cat in CATEGORIES:
            sa, sb = a["symbols"][cat], b["symbols"][cat]
            entry[cat] = sorted(sa & sb)
        entry["lines_common"] = len(a["lines"] & b["lines"])
        if len(results) == 2:
            # With exactly two files, also report what is unique to each.
            entry["only_in_first"] = {
                **{cat: len(a["symbols"][cat] - b["symbols"][cat]) for cat in CATEGORIES},
                "lines": len(a["lines"] - b["lines"]),
            }
            entry["only_in_second"] = {
                **{cat: len(b["symbols"][cat] - a["symbols"][cat]) for cat in CATEGORIES},
                "lines": len(b["lines"] - a["lines"]),
            }
        pairwise.append(entry)
    report = {"common_entities": common_entities, "pairwise": pairwise}
    if len(results) > 2:
        report["common_to_all"] = {
            **{cat: sorted(set.intersection(*(r["symbols"][cat] for r in results))) for cat in CATEGORIES},
            "lines": len(set.intersection(*(r["lines"] for r in results))),
        }
    return report


def is_constant_name(name: str) -> bool:
    """Constants are names whose letters are all uppercase, e.g. MAX_SIZE or _DEBUG."""
    stripped = name.strip("_")
    return bool(stripped) and stripped.isupper()


def extract_symbols(tree: ast.Module) -> dict[str, set[str]]:
    """Collect top-level functions, classes, and constants."""
    symbols = {cat: set() for cat in CATEGORIES}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols["functions"].add(node.name)
        elif isinstance(node, ast.ClassDef):
            symbols["classes"].add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and is_constant_name(target.id):
                    symbols["constants"].add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if is_constant_name(node.target.id):
                symbols["constants"].add(node.target.id)
    return symbols


def significant_lines(source: str) -> set[str]:
    """Unique, stripped, non-blank, non-comment lines."""
    lines = set()
    for line in source.splitlines():
        text = line.strip()
        if text and not text.startswith("#"):
            lines.add(text)
    return lines


def analyze_file(path: str) -> dict:
    """Runs in a worker process. Returns symbols and lines, or an error."""
    try:
        source = Path(path).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=path)
    except (SyntaxError, UnicodeDecodeError, OSError) as exc:
        return {"path": path, "error": f"{type(exc).__name__}: {exc}"}
    return {"path": path, "error": None, "symbols": extract_symbols(tree), "lines": significant_lines(source)}


def collect_files(inputs: list[str]) -> list[str]:
    """Expand files and directories into a sorted, de-duplicated list of .py files."""
    found = {}
    for item in inputs:
        p = Path(item)
        if p.is_file():
            if p.suffix == ".py":
                found[p.resolve()] = None
            else:
                console.print(f"[yellow]Warning:[/] skipping non-.py file '{item}'")
        elif p.is_dir():
            for root, dirs, files in os.walk(p):
                dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS]
                for name in files:
                    if name.endswith(".py"):
                        found[(Path(root) / name).resolve()] = None
        else:
            console.print(f"[yellow]Warning:[/] '{item}' does not exist")
    return sorted(str(p) for p in found)


def run_analysis(files: list[str], jobs: int, show_progress: bool) -> list[dict]:
    """Analyze files in parallel, optionally showing a rich progress bar."""
    from multiprocessing import Pool, cpu_count

    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        Progress,
        SpinnerColumn,
        TaskProgressColumn,
        TextColumn,
        TimeElapsedColumn,
    )

    workers = min(jobs, len(files))
    if not show_progress:
        with Pool(processes=workers) as pool:
            return pool.map(analyze_file, files)
    results = []
    columns = [
        SpinnerColumn(),
        TextColumn("[bold blue]Analyzing"),
        BarColumn(),
        MofNCompleteColumn(),
        TaskProgressColumn(),
        TimeElapsedColumn(),
        TextColumn("[dim]{task.fields[current]}"),
    ]
    with Progress(*columns, console=console, transient=True) as progress:
        task = progress.add_task("", total=len(files), current="")
        with Pool(processes=workers) as pool:
            for result in pool.imap_unordered(analyze_file, files):
                results.append(result)
                progress.update(task, advance=1, current=Path(result["path"]).name)
    results.sort(key=lambda r: r["path"])
    return results


def compare_pair(a: dict, b: dict) -> dict:
    symbols = {}
    for cat in CATEGORIES:
        sa, sb = a["symbols"][cat], b["symbols"][cat]
        symbols[cat] = {"common": sorted(sa & sb), "only_in_first": sorted(sa - sb), "only_in_second": sorted(sb - sa)}
    la, lb = a["lines"], b["lines"]
    return {
        "mode": "pairwise",
        "symbols": symbols,
        "lines": {"common": len(la & lb), "only_in_first": len(la - lb), "only_in_second": len(lb - la)},
    }


def compare_many(results: list[dict]) -> dict:
    symbols = {}
    for cat in CATEGORIES:
        common = set.intersection(*(r["symbols"][cat] for r in results))
        symbols[cat] = {"common_to_all": sorted(common)}
    common_lines = set.intersection(*(r["lines"] for r in results))
    per_file = {}
    for r in results:
        entry = {cat: len(r["symbols"][cat]) for cat in CATEGORIES}
        entry["lines"] = len(r["lines"])
        per_file[r["path"]] = entry
    return {
        "mode": "multi" if len(results) > 1 else "single",
        "symbols": symbols,
        "lines": {"common_to_all": len(common_lines)},
        "per_file": per_file,
    }


def print_summary(analysis: dict) -> None:
    for cat in CATEGORIES:
        console.print(f"[bold]{cat.capitalize()} shared by 2+ files:[/] {len(analysis['common_entities'][cat])}")
    console.print(f"[bold]File pairs compared:[/] {len(analysis['pairwise'])}")


def main() -> int:
    from multiprocessing import Pool, cpu_count

    parser = argparse.ArgumentParser(description="Compare Python files and directories.")
    parser.add_argument("inputs", nargs="*", default=["."], help="files or directories to scan (default: '.')")
    parser.add_argument(
        "-o", "--output", default="py_compare_report.json", help="JSON report path (default: py_compare_report.json)"
    )
    parser.add_argument(
        "-j", "--jobs", type=int, default=cpu_count(), help="number of worker processes (default: CPU count)"
    )
    args = parser.parse_args()
    inputs = args.inputs or ["."]
    base_dir = Path(inputs[0]).parent if Path(inputs[0]).is_file() else Path(inputs[0])

    dir_mode = any(Path(item).is_dir() for item in inputs)
    if dir_mode:
        with console.status("Scanning for .py files..."):
            files = collect_files(inputs)
    else:
        files = collect_files(inputs)
    if not files:
        console.print("[red]Error:[/] no .py files found")
        return 1
    results = run_analysis(files, args.jobs, show_progress=dir_mode)

    skipped = [{"path": to_rel(r["path"]), "error": r["error"]} for r in results if r["error"]]
    valid = [r for r in results if not r["error"]]

    if not valid:
        analysis = {"mode": "none"}
    elif len(valid) == 2:
        analysis = compare_pair(valid[0], valid[1])
    else:
        analysis = compare_all(valid) if valid else {}
        if "per_file" in analysis:
            analysis["per_file"] = {to_rel(p): v for p, v in analysis["per_file"].items()}
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "inputs": inputs,
        "files_analyzed": [to_rel(r["path"]) for r in valid],
        "skipped": skipped,
        **analysis,
    }
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    console.print(f"Analyzed [bold]{len(valid)}[/] file(s), skipped {len(skipped)}.")
    if valid:
        print_summary(analysis)
    console.print(f"Report saved to [green]{args.output}[/]")
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
