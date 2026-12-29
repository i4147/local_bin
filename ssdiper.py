#!/data/data/com.termux/files/usr/bin/env python

from __future__ import annotations
import argparse
import ctypes
import datetime
import html
import json
import os
import shutil
import sys
import time

# ---------------------------------------------------------------------------
# ssdeep binding: official package if present, else ctypes on libfuzzy
# ---------------------------------------------------------------------------

FUZZY_MAX_RESULT_LENGTH = 103  # from fuzzy.h (SSDEEP_BS *  ... + block size strings)


def _load_libfuzzy():
    names = ["libfuzzy.so.2", "libfuzzy.so", "libfuzzy.dylib", "fuzzy.dll"]
    here = os.path.dirname(os.path.abspath(__file__))
    search_dirs = [
        "/data/data/com.termux/files/usr/lib",
        "",
        "/data/data/com.termux/files//home/.local/lib",
        os.path.join(here, "lib"),
        os.path.join(here, "lib", ".fuzzy", "lib"),
    ]
    for d in search_dirs:
        for n in names:
            p = os.path.join(d, n) if d else n
            try:
                return ctypes.CDLL(p)
            except OSError:
                continue
    raise OSError(
        "libfuzzy not found. Install it (e.g. 'apt install libfuzzy-dev') or "
        "build ssdeep from source and place libfuzzy.so.2 in ./lib/ next to "
        "this script."
    )


class _Ssdeep:
    """Uniform interface around ssdeep.hash()/compare() semantics."""

    def __init__(self):
        try:
            import ssdeep as _pkg  # official python binding

            self._pkg = _pkg
            self._mode = "package"
        except ImportError:
            lib = _load_libfuzzy()
            lib.fuzzy_hash_filename.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
            lib.fuzzy_hash_filename.restype = ctypes.c_int
            lib.fuzzy_compare.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
            lib.fuzzy_compare.restype = ctypes.c_int
            self._lib = lib
            self._mode = "ctypes"

    def hash_file(self, path):
        if self._mode == "package":
            return self._pkg.hash_from_file(path)
        buf = ctypes.create_string_buffer(FUZZY_MAX_RESULT_LENGTH)
        rc = self._lib.fuzzy_hash_filename(path.encode("utf-8", "surrogateescape"), buf)
        if rc != 0:
            return None
        return buf.value.decode("ascii", "replace")

    def compare(self, h1, h2):
        if self._mode == "package":
            return int(self._pkg.compare(h1, h2))
        return int(self._lib.fuzzy_compare(h1.encode("ascii"), h2.encode("ascii")))

    @property
    def mode(self):
        return self._mode


# ---------------------------------------------------------------------------
# Clustering (union-find)
# ---------------------------------------------------------------------------


class UnionFind:
    def __init__(self, n):
        self.parent = list(range(n))

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


# ---------------------------------------------------------------------------
# Core scan / compare / cluster
# ---------------------------------------------------------------------------

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv"}
REPORT_PREFIX = "ssdeep_report."


def collect_files(root):
    """All regular files under root (skipping helper dirs and old reports)."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in sorted(filenames):
            if name.startswith(REPORT_PREFIX):
                continue
            path = os.path.join(dirpath, name)
            if os.path.isfile(path) and not os.path.islink(path):
                found.append(path)
    return sorted(found)


def scan_and_hash(files, hasher):
    recs = []
    for path in files:
        t0 = time.time()
        try:
            h = hasher.hash_file(path)
        except OSError:
            h = None
        recs.append({
            "path": os.path.abspath(path),
            "orig": os.path.abspath(path),
            "name": os.path.basename(path),
            "size": os.path.getsize(path) if os.path.exists(path) else None,
            "ssdeep": h,
            "hash_seconds": round(time.time() - t0, 4),
        })
    return recs


def compare_pairs(recs, hasher, threshold):
    """All pairs with similarity > threshold (strictly greater)."""
    matches = []
    n = len(recs)
    for i in range(n):
        h1 = recs[i]["ssdeep"]
        if not h1:
            continue
        for j in range(i + 1, n):
            h2 = recs[j]["ssdeep"]
            if not h2:
                continue
            score = hasher.compare(h1, h2)
            if score > threshold:
                matches.append({"a": recs[i]["path"], "b": recs[j]["path"], "similarity": score})
    return matches


def build_clusters(recs, matches, min_cluster):
    uf = UnionFind(len(recs))
    idx = {r["path"]: i for i, r in enumerate(recs)}
    for m in matches:
        uf.union(idx[m["a"]], idx[m["b"]])
    groups = {}
    for i, r in enumerate(recs):
        groups.setdefault(uf.find(i), []).append(i)
    clusters, singletons = [], []
    for members in groups.values():
        if len(members) >= min_cluster:
            clusters.append(sorted(members))
        else:
            singletons.append(members[0])
    clusters.sort(key=lambda ms: -len(ms))
    return clusters, singletons


def move_clusters(recs, clusters, root, dry_run, do_move):
    moves = []
    if not do_move:
        return moves
    counter = 1
    for members in clusters:
        base = os.path.basename(recs[members[0]]["name"])
        stem = os.path.splitext(base)[0][:30] or "cluster"
        folder = os.path.join(root, f"{counter}")
        counter += 1
        if not dry_run:
            os.makedirs(folder, exist_ok=True)
        for i in members:
            src = recs[i]["path"]
            dst = os.path.join(folder, recs[i]["name"])
            # avoid overwriting on name clash
            if os.path.exists(dst):
                stem2, ext2 = os.path.splitext(recs[i]["name"])
                k = 1
                while os.path.exists(os.path.join(folder, f"{stem2}_{k}{ext2}")):
                    k += 1
                dst = os.path.join(folder, f"{stem2}_{k}{ext2}")
            entry = {"from": src, "to": dst, "dry_run": dry_run}
            if not dry_run:
                shutil.move(src, dst)
                entry["moved"] = True
                recs[i]["path"] = dst
            moves.append(entry)
    return moves


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------


def write_json_report(out_dir, payload):
    path = os.path.join(out_dir, REPORT_PREFIX + "json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    return path


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ssdeep similarity report</title>
<style>
:root {{ --ink:#1f2430; --muted:#6b7280; --line:#e5e7eb; --accent:#2563eb;
        --warn:#b45309; --ok:#047857; }}
* {{ box-sizing: border-box; }}
body {{ font-family: -apple-system, "Segoe UI", Roboto, "Helvetica Neue",
        Arial, sans-serif; color: var(--ink); margin: 0;
        background: #f8fafc; line-height: 1.55; }}
.wrap {{ max-width: 1080px; margin: 0 auto; padding: 24px 16px 64px; }}
h1 {{ font-size: clamp(1.5rem, 4vw, 2.1rem); margin: 0 0 4px; }}
h2 {{ font-size: clamp(1.1rem, 3vw, 1.4rem); margin: 36px 0 12px;
      border-bottom: 2px solid var(--line); padding-bottom: 6px; }}
.sub {{ color: var(--muted); font-size: .95rem; }}
.cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px,1fr));
          gap: 12px; margin: 20px 0; }}
.card {{ background: #fff; border: 1px solid var(--line); border-radius: 10px;
         padding: 14px 16px; }}
.card .v {{ font-size: 1.7rem; font-weight: 700; }}
.card .k {{ color: var(--muted); font-size: .85rem; }}
table {{ border-collapse: collapse; width: 100%; background: #fff;
         border: 1px solid var(--line); border-radius: 10px; overflow: hidden;
         font-size: .92rem; }}
th, td {{ text-align: left; padding: 8px 12px; border-bottom: 1px solid var(--line);
          vertical-align: top; word-break: break-word; }}
th {{ background: #f1f5f9; font-size: .8rem; text-transform: uppercase;
      letter-spacing: .04em; color: var(--muted); }}
tr:last-child td {{ border-bottom: none; }}
.score {{ font-weight: 700; }}
.score.high {{ color: var(--ok); }}
.score.mid {{ color: var(--warn); }}
code, .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
               font-size: .85em; }}
.badge {{ display: inline-block; background: #dbeafe; color: #1e40af;
          border-radius: 999px; padding: 2px 10px; font-size: .78rem;
          font-weight: 600; }}
.cluster {{ background: #fff; border: 1px solid var(--line); border-radius: 10px;
            margin-bottom: 16px; overflow: hidden; }}
.cluster .head {{ background: #eff6ff; padding: 10px 14px; font-weight: 600; }}
.note {{ background: #fffbeb; border: 1px solid #fde68a; border-radius: 8px;
         padding: 10px 14px; margin: 16px 0; color: #92400e; }}
.footer {{ color: var(--muted); font-size: .85rem; margin-top: 40px; }}
@media (max-width: 640px) {{ th, td {{ padding: 6px 8px; }} }}
</style>
</head>
<body>
<div class="wrap">
<h1>ssdeep Similarity Report</h1>
<p class="sub">Generated {generated} &middot; threshold <b>&gt; {threshold}</b>
&middot; engine: {engine}</p>

<div class="cards">
  <div class="card"><div class="v">{n_files}</div><div class="k">files hashed</div></div>
  <div class="card"><div class="v">{n_hash_fail}</div><div class="k">hash failures</div></div>
  <div class="card"><div class="v">{n_pairs}</div><div class="k">pairs compared</div></div>
  <div class="card"><div class="v">{n_matches}</div><div class="k">matches &gt; {threshold}</div></div>
  <div class="card"><div class="v">{n_clusters}</div><div class="k">clusters found</div></div>
  <div class="card"><div class="v">{n_moved}</div><div class="k">files moved</div></div>
</div>

{move_note}

<h2>Clusters</h2>
{clusters_html}

<h2>Matching pairs (similarity &gt; {threshold})</h2>
{matches_html}

<h2>All files &amp; fuzzy hashes</h2>
<table>
<thead><tr><th>#</th><th>File</th><th>Size</th><th>ssdeep hash</th><th>Cluster</th></tr></thead>
<tbody>
{files_rows}
</tbody>
</table>

<p class="footer">Similarity scores are ssdeep context-triggered piecewise
hashing (CTPH) match scores, 0&ndash;100. Scores above 50 usually indicate
strong resemblance; the configured clustering threshold was
<b>&gt; {threshold}</b>.</p>
</div>
</body>
</html>
"""


def score_class(s):
    return "high" if s >= 50 else "mid"


def build_html_report(payload):
    recs = payload["files"]
    cluster_of = {}
    for n, cl in enumerate(payload["clusters"], 1):
        for p in cl["files"]:
            for i, r in enumerate(recs):
                if r["original_path"] == p:
                    cluster_of[i] = n

    clusters_html = ""
    for n, cl in enumerate(payload["clusters"], 1):
        members = []
        for i, r in enumerate(recs):
            if cluster_of.get(i) == n:
                members.append(i)
        folder = cl["folder"]
        rows = ""
        for i in members:
            r = recs[i]
            rows += (
                f"<tr><td class='mono'>{html.escape(r['name'])}</td>"
                f"<td class='mono'>{html.escape(r['original_path'])}</td>"
                f"<td>{r['size']:,} B</td></tr>"
            )
        clusters_html += (
            f"<div class='cluster'><div class='head'>Cluster {n} "
            f"<span class='badge'>{len(members)} files</span> "
            f"<span class='sub mono'>{html.escape(folder)}</span></div>"
            f"<table><thead><tr><th>File</th><th>Original location</th>"
            f"<th>Size</th></tr></thead><tbody>{rows}</tbody></table></div>"
        )
    if not payload["clusters"]:
        clusters_html = "<p>No clusters above the threshold.</p>"

    mrows = ""
    for m in payload["matches"]:
        a, b = m["a"], m["b"]
        for i, r in enumerate(recs):
            if r["original_path"] == a:
                a = r["name"]
            if r["original_path"] == b:
                b = r["name"]
        mrows += (
            f"<tr><td class='mono'>{html.escape(a)}</td>"
            f"<td class='mono'>{html.escape(b)}</td>"
            f"<td class='score {score_class(m['similarity'])}'>"
            f"{m['similarity']}</td></tr>"
        )
    matches_html = (
        (
            "<table><thead><tr><th>File A</th><th>File B</th>"
            "<th>Similarity</th></tr></thead><tbody>" + mrows + "</tbody></table>"
        )
        if mrows
        else "<p>No pairs exceeded the threshold.</p>"
    )

    frows = ""
    for i, r in enumerate(recs):
        cl = f"#{cluster_of[i]}" if i in cluster_of else "&mdash;"
        frows += (
            f"<tr><td>{i + 1}</td>"
            f"<td class='mono'>{html.escape(r['name'])}</td>"
            f"<td>{r['size']:,} B</td>"
            f"<td class='mono'>{html.escape(r['ssdeep'] or 'FAILED')}</td>"
            f"<td>{cl}</td></tr>"
        )

    n_moved = sum(1 for mv in payload["moves"] if mv.get("moved"))
    move_note = ""
    if payload["moves"]:
        lines = "".join(
            f"<li><code>{html.escape(mv['from'])}</code> &rarr; <code>{html.escape(mv['to'])}</code></li>"
            for mv in payload["moves"][:50]
        )
        more = "" if len(payload["moves"]) <= 50 else f"<li>&hellip; and {len(payload['moves']) - 50} more</li>"
        mode = "would move" if payload["dry_run"] else "moved"
        move_note = (
            f"<div class='note'><b>{mode} {len(payload['moves'])} "
            f"file(s)</b> into cluster folders:"
            f"<ul style='margin:8px 0 0'>{lines}{more}</ul></div>"
        )

    return HTML_TEMPLATE.format(
        generated=payload["generated"],
        threshold=payload["threshold"],
        engine=payload["engine"],
        n_files=len(recs),
        n_hash_fail=sum(1 for r in recs if not r["ssdeep"]),
        n_pairs=payload["pairs_compared"],
        n_matches=len(payload["matches"]),
        n_clusters=len(payload["clusters"]),
        n_moved=n_moved,
        move_note=move_note,
        clusters_html=clusters_html,
        matches_html=matches_html,
        files_rows=frows,
    )


def write_html_report(out_dir, payload):
    path = os.path.join(out_dir, REPORT_PREFIX + "html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(build_html_report(payload))
    return path


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="ssdeep similarity check: cluster files with fuzzy similarity above a threshold and report."
    )
    ap.add_argument(
        "targets",
        nargs="*",
        default=["."],
        metavar="TARGET",
        help="director(y/ies) or file(s) to scan (default: .)",
    )
    ap.add_argument(
        "-t",
        "--threshold",
        type=int,
        default=25,
        help="similarity threshold; files with score > threshold are grouped (default: 25)",
    )
    ap.add_argument(
        "-m", "--min-cluster", type=int, default=2, help="minimum files to form a cluster folder (default: 2)"
    )
    ap.add_argument("-o", "--out", default=None, help="output directory for reports (default: target dir)")
    ap.add_argument("-n", "--no-move", action="store_true", help="do not move files into cluster folders")
    ap.add_argument("-d", "--dry-run", action="store_true", help="show planned moves without touching files")
    args = ap.parse_args(argv)

    if args.threshold < 0 or args.threshold > 100:
        print("error: threshold must be 0..100", file=sys.stderr)
        return 2

    try:
        hasher = _Ssdeep()
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    engine = f"python ssdeep package ({hasher.mode})" if hasher.mode == "package" else "libfuzzy via ctypes"

    rc = 0
    for target in args.targets:
        if os.path.isdir(target):
            root = os.path.abspath(target)
            files = collect_files(root)
        elif os.path.isfile(target):
            root = os.path.dirname(os.path.abspath(target)) or "."
            files = [os.path.abspath(target)]
        else:
            print(f"error: no such file or directory: {target}", file=sys.stderr)
            rc = 2
            continue

        t0 = time.time()
        recs = scan_and_hash(files, hasher)
        pairs = len(recs) * (len(recs) - 1) // 2
        matches = compare_pairs(recs, hasher, args.threshold)
        clusters, _singletons = build_clusters(recs, matches, args.min_cluster)
        moves = move_clusters(recs, clusters, root, args.dry_run, do_move=not args.no_move)
        elapsed = round(time.time() - t0, 3)

        out_dir = os.path.abspath(args.out) if args.out else root
        os.makedirs(out_dir, exist_ok=True)

        payload = {
            "generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "target": root,
            "threshold": args.threshold,
            "cluster_rule": "similarity > threshold (union-find transitive)",
            "engine": engine,
            "dry_run": args.dry_run,
            "moved_files": not args.no_move,
            "scan_seconds": elapsed,
            "pairs_compared": pairs,
            "summary": {
                "files": len(recs),
                "hash_failures": sum(1 for r in recs if not r["ssdeep"]),
                "matches": len(matches),
                "clusters": len(clusters),
                "files_moved": sum(1 for mv in moves if mv.get("moved")),
            },
            "clusters": [
                {
                    "cluster": n,
                    "folder": os.path.basename(os.path.dirname(recs[members[0]]["path"])),
                    "files": [recs[i]["orig"] for i in members],
                }
                for n, members in enumerate(clusters, 1)
            ],
            "matches": matches,
            "moves": moves,
            "files": [
                {
                    "name": r["name"],
                    "original_path": r["orig"],
                    "path": r["path"],
                    "size": r["size"],
                    "ssdeep": r["ssdeep"],
                }
                for r in recs
            ],
        }

        jpath = write_json_report(out_dir, payload)
        hpath = write_html_report(out_dir, payload)

        s = payload["summary"]
        print(f"[ssdeep] engine   : {engine}")
        print(f"[ssdeep] target   : {root}")
        print(
            f"[ssdeep] files    : {s['files']} hashed, {s['hash_failures']} failed, {pairs} pairs compared ({elapsed}s)"
        )
        print(f"[ssdeep] threshold: > {args.threshold}")
        print(
            f"[ssdeep] matches  : {s['matches']}  clusters: {s['clusters']}  "
            f"moved: {s['files_moved']}" + (" (dry run)" if args.dry_run else "")
        )
        print(f"[ssdeep] JSON     : {jpath}")
        print(f"[ssdeep] HTML     : {hpath}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
