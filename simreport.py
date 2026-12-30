#!/data/data/com.termux/files/usr/bin/env python
"""
simreport.py — similarity report (HTML + SVG) for *.py files.

- Recursively scans a directory for .py files (pathlib) - Jaccard +
containment prefilter, then difflib line-level SequenceMatcher ratio -
Multiprocessing via ProcessPoolExecutor (--jobs) - Pluggable
similarity backends (-b/--backend) - -m/--folderize moves clustered
similar files into folders - -p/--progress shows rich progress bars

"""

from __future__ import annotations
import argparse
import contextlib
import difflib
from fnmatch import translate
import html
import math
import os
from pathlib import Path
import re
import shutil
import sys
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from collections.abc import Iterator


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


try:
    from rich.progress import BarColumn, Progress, TextColumn, TimeRemainingColumn

    RICH_AVAILABLE = True
except ImportError:  # rich is optional; only needed for -p
    RICH_AVAILABLE = False
    Progress = BarColumn = TextColumn = TimeRemainingColumn = None


EXCLUDE_DIRS = {
    "__pycache__",
    ".git",
    ".hg",
    ".svn",
    ".tox",
    ".nox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "build",
    "dist",
    ".eggs",
}


# --------------------------------------------------------------------------- #
# progress helper
# --------------------------------------------------------------------------- #
@contextlib.contextmanager
def progress_context(enabled: bool):
    """Yield a rich Progress (or None if disabled)."""
    if not enabled:
        yield None
        return
    if not RICH_AVAILABLE:
        msg = "--progress requires: pip install rich"
        raise SystemExit(msg)
    with Progress(
        TextColumn("[bold blue]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeRemainingColumn(),
    ) as p:
        yield p


# --------------------------------------------------------------------------- #
# normalization
# --------------------------------------------------------------------------- #
def normalize_lines(text: str) -> list[str]:
    out = []
    for ln in text.splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        out.append(s)
    return out


# --------------------------------------------------------------------------- #
# similarity backends
# --------------------------------------------------------------------------- #
class DifflibBackend:
    name = "difflib"

    def score(self, a: list[str], b: list[str]) -> float:
        return difflib.SequenceMatcher(None, a, b).ratio()


class RapidFuzzBackend:
    name = "rapidfuzz"

    def __init__(self):
        from rapidfuzz import fuzz

        try:
            pass
        except ImportError:
            msg = "backend 'rapidfuzz' requires: pip install rapidfuzz"
            raise SystemExit(msg)
        self._fuzz = fuzz

    def score(self, a: list[str], b: list[str]) -> float:
        return self._fuzz.ratio("\n".join(a), "\n".join(b)) / 100.0


class JaccardBackend:
    name = "jaccard"

    def score(self, a: list[str], b: list[str]) -> float:
        sa, sb = set(a), set(b)
        if not sa and not sb:
            return 0.0
        return len(sa & sb) / len(sa | sb)


BACKENDS = {"difflib": DifflibBackend, "rapidfuzz": RapidFuzzBackend, "jaccard": JaccardBackend}


def make_backend(name: str):
    if name not in BACKENDS:
        msg = f"unknown backend '{name}' (available: {', '.join(BACKENDS)})"
        raise SystemExit(msg)
    return BACKENDS[name]()


# --------------------------------------------------------------------------- #
# worker functions
# --------------------------------------------------------------------------- #
_LINES: dict[int, list[str]] = {}
_BACKEND = None


def _init_worker(paths: list[str], backend_name: str) -> None:
    global _LINES, _BACKEND
    _BACKEND = make_backend(backend_name)
    _LINES = {}
    for i, p in enumerate(paths):
        try:
            text = Path(p).read_text(errors="replace")
        except Exception:
            text = ""
        _LINES[i] = normalize_lines(text)


def _score_pair(pair: tuple[int, int]) -> float:
    i, j = pair
    return _BACKEND.score(_LINES[i], _LINES[j])


# --------------------------------------------------------------------------- #
# similarity computation
# --------------------------------------------------------------------------- #
def compute_similarity(files: list[Path], args, progress=None):
    from concurrent.futures import ProcessPoolExecutor

    n = len(files)
    paths = [str(p) for p in files]

    # --- load + normalize (main process; reused for prefilter) ---------- #
    lines_list: list[list[str]] = []
    sets: list[set[str]] = []
    if progress:
        load_task = progress.add_task("Loading files", total=n)
    for p in files:
        try:
            text = p.read_text(errors="replace")
        except Exception:
            text = ""
        ls = normalize_lines(text)
        lines_list.append(ls)
        sets.append(set(ls))
        if progress:
            progress.update(load_task, advance=1)

    # --- prefilter: Jaccard OR containment over line sets --------------- #
    candidates: list[tuple[int, int]] = []
    total_pairs = n * (n - 1) // 2
    if progress:
        pre_task = progress.add_task("Prefiltering pairs", total=total_pairs)
    for i in range(n):
        si = sets[i]
        for j in range(i + 1, n):
            if si:
                sj = sets[j]
                if sj:
                    inter = len(si & sj)
                    if inter:
                        union = len(si | sj)
                        jac = inter / union
                        cont = inter / min(len(si), len(sj))
                        if jac >= args.jaccard_thresh or cont >= args.containment_thresh:
                            candidates.append((i, j))
            if progress:
                progress.update(pre_task, advance=1)

    if not candidates:
        return [], lines_list

    # --- backend scoring (multiprocessing) ------------------------------ #
    edges: list[tuple[int, int, float]] = []
    if args.jobs <= 1:
        backend = make_backend(args.backend)
        if progress:
            score_task = progress.add_task("Scoring pairs", total=len(candidates))
        for i, j in candidates:
            s = backend.score(lines_list[i], lines_list[j])
            if s >= args.score_thresh:
                edges.append((i, j, s))
            if progress:
                progress.update(score_task, advance=1)
    else:
        chunksize = max(1, len(candidates) // (args.jobs * 4))
        if progress:
            score_task = progress.add_task("Scoring pairs", total=len(candidates))
        with ProcessPoolExecutor(max_workers=args.jobs, initializer=_init_worker, initargs=(paths, args.backend)) as ex:
            # ex.map preserves order; iterating updates progress as
            # results become available.
            for (i, j), s in zip(candidates, ex.map(_score_pair, candidates, chunksize=chunksize)):
                if s >= args.score_thresh:
                    edges.append((i, j, s))
                if progress:
                    progress.update(score_task, advance=1)
    return edges, lines_list


# --------------------------------------------------------------------------- #
# clustering / folderize
# --------------------------------------------------------------------------- #
def cluster_groups(n: int, edges: list[tuple[int, int, float]], threshold: float) -> list[list[int]]:
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, j, s in edges:
        if s >= threshold:
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[ri] = rj

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return [g for g in groups.values() if len(g) > 1]


def common_ancestor(paths: list[Path]) -> Path:
    parts_list = [p.parts for p in paths]
    common: list[str] = []
    for group in zip(*parts_list):
        if all(x == group[0] for x in group):
            common.append(group[0])
        else:
            break
    if not common:
        return Path()
    p = Path(*common)
    if p.is_file():
        p = p.parent
    return p


def folderize(
    files: list[Path], edges: list[tuple[int, int, float]], threshold: float, dry_run: bool = False, progress=None
):
    groups = cluster_groups(len(files), edges, threshold)
    total_files = sum(len(g) for g in groups)
    if progress:
        task = progress.add_task("Folderizing", total=total_files)

    moves: list[tuple[Path, Path]] = []
    for idx, group in enumerate(groups, 1):
        group_paths = [files[i] for i in group]
        parent = common_ancestor(group_paths)
        name = f"similar_{idx}"
        dest = parent / name
        k = 2
        while dest.exists():
            dest = parent / f"{name}_{k}"
            k += 1
        if not dry_run:
            dest.mkdir(parents=True, exist_ok=True)
        for p in group_paths:
            target = dest / p.name
            suffix_n = 1
            while target.exists():
                target = dest / f"{p.stem}_{suffix_n}{p.suffix}"
                suffix_n += 1
            moves.append((p, target))
            if not dry_run:
                shutil.move(str(p), str(target))
            if progress:
                progress.update(task, advance=1)
    return moves


# --------------------------------------------------------------------------- #
# SVG rendering
# --------------------------------------------------------------------------- #
def score_color(v: float) -> str:
    v = max(0.0, min(1.0, v))
    if v <= 0.5:
        t = v / 0.5
        return f"rgb(255,{int(255 + (165 - 255) * t)},{int(255 + (0 - 255) * t)})"
    t = (v - 0.5) / 0.5
    return f"rgb({int(255 + (200 - 255) * t)},{int(165 + (0 - 165) * t)},0)"


def svg_matrix(files: list[Path], edges: list[tuple[int, int, float]], cell: int = 14, pad: int = 60) -> str:
    n = len(files)
    if n > 200:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="420" height="60">'
            '<text x="10" y="30" font-size="14" fill="#555">'
            f"Similarity matrix hidden: {n} files (&gt;200).</text></svg>"
        )
    sim: dict[tuple[int, int], float] = {}
    for i, j, s in edges:
        sim[(i, j)] = s
        sim[(j, i)] = s
    size = n * cell + pad
    parts = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
            f'viewBox="0 0 {size} {size}" font-family="sans-serif">'
        )
    ]
    parts.append(f'<rect width="{size}" height="{size}" fill="#fff"/>')
    for i in range(n):
        for j in range(n):
            v = 1.0 if i == j else sim.get((i, j), 0.0)
            parts.append(
                f'<rect x="{pad + j * cell}" y="{pad + i * cell}" '
                f'width="{cell - 0.5}" height="{cell - 0.5}" fill="{score_color(v)}"/>'
            )
    for i in range(n):
        parts.append(
            f'<text x="{pad - 4}" y="{pad + i * cell + cell * 0.7}" '
            f'font-size="9" text-anchor="end" fill="#333">{i}</text>'
        )
    for j in range(n):
        x = pad + j * cell + cell * 0.5
        parts.append(
            f'<text x="{x}" y="{pad - 4}" font-size="9" text-anchor="end" fill="#333" '
            f'transform="rotate(-90 {x} {pad - 4})">{j}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)


def svg_graph(files: list[Path], edges: list[tuple[int, int, float]], size: int = 720, pad: int = 40) -> str:
    n = len(files)
    if n > 80:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="420" height="60">'
            '<text x="10" y="30" font-size="14" fill="#555">'
            f"Graph hidden: {n} files (&gt;80).</text></svg>"
        )
    if n == 0:
        return '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="40"></svg>'

    show_edges = sorted(edges, key=lambda e: -e[2])[:600]
    cx = cy = size / 2
    r = max(40.0, min(size / 2 - pad, 30 + n * 8))
    positions = []
    for i in range(n):
        ang = 2 * math.pi * i / n - math.pi / 2
        positions.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))

    parts = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
            f'viewBox="0 0 {size} {size}" font-family="sans-serif">'
        )
    ]
    parts.append(f'<rect width="{size}" height="{size}" fill="#fff"/>')
    for i, j, s in sorted(show_edges, key=lambda e: e[2]):
        x1, y1 = positions[i]
        x2, y2 = positions[j]
        parts.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{score_color(s)}" stroke-opacity="{0.25 + 0.6 * s:.2f}" '
            f'stroke-width="{1 + 3 * s:.2f}"/>'
        )
    for i, (x, y) in enumerate(positions):
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6" fill="#2b6cb0" stroke="#fff" stroke-width="1.5"/>')
        parts.append(f'<text x="{x:.1f}" y="{y - 10:.1f}" font-size="10" text-anchor="middle" fill="#333">{i}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


# --------------------------------------------------------------------------- #
# HTML report
# --------------------------------------------------------------------------- #
def esc(s) -> str:
    return html.escape(str(s))


def build_html(
    files: list[Path], edges: list[tuple[int, int, float]], lines_list: list[list[str]], score_thresh: float
) -> str:
    n = len(files)
    matrix_svg = svg_matrix(files, edges)
    graph_svg = svg_graph(files, edges)

    rows = []
    for i, j, s in sorted(edges, key=lambda e: -e[2]):
        rows.append(
            f"<tr><td>{i}</td><td>{j}</td>"
            f"<td><code>{esc(files[i])}</code></td>"
            f"<td><code>{esc(files[j])}</code></td>"
            f'<td class="num">{s:.3f}</td></tr>'
        )
    edge_table = "\n".join(rows) if rows else '<tr><td colspan="5">No similar pairs found.</td></tr>'

    file_rows = []
    for i, p in enumerate(files):
        file_rows.append(
            f'<tr><td>{i}</td><td><code>{esc(p)}</code></td><td class="num">{len(lines_list[i])}</td></tr>'
        )
    file_table = "\n".join(file_rows)

    legend_swatches = "".join(
        f'<span style="background:{score_color(v)}"></span>{v:g}' for v in (0.0, 0.25, 0.5, 0.75, 1.0)
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Python Similarity Report</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
          margin: 24px; color: #222; }}
  h1, h2, h3 {{ margin: 0.7em 0 0.4em; }}
  table {{ border-collapse: collapse; margin: 8px 0 24px; }}
  th, td {{ border: 1px solid #ddd; padding: 4px 8px; font-size: 13px; vertical-align: top; }}
  th {{ background: #f5f5f5; text-align: left; }}
  td.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }}
  .viz {{ display: flex; flex-wrap: wrap; gap: 24px; }}
  .viz > div {{ flex: 1 1 360px; }}
  .legend {{ font-size: 12px; color: #555; margin-top: 6px; }}
  .legend span {{ display: inline-block; width: 14px; height: 14px;
                  vertical-align: middle; margin: 0 4px 0 8px; border: 1px solid #ccc; }}
</style>
</head>
<body>
<h1>Python File Similarity Report</h1>
<p>Files analyzed: <strong>{n}</strong> &middot; Similar pairs: <strong>{len(edges)}</strong></p>

<h2>Files</h2>
<table>
<thead><tr><th>#</th><th>Path</th><th>Effective lines</th></tr></thead>
<tbody>
{file_table}
</tbody>
</table>

<h2>Visualizations</h2>
<div class="viz">
  <div>
    <h3>Similarity matrix</h3>
    {matrix_svg}
    <div class="legend">{legend_swatches}</div>
  </div>
  <div>
    <h3>Similarity graph</h3>
    {graph_svg}
    <div class="legend">Edge opacity and thickness are proportional to score.</div>
  </div>
</div>

<h2>Similar pairs (score &ge; {score_thresh:g})</h2>
<table>
<thead><tr><th>#</th><th>#</th><th>File A</th><th>File B</th><th>Score</th></tr></thead>
<tbody>
{edge_table}
</tbody>
</table>
</body>
</html>
"""


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def should_include(root: Path, p: Path) -> bool:
    try:
        rel = p.relative_to(root)
    except ValueError:
        return False
    return all(not (part in EXCLUDE_DIRS or part.startswith(".")) for part in rel.parts[:-1])


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Similarity report for .py files (HTML + SVG).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    ap.add_argument(
        "roots",
        nargs="*",
        default=["."],
        metavar="ROOT",
        help="Root director(y/ies) or .py file(s) to scan recursively (default: .)",
    )
    ap.add_argument("-o", "--output", default="similarity_report.html", help="Output HTML file")
    ap.add_argument("-b", "--backend", default="difflib", choices=list(BACKENDS), help="Similarity backend")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1, help="Worker processes")
    ap.add_argument(
        "--jaccard-thresh", type=float, default=0.2, help="Jaccard prefilter threshold (OR with containment)"
    )
    ap.add_argument(
        "--containment-thresh", type=float, default=0.5, help="Containment prefilter threshold (OR with Jaccard)"
    )
    ap.add_argument("--score-thresh", type=float, default=0.5, help="Final similarity threshold")
    ap.add_argument("-m", "--folderize", action="store_true", help="Move clustered similar files into folders")
    ap.add_argument(
        "--folderize-thresh", type=float, default=None, help="Score threshold for clustering (default: --score-thresh)"
    )
    ap.add_argument("--dry-run", action="store_true", help="With -m: print planned moves without moving anything")
    ap.add_argument("-p", "--progress", action="store_true", help="Show progress bars via rich (pip install rich)")
    args = ap.parse_args()

    roots = [Path(r).resolve() for r in args.roots]
    for root in roots:
        if not root.exists():
            print(f"root does not exist: {root}", file=sys.stderr)
            return 2

    files: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        cands = (
            [root]
            if root.is_file()
            else (p for p in _scandir_glob(root, "*.py", recursive=True) if should_include(root, p))
        )
        for p in cands:
            resolved = p.resolve()
            if resolved not in seen:
                seen.add(resolved)
                files.append(p)
    files = sorted(files)
    if not files:
        print("No .py files found.", file=sys.stderr)
        return 1

    print(f"Found {len(files)} .py files under {', '.join(str(r) for r in roots)}", file=sys.stderr)

    with progress_context(args.progress) as progress:
        edges, lines_list = compute_similarity(files, args, progress=progress)
        print(f"Found {len(edges)} similar pairs (score >= {args.score_thresh})", file=sys.stderr)

        html_text = build_html(files, edges, lines_list, args.score_thresh)
        out = Path(args.output)
        out.write_text(html_text, encoding="utf-8")
        print(f"Report written to {out}", file=sys.stderr)

        if args.folderize:
            thr = args.folderize_thresh if args.folderize_thresh is not None else args.score_thresh
            moves = folderize(files, edges, thr, dry_run=args.dry_run, progress=progress)
            for src, dst in moves:
                tag = "would move" if args.dry_run else "moved"
                print(f"  {tag}: {src} -> {dst}", file=sys.stderr)
            print(f"{len(moves)} files {'planned' if args.dry_run else 'moved'}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
