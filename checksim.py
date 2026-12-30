#!/data/data/com.termux/files/usr/bin/env python
"""
Similarity check for *.py files in the current directory.

Run it from your repo root (or any directory):

python similarity_check.py

It analyzes every *.py file in the CURRENT directory (non-recursive),
computes pairwise similarity, and writes two self-contained reports
next to you:

similarity_report.html -- full interactive report (open in a browser)
similarity_report.svg -- standalone SVG summary (histogram + top
pairs)

Optional flags:

--threshold 0.60 final "matched" similarity ratio (difflib line-level)
--near 0.40 lower bound of the "near match" band --html PATH custom
path for the HTML report --svg PATH custom path for the SVG report
--json PATH also dump the raw results as JSON --top N how many top
pairs to print to the console (default 25)

Method (same as the repo-wide analysis): 1.
Normalize every file: drop blank lines, comment lines, docstring
openers and inline comments; lowercase; collapse inner whitespace.
2.
Exact duplicates: sha1 of the normalized text.
3.
Cheap prefilter for every pair: jaccard / containment on the
normalized line SETS (built via an inverted index, so large repos stay
fast).
4.
Accurate score for candidate pairs: difflib.SequenceMatcher ratio over
the normalized line LISTS.
5.
Cluster files with union-find at --threshold.

Stdlib only; no third-party dependencies.
Python 3.8+.

"""

from __future__ import annotations
import argparse
import ast
from collections import defaultdict
from datetime import datetime
import difflib
from fnmatch import translate
import hashlib
import html
from itertools import combinations
import json
import math
import os
from pathlib import Path
import re
import sys
import time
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


# ----------------------------------------------------------------------------
# tunables
# ----------------------------------------------------------------------------
PREFILTER = 0.12  # jaccard prefilter (safety margin below final threshold)
CONTAIN = 0.42  # containment prefilter: inter / min(|A|,|B|); catches
# "short script vs long variant of the same family"

_comment_re = re.compile(r"(^|\s)#.*$")


# ----------------------------------------------------------------------------
# analysis
# ----------------------------------------------------------------------------
def normalize(text: str) -> list:
    """Strip comments/blanks, lowercase, collapse inner whitespace per line."""
    lines = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith(("#", '"""', "'''")):
            continue
        s = _comment_re.sub("", s)
        s = re.sub(r"\s+", " ", s).lower()
        lines.append(s)
    return lines


def docstring_of(path: Path) -> str:
    """First docstring of the file (best effort, syntax errors tolerated)."""

    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, ValueError):
        return ""
    d = ast.get_docstring(tree) or ""
    return " ".join(d.split())[:200]


def analyze(roots: list[Path], threshold: float, near_lo: float) -> dict:
    """Run the whole pipeline on the *.py files below the given roots; return a result dict."""
    t_start = time.time()
    # collect files: explicit files are kept, directories are scanned recursively;
    # don't analyze this script itself if it happens to live in the target dir
    try:
        me = Path(__file__).resolve()
    except NameError:
        me = None
    entries: list[tuple[str, Path]] = []
    taken: set[str] = set()
    for root in roots:
        cands = [root] if root.is_file() else sorted(_scandir_glob(root, "*.py", recursive=True))
        for f in cands:
            if not f.is_file():
                continue
            try:
                if me is not None and f.resolve() == me:
                    continue
            except OSError:
                pass
            key = f.name if f.name not in taken else str(f)
            taken.add(key)
            entries.append((key, f))

    files = [p for _, p in entries]
    n = len(files)
    names = [k for k, _ in entries]
    norm = {}
    nlines = {}
    docs = {}
    raw_lines = {}

    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace")
        raw_lines[f.name] = text.count("\n") + 1
        lines = normalize(text)
        norm[f.name] = lines
        nlines[f.name] = len(lines)
        docs[f.name] = docstring_of(f)

    # ---- exact duplicates on normalized text -------------------------------
    hashes = {}
    for name in names:
        hashes[name] = hashlib.sha1("\n".join(norm[name]).encode()).hexdigest()
    by_hash = defaultdict(list)
    for name in names:
        by_hash[hashes[name]].append(name)
    dup_groups = sorted((sorted(v) for v in by_hash.values() if len(v) > 1))

    # ---- prefilter via inverted index over distinct lines -------------------
    # pair_counts[(i, j)] = number of DISTINCT normalized lines shared by the
    # two files  ==  |set(A) & set(B)|, but without n^2/2 set intersections.
    t0 = time.time()
    line_files = defaultdict(list)
    for i, name in enumerate(names):
        for line in set(norm[name]):
            line_files[line].append(i)
    pair_inter = defaultdict(int)
    for fl in line_files.values():
        if len(fl) > 1:
            for a, b in combinations(fl, 2):
                pair_inter[(a, b)] += 1
    t_prefilter = time.time() - t0

    candidates = []
    for (i, j), inter in pair_inter.items():
        na, nb = nlines[names[i]], nlines[names[j]]
        jac = inter / (na + nb - inter)
        con = inter / min(na, nb)
        if jac >= PREFILTER or con >= CONTAIN:
            candidates.append((jac, i, j))
    candidates.sort(reverse=True)
    n_total_pairs = n * (n - 1) // 2

    # ---- accurate pass (difflib line-level ratio) ---------------------------
    t0 = time.time()
    matched, near, flagged = [], [], []
    sm = difflib.SequenceMatcher(autojunk=True)
    for jac, i, j in candidates:
        la, lb = norm[names[i]], norm[names[j]]
        con = pair_inter[(i, j)] / min(nlines[names[i]], nlines[names[j]])
        sm.set_seq2(lb)
        sm.set_seq1(la)
        qr = sm.quick_ratio()  # upper bound on the true ratio
        if qr >= near_lo:  # worth scoring exactly
            r = sm.ratio()
        else:
            r = qr * 0.85  # cheap estimate; provably < near_lo,
            # so it never lands in matched/near
        rec = {"a": names[i], "b": names[j], "sim": round(r, 3), "jac": round(jac, 3), "con": round(con, 3)}
        if r >= threshold:
            matched.append(rec)
        elif r >= near_lo:
            near.append(rec)
        if r >= near_lo:
            flagged.append(rec)
    t_difflib = time.time() - t0
    matched.sort(key=lambda p: -p["sim"])
    near.sort(key=lambda p: -p["sim"])
    flagged.sort(key=lambda p: -p["sim"])

    # ---- union-find clustering at threshold ---------------------------------
    parent = {name: name for name in names}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x, y):
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    for p in matched:
        union(p["a"], p["b"])
    clusters_raw = defaultdict(list)
    for name in names:
        clusters_raw[find(name)].append(name)
    clusters = sorted((sorted(v) for v in clusters_raw.values() if len(v) > 1), key=lambda c: -len(c))
    singles = sorted(v[0] for v in clusters_raw.values() if len(v) == 1)

    # per-cluster similarity range (from the matched pairs inside it)
    cluster_sim = {}
    for c in clusters:
        members = set(c)
        sims = [p["sim"] for p in matched if p["a"] in members and p["b"] in members]
        cluster_sim[tuple(c)] = (min(sims), max(sims)) if sims else (None, None)

    return {
        "cwd": cwd,
        "n_files": n,
        "n_pairs": n_total_pairs,
        "n_candidates": len(candidates),
        "files": {
            name: {"lines_raw": raw_lines[name], "lines_norm": nlines[name], "doc": docs[name]} for name in names
        },
        "matched": matched,
        "near": near,
        "flagged": flagged,
        "dup_groups": dup_groups,
        "clusters": clusters,
        "cluster_sim": cluster_sim,
        "singles": singles,
        "threshold": threshold,
        "near_lo": near_lo,
        "elapsed": round(time.time() - t_start, 1),
        "t_prefilter": round(t_prefilter, 1),
        "t_difflib": round(t_difflib, 1),
    }


# ----------------------------------------------------------------------------
# HTML report
# ----------------------------------------------------------------------------
_CSS = """
:root { --text:#1f2937; --mute:#64748b; --blue:#2563eb; --amber:#d97706;
        --line:#e2e8f0; }
* { box-sizing:border-box }
body { font:14px/1.55 -apple-system,'Segoe UI',Roboto,sans-serif;color:var(--text);
       margin:0;background:#f1f5f9 }
.wrap { max-width:1100px;margin:0 auto;padding:28px 20px 60px }
h1 { font-size:26px;margin:0 0 4px }
h2 { font-size:19px;margin:36px 0 10px;border-bottom:2px solid var(--line);
     padding-bottom:6px }
.sub { color:var(--mute);font-size:13px }
.cards { display:flex;flex-wrap:wrap;gap:10px;margin:18px 0 }
.card { background:#fff;border:1px solid var(--line);border-radius:10px;
        padding:10px 18px;min-width:130px }
.card .num { font-size:24px;font-weight:700;color:var(--blue) }
.card .num.amber { color:var(--amber) }
.card .lbl { font-size:11.5px;color:var(--mute) }
table { border-collapse:collapse;width:100%;background:#fff;font-size:13px;
        display:block;overflow-x:auto }
th,td { border:1px solid var(--line);padding:5px 9px;text-align:left;
        vertical-align:top }
th { background:#f8fafc;position:sticky;top:0 }
td.sim { font-weight:700;white-space:nowrap }
td.sim.blue { color:var(--blue) }
td.sim.amber { color:var(--amber) }
td.n { text-align:center;font-weight:700 }
td.basis { color:var(--mute);font-size:12px;white-space:nowrap }
.mono { font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px }
.bartrack { width:90px;background:#eef2f7;height:8px;border-radius:2px;
            margin-top:4px }
.barfill { height:8px;border-radius:2px;background:var(--blue) }
.barfill.amber { background:var(--amber) }
.cols { display:flex;align-items:flex-end;gap:6px;height:170px;background:#fff;
        border:1px solid var(--line);border-radius:10px;padding:14px 16px 8px;
        overflow-x:auto }
.col { flex:1 0 58px;display:flex;flex-direction:column;align-items:center;height:100% }
.cnt { font-size:10px;height:14px;color:var(--text) }
.bw { flex:1;width:100%;display:flex;align-items:flex-end;justify-content:center }
.bar { width:68%;border-radius:3px 3px 0 0;min-height:2px }
.bar.blue { background:var(--blue) }
.bar.amber { background:var(--amber) }
.bin { font-size:9.5px;color:var(--mute);margin-top:4px }
input { padding:6px 10px;border:1px solid var(--line);border-radius:8px;
        width:280px;margin:6px 0 }
details { background:#fff;border:1px solid var(--line);border-radius:10px;
          padding:12px 16px;margin-top:10px }
details summary { cursor:pointer;font-weight:600 }
.note { background:#fffbeb;border:1px solid #fde68a;border-radius:10px;
        padding:10px 14px;font-size:12.5px;margin:14px 0 }
.filelist { font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;
            line-height:1.7 }
footer { margin-top:40px;color:var(--mute);font-size:12px }
.cl { font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px }
"""

_JS = """
<script>
function filterTable(q, tableId) {
  var s = q.value.toLowerCase();
  var rows = document.querySelectorAll('#' + tableId + ' tbody tr');
  rows.forEach(function (r) {
    r.style.display = !s || r.textContent.toLowerCase().indexOf(s) >= 0 ? '' : 'none';
  });
}
</script>
"""


def _esc(s) -> str:
    return html.escape(str(s), quote=True)


def _fmt_int(x: int) -> str:
    return f"{x:,}"


def _histogram_bins(flagged, near_lo):
    """bins of width 0.05 from near_lo (rounded to grid) to 1.0."""

    start = math.floor(near_lo / 0.05) * 0.05
    edges = []
    e = start
    while e < 1.0 - 1e-9:
        edges.append((round(e, 2), round(e + 0.05, 2)))
        e += 0.05
    counts = [0] * len(edges)
    for p in flagged:
        for k, (lo, hi) in enumerate(edges):
            if lo <= p["sim"] <= hi + 1e-9 or (k == len(edges) - 1 and p["sim"] >= lo):
                counts[k] += 1
                break
    return edges, counts


def render_html(d: dict, html_path: Path) -> str:
    th, nl = d["threshold"], d["near_lo"]
    p = []
    p.append('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">')
    p.append('<meta name="viewport" content="width=device-width, initial-scale=1">')
    p.append(f"<title>{_esc(d['cwd'].resolve().name or 'dir')} — .py similarity report</title>")
    p.append(f'<style>{_CSS}</style></head><body><div class="wrap">')

    # header
    gen = datetime.now().strftime("%Y-%m-%d %H:%M")
    p.append(f'<h1>.py similarity report — <span class="mono">{_esc(d["cwd"].resolve())}</span></h1>')
    p.append(
        f'<div class="sub">generated {gen} · {_fmt_int(d["n_files"])} scripts · '
        f"{_fmt_int(d['n_pairs'])} pairs compared · method: comment/blank-stripped line sets "
        f"(jaccard + containment prefilter) → difflib line-level ratio · "
        f"match ≥ {th}, near band {nl}–{th} · runtime {d['elapsed']}s</div>"
    )

    # stat cards
    cards = [
        (_fmt_int(d["n_files"]), "scripts analyzed", False),
        (_fmt_int(d["n_pairs"]), "pairs compared", False),
        (str(len(d["matched"])), f"matched pairs (≥{th})", False),
        (str(len(d["near"])), f"near pairs ({nl}–{th})", True),
        (str(len(d["clusters"])), "similarity clusters (≥2 members)", False),
        (str(len(d["singles"])), "standalone scripts", False),
        (str(len(d["dup_groups"])), "exact-duplicate groups", True),
    ]
    p.append('<div class="cards">')
    for num, lbl, amber in cards:
        cls = " amber" if amber and num != "0" else ""
        p.append(f'<div class="card"><div class="num{cls}">{num}</div><div class="lbl">{_esc(lbl)}</div></div>')
    p.append("</div>")

    # ---- similarity distribution ------------------------------------------
    p.append(f"<h2>Similarity distribution of flagged pairs (≥ {nl})</h2>")
    edges, counts = _histogram_bins(d["flagged"], nl)
    if counts and max(counts) > 0:
        maxc = max(counts)
        p.append('<div class="cols">')
        for (lo, hi), c in zip(edges, counts):
            h_px = round(c / maxc * 120)
            bar_cls = "blue" if lo >= th - 1e-9 else "amber"
            p.append(
                f'<div class="col"><div class="cnt">{c or ""}</div>'
                f'<div class="bw"><div class="bar {bar_cls}" style="height:{h_px}px"></div></div>'
                f'<div class="bin">{lo:.2f}–{hi:.2f}</div></div>'
            )
        p.append("</div>")
        p.append(
            f'<div class="sub">blue = matched (≥ {th}) · amber = near band '
            f"({nl}–{th}) · all values are exact difflib ratios</div>"
        )
    else:
        p.append(f'<div class="sub">no pair reached {nl} — nothing flagged</div>')

    # ---- matched pairs table ----------------------------------------------
    p.append(f"<h2>Matched pairs (similarity ≥ {th})</h2>")
    p.append('<input type="text" placeholder="filter by filename…" onkeyup="filterTable(this, \'matched-tbl\')">')
    if d["matched"]:
        p.append(
            '<table id="matched-tbl"><thead><tr><th>#</th><th>file A</th>'
            "<th>file B</th><th>similarity</th><th>prefilter basis</th></tr></thead><tbody>"
        )
        for k, m in enumerate(d["matched"], 1):
            p.append(
                f'<tr><td class="n">{k}</td><td class="mono">{_esc(m["a"])}</td>'
                f'<td class="mono">{_esc(m["b"])}</td>'
                f'<td class="sim blue">{m["sim"]:.3f}'
                f'<div class="bartrack"><div class="barfill" '
                f'style="width:{m["sim"] * 100:.1f}%"></div></div></td>'
                f'<td class="basis">J {m["jac"]:.2f} · C {m["con"]:.2f}</td></tr>'
            )
        p.append("</tbody></table>")
    else:
        p.append(f'<div class="sub">no pair reached {th}</div>')

    # ---- near band table ----------------------------------------------------
    p.append(f"<h2>Near matches ({nl}–{th}) — same family?</h2>")
    if d["near"]:
        p.append('<input type="text" placeholder="filter by filename…" onkeyup="filterTable(this, \'near-tbl\')">')
        p.append(
            '<table id="near-tbl"><thead><tr><th>#</th><th>file A</th>'
            "<th>file B</th><th>similarity</th><th>prefilter basis</th></tr></thead><tbody>"
        )
        cap = 150
        for k, m in enumerate(d["near"][:cap], 1):
            p.append(
                f'<tr><td class="n">{k}</td><td class="mono">{_esc(m["a"])}</td>'
                f'<td class="mono">{_esc(m["b"])}</td>'
                f'<td class="sim amber">{m["sim"]:.3f}'
                f'<div class="bartrack"><div class="barfill amber" '
                f'style="width:{m["sim"] * 100:.1f}%"></div></div></td>'
                f'<td class="basis">J {m["jac"]:.2f} · C {m["con"]:.2f}</td></tr>'
            )
        p.append("</tbody></table>")
        if len(d["near"]) > cap:
            p.append(
                f'<div class="sub">showing top {cap} of {len(d["near"])} — see --json output for the full list</div>'
            )
    else:
        p.append(f'<div class="sub">no pair in the {nl}–{th} band</div>')

    # ---- exact duplicates ---------------------------------------------------
    p.append("<h2>Exact duplicates (identical after normalization)</h2>")
    if d["dup_groups"]:
        p.append("<table><thead><tr><th>#</th><th>files</th></tr></thead><tbody>")
        for k, g in enumerate(d["dup_groups"], 1):
            p.append(f'<tr><td class="n">{k}</td><td class="mono">{_esc(" · ".join(g))}</td></tr>')
        p.append("</tbody></table>")
    else:
        p.append('<div class="sub">none</div>')

    # ---- clusters ------------------------------------------------------------
    p.append("<h2>Similarity clusters (union-find at threshold)</h2>")
    if d["clusters"]:
        p.append(
            "<table><thead><tr><th>cluster</th><th>size</th><th>members</th><th>sim range</th></tr></thead><tbody>"
        )
        for k, c in enumerate(d["clusters"], 1):
            lo, hi = d["cluster_sim"][tuple(c)]
            rng = f"{lo:.2f}–{hi:.2f}" if lo is not None else "—"
            shown = ", ".join(c[:10]) + (f" … +{len(c) - 10} more" if len(c) > 10 else "")
            p.append(
                f'<tr><td class="n">{k}</td><td class="n">{len(c)}</td>'
                f'<td class="cl">{_esc(shown)}</td><td class="basis">{rng}</td></tr>'
            )
        p.append("</tbody></table>")
    else:
        p.append(f'<div class="sub">no cluster reached {th} — every script is standalone</div>')

    # ---- singles ---------------------------------------------------------------
    p.append(f"<h2>Standalone scripts ({len(d['singles'])})</h2>")
    if d["singles"]:
        p.append(
            "<details><summary>show all standalone scripts</summary>"
            f'<div class="filelist">{_esc("<br>".join(sorted(d["singles"])))}</div></details>'
        )
    else:
        p.append('<div class="sub">none</div>')

    # ---- methodology + footer ---------------------------------------------------
    p.append(
        '<h2>Method</h2><div class="note">'
        "Normalization drops blank lines, comment-only lines, docstring openers and "
        "inline comments, lowercases and collapses whitespace, so purely cosmetic "
        "changes do not count. Every surviving pair is prefiltered with "
        f"jaccard ≥ {PREFILTER} or containment ≥ {CONTAIN} on the line sets "
        "(built through an inverted index, so 1000+ file repos stay fast), then "
        "scored exactly with difflib SequenceMatcher over the line lists. "
        f"Pairs ≥ {th} are matched; {nl}–{th} is the near band. Matched pairs are "
        "clustered with union-find. quick_ratio is an upper bound, so every value "
        "shown in the tables above is an exact ratio. The script itself is excluded "
        "from the analysis when it sits in the target directory.</div>"
    )
    p.append(_JS)
    p.append(
        f"<footer>similarity_check.py · run again with: "
        f'<span class="mono">python similarity_check.py --threshold {th} --near {nl}</span> · '
        f"reports written to {_esc(html_path)}</footer>"
    )
    p.append("</div></body></html>")
    return "".join(p)


# ----------------------------------------------------------------------------
# SVG report
# ----------------------------------------------------------------------------
def render_svg(d: dict) -> str:
    W = 1200
    th, nl = d["threshold"], d["near_lo"]
    y = 0
    el = []  # svg elements

    def text(x, yy, s, size=12, fill="#1f2937", bold=False, mono=True):
        fam = "ui-monospace, Menlo, Consolas, monospace" if mono else "-apple-system, Segoe UI, Roboto, sans-serif"
        b = ' font-weight="bold"' if bold else ""
        el.append(
            f'<text x="{x}" y="{yy:.1f}" font-size="{size}"{b} fill="{fill}" font-family="{fam}">{_esc(s)}</text>'
        )

    def rect(x, yy, w, h, fill, opacity="0.9"):
        el.append(
            f'<rect x="{x:.1f}" y="{yy:.1f}" width="{w:.1f}" height="{h:.1f}" fill="{fill}" opacity="{opacity}"/>'
        )

    gen = datetime.now().strftime("%Y-%m-%d %H:%M")
    y = 44
    text(40, y, ".py similarity report", 26, "#1f2937", bold=True, mono=False)
    y = 70
    text(
        40,
        y,
        f"generated {gen} · {_fmt_int(d['n_files'])} scripts · "
        f"{_fmt_int(d['n_pairs'])} pairs compared · "
        f"match ≥ {th}, near band {nl}–{th} · runtime {d['elapsed']}s",
        13,
        "#64748b",
        mono=False,
    )

    # histogram -------------------------------------------------------------
    y = 110
    text(
        40,
        y,
        f"Similarity distribution of {len(d['flagged'])} flagged pairs (≥ {nl})",
        16,
        "#1f2937",
        bold=True,
        mono=False,
    )
    edges, counts = _histogram_bins(d["flagged"], nl)
    y += 18
    if counts and max(counts) > 0:
        maxc = max(counts)
        plot_h, x0, plot_w = 130, 60, W - 120
        bw = plot_w / len(edges) * 0.7
        base = y + plot_h
        for k, ((lo, hi), c) in enumerate(zip(edges, counts)):
            bh = round(c / maxc * plot_h)
            bx = x0 + (k + 0.15) * plot_w / len(edges)
            color = "#2563eb" if lo >= th - 1e-9 else "#d97706"
            if bh > 0:
                rect(bx, base - bh, bw, bh, color)
            if c:
                text(bx + bw / 2 - 10, base - bh - 6, str(c), 10, "#1f2937")
            text(bx + bw / 2 - 14, base + 14, f"{lo:.2f}", 9, "#64748b")
        el.append(f'<line x1="{x0 - 10}" y1="{base}" x2="{W - 40}" y2="{base}" stroke="#e2e8f0" stroke-width="1"/>')
        y = base + 34
        text(x0, y, f"blue = matched (≥ {th}) · amber = near band ({nl}–{th})", 11, "#64748b", mono=False)
        y += 30
    else:
        y += 10
        text(60, y, f"no pair reached {nl}", 12, "#64748b", mono=False)
        y += 30

    # top pairs ---------------------------------------------------------------
    y += 10
    text(40, y, "Top matched pairs", 16, "#1f2937", bold=True, mono=False)
    y += 24
    if d["matched"]:
        for m in d["matched"][:20]:
            text(60, y, f"{m['sim']:.3f}  {m['a']} ~ {m['b']}", 12, "#1f2937")
            y += 17
    else:
        text(60, y, f"no pair reached {th}", 12, "#64748b")
        y += 17
    y += 10

    # clusters -----------------------------------------------------------------
    text(
        40,
        y,
        f"Clusters (≥2 members): {len(d['clusters'])} · standalone scripts: {len(d['singles'])}",
        16,
        "#1f2937",
        bold=True,
        mono=False,
    )
    y += 24
    if d["clusters"]:
        for c in d["clusters"][:40]:
            shown = ", ".join(c[:8]) + (f" … +{len(c) - 8} more" if len(c) > 8 else "")
            line = f"[{len(c)}] {shown}"
            if len(line) > 150:
                line = line[:147] + "…"
            text(60, y, line, 12, "#1f2937")
            y += 18
        if len(d["clusters"]) > 40:
            text(60, y, f"… +{len(d['clusters']) - 40} more clusters (see HTML report)", 12, "#64748b")
            y += 18
    else:
        text(60, y, f"no cluster reached {th}", 12, "#64748b")
        y += 18
    y += 10

    # exact dups ---------------------------------------------------------------
    text(
        40,
        y,
        f"Exact-duplicate groups (identical after normalization): {len(d['dup_groups'])}",
        16,
        "#1f2937",
        bold=True,
        mono=False,
    )
    y += 24
    for g in d["dup_groups"][:20]:
        shown = " · ".join(g)
        if len(shown) > 150:
            shown = shown[:147] + "…"
        text(60, y, shown, 12, "#1f2937")
        y += 18
    if len(d["dup_groups"]) > 20:
        text(60, y, f"… +{len(d['dup_groups']) - 20} more groups (see HTML report)", 12, "#64748b")
        y += 18
    y += 10

    # method footer --------------------------------------------------------------
    text(
        40,
        y,
        "Method: comment/blank-stripped line sets (jaccard + containment "
        "prefilter via inverted index) → difflib line-level ratio → "
        "union-find clustering at threshold.",
        11,
        "#64748b",
        mono=False,
    )
    y += 18
    text(
        40,
        y,
        f"similarity_check.py · reports: similarity_report.html / "
        f"similarity_report.svg · run: python similarity_check.py "
        f"--threshold {th} --near {nl}",
        11,
        "#64748b",
        mono=False,
    )
    y += 20
    H = y
    head = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}" font-family="ui-monospace, Menlo, Consolas, monospace">'
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        + head
        + f'\n<rect width="{W}" height="{H}" fill="#ffffff"/>'
        + "".join(el)
        + "</svg>\n"
    )


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(
        description="Similarity check for *.py in the current directory; "
        "writes similarity_report.html and similarity_report.svg."
    )
    ap.add_argument(
        "--threshold", type=float, default=0.60, help="final similarity ratio for a matched pair (default 0.60)"
    )
    ap.add_argument("--near", type=float, default=0.40, help="lower bound of the near-match band (default 0.40)")
    ap.add_argument(
        "--html", default="similarity_report.html", help="path of the HTML report (default ./similarity_report.html)"
    )
    ap.add_argument(
        "--svg", default="similarity_report.svg", help="path of the SVG report (default ./similarity_report.svg)"
    )
    ap.add_argument("--json", default=None, help="also write raw results to this JSON file")
    ap.add_argument("--top", type=int, default=25, help="top pairs printed to the console (default 25)")
    ap.add_argument(
        "paths",
        nargs="*",
        metavar="PATH",
        help="*.py file(s) or director(y/ies) to analyze (default: current directory, recursive)",
    )
    args = ap.parse_args()

    roots = [Path(p).resolve() for p in (args.paths or ["."])]
    for r in roots:
        if not r.exists():
            print(f"path does not exist: {r}", file=sys.stderr)
            return 2
    print(f"similarity_check.py — analyzing *.py in {', '.join(str(r) for r in roots)}", flush=True)
    d = analyze(roots, args.threshold, args.near)

    print(
        f"  {_fmt_int(d['n_files'])} scripts · {_fmt_int(d['n_pairs'])} pairs total · "
        f"{_fmt_int(d['n_candidates'])} prefilter candidates "
        f"(jaccard ≥ {PREFILTER} or containment ≥ {CONTAIN}) · "
        f"prefilter {d['t_prefilter']}s",
        flush=True,
    )
    print(
        f"  {len(d['matched'])} matched (≥ {args.threshold}) · "
        f"{len(d['near'])} near ({args.near}–{args.threshold}) · "
        f"difflib {d['t_difflib']}s",
        flush=True,
    )
    print(f"  exact-duplicate groups: {len(d['dup_groups'])}", flush=True)
    print(f"  clusters (≥2 members): {len(d['clusters'])} · singles: {len(d['singles'])}", flush=True)
    if d["matched"]:
        print("top pairs:")
        for m in d["matched"][: args.top]:
            print(f"    {m['sim']:.3f}  {m['a']} ~ {m['b']}")
    for c in d["clusters"][:10]:
        shown = ", ".join(c[:8]) + (f" …+{len(c) - 8}" if len(c) > 8 else "")
        print(f"  cluster[{len(c)}]: {shown}")

    html_path = Path(args.html)
    svg_path = Path(args.svg)
    html_path.write_text(render_html(d, html_path), encoding="utf-8")
    kb = html_path.stat().st_size / 1024
    print(f"wrote {html_path.resolve()} ({kb:.1f} KB)")
    svg_path.write_text(render_svg(d), encoding="utf-8")
    kb = svg_path.stat().st_size / 1024
    print(f"wrote {svg_path.resolve()} ({kb:.1f} KB)")

    if args.json:
        jp = Path(args.json)
        slim = dict(d)
        slim.pop("cluster_sim", None)
        slim["cwd"] = str(cwd.resolve())
        jp.write_text(json.dumps(slim, indent=1), encoding="utf-8")
        print(f"wrote {jp.resolve()} ({jp.stat().st_size / 1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
