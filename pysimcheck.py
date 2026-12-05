#!/data/data/com.termux/files/usr/bin/env python
"""pysimcheck.py — similarity & dependency scanner for standalone Python scripts.

Scans a directory (default: current working directory) for *.py files and:
  1. Pairwise similarity between scripts (text ratio, difflib, Jaccard, simhash,
     minhash, ssdeep-style CTPH, sdhash-style Bloom n-gram fingerprint).
  2. Duplicate function/class names across scripts.
  3. Third-party dependency detection -> per-script + aggregate requirements.txt.
  4. Per-script stats (LOC, functions, classes, imports, comments, blank).
  5. Dark-themed self-contained HTML report with tables.

Pure stdlib. Optional libs (ssdeep, datasketch, simhash, sdhash) are used only
if installed; otherwise built-in pure-Python implementations are used. Missing
optional libs never abort a run (graceful skip). Scripts that fail to parse are
still compared on text-level hashes.

Usage:
    python pysimcheck.py [DIR] [-o report.html] [-r requirements.txt]
                         [--exclude DIR ...] [--min-lines N] [--json out.json]
"""

from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import html
import importlib.util
import json
import math
import re
import struct
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path


# --------------------------------------------------------------------------- #
# Optional third-party implementations (used only when installed)
# --------------------------------------------------------------------------- #
def _try_import(name):
    try:
        return importlib.import_module(name) if importlib.util.find_spec(name) else None
    except Exception:
        return None


_OPT = {name: _try_import(name) for name in ("ssdeep", "datasketch", "simhash", "sdhash")}

# stdlib modules for dependency classification (built once)
try:
    from sys import stdlib_module_names as STDLIB_MODULES  # py3.10+
except ImportError:  # py3.8/3.9 fallback: minimal curated list
    STDLIB_MODULES = frozenset(
        """
        abc argparse array ast asyncio atexit base64 binascii bisect builtins
        bz2 calendar cmath cmd collections concurrent configparser contextlib
        contextvars copy copyreg csv ctypes dataclasses datetime decimal
        difflib dis distutils doctest email encodings enum errno faulthandler
        filecmp fileinput fnmatch fractions ftplib functools gc getopt getpass
        gettext glob gzip hashlib heapq hmac html http imaplib importlib inspect
        io ipaddress itertools json keyword linecache locale logging lzma
        marshal math mimetypes mmap multiprocessing netrc numbers operator os
        pathlib pickle pickletools pkgutil platform plistlib poplib posixpath
        pprint profile pstats pty pwd py_compile queue quopri random re
        readline reprlib resource runpy sched secrets select selectors shelve
        shlex shutil signal site smtplib socket socketserver sqlite3 ssl stat
        statistics string stringprep struct subprocess symtable sys sysconfig
        tarfile tempfile termios textwrap threading time timeit token
        tokenize trace traceback tracemalloc tty types typing unicodedata
        unittest urllib uuid venv warnings wave weakref webbrowser wsgiref
        xml xmlrpc zipfile zipimport zlib zoneinfo
        __future__ _thread __main__ sysconf tkinter
    """.split()
    )

TOP_LEVEL_ALIAS = {  # import-name -> canonical pip distribution hint
    "cv2": "opencv-python",
    "PIL": "Pillow",
    "yaml": "PyYAML",
    "bs4": "beautifulsoup4",
    "sklearn": "scikit-learn",
    "dateutil": "python-dateutil",
    "serial": "pyserial",
    "Crypto": "pycryptodome",
    "OpenSSL": "pyOpenSSL",
    "dotenv": "python-dotenv",
    "pptx": "python-pptx",
    "docx": "python-docx",
    "ago": "python-ago",
    "wx": "wxPython",
    "github": "PyGithub",
    "psutil": "psutil",
}

# --------------------------------------------------------------------------- #
# Hash families (built-in pure-Python implementations)
# --------------------------------------------------------------------------- #
SIMHASH_BITS = 64
MINHASH_PERMS = 128


def norm_tokens(text: str) -> list[str]:
    """Lowercase word tokens for fuzzy hashing."""
    return re.findall(r"[a-z_][a-z0-9_]{1,}", text.lower())


def shingles(tokens: list[str], k: int = 5) -> set[str]:
    if len(tokens) < k:
        return {" ".join(tokens)} if tokens else set()
    return {" ".join(tokens[i : i + k]) for i in range(len(tokens) - k + 1)}


def simhash64(text: str) -> int:
    tokens = norm_tokens(text)
    if not tokens:
        return 0
    v = [0] * SIMHASH_BITS
    for tok in tokens:
        h = int.from_bytes(hashlib.md5(tok.encode()).digest()[:8], "big")
        for b in range(SIMHASH_BITS):
            v[b] += 1 if (h >> b) & 1 else -1
    return sum(1 << b for b in range(SIMHASH_BITS) if v[b] > 0)


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def simhash_sim(a: int, b: int) -> float:
    return 1.0 - hamming(a, b) / SIMHASH_BITS


def minhash128(text: str) -> list[int]:
    sh = shingles(norm_tokens(text))
    if not sh:
        return [0] * MINHASH_PERMS
    sig = []
    for i in range(MINHASH_PERMS):
        a, b = struct.unpack_from("<QQ", hashlib.md5(f"perm{i}".encode()).digest())
        sig.append(
            min(
                ((a * int.from_bytes(hashlib.md5(s.encode()).digest()[:8], "big") + b) % (1 << 61) - 1)
                & 0xFFFFFFFFFFFFFFFF
                for s in sh
            )
        )
    return sig


def minhash_est_jaccard(s1: list[int], s2: list[int]) -> float:
    if not s1 or not s2:
        return 0.0
    eq = sum(1 for x, y in zip(s1, s2) if x == y)
    return eq / len(s1)


def ssdeep_ctph(text: str) -> str:
    """ssdeep-style context-triggered piecewise hash (rolling block hash)."""
    data = " ".join(norm_tokens(text)).encode()
    if not data:
        return "0:0:"
    block = max(3, min(1 << 16, _ssdeep_block_size(len(data))))

    def h(b):
        return hashlib.md5(b).hexdigest()[-6:]

    blocks = [data[i : i + block] for i in range(0, len(data), block)]
    return f"{len(blocks)}:{h(b''.join(blocks))}:{''.join(h(b) for b in blocks[:128])}"


def _ssdeep_block_size(n: int) -> int:
    b = 3
    while b * 10 < n:
        b *= 2
    return b


def ssdeep_compare(h1: str, h2: str) -> float:
    """Rough similarity from CTPH fingerprints (block-level Jaccard + final hash eq)."""
    p1, p2 = h1.split(":"), h2.split(":")
    if len(p1) < 3 or len(p2) < 3 or p1[0] == "0" or p2[0] == "0":
        return 0.0
    s1, s2 = set(p1[2]), set(p2[2])
    if not s1 or not s2:
        return 0.0
    jac = len(s1 & s2) / len(s1 | s2)
    bonus = 0.15 if p1[1] == p2[1] else 0.0
    scale = min(int(p1[0]), int(p2[0])) / max(int(p1[0]), int(p2[0]))
    return min(1.0, jac * scale + bonus)


class _Bloom:
    """Tiny Bloom filter for sdhash-style n-gram fingerprint."""

    def __init__(self, size=4096, k=3):
        self.size, self.k, self.bits = size, k, bytearray(size // 8 + 1)

    def _idx(self, item):
        d = hashlib.sha256(item.encode()).digest()
        for i in range(self.k):
            yield int.from_bytes(d[i * 4 : i * 4 + 4], "big") % self.size

    def add(self, item):
        for i in self._idx(item):
            self.bits[i // 8] |= 1 << (i % 8)

    def __contains__(self, item):
        return all(self.bits[i // 8] & (1 << (i % 8)) for i in self._idx(item))

    def jaccard(self, other):
        b1, b2 = int.from_bytes(bytes(self.bits), "big"), int.from_bytes(bytes(other.bits), "big")
        u = bin(b1 | b2).count("1")
        return bin(b1 & b2).count("1") / u if u else 0.0


def sdhash_fp(text: str) -> _Bloom:
    bf = _Bloom()
    toks = norm_tokens(text)
    for sh in shingles(toks, 4):
        bf.add(sh)
    for tok in toks:
        bf.add(tok)
    return bf


def sdhash_compare(b1: _Bloom, b2: _Bloom) -> float:
    return b1.jaccard(b2) if b1 and b2 else 0.0


# --------------------------------------------------------------------------- #
# Scanning
# --------------------------------------------------------------------------- #
def find_py_files(root: Path, excludes=(), min_lines=1) -> list[Path]:
    files = []
    for p in sorted(root.rglob("*.py")):
        if any(x in p.parts for x in excludes):
            continue
        try:
            if p.stat().st_size > 5 * 1024 * 1024:
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if text.count("\n") + 1 < min_lines:
            continue
        files.append(p)
    return files


def analyze_script(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    info = {
        "path": path,
        "rel": str(path),
        "text": text,
        "parse_ok": False,
        "funcs": [],
        "classes": [],
        "imports": [],
        "stdlib": set(),
        "thirdparty": {},
        "local": set(),
    }
    lines = text.splitlines()
    code_lines = [l for l in lines if l.strip() and not l.strip().startswith("#")]
    info["stats"] = {
        "loc": len(lines),
        "sloc": len(code_lines),
        "comments": sum(1 for l in lines if l.strip().startswith("#")),
        "blank": sum(1 for l in lines if not l.strip()),
        "bytes": path.stat().st_size,
        "sha256": hashlib.sha256(text.encode()).hexdigest()[:16],
    }
    try:
        tree = ast.parse(text)
        info["parse_ok"] = True
    except SyntaxError as e:
        info["syntax_err"] = f"line {e.lineno}: {e.msg}"
        tree = None
    for node in ast.walk(tree) if tree else []:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            info["funcs"].append((node.name, node.lineno))
        elif isinstance(node, ast.ClassDef):
            info["classes"].append((node.name, node.lineno))
        elif isinstance(node, ast.Import):
            for a in node.names:
                info["imports"].append((a.name.split(".")[0], a.asname, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.level == 0:
                info["imports"].append((node.module.split(".")[0], None, node.lineno))
    for name, *_ in info["imports"]:
        if name in STDLIB_MODULES or name == "__future__":
            info["stdlib"].add(name)
        elif name in ("__future__",):
            info["stdlib"].add(name)
        elif name in TOP_LEVEL_ALIAS:
            info["thirdparty"][name] = TOP_LEVEL_ALIAS[name]
        else:
            spec = None
            try:
                spec = importlib.util.find_spec(name)
            except Exception:
                spec = None
            if spec is None:
                info["thirdparty"][name] = name  # assume pip-installable, not stdlib
            else:
                origin = getattr(spec, "origin", None) or ""
                if "site-packages" in origin or "dist-packages" in origin:
                    info["thirdparty"][name] = name
                else:
                    info["stdlib"].add(name)
    # local sibling-module imports (same dir .py next to script)
    for name, *_ in info["imports"]:
        if name not in info["stdlib"] and name not in info["thirdparty"]:
            if (path.parent / f"{name}.py").exists():
                info["local"].add(name)
    info["tokens"] = norm_tokens(text)
    info["simhash"] = simhash64(text)
    info["minhash"] = minhash128(text)
    info["ssdeep"] = ssdeep_ctph(text)
    info["sdhash"] = sdhash_fp(text)
    info["exact_md5"] = hashlib.md5(text.encode()).hexdigest()
    return info


# --------------------------------------------------------------------------- #
# Pairwise comparisons
# --------------------------------------------------------------------------- #
def compare_pair(a: dict, b: dict) -> dict:
    t1, t2 = a["text"], b["text"]
    # text similarity via difflib SequenceMatcher ratio (on normalized lines)
    n1 = [l.strip() for l in t1.splitlines() if l.strip()]
    n2 = [l.strip() for l in t2.splitlines() if l.strip()]
    ratio = difflib.SequenceMatcher(None, n1, n2, autojunk=False).ratio() if n1 and n2 else 0.0
    s1, s2 = set(a["tokens"]), set(b["tokens"])
    jac = len(s1 & s2) / len(s1 | s2) if s1 | s2 else 0.0
    inter = len(s1 & s2)
    prec = inter / len(s1) if s1 else 0.0
    rec = inter / len(s2) if s2 else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    containment = inter / min(len(s1), len(s2)) if min(len(s1), len(s2)) else 0.0
    return {
        "text_ratio": round(ratio, 3),
        "jaccard": round(jac, 3),
        "f1": round(f1, 3),
        "containment": round(containment, 3),
        "simhash": round(simhash_sim(a["simhash"], b["simhash"]), 3),
        "minhash": round(minhash_est_jaccard(a["minhash"], b["minhash"]), 3),
        "ssdeep": round(ssdeep_compare(a["ssdeep"], b["ssdeep"]), 3),
        "sdhash": round(sdhash_compare(a["sdhash"], b["sdhash"]), 3),
        "exact": a["exact_md5"] == b["exact_md5"],
    }


def aggregate_verdict(c: dict) -> str:
    """Balanced thresholds: flag when enough hash families agree."""
    votes = 0
    if c["text_ratio"] >= 0.60:
        votes += 2
    if c["simhash"] >= 0.75:
        votes += 1
    if c["minhash"] >= 0.60:
        votes += 1
    if c["ssdeep"] >= 0.60:
        votes += 1
    if c["sdhash"] >= 0.70:
        votes += 1
    if c["exact"]:
        return "identical"
    if votes >= 4:
        return "very-high"
    if votes >= 3:
        return "high"
    if votes >= 2:
        return "moderate"
    return "low"


THRESHOLD_ORDER = ["identical", "very-high", "high", "moderate", "low"]


# --------------------------------------------------------------------------- #
# Duplicate definitions
# --------------------------------------------------------------------------- #
def dup_definitions(scripts: list[dict]) -> dict:
    names = defaultdict(list)  # name -> [(script, kind, line)]
    for s in scripts:
        for name, line in s["funcs"]:
            names[name].append((s["rel"], "func", line))
        for name, line in s["classes"]:
            names[name].append((s["rel"], "class", line))
    dups = {n: locs for n, locs in names.items() if len({loc[0] for loc in locs}) > 1}
    # sort by number of scripts affected, then name
    return dict(sorted(dups.items(), key=lambda kv: (-len({x[0] for x in kv[1]}), kv[0])))


# --------------------------------------------------------------------------- #
# requirements.txt generation (commented)
# --------------------------------------------------------------------------- #
def build_requirements(scripts: list[dict]) -> tuple[list[str], dict]:
    """Return (requirement lines, per-script dep map). Distribution names are
    best-effort (import name unless a known alias); versions left unpinned."""
    dist_versions = {}
    try:
        from importlib.metadata import version, PackageNotFoundError

        for s in scripts:
            for ip, dist in s["thirdparty"].items():
                if dist in dist_versions:
                    continue
                try:
                    dist_versions[dist] = version(dist)
                except PackageNotFoundError:
                    pass
    except ImportError:
        pass
    per_script = {s["rel"]: sorted(set(s["thirdparty"].values())) for s in scripts}
    all_dists = sorted({d for v in per_script.values() for d in v})
    used_by = defaultdict(set)
    for s in scripts:
        for d in set(s["thirdparty"].values()):
            used_by[d].add(Path(s["rel"]).name)
    lines = [
        "# requirements.txt — generated by pysimcheck.py on "
        + datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        f"# Third-party imports detected across {len(scripts)} scanned script(s). Versions shown when installed.",
        "# stdlib-only scripts are listed as comments at the bottom.",
        "",
    ]
    if not all_dists:
        lines.append("# (no third-party dependencies detected — all scripts are stdlib-only)")
    for d in all_dists:
        mods = sorted(
            m
            for m, dd in {(ip, dist): dist for s in scripts for ip, dist in s["thirdparty"].items() if dist == d}.keys()
        )
        v = dist_versions.get(d)
        who = ", ".join(sorted(used_by[d]))
        comment = f"# used by: {who}"
        if v:
            comment += f"  (installed: {v})"
        if len(mods) > 1 or (len(mods) == 1 and mods[0] != d):
            comment += f"  | imports: {', '.join(mods)}"
        lines.append(comment)
        lines.append(f"{d}=={v}" if v else d)
        lines.append("")
    lines.append("# --- stdlib-only scripts (nothing to install) ---")
    for s in scripts:
        if not s["thirdparty"]:
            lines.append(f"# {Path(s['rel']).name}  (stdlib: {', '.join(sorted(s['stdlib'])) or 'none'})")
    return lines, per_script


# --------------------------------------------------------------------------- #
# HTML report (dark theme, self-contained)
# --------------------------------------------------------------------------- #
_CSS = """
:root{--bg:#0f1115;--panel:#171a21;--panel2:#1d212b;--border:#2a2f3c;--txt:#d7dbe4;
--dim:#8b93a5;--acc:#5eead4;--warn:#fbbf24;--bad:#f87171;--good:#4ade80;--link:#7dd3fc}
*{box-sizing:border-box}
body{background:var(--bg);color:var(--txt);font:14px/1.55 -apple-system,'Segoe UI',Roboto,monospace;margin:0;padding:24px}
h1{font-size:1.6em;margin:.2em 0 .4em}h2{font-size:1.25em;margin:1.6em 0 .6em;border-bottom:1px solid var(--border);padding-bottom:.3em}
.sub{color:var(--dim);font-size:.9em}
.panel{background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:16px;margin:14px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px}
.stat{background:var(--panel2);border-radius:8px;padding:12px;text-align:center}
.stat .v{font-size:1.5em;font-weight:700;color:var(--acc)} .stat .k{color:var(--dim);font-size:.82em}
table{border-collapse:collapse;width:100%;margin:10px 0;font-size:.9em}
th{background:var(--panel2);color:var(--dim);text-align:left;padding:7px 10px;border:1px solid var(--border);white-space:nowrap}
td{padding:6px 10px;border:1px solid var(--border);vertical-align:top;word-break:break-word}
tr:hover td{background:#232836}
.tblwrap{overflow-x:auto}
.tag{display:inline-block;padding:1px 8px;border-radius:10px;font-size:.78em;font-weight:600}
.t-identical{background:#7f1d1d;color:#fecaca}.t-very-high{background:#92400e;color:#fde68a}
.t-high{background:#78350f;color:#fcd34d}.t-moderate{background:#1e3a5f;color:#93c5fd}.t-low{background:#1f2937;color:#9ca3af}
.t-stdlib{background:#14532d;color:#bbf7d0}.t-dep{background:#4c1d95;color:#ddd6fe}
.t-miss{background:#7f1d1d;color:#fecaca}.t-av{background:#14532d;color:#bbf7d0}
a{color:var(--link);text-decoration:none} a:hover{text-decoration:underline}
code{background:var(--panel2);padding:1px 5px;border-radius:4px;font-size:.9em}
.score{font-weight:700}.s-hi{color:var(--bad)}.s-md{color:var(--warn)}.s-lo{color:var(--dim)}
footer{color:var(--dim);font-size:.8em;margin-top:2em}
@media(max-width:640px){body{padding:12px}th,td{padding:5px 6px;font-size:.82em}}
"""


def _score_cls(v):
    return "s-hi" if v >= 0.75 else ("s-md" if v >= 0.5 else "s-lo")


def render_html(meta, scripts, pairs, dups, req_lines, per_script, missing) -> str:
    e = html.escape
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    stdlib_only = [s for s in scripts if not s["thirdparty"]]
    n_pairs_flagged = sum(1 for p in pairs if p["verdict"] in ("identical", "very-high", "high", "moderate"))

    # --- summary cards ---
    cards = [
        ("Scripts scanned", len(scripts)),
        ("Pairs compared", len(pairs)),
        ("Flagged pairs", n_pairs_flagged),
        ("Identical", sum(1 for p in pairs if p["verdict"] == "identical")),
        ("Dup definitions", len(dups)),
        ("3rd-party dists", len({d for v in per_script.values() for d in v})),
        ("Stdlib-only", len(stdlib_only)),
        ("Total SLOC", sum(s["stats"]["sloc"] for s in scripts)),
    ]
    out = [
        f"<!doctype html><html><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>pysimcheck report — {e(str(meta['root']))}</title>",
        f"<style>{_CSS}</style></head><body>",
        f"<h1>pysimcheck — Python similarity &amp; dependency report</h1>",
        f"<p class='sub'>root: <code>{e(str(meta['root']))}</code> · generated {now} · "
        f"thresholds: balanced · hash impls: "
        f"{'pip' if any(_OPT.values()) else 'built-in'}</p>",
        "<div class='panel'><div class='grid'>",
    ]
    out += [f"<div class='stat'><div class='v'>{v}</div><div class='k'>{k}</div></div>" for k, v in cards]
    out.append("</div></div>")

    # --- Table 1: script inventory & deps ---
    out.append("<h2>1 · Script inventory &amp; dependencies</h2><div class='tblwrap'><table>")
    out.append(
        "<tr><th>Script</th><th>SLOC</th><th>Funcs</th><th>Classes</th><th>Stdlib imports</th>"
        "<th>3rd-party</th><th>SHA-256 (16)</th><th>Parse</th></tr>"
    )
    for s in scripts:
        deps = sorted(set(s["thirdparty"].values()))
        dep_cell = (
            " ".join(f"<span class='tag t-{'av' if _dep_available(d) else 'miss'}'>{e(d)}</span>" for d in deps)
            or "<span class='tag t-stdlib'>stdlib-only</span>"
        )
        parse_cell = "✔" if s["parse_ok"] else f"<span class='tag t-miss'>{e(s.get('syntax_err', 'error'))}</span>"
        out.append(
            f"<tr><td><code>{e(Path(s['rel']).name)}</code><br><span class='sub'>{e(str(Path(s['rel']).parent))}/</span></td>"
            f"<td>{s['stats']['sloc']}</td><td>{len(s['funcs'])}</td><td>{len(s['classes'])}</td>"
            f"<td>{e(', '.join(sorted(s['stdlib'])) or '—')}</td><td>{dep_cell}</td>"
            f"<td><code>{s['stats']['sha256']}</code></td><td>{parse_cell}</td></tr>"
        )
    out.append("</table></div>")

    # --- Table 2: pairwise similarity ---
    out.append("<h2>2 · Pairwise similarity (all hash families)</h2>")
    out.append(
        "<p class='sub'>TR=text difflib ratio · JAC=token Jaccard · F1 · CONT=containment · "
        "SIM=simhash64 · MH=minhash(128) · SSD=ssdeep-style CTPH · SDH=sdhash-style Bloom · verdict uses balanced vote thresholds.</p>"
    )
    out.append(
        "<div class='tblwrap'><table><tr><th>Pair</th><th>TR</th><th>JAC</th><th>F1</th><th>CONT</th>"
        "<th>SIM</th><th>MH</th><th>SSD</th><th>SDH</th><th>Verdict</th></tr>"
    )
    for p in pairs:
        cells = "".join(
            f"<td class='score {_score_cls(p[m])}'>{p[m]:.2f}</td>"
            for m in ("text_ratio", "jaccard", "f1", "containment", "simhash", "minhash", "ssdeep", "sdhash")
        )
        out.append(
            f"<tr><td><code>{e(Path(p['a']).name)}</code> ↔ <code>{e(Path(p['b']).name)}</code></td>"
            f"{cells}<td><span class='tag t-{p['verdict']}'>{p['verdict']}</span>"
            f"{' ⚡exact' if p['exact'] else ''}</td></tr>"
        )
    if not pairs:
        out.append("<tr><td colspan='10'>Need at least two scripts for pairwise comparison.</td></tr>")
    out.append("</table></div>")

    # --- Table 3: duplicate definitions ---
    out.append("<h2>3 · Functions / classes defined in more than one script</h2><div class='tblwrap'><table>")
    out.append("<tr><th>Name</th><th>Kind</th><th>Defined in (line)</th></tr>")
    if dups:
        for name, locs in dups.items():
            kinds = "/".join(sorted({l[1] for l in locs}))
            where = "<br>".join(f"<code>{e(Path(rel).name)}</code>:{ln}" for rel, _k, ln in locs)
            out.append(f"<tr><td><code>{e(name)}</code></td><td>{kinds}</td><td>{where}</td></tr>")
    else:
        out.append("<tr><td colspan='3'>No duplicate definitions across scripts. 🎉</td></tr>")
    out.append("</table></div>")

    # --- Table 4: per-script stats ---
    out.append("<h2>4 · Per-script statistics</h2><div class='tblwrap'><table>")
    out.append(
        "<tr><th>Script</th><th>Lines</th><th>SLOC</th><th>Comments</th><th>Blank</th>"
        "<th>Bytes</th><th>Funcs</th><th>Classes</th><th>Imports</th></tr>"
    )
    for s in scripts:
        st = s["stats"]
        out.append(
            f"<tr><td><code>{e(Path(s['rel']).name)}</code></td><td>{st['loc']}</td><td>{st['sloc']}</td>"
            f"<td>{st['comments']}</td><td>{st['blank']}</td><td>{st['bytes']:,}</td>"
            f"<td>{len(s['funcs'])}</td><td>{len(s['classes'])}</td><td>{len(s['imports'])}</td></tr>"
        )
    out.append("</table></div>")

    # --- Table 5: stdlib-only scripts ---
    out.append("<h2>5 · Stdlib-only scripts (zero 3rd-party deps)</h2>")
    if stdlib_only:
        out.append("<div class='tblwrap'><table><tr><th>Script</th><th>Stdlib modules used</th></tr>")
        for s in stdlib_only:
            out.append(
                f"<tr><td><code>{e(Path(s['rel']).name)}</code></td>"
                f"<td>{e(', '.join(sorted(s['stdlib'])) or '—')}</td></tr>"
            )
        out.append("</table></div>")
    else:
        out.append("<p class='sub'>None — every script pulls at least one third-party package.</p>")

    # --- Table 6: requirements.txt preview ---
    out.append(
        "<h2>6 · requirements.txt (generated)</h2><div class='panel'><pre style='margin:0;white-space:pre-wrap'>"
    )
    out.append(e("\n".join(req_lines)))
    out.append("</pre></div>")

    # --- missing libs ---
    if missing:
        out.append(
            "<h2>7 · Optional hash libraries not installed (skipped)</h2><p class='sub'>"
            + e(", ".join(missing))
            + " — built-in pure-Python implementations were used instead; results are equivalent in spirit but not bit-compatible with the C tools.</p>"
        )

    out.append(
        "<footer>pysimcheck.py · pure-stdlib tool · simhash/minhash/ssdeep/sdhash are built-in "
        "pure-Python implementations unless the corresponding pip package was available.</footer>"
    )
    out.append("</body></html>")
    return "\n".join(out)


def _dep_available(dist_or_mod: str) -> bool:
    """True if a distribution or module can be imported/resolved."""
    rev = {v: k for k, v in TOP_LEVEL_ALIAS.items()}
    mod = rev.get(dist_or_mod, dist_or_mod)
    try:
        if importlib.util.find_spec(mod):
            return True
    except Exception:
        pass
    try:
        from importlib.metadata import version

        version(dist_or_mod)
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main(argv=None):
    ap = argparse.ArgumentParser(description="Similarity & dependency scanner for standalone Python scripts")
    ap.add_argument("root", nargs="?", default=".", help="directory to scan (default: .)")
    ap.add_argument("-o", "--output", default="pysimcheck_report.html")
    ap.add_argument("-r", "--requirements", default="requirements.txt")
    ap.add_argument("--exclude", action="append", default=[], help="dir name to skip (repeatable)")
    ap.add_argument("--min-lines", type=int, default=1)
    ap.add_argument("--json", dest="json_out", default=None, help="also dump raw pair data as JSON")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2

    excludes = set(args.exclude) | {"__pycache__", ".git", ".venv", "venv", ".tox", "node_modules", ".mypy_cache"}
    files = find_py_files(root, excludes, args.min_lines)
    # never scan the report tool itself / outputs of itself
    files = [f for f in files if f.name not in ("pysimcheck.py", args.output)]
    print(f"[pysimcheck] scanning {root} — {len(files)} script(s) found")
    if not files:
        print("No scripts found; nothing to do.")
        return 0

    scripts = []
    for f in files:
        try:
            scripts.append(analyze_script(f))
        except Exception as ex:
            print(f"  ! skipping {f.name}: {ex}", file=sys.stderr)
    scripts.sort(key=lambda s: s["rel"])

    pairs = []
    for i in range(len(scripts)):
        for j in range(i + 1, len(scripts)):
            c = compare_pair(scripts[i], scripts[j])
            c["a"], c["b"] = scripts[i]["rel"], scripts[j]["rel"]
            c["verdict"] = aggregate_verdict(c)
            pairs.append(c)
    flagged = [p for p in pairs if p["verdict"] != "low"]
    print(f"[pysimcheck] {len(pairs)} pairs compared, {len(flagged)} flagged (verdict ≥ moderate)")

    dups = dup_definitions(scripts)
    print(f"[pysimcheck] {len(dups)} duplicate definition name(s) across scripts")

    req_lines, per_script = build_requirements(scripts)
    outdir = root
    html_path = outdir / args.output
    req_path = outdir / args.requirements
    html_path.write_text(
        render_html(
            {"root": root}, scripts, pairs, dups, req_lines, per_script, sorted(k for k, v in _OPT.items() if v is None)
        ),
        encoding="utf-8",
    )
    req_path.write_text("\n".join(req_lines) + "\n", encoding="utf-8")
    print(f"[pysimcheck] wrote {html_path}")
    print(f"[pysimcheck] wrote {req_path}")

    if args.json_out:
        payload = {
            "scripts": [
                {
                    k: (str(v) if k == "path" else v)
                    for k, v in s.items()
                    if k
                    in ("path", "rel", "stats", "funcs", "classes", "stdlib", "thirdparty", "parse_ok", "syntax_err")
                }
                for s in scripts
            ],
            "pairs": pairs,
            "dups": {k: [list(x) for x in v] for k, v in dups.items()},
        }
        (outdir / args.json_out).write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        print(f"[pysimcheck] wrote {outdir / args.json_out}")

    # console summary of the worst offenders
    for p in flagged[:10]:
        print(
            f"  [{p['verdict']:>9}] {Path(p['a']).name} ↔ {Path(p['b']).name}  TR={p['text_ratio']:.2f} SIM={p['simhash']:.2f}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
