#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations
import argparse
import ast
from collections import defaultdict
import contextlib
import datetime as dt
import difflib
import fnmatch
from fnmatch import translate
import hashlib
import html
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
from typing import TYPE_CHECKING, Any, Iterable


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


__version__ = "2.4.7"

VERSION = __version__
DEFAULT_EXCLUDES: set[str] = {".git", ".venv", "venv", "__pycache__", ".tox", "node_modules", ".mypy_cache"}
MAX_TEXT_BYTES: int = 2_000_000
TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
IMPORT_TO_DIST: dict[str, str] = {
    "PIL": "Pillow",
    "cv2": "opencv-python",
    "bs4": "beautifulsoup4",
    "sklearn": "scikit-learn",
    "yaml": "PyYAML",
    "dotenv": "python-dotenv",
    "dateutil": "python-dateutil",
    "Crypto": "pycryptodome",
    "Cryptodome": "pycryptodomex",
    "serial": "pyserial",
    "OpenSSL": "pyOpenSSL",
    "MySQLdb": "mysqlclient",
    "psycopg2": "psycopg2-binary",
    "jwt": "PyJWT",
    "git": "GitPython",
    "fitz": "PyMuPDF",
    "pkg_resources": "setuptools",
    "attr": "attrs",
    "wx": "wxPython",
    "gi": "PyGObject",
    "snappy": "python-snappy",
    "pptx": "python-pptx",
    "docx": "python-docx",
    "github": "PyGithub",
}

try:
    STDLIB = set(sys.stdlib_module_names)
except AttributeError:  # Python < 3.10 fallback
    STDLIB = set(sys.builtin_module_names)
STDLIB.update({"__future__", "builtins"})


def optional_backends() -> dict[str, Any]:
    """Load optional libraries defensively; a broken optional install is ignored."""
    from datasketch import MinHash
    from simhash import Simhash

    result: dict[str, Any] = {"ssdeep": None, "Simhash": None, "MinHash": None}
    for module_name in ("ppdeep", "ssdeep"):
        try:
            result["ssdeep"] = __import__(module_name)
            break
        except Exception:
            pass
    with contextlib.suppress(Exception):
        result["Simhash"] = Simhash
    with contextlib.suppress(Exception):
        result["MinHash"] = MinHash
    result["sdhash"] = shutil.which("sdhash")
    return result


BACKENDS = optional_backends()


def tokens(text: str) -> list[str]:
    return TOKEN_RE.findall(text.lower())


def shingles(items: list[str], size: int = 3) -> set[str]:
    if not items:
        return set()
    if len(items) < size:
        return {" ".join(items)}
    return {" ".join(items[i : i + size]) for i in range(len(items) - size + 1)}


def simhash64(items: Iterable[str]) -> int:
    counts = [0] * 64
    for item in items:
        value = int.from_bytes(hashlib.md5(item.encode("utf-8")).digest()[:8], "big")
        for bit in range(64):
            counts[bit] += 1 if (value >> bit) & 1 else -1
    return sum(1 << bit for bit, count in enumerate(counts) if count >= 0)


def minhash(items: Iterable[str], permutations: int = 128) -> list[int]:
    values = set(items)
    if not values:
        return [0] * permutations
    mask = (1 << 61) - 1
    hashes = [int.from_bytes(hashlib.md5(x.encode("utf-8")).digest()[:8], "big") for x in values]
    result = []
    for index in range(permutations):
        digest = hashlib.md5(f"perm{index}".encode()).digest()
        a = int.from_bytes(digest[:8], "little") | 1
        b = int.from_bytes(digest[8:], "little")
        result.append(min((a * value + b) & mask for value in hashes))
    return result


def bloom_signature(items: Iterable[str], size: int = 4096, hashes: int = 3) -> int:
    bits = 0
    for item in items:
        digest = hashlib.sha256(item.encode("utf-8")).digest()
        for index in range(hashes):
            pos = int.from_bytes(digest[index * 4 : index * 4 + 4], "big") % size
            bits |= 1 << pos
    return bits


def jaccard(left: set[Any], right: set[Any]) -> float:
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def ctp_hash(text: str) -> str:
    """Small built-in block-digest signature (ssdeep-like, not wire-compatible)."""
    data = " ".join(tokens(text)).encode("utf-8")
    if not data:
        return "0:0:"
    block = 3
    while block * 64 < len(data):
        block *= 2
    block = min(block, 65536)

    def digest(chunk: bytes) -> str:
        return hashlib.md5(chunk).hexdigest()[-6:]

    chunks = [data[pos : pos + block] for pos in range(0, len(data), block)]
    return f"{len(chunks)}:{digest(data)}:{''.join(digest(c) for c in chunks[:128])}"


def ctp_similarity(left: str, right: str) -> float:
    a, b = left.split(":"), right.split(":")
    if len(a) < 3 or len(b) < 3 or a[0] == "0" or b[0] == "0":
        return 0.0
    sa, sb = set(a[2]), set(b[2])
    overlap = jaccard(sa, sb)
    balance = min(int(a[0]), int(b[0])) / max(int(a[0]), int(b[0]))
    return min(1.0, overlap * balance + (0.15 if a[1] == b[1] else 0.0))


def file_digest(text: str, algorithm: str = "sha256") -> str:
    return hashlib.new(algorithm, text.encode("utf-8", errors="replace")).hexdigest()


def _module_origin(module: str) -> str | None:
    try:
        spec = importlib.util.find_spec(module)
        return getattr(spec, "origin", None) if spec else None
    except (ImportError, ValueError, AttributeError, ModuleNotFoundError):
        return None


def classify_import(module: str, local_names: set[str]) -> tuple[str, str | None]:
    if module in STDLIB:
        return "stdlib", None
    if module in local_names:
        return "local", None
    origin = _module_origin(module)
    if origin:
        normalized = origin.replace("\\", "/")
        if "site-packages" not in normalized and "dist-packages" not in normalized:
            return "stdlib", None
    return "thirdparty", IMPORT_TO_DIST.get(module, module)


def analyze_file(path: Path, local_names: set[str]) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        stat = path.stat()
    except OSError as exc:
        text = ""
        stat = None
        read_error = str(exc)
    else:
        read_error = None

    lines = text.splitlines()
    nonblank = [line for line in lines if line.strip()]
    comments = sum(1 for line in lines if line.lstrip().startswith("#"))
    record: dict[str, Any] = {
        "path": str(path),
        "name": path.name,
        "text": text,
        "size": stat.st_size if stat else len(text.encode("utf-8")),
        "stats": {
            "loc": len(lines),
            "sloc": len(nonblank),
            "comments": comments,
            "blank": len(lines) - len(nonblank),
            "sha256": file_digest(text)[:16],
        },
        "imports": [],
        "stdlib_imports": set(),
        "local_imports": set(),
        "third_imports": {},
        "functions": [],
        "classes": [],
        "parse_ok": False,
        "parse_error": read_error,
    }
    if stat:
        record["stats"]["bytes"] = stat.st_size
    if read_error:
        return add_fingerprints(record)

    try:
        tree = ast.parse(text, filename=str(path))
        record["parse_ok"] = True
    except (SyntaxError, ValueError, RecursionError) as exc:
        lineno = getattr(exc, "lineno", None)
        record["parse_error"] = f"{getattr(exc, 'msg', str(exc))}" + (f" (line {lineno})" if lineno else "")
        return add_fingerprints(record)

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            try:
                body = ast.dump(
                    ast.Module(body=node.body, type_ignores=[]), annotate_fields=False, include_attributes=False
                )
                body_hash = hashlib.sha1(body.encode("utf-8")).hexdigest()
            except Exception:
                body_hash = None
            record["functions"].append({"name": node.name, "lineno": node.lineno, "body_hash": body_hash})
        elif isinstance(node, ast.ClassDef):
            record["classes"].append({"name": node.name, "lineno": node.lineno})
        elif isinstance(node, ast.Import):
            for alias in node.names:
                record["imports"].append({"module": alias.name.split(".")[0], "lineno": node.lineno})
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            record["imports"].append({"module": node.module.split(".")[0], "lineno": node.lineno})

    for item in record["imports"]:
        module = item["module"]
        kind, dist = classify_import(module, local_names)
        if kind == "stdlib":
            record["stdlib_imports"].add(module)
        elif kind == "local":
            record["local_imports"].add(module)
        else:
            record["third_imports"][module] = dist or module
    return add_fingerprints(record)


def add_fingerprints(record: dict[str, Any], permutations: int = 128) -> dict[str, Any]:
    import subprocess

    words = tokens(record["text"])
    record["tokens"] = words
    record["shingles"] = shingles(words)
    record["hashes"] = {
        "sha256": file_digest(record["text"]),
        "simhash": simhash64(words),
        "minhash": minhash(record["shingles"], permutations),
        "bloom": bloom_signature(words),
        "ctph": ctp_hash(record["text"]),
    }
    if BACKENDS["ssdeep"]:
        try:
            record["hashes"]["ssdeep"] = BACKENDS["ssdeep"].hash(record["text"])
        except Exception:
            record["hashes"]["ssdeep"] = None
    if BACKENDS["Simhash"]:
        try:
            record["hashes"]["optional_simhash"] = BACKENDS["Simhash"](words).value
        except Exception:
            record["hashes"]["optional_simhash"] = None
    if BACKENDS["MinHash"]:
        try:
            mh = BACKENDS["MinHash"](num_perm=permutations)
            for word in record["shingles"]:
                mh.update(word.encode("utf-8"))
            record["hashes"]["optional_minhash"] = mh
        except Exception:
            record["hashes"]["optional_minhash"] = None
    if BACKENDS["sdhash"]:
        try:
            result = subprocess.run(
                [BACKENDS["sdhash"], "-q", record["path"]], capture_output=True, text=True, timeout=120, check=False
            )
            record["hashes"]["sdhash"] = (
                result.stdout.strip().splitlines()[0] if result.returncode == 0 and result.stdout.strip() else None
            )
        except (OSError, subprocess.TimeoutExpired):
            record["hashes"]["sdhash"] = None
    return record


def scan_files(
    root: Path,
    *,
    recursive: bool,
    include: str,
    excludes: list[str],
    min_size: int,
    max_size: int,
    follow_symlinks: bool,
) -> list[Path]:
    found: list[Path] = []
    iterator = _scandir_glob(root, "*", recursive=True) if recursive else _scandir_glob(root, "*")
    skip_dirs = DEFAULT_EXCLUDES | set(excludes)
    for path in iterator:
        try:
            if path.is_symlink() and not follow_symlinks:
                continue
            relative = path.relative_to(root).as_posix()
            if any(part in skip_dirs for part in path.relative_to(root).parts[:-1]):
                continue
            if not path.is_file() or not fnmatch.fnmatch(path.name, include):
                continue
            if any(fnmatch.fnmatch(path.name, pattern) or fnmatch.fnmatch(relative, pattern) for pattern in excludes):
                continue
            size = path.stat().st_size
            if size < min_size or (max_size > 0 and size > max_size):
                continue
            found.append(path)
        except (OSError, ValueError):
            continue
    return sorted(set(found))


def compare_files(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    a, b = left["text"], right["text"]
    ta, tb = set(left["tokens"]), set(right["tokens"])
    common, union = len(ta & tb), len(ta | tb)
    precision = common / len(ta) if ta else 0.0
    recall = common / len(tb) if tb else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    sa, sb = left["shingles"], right["shingles"]
    text_ratio = (
        difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() if max(len(a), len(b)) <= MAX_TEXT_BYTES else None
    )
    h1, h2 = left["hashes"], right["hashes"]
    sim = 1.0 - ((h1["simhash"] ^ h2["simhash"]).bit_count() / 64)
    minhash_score = (
        sum(x == y for x, y in zip(h1["minhash"], h2["minhash"])) / min(len(h1["minhash"]), len(h2["minhash"]))
        if h1["minhash"] and h2["minhash"]
        else 0.0
    )
    bloom_union = (h1["bloom"] | h2["bloom"]).bit_count()
    bloom_score = (h1["bloom"] & h2["bloom"]).bit_count() / bloom_union if bloom_union else 0.0
    result: dict[str, Any] = {
        "a": left["name"],
        "b": right["name"],
        "text_ratio": text_ratio,
        "token_jaccard": common / union if union else 0.0,
        "f1": f1,
        "containment": common / min(len(ta), len(tb)) if min(len(ta), len(tb)) else 0.0,
        "simhash": sim,
        "minhash": minhash_score,
        "shingle_jaccard": jaccard(sa, sb),
        "bloom": bloom_score,
        "ctph": ctp_similarity(h1["ctph"], h2["ctph"]),
        "exact": h1["sha256"] == h2["sha256"],
    }
    if BACKENDS["ssdeep"] and h1.get("ssdeep") and h2.get("ssdeep"):
        try:
            result["ssdeep"] = BACKENDS["ssdeep"].compare(h1["ssdeep"], h2["ssdeep"]) / 100.0
        except Exception:
            result["ssdeep"] = None
    scores = [
        result[k]
        for k in ("text_ratio", "token_jaccard", "simhash", "minhash", "shingle_jaccard", "bloom", "ctph")
        if result[k] is not None
    ]
    result["best"] = max(scores, default=0.0)
    result["verdict"] = verdict(result)
    return result


def verdict(pair: dict[str, Any]) -> str:
    if pair.get("exact"):
        return "identical"
    votes = sum(
        (pair.get(key) or 0) >= threshold
        for key, threshold in (
            ("text_ratio", 0.60),
            ("simhash", 0.75),
            ("minhash", 0.60),
            ("shingle_jaccard", 0.60),
            ("ctph", 0.60),
            ("bloom", 0.70),
        )
    )
    return "very-high" if votes >= 5 else "high" if votes >= 4 else "moderate" if votes >= 2 else "low"


def collect_duplicates(files: list[dict[str, Any]]) -> dict[str, Any]:
    functions: dict[str, list[dict[str, Any]]] = defaultdict(list)
    classes: dict[str, list[dict[str, Any]]] = defaultdict(list)
    bodies: dict[str, list[dict[str, Any]]] = defaultdict(list)
    exact: dict[str, list[str]] = defaultdict(list)
    imports: dict[str, set[str]] = defaultdict(set)
    for file in files:
        for item in file["functions"]:
            functions[item["name"]].append({"file": file["name"], "line": item["lineno"]})
            if item["body_hash"]:
                bodies[item["body_hash"]].append({"file": file["name"], "name": item["name"], "line": item["lineno"]})
        for item in file["classes"]:
            classes[item["name"]].append({"file": file["name"], "line": item["lineno"]})
        exact[file["hashes"]["sha256"]].append(file["name"])
        for item in file["imports"]:
            imports[item["module"]].add(file["name"])
    return {
        "functions": {k: v for k, v in functions.items() if len({x["file"] for x in v}) > 1},
        "classes": {k: v for k, v in classes.items() if len({x["file"] for x in v}) > 1},
        "function_bodies": {k: v for k, v in bodies.items() if len(v) > 1},
        "exact_files": {k: v for k, v in exact.items() if len(v) > 1},
        "shared_imports": {k: sorted(v) for k, v in imports.items() if len(v) > 1},
    }


def build_requirements(files: list[dict[str, Any]]) -> list[str]:
    used: dict[str, set[str]] = defaultdict(set)
    import_names: dict[str, set[str]] = defaultdict(set)
    for file in files:
        for module, dist in file["third_imports"].items():
            used[dist].add(file["name"])
            import_names[dist].add(module)
    lines = [
        f"# requirements.txt — generated by pysimcheck {VERSION} at {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M UTC}",
        f"# Third-party distributions found in {len(files)} scanned Python file(s).",
        "",
    ]
    if not used:
        lines.append("# No third-party dependencies detected.")
    for dist in sorted(used, key=str.lower):
        try:
            installed = importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            installed = None
        note = f"# used by: {', '.join(sorted(used[dist]))}"
        imports = sorted(import_names[dist])
        if len(imports) > 1 or (imports and imports[0] != dist):
            note += f"; imports: {', '.join(imports)}"
        if installed:
            note += f"; installed: {installed}"
        lines.extend([note, f"{dist}=={installed}" if installed else dist, ""])
    return lines


def json_safe(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, set):
        return sorted(value)
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items() if k not in {"text", "tokens", "shingles"}}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    if hasattr(value, "digest") and value.__class__.__module__.startswith("datasketch"):
        return "present"
    return value


def _fmt_pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}%"


def make_html(
    root: Path,
    files: list[dict[str, Any]],
    pairs: list[dict[str, Any]],
    duplicates: dict[str, Any],
    requirements: list[str],
    stats: dict[str, Any],
) -> str:
    esc = html.escape
    css = """
    :root{color-scheme:dark;--bg:#0f1115;--panel:#171a21;--panel2:#1d212b;--border:#2a2f3c;--txt:#d7dbe4;--dim:#8b93a5;--acc:#5eead4;--link:#7dd3fc}
    *{box-sizing:border-box}body{background:var(--bg);color:var(--txt);font:14px/1.55 system-ui,-apple-system,Segoe UI,sans-serif;margin:0;padding:24px}
    h1{font-size:1.6em;margin:.2em 0 .4em}h2{font-size:1.2em;margin:1.6em 0 .6em;border-bottom:1px solid var(--border);padding-bottom:.3em}
    .sub{color:var(--dim);font-size:.9em}.panel{background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:16px;margin:14px 0}
    .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px}.stat{background:var(--panel2);border-radius:8px;padding:12px;text-align:center}.v{font-size:1.45em;font-weight:700;color:var(--acc)}.k{color:var(--dim);font-size:.82em}
    .wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;margin:10px 0;font-size:.9em}th{background:var(--panel2);color:var(--dim);text-align:left;white-space:nowrap}th,td{padding:7px 9px;border:1px solid var(--border);vertical-align:top}tr:hover td{background:#232836}
    code,pre{background:var(--panel2);padding:2px 5px;border-radius:4px}pre{white-space:pre-wrap;padding:14px}.tag{display:inline-block;padding:1px 8px;border-radius:10px;font-size:.78em;font-weight:600;background:#1f2937;color:#cbd5e1}
    a{color:var(--link)}footer{color:var(--dim);font-size:.8em;margin-top:2em}@media(max-width:640px){body{padding:12px}}
    """
    flagged = sum(p["verdict"] != "low" for p in pairs)
    stat_items = [
        ("Files scanned", len(files)),
        ("Pairs compared", len(pairs)),
        ("Flagged pairs", flagged),
        ("Duplicate function names", len(duplicates["functions"])),
        ("Duplicate classes", len(duplicates["classes"])),
        ("Third-party distributions", len({d for f in files for d in f["third_imports"].values()})),
        ("Total SLOC", sum(f["stats"]["sloc"] for f in files)),
    ]
    out = [
        "<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>",
        f"<title>pysimcheck — {esc(str(root))}</title><style>{css}</style></head><body>",
        "<h1>pysimcheck — Python similarity &amp; dependency report</h1>",
        f"<p class='sub'>Root: <code>{esc(str(root))}</code> · generated {dt.datetime.now().astimezone():%Y-%m-%d %H:%M %Z} · version {VERSION}</p>",
        "<div class='panel'><div class='grid'>",
    ]
    out.extend(
        f"<div class='stat'><div class='v'>{value}</div><div class='k'>{esc(label)}</div></div>"
        for label, value in stat_items
    )
    out.append(
        "</div></div><h2>1 · File inventory and dependencies</h2><div class='wrap'><table><tr><th>File</th><th>SLOC</th><th>Functions</th><th>Classes</th><th>Stdlib imports</th><th>Third-party</th><th>SHA-256</th><th>Parse</th></tr>"
    )
    for f in files:
        deps = ", ".join(sorted(set(f["third_imports"].values()))) or "stdlib/local only"
        parse = "OK" if f["parse_ok"] else f"ERROR: {f['parse_error']}"
        out.append(
            f"<tr><td><code>{esc(f['name'])}</code></td><td>{f['stats']['sloc']}</td><td>{len(f['functions'])}</td><td>{len(f['classes'])}</td><td>{esc(', '.join(sorted(f['stdlib_imports'])) or '—')}</td><td>{esc(deps)}</td><td><code>{f['stats']['sha256']}</code></td><td>{esc(parse)}</td></tr>"
        )
    out.append(
        "</table></div><h2>2 · Pairwise similarity</h2><p class='sub'>Scores are 0–100%; built-in SimHash, MinHash, shingle, Bloom and CTPH-style metrics are provided without optional packages. CTPH-style is not compatible with ssdeep signatures.</p><div class='wrap'><table><tr><th>Pair</th><th>Verdict</th><th>Text</th><th>Token Jaccard</th><th>F1</th><th>Containment</th><th>SimHash</th><th>MinHash</th><th>Shingles</th><th>Bloom</th><th>CTPH-style</th></tr>"
    )
    for p in pairs:
        cols = [
            "text_ratio",
            "token_jaccard",
            "f1",
            "containment",
            "simhash",
            "minhash",
            "shingle_jaccard",
            "bloom",
            "ctph",
        ]
        scores = "".join(f"<td>{_fmt_pct(p.get(k))}</td>" for k in cols)
        out.append(
            f"<tr><td><code>{esc(p['a'])}</code> ↔ <code>{esc(p['b'])}</code></td><td><span class='tag'>{esc(p['verdict'])}{' · exact' if p['exact'] else ''}</span></td>{scores}</tr>"
        )
    if not pairs:
        out.append(
            "<tr><td colspan='11'>At least two matching Python files are needed for pairwise comparison.</td></tr>"
        )
    out.append("</table></div><h2>3 · Repeated definitions and exact duplicates</h2>")
    for heading, key in (
        ("Function names", "functions"),
        ("Class names", "classes"),
        ("Function bodies", "function_bodies"),
        ("Exact duplicate files", "exact_files"),
    ):
        out.append(f"<h3>{heading}</h3>")
        entries = duplicates[key]
        if not entries:
            out.append("<p class='sub'>None found.</p>")
        else:
            out.append("<ul>")
            for name, locations in sorted(entries.items()):
                label = (
                    name[:16] + ("…" if len(name) > 16 else "") if key in {"function_bodies", "exact_files"} else name
                )
                if key in {"functions", "classes", "function_bodies"}:
                    where = ", ".join(f"{x['file']}:{x['line']}" for x in locations)
                else:
                    where = ", ".join(locations)
                out.append(f"<li><code>{esc(label)}</code> — {esc(where)}</li>")
            out.append("</ul>")
    out.append("<h2>4 · requirements.txt</h2><div class='panel'><pre>" + esc("\n".join(requirements)) + "</pre></div>")
    out.append(
        f"<footer>pysimcheck {VERSION} · optional backends: {esc(', '.join(k for k, v in BACKENDS.items() if v) or 'none')}</footer></body></html>"
    )
    return "\n".join(out)


def make_markdown(
    root: Path,
    files: list[dict[str, Any]],
    pairs: list[dict[str, Any]],
    duplicates: dict[str, Any],
    stats: dict[str, Any],
) -> str:
    lines = [
        "# Python similarity and dependency report",
        "",
        f"**Root:** `{root}`  ",
        f"**Generated:** {dt.datetime.now().astimezone().isoformat(timespec='minutes')}  ",
        f"**Files:** {len(files)}",
        "",
        "## Processing statistics",
        "",
    ]
    lines.extend(f"- **{k}:** {v}" for k, v in stats.items())
    lines += [
        "",
        "## Files",
        "",
        "| File | SLOC | Functions | Classes | Third-party imports | Parse |",
        "|---|---:|---:|---:|---|---|",
    ]
    for f in files:
        third = ", ".join(sorted(set(f["third_imports"].values()))) or "—"
        parse = "OK" if f["parse_ok"] else f"Error: {f['parse_error']}"
        lines.append(
            f"| `{f['name']}` | {f['stats']['sloc']} | {len(f['functions'])} | {len(f['classes'])} | {third} | {parse} |"
        )
    lines += [
        "",
        "## Similarity pairs",
        "",
        "| File A | File B | Verdict | Best | Text | Token Jaccard | SimHash | MinHash |",
        "|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for p in pairs:
        lines.append(
            f"| `{p['a']}` | `{p['b']}` | {p['verdict']} | {_fmt_pct(p['best'])} | {_fmt_pct(p['text_ratio'])} | {_fmt_pct(p['token_jaccard'])} | {_fmt_pct(p['simhash'])} | {_fmt_pct(p['minhash'])} |"
        )
    if not pairs:
        lines.append("| — | — | No pairs | — | — | — | — | — |")
    for title, key in (
        ("Repeated function names", "functions"),
        ("Repeated class names", "classes"),
        ("Duplicate function bodies", "function_bodies"),
        ("Exact duplicate files", "exact_files"),
    ):
        lines += ["", f"## {title}", ""]
        entries = duplicates[key]
        if entries:
            for name, locations in sorted(entries.items()):
                lines.append(f"- `{name[:16]}`: {locations}")
        else:
            lines.append("None found.")
    return "\n".join(lines) + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Similarity and dependency report for Python source files.")
    parser.add_argument(
        "paths", nargs="*", default=["."], help="files or directories to scan (default: current directory, recursive)"
    )
    parser.add_argument(
        "-o", "--output", default=None, help="HTML report path (default: sim_report.html inside directory)"
    )
    parser.add_argument("--no-requirements", action="store_true", help="do not write requirements.txt")
    parser.add_argument(
        "--threshold", type=float, default=0.0, help="minimum best similarity score to include, 0–1 (default: 0)"
    )
    parser.add_argument("-j", "--workers", type=int, default=0, help="analysis workers; 0 selects up to 4 CPUs")
    parser.add_argument("--minhash-perm", type=int, default=128, help="number of built-in MinHash permutations")
    parser.add_argument(
        "--no-hashes",
        action="store_true",
        help="reserved for compatibility; lightweight built-in fingerprints remain enabled",
    )
    parser.add_argument("-r", "--recursive", action="store_true", help="include subdirectories")
    parser.add_argument("--include", default="*.py", help="filename glob to include")
    parser.add_argument("--exclude", action="append", default=[], help="directory or glob to exclude (repeatable)")
    parser.add_argument("--min-size", type=int, default=0, help="minimum file size in bytes")
    parser.add_argument(
        "--max-size", type=int, default=10 * 1024 * 1024, help="maximum file size in bytes; 0 disables limit"
    )
    parser.add_argument("--follow-symlinks", action="store_true", help="follow symlinked files")
    parser.add_argument(
        "--fast-text", action="store_true", help="use token-shingle Jaccard in place of difflib for text score"
    )
    parser.add_argument("--top", type=int, default=0, help="show only the top N pairs in reports; 0 means all")
    parser.add_argument(
        "--title", default="Python Script Similarity Report", help="report title (HTML heading uses standard title)"
    )
    parser.add_argument("-J", "--json", dest="json_out", default=None, metavar="PATH", help="also write JSON data")
    parser.add_argument(
        "--markdown", dest="markdown_out", default=None, metavar="PATH", help="also write Markdown report"
    )
    parser.add_argument(
        "--fail-on-duplicates", action="store_true", help="exit with status 2 if duplicates are detected"
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="suppress progress output")
    parser.add_argument("-v", "--verbose", action="store_true", help="print extra progress information")
    parser.add_argument("--version", action="version", version=f"pysimcheck {VERSION}")
    args = parser.parse_args(argv)
    if not 0 <= args.threshold <= 1:
        parser.error("--threshold must be between 0 and 1")
    if args.minhash_perm < 1:
        parser.error("--minhash-perm must be at least 1")
    return args


def run(argv: list[str] | None = None) -> int:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    args = parse_args(argv)
    roots = [Path(p).expanduser().resolve() for p in args.paths]
    for r in roots:
        if not r.exists():
            print(f"error: path not found: {r}", file=sys.stderr)
            return 1
    root = next((r for r in roots if r.is_dir()), roots[0].parent)
    started = time.perf_counter()
    paths: list[Path] = []
    seen_paths: set[Path] = set()
    for r in roots:
        if r.is_dir():
            candidates: list[Path] = scan_files(
                r,
                recursive=True,
                include=args.include,
                excludes=args.exclude,
                min_size=args.min_size,
                max_size=args.max_size,
                follow_symlinks=args.follow_symlinks,
            )
        else:
            candidates = [r]
        for p in candidates:
            if p.resolve() not in seen_paths:
                seen_paths.add(p.resolve())
                paths.append(p)
    # Avoid scanning this tool and generated output reports.
    excluded_names = {Path(__file__).name, Path(args.output).name if args.output else "sim_report.html"}
    generated_names = set(excluded_names)
    if args.json_out:
        generated_names.add(Path(args.json_out).name)
    if args.markdown_out:
        generated_names.add(Path(args.markdown_out).name)
    paths = [p for p in paths if p.name not in generated_names]
    if not paths:
        print(f"No Python files matching {args.include!r} found in {root}.")
        return 0

    local_names = {p.stem for p in paths}
    workers = args.workers if args.workers > 0 else min(os.cpu_count() or 1, 4)
    if not args.quiet:
        print(f"[pysimcheck] scanning {', '.join(str(r) for r in roots)} — {len(paths)} file(s), {workers} worker(s)")
    files: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(analyze_file, path, local_names): path for path in paths}
        for future in as_completed(futures):
            try:
                record = future.result()
                if args.fast_text:
                    record["fast_text_score"] = True
                files.append(record)
            except Exception as exc:
                if not args.quiet:
                    print(f"[pysimcheck] skipping {futures[future]}: {exc}", file=sys.stderr)
    files.sort(key=lambda f: f["path"])

    pairs = []
    total_pairs = len(files) * (len(files) - 1) // 2
    if total_pairs:
        for i in range(len(files)):
            for j in range(i + 1, len(files)):
                pair = compare_files(files[i], files[j])
                if args.fast_text:
                    pair["text_ratio"] = pair["shingle_jaccard"]
                if pair["best"] >= args.threshold:
                    pairs.append(pair)
    pairs.sort(key=lambda p: (-p["best"], p["a"].lower(), p["b"].lower()))
    duplicates = collect_duplicates(files)
    requirements = build_requirements(files)
    stats = {
        "Total files analyzed": len(files),
        "Stdlib-only files": sum(not f["third_imports"] and not f["local_imports"] for f in files),
        "Files with third-party imports": sum(bool(f["third_imports"]) for f in files),
        "Duplicate function names": len(duplicates["functions"]),
        "Duplicate class names": len(duplicates["classes"]),
        "Duplicate function bodies": len(duplicates["function_bodies"]),
        "Exact duplicate file groups": len(duplicates["exact_files"]),
        "Pairs evaluated": total_pairs,
        "Pairs included": len(pairs),
        "Analysis elapsed seconds": round(time.perf_counter() - started, 2),
    }
    report_pairs = pairs[: args.top] if args.top > 0 else pairs
    html_path = Path(args.output).expanduser() if args.output else root / "sim_report.html"
    if not html_path.is_absolute():
        html_path = root / html_path
    html_path.write_text(make_html(root, files, report_pairs, duplicates, requirements, stats), encoding="utf-8")
    if not args.no_requirements:
        req_path = root / "requirements.txt"
        req_path.write_text("\n".join(requirements) + "\n", encoding="utf-8")
    if args.json_out:
        json_path = Path(args.json_out).expanduser()
        if not json_path.is_absolute():
            json_path = root / json_path
        data = {
            "title": args.title,
            "version": VERSION,
            "generated": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "root": str(root),
            "tools": {k: bool(v) for k, v in BACKENDS.items()},
            "stats": stats,
            "files": [json_safe(f) for f in files],
            "pairs": report_pairs,
            "duplicates": duplicates,
        }
        json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.markdown_out:
        md_path = Path(args.markdown_out).expanduser()
        if not md_path.is_absolute():
            md_path = root / md_path
        md_path.write_text(make_markdown(root, files, report_pairs, duplicates, stats), encoding="utf-8")
    if not args.quiet:
        print(f"[pysimcheck] compared {total_pairs} pair(s); {sum(p['verdict'] != 'low' for p in pairs)} flagged")
        print(f"[pysimcheck] wrote {html_path}")
        if not args.no_requirements:
            print(f"[pysimcheck] wrote {root / 'requirements.txt'}")
        if args.json_out:
            print(f"[pysimcheck] wrote {json_path}")
        if args.markdown_out:
            print(f"[pysimcheck] wrote {md_path}")
    if args.fail_on_duplicates and any(duplicates.values()):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
