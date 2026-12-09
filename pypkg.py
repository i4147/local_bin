#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import argparse
import re
import zipfile
from typing import Any, Iterable, Optional


PROTECTED: set[str] = {
    "pip",
    "setuptools",
    "pkg-resources",
    "wheel",
    "distutils-hack",
    "sitecustomize",
    "usercustomize",
    "_virtualenv",
}
SITECUSTOMIZE_START: str = "# pypkg-managed: {pylibs}"
SITECUSTOMIZE_END: str = "# end-pypkg-managed: {pylibs}"
SITECUSTOMIZE_TEMPLATE: str = """\
# pypkg-managed: {pylibs}
import os as _os
import sys as _sys

_DIR = {pylibs!r}
if _os.path.isdir(_DIR):
    for _f in sorted(_os.listdir(_DIR), reverse=True):
        if _f.endswith((".zip", ".whl", ".egg")):
            _p = _os.path.join(_DIR, _f)
            if _os.path.isfile(_p) and _p not in _sys.path:
                _sys.path.insert(0, _p)
# end-pypkg-managed: {pylibs}
"""


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).strip().lower()


def pylibs_dir() -> str:
    import os

    d = os.environ.get("PYPKG_PYLIBS") or os.path.expanduser("~/pylibs")
    return os.path.abspath(d)


def site_dir() -> str:
    import os
    import sys
    import sysconfig

    d = os.environ.get("PYPKG_SITE_DIR")
    if d:
        return os.path.abspath(d)

    p = sysconfig.get_paths().get("purelib")
    if p and os.path.isdir(p):
        return p
    try:
        import site

        cands = site.getsitepackages()
    except Exception:
        cands = []
    for c in cands:
        if c and os.path.isdir(c):
            return c
    prefix = os.environ.get("PREFIX")
    if prefix:
        ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
        cand = os.path.join(prefix, "lib", ver, "site-packages")
        if os.path.isdir(cand):
            return cand
    raise SystemExit(f"could not locate a system site dir (sysconfig gave {p!r})")


def is_binary(fname: str) -> bool:
    return fname.endswith((".so", ".pyd", ".dylib", ".dll", ".exe")) or ".so." in fname


def iter_files(path: str) -> Iterable[tuple[str, str]]:
    import os

    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in sorted(dirs) if d != "__pycache__"]
        for f in sorted(files):
            if f.endswith((".pyc", ".pyo")):
                continue
            src = os.path.join(root, f)
            yield src, os.path.relpath(src, path)


def analyze(path: str) -> tuple[int, int]:
    import os

    if os.path.isfile(path):
        return (1 if path.endswith(".py") else 0, 0)
    npy = nbin = 0
    for _src, rel in iter_files(path):
        f = os.path.basename(rel)
        if f.endswith(".py"):
            npy += 1
        elif is_binary(f):
            nbin += 1
    return npy, nbin


CACHE_VERSION: int = 3


def cache_path() -> str:
    import os

    p = os.environ.get("PYPKG_CACHE")
    if p:
        return os.path.abspath(p)
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "pypkg", "cache.json")


def load_cache(path: str) -> dict[str, Any]:
    import json

    empty: dict[str, Any] = {"version": CACHE_VERSION, "sites": {}}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION or not isinstance(data.get("sites"), dict):
        return empty
    return data


def save_cache(path: str, data: dict[str, Any], *, dry_run: bool = False) -> None:
    import json
    import os

    if dry_run:
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except OSError as e:
        print(f"(could not write cache {path}: {e})")


_NS_RE = re.compile(r"declare_namespace|extend_path")


def is_namespace(path: str, is_module: bool) -> bool:
    import os

    if is_module:
        return False
    init = os.path.join(path, "__init__.py")
    if not os.path.isfile(init):
        return True
    try:
        with open(init, encoding="utf-8", errors="replace") as fh:
            return bool(_NS_RE.search(fh.read(4096)))
    except OSError:
        return False


def skip_reason(p: dict[str, Any]) -> Optional[str]:
    if p.get("editable"):
        return "editable install"
    if p.get("multi_top"):
        return "multiple top-level directories/modules"
    if not p["pure"]:
        return "contains compiled files, not pure-Python"
    if p["namespace"]:
        return "namespace package"
    if "_" in p["name"] or "-" in p["name"]:
        return "name contains '_' or '-'"
    if p.get("failed"):
        return "failed in a previous run (use --retry-failed)"
    return None


def _is_dist_editable(dist_dir: str) -> bool:
    """Detect PEP 660 editable installs via direct_url.json."""
    import json
    import os

    direct_url = os.path.join(dist_dir, "direct_url.json")
    if not os.path.isfile(direct_url):
        return False
    try:
        with open(direct_url, encoding="utf-8", errors="replace") as fh:
            meta = json.load(fh)
        dir_info = meta.get("dir_info")
        if isinstance(dir_info, dict) and bool(dir_info.get("editable")):
            return True
    except (OSError, ValueError):
        pass
    return False


def _scan_editable_markers(sd: str) -> set[str]:
    """Detect legacy .egg-link and __editable__*.pth / external-path .pth files."""
    import os

    editable_norms: set[str] = set()
    try:
        entries = os.listdir(sd)
    except OSError:
        return editable_norms

    sd_real = os.path.realpath(sd)
    for e in entries:
        full = os.path.join(sd, e)
        if e.endswith(".egg-link"):
            stem = e[:-9]
            if stem:
                editable_norms.add(norm(stem))
        elif e.endswith(".pth") and os.path.isfile(full):
            m = re.match(r"^__editable__\.([A-Za-z0-9_.-]+?)(?:-\d.*)?\.pth$", e)
            if m:
                editable_norms.add(norm(m.group(1)))
            try:
                with open(full, encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line or line.startswith("#"):
                            continue
                        if line.startswith("import "):
                            for fm in re.findall(r"__editable___([A-Za-z0-9_]+?)_finder", line):
                                editable_norms.add(norm(fm))
                            continue
                        target = line if os.path.isabs(line) else os.path.abspath(os.path.join(sd, line))
                        if os.path.isdir(target) and not os.path.realpath(target).startswith(sd_real):
                            editable_norms.add(norm(os.path.basename(target)))
                            editable_norms.add(norm(e[:-4]))
            except OSError:
                pass
    return editable_norms


def read_dists(sd: str, cached: Optional[dict[str, Any]] = None) -> dict[str, dict[str, Any]]:
    import os

    cached = cached or {}
    out: dict[str, dict[str, Any]] = {}
    try:
        entries = os.listdir(sd)
    except OSError:
        return out
    for e in entries:
        if not e.endswith((".dist-info", ".egg-info")):
            continue
        d = os.path.join(sd, e)
        if not os.path.isdir(d):
            continue
        try:
            mt = os.stat(d).st_mtime_ns
        except OSError:
            continue
        c = cached.get(e)
        if c and c.get("mtime") == mt and "editable" in c:
            out[e] = {
                "name": c["name"],
                "version": c["version"],
                "tops": set(c["tops"]),
                "editable": bool(c["editable"]),
                "mtime": mt,
            }
            continue
        body = e.rsplit(".", 1)[0]
        name, sep, ver = body.rpartition("-")
        if not sep or not name:
            name, ver = body, ""
        tops: set[str] = set()
        tl = os.path.join(d, "top_level.txt")
        rec = os.path.join(d, "RECORD")
        try:
            if os.path.isfile(tl):
                with open(tl, encoding="utf-8", errors="replace") as fh:
                    tops = {line.strip() for line in fh if line.strip()}
            elif os.path.isfile(rec):
                with open(rec, encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        first = line.split(",")[0].replace("\\", "/").split("/")[0]
                        if not first or first.startswith("..") or first.endswith((".dist-info", ".egg-info", ".data")):
                            continue
                        if first.endswith(".py"):
                            first = first[:-3]
                        tops.add(first)
        except OSError:
            pass
        if not tops:
            tops = {name.replace("-", "_")}
        editable = _is_dist_editable(d)
        out[e] = {"name": name, "version": ver, "tops": tops, "editable": editable, "mtime": mt}
    return out


def list_installed(sd: str, cache: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    import os

    old_pkgs = (cache or {}).get("pkgs", {})
    old_failed = (cache or {}).get("failed", {})
    dists = read_dists(sd, (cache or {}).get("dists"))
    editable_markers = _scan_editable_markers(sd)

    top_index: dict[str, list[str]] = {}
    for k, v in dists.items():
        for t in v["tops"]:
            top_index.setdefault(norm(t), []).append(k)
    new_pkgs: dict[str, Any] = {}
    pkgs: list[dict[str, Any]] = []
    total = hits = 0
    try:
        entries = sorted(os.listdir(sd))
    except OSError as e:
        raise SystemExit(f"cannot list site dir {sd}: {e}")

    # Track how many distinct normalized top-level entries belong to each distribution
    dist_top_entries: dict[str, set[str]] = {}
    for entry in entries:
        if entry.startswith("__") or entry == "bin":
            continue
        if entry.endswith((".dist-info", ".egg-info", ".egg-link", ".pth", ".pyc")):
            continue
        full = os.path.join(sd, entry)
        is_mod = entry.endswith(".py") and os.path.isfile(full)
        if not (is_mod or os.path.isdir(full)):
            continue
        e_name = entry[:-3] if is_mod else entry
        if not e_name or norm(e_name) in PROTECTED:
            continue
        for dk in top_index.get(norm(e_name), []):
            dist_top_entries.setdefault(dk, set()).add(norm(e_name))

    for entry in entries:
        if entry.startswith("__") or entry == "bin":
            continue
        if entry.endswith((".dist-info", ".egg-info", ".egg-link", ".pth", ".pyc")):
            continue
        full = os.path.join(sd, entry)
        is_symlink = os.path.islink(full)
        is_module = entry.endswith(".py") and os.path.isfile(full)
        if not (is_module or os.path.isdir(full)):
            continue
        name = entry[:-3] if is_module else entry
        if not name or norm(name) in PROTECTED:
            continue
        try:
            mt = os.lstat(full).st_mtime_ns
        except OSError:
            continue
        mine = sorted(top_index.get(norm(name), []))
        editable = (
            is_symlink
            or norm(name) in editable_markers
            or any(dists[k].get("editable") for k in mine)
            or any(norm(dists[k]["name"]) in editable_markers for k in mine)
        )
        multi_top = any(
            len({norm(t) for t in dists[k]["tops"]}) > 1 or len(dist_top_entries.get(k, set())) > 1 for k in mine
        )
        fp = [mt, [[k, dists[k]["mtime"]] for k in mine], editable, multi_top]
        total += 1
        c = old_pkgs.get(entry)
        if c and c.get("fp") == fp:
            npy, nbin, ns = c["npy"], c["nbin"], c["namespace"]
            hits += 1
        else:
            npy, nbin = analyze(full)
            ns = is_namespace(full, is_module) if npy else False
        new_pkgs[entry] = {"fp": fp, "npy": npy, "nbin": nbin, "namespace": ns}
        if npy == 0:
            continue
        pkgs.append({
            "entry": entry,
            "name": name,
            "fp": fp,
            "version": dists[mine[0]]["version"] if mine else "",
            "dist_names": {norm(dists[k]["name"]) for k in mine},
            "dists": mine,
            "path": full,
            "is_module": is_module,
            "editable": editable,
            "multi_top": multi_top,
            "pure": nbin == 0,
            "namespace": ns,
            "failed": old_failed.get(name) == fp,
            "npy": npy,
            "nbin": nbin,
        })
    if cache is not None:
        cache["dists"] = {k: {**v, "tops": sorted(v["tops"])} for k, v in dists.items()}
        cache["pkgs"] = new_pkgs
        cache["failed"] = {p["name"]: p["fp"] for p in pkgs if p["failed"]}
        print(f"Scanned {total} entries ({hits} from cache)")
    return pkgs


def list_packed(pl: str) -> list[dict[str, Any]]:
    import os

    packed: list[dict[str, Any]] = []
    if not os.path.isdir(pl):
        return packed
    for fname in sorted(os.listdir(pl)):
        if not fname.endswith((".zip", ".whl", ".egg")):
            continue
        full = os.path.join(pl, fname)
        if not os.path.isfile(full):
            continue
        stem = fname.rsplit(".", 1)[0]
        name, sep, ver = stem.rpartition("-")
        if not sep or not name:
            name, ver = stem, ""
        has_py = False
        has_pyc = False
        dist_dirs: set[str] = set()
        top_entries: set[str] = set()
        entry_count = 0
        try:
            with zipfile.ZipFile(full, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    entry_count += 1
                    arc = info.filename.replace("\\", "/")
                    top = arc.split("/", 1)[0]
                    if top.endswith((".dist-info", ".egg-info")):
                        dist_dirs.add(top)
                    else:
                        top_entries.add(top)
                    if arc.endswith(".py"):
                        has_py = True
                    elif arc.endswith(".pyc"):
                        has_pyc = True
        except (OSError, zipfile.BadZipFile) as e:
            print(f"  ! skipping unreadable archive {fname}: {e}")
            continue

        inferred_name = name
        for top in sorted(top_entries):
            clean = top[:-3] if top.endswith((".py", ".pyc")) else top
            if clean and not clean.startswith("__"):
                inferred_name = clean
                break

        packed.append({
            "entry": fname,
            "name": inferred_name,
            "dist_name": name,
            "version": ver,
            "path": full,
            "dist_names": {norm(name), norm(inferred_name)},
            "dist_dirs": sorted(dist_dirs),
            "top_entries": sorted(top_entries),
            "has_py": has_py,
            "has_pyc": has_pyc,
            "pyc_only": has_pyc and not has_py,
            "count": entry_count,
        })
    return packed


def print_list_report(
    sd: str, pl: str, allp: list[dict[str, Any]], packed: list[dict[str, Any]], reverse: bool
) -> None:
    print()
    if reverse:
        print(f"Packed archives in {pl} (target site dir: {sd}):")
        if not packed:
            print("  (none found)")
            return
        for i, p in enumerate(packed, 1):
            fmt = "pyc-only" if p.get("pyc_only") else ("source (.py)" if p.get("has_py") else "other")
            print(
                f"  {i:2d}. {p['name']:<28} {p['version'] or '?':<12} entries: {p['count']:<4} [{fmt}] -> {p['entry']}"
            )
        return

    eligible = [p for p in allp if skip_reason(p) is None]
    skipped = [p for p in allp if skip_reason(p) is not None]
    print(f"Eligible pure-Python packages in {sd}:")
    if not eligible:
        print("  (none found)")
    for i, p in enumerate(eligible, 1):
        print(f"  {i:2d}. {p['name']:<28} {p['version'] or '?':<12} py files: {p['npy']}")

    if skipped:
        print()
        print("Skipped / ineligible packages:")
        for p in skipped:
            print(f"  -  {p['name']:<28} {p['version'] or '?':<12} ({skip_reason(p)})")

    if packed:
        print()
        print(f"Currently packed in {pl}:")
        for p in packed:
            print(f"  *  {p['entry']}")


def find_pkg(pkgs: list[dict[str, Any]], tok: str) -> Optional[dict[str, Any]]:
    if tok.isdigit():
        idx = int(tok)
        return pkgs[idx - 1] if 1 <= idx <= len(pkgs) else None
    t = norm(tok)
    for p in pkgs:
        if norm(p["name"]) == t or norm(p["entry"]) == t:
            return p
    for p in pkgs:
        if t in p.get("dist_names", set()):
            return p
    return None


def select_packages(pkgs: list[dict[str, Any]], title: str, hidden_note: str = "") -> list[dict[str, Any]]:
    print()
    print(title)
    for i, p in enumerate(pkgs, 1):
        extra = (
            f"py files: {p['npy']}"
            if "npy" in p
            else (f"entries: {p['count']}" + (" [pyc-only]" if p.get("pyc_only") else ""))
        )
        print(f"  {i:2d}. {p['name']:<30} {p['version'] or '?':<14} {extra}")
    if not pkgs:
        print("  (none found)")
    if hidden_note:
        print(f"  {hidden_note}")
    print()
    while True:
        try:
            ans = input("Enter numbers/names separated by commas, 'a' = all, or blank (Enter) to exit: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return []
        if not ans:
            return []
        if ans.lower() in ("a", "all"):
            return list(pkgs)
        chosen: list[dict[str, Any]] = []
        for tok in [t.strip() for t in ans.split(",") if t.strip()]:
            p = find_pkg(pkgs, tok)
            if p is None:
                print(f"  (not recognized: {tok})")
            elif p not in chosen:
                chosen.append(p)
        if chosen:
            return chosen
        print("  Nothing selected.")


def select_from_file(path: str, allp: list[dict[str, Any]], reverse: bool = False) -> list[dict[str, Any]]:
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError as e:
        raise SystemExit(f"cannot read {path}: {e}")
    where = pylibs_dir() if reverse else site_dir()
    chosen: list[dict[str, Any]] = []
    for line in lines:
        line = line.split("#", 1)[0]
        for tok in re.split(r"[,\s]+", line):
            tok = re.split(r"[=<>!~;\[@]", tok)[0].strip()
            if not tok:
                continue
            p = None if tok.isdigit() else find_pkg(allp, tok)
            if p is None:
                print(f"  skip {tok}: not found in {where}")
                continue
            if not reverse:
                why = skip_reason(p)
                if why:
                    print(f"  skip {tok}: {why}")
                    continue
            if p not in chosen:
                chosen.append(p)
    return chosen


def _write_dist_info_into_zip(sd: str, pkg: dict[str, Any], zf: zipfile.ZipFile) -> None:
    """Embed matching .dist-info/.egg-info metadata into the zip so --revert can restore it cleanly."""
    import os

    for d in pkg.get("dists", []):
        dist_path = os.path.join(sd, d)
        if not os.path.isdir(dist_path):
            continue
        for src, rel in iter_files(dist_path):
            zf.write(src, os.path.join(d, rel))


def build_zip_pyc(sd: str, pkg: dict[str, Any], out_zip: str, optimize: int) -> tuple[bool, int]:
    import os
    import tempfile

    name, path = pkg["name"], pkg["path"]
    n = 0
    ok = True
    out_dir = os.path.dirname(out_zip)
    with tempfile.TemporaryDirectory(prefix="pypkg-", dir=out_dir) as stage:
        tmp_zip = os.path.join(stage, "out.zip")
        tmp_pyc = os.path.join(stage, "c.pyc")
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:

            def add_py(src: str, arc: str) -> bool:
                import py_compile

                try:
                    py_compile.compile(src, cfile=tmp_pyc, doraise=True, optimize=optimize)
                except Exception as e:
                    print(f"  ! compile failed for {arc}: {e}")
                    return False
                zf.write(tmp_pyc, arc[:-3] + ".pyc")
                return True

            if pkg["is_module"]:
                if add_py(path, name + ".py"):
                    n += 1
                else:
                    ok = False
            else:
                for src, rel in iter_files(path):
                    arc = os.path.join(name, rel)
                    if src.endswith(".py"):
                        if add_py(src, arc):
                            n += 1
                        else:
                            ok = False
                    else:
                        zf.write(src, arc)
                        n += 1
            if ok and n > 0:
                _write_dist_info_into_zip(sd, pkg, zf)
        if ok and n > 0:
            os.replace(tmp_zip, out_zip)
    return ok, n


def build_zip_sources(sd: str, pkg: dict[str, Any], out_zip: str) -> tuple[bool, int]:
    import os
    import tempfile

    name, path = pkg["name"], pkg["path"]
    n = 0
    out_dir = os.path.dirname(out_zip)
    with tempfile.TemporaryDirectory(prefix="pypkg-", dir=out_dir) as stage:
        tmp_zip = os.path.join(stage, "out.zip")
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            if pkg["is_module"]:
                zf.write(path, name + ".py")
                n += 1
            else:
                for src, rel in iter_files(path):
                    zf.write(src, os.path.join(name, rel))
                    n += 1
            if n > 0:
                _write_dist_info_into_zip(sd, pkg, zf)
        if n > 0:
            os.replace(tmp_zip, out_zip)
    return True, n


def test_zip_import(zip_path: str, name: str) -> Optional[str]:
    import os
    import subprocess
    import sys

    zip_path = os.path.abspath(zip_path)
    code = (
        "import sys, importlib\n"
        f"sys.path.insert(0, {zip_path!r})\n"
        f"m = importlib.import_module({name!r})\n"
        f"assert {zip_path!r} in (getattr(m, '__file__', None) or ''), \\\n"
        f"    'resolved to ' + repr(getattr(m, '__file__', None))\n"
        "print('IMPORT_OK', getattr(m, '__file__', None))\n"
    )
    env = os.environ.copy()
    env["PYTHONNOUSERSITE"] = "1"
    env.pop("PYTHONPATH", None)
    try:
        r = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=tempfile.gettempdir(),
            env=env,
        )
    except Exception as e:
        return f"subprocess error: {e}"
    if r.returncode != 0:
        lines = [line for line in (r.stderr or r.stdout).splitlines() if line.strip()]
        return "; ".join(lines[-4:]) or f"exit code {r.returncode}"
    return None


def _rm(path: str) -> bool:
    import os
    import shutil

    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        elif os.path.exists(path) or os.path.islink(path):
            os.remove(path)
        else:
            return False
        return True
    except OSError as e:
        print(f"  ! could not remove {path}: {e}")
        return False


def uninstall_pkg(sd: str, pkg: dict[str, Any]) -> list[str]:
    import os

    removed: list[str] = []
    name = pkg["name"]
    if _rm(pkg["path"]):
        removed.append(os.path.basename(pkg["path"]))
    if pkg["is_module"]:
        cache = os.path.join(sd, "__pycache__")
        if os.path.isdir(cache):
            for f in os.listdir(cache):
                if f.startswith(name + ".") and f.endswith(".pyc"):
                    _rm(os.path.join(cache, f))
    dists = read_dists(sd)
    left = [e for e in os.listdir(sd) if not e.endswith((".dist-info", ".egg-info"))]
    for d in pkg["dists"]:
        info = dists.get(d)
        if not info:
            continue
        still = any(e == t or e.startswith(t + ".") for t in info["tops"] for e in left)
        if not still and _rm(os.path.join(sd, d)):
            removed.append(d)
    return removed


def _synthesize_dist_info(sd: str, pkg_name: str, version: str, installed_files: list[str]) -> str:
    """Create minimal PEP 376 .dist-info metadata if the zip lacked embedded .dist-info."""
    import base64
    import hashlib
    import os

    dist_name = pkg_name.replace("-", "_")
    ver = version or "0.0.0"
    dist_dir_name = f"{dist_name}-{ver}.dist-info"
    dist_dir = os.path.join(sd, dist_dir_name)
    os.makedirs(dist_dir, exist_ok=True)

    meta_path = os.path.join(dist_dir, "METADATA")
    with open(meta_path, "w", encoding="utf-8") as fh:
        fh.write(f"Metadata-Version: 2.1\nName: {pkg_name}\nVersion: {ver}\n")

    wheel_path = os.path.join(dist_dir, "WHEEL")
    with open(wheel_path, "w", encoding="utf-8") as fh:
        fh.write("Wheel-Version: 1.0\nGenerator: pypkg-revert\nRoot-Is-Purelib: true\nTag: py3-none-any\n")

    top_mods = sorted({
        (f.split("/", 1)[0][:-3] if f.split("/", 1)[0].endswith((".py", ".pyc")) else f.split("/", 1)[0])
        for f in installed_files
        if not f.split("/", 1)[0].startswith("__")
    }) or [dist_name]
    top_path = os.path.join(dist_dir, "top_level.txt")
    with open(top_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(top_mods) + "\n")

    inst_path = os.path.join(dist_dir, "INSTALLER")
    with open(inst_path, "w", encoding="utf-8") as fh:
        fh.write("pypkg\n")

    rec_path = os.path.join(dist_dir, "RECORD")
    all_rel = sorted(
        set(
            installed_files
            + [
                f"{dist_dir_name}/METADATA",
                f"{dist_dir_name}/WHEEL",
                f"{dist_dir_name}/top_level.txt",
                f"{dist_dir_name}/INSTALLER",
            ]
        )
    )
    with open(rec_path, "w", encoding="utf-8") as fh:
        for rel in all_rel:
            full = os.path.join(sd, rel)
            if os.path.isfile(full):
                with open(full, "rb") as bin_fh:
                    digest = hashlib.sha256(bin_fh.read()).digest()
                b64 = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
                size = os.path.getsize(full)
                fh.write(f"{rel},sha256={b64},{size}\n")
        fh.write(f"{dist_dir_name}/RECORD,,\n")

    return dist_dir_name


def revert_package(sd: str, pkg: dict[str, Any], force_pyc: bool = False, dry_run: bool = False) -> bool:
    import os
    import shutil
    import tempfile

    name = pkg["name"]
    zip_path = pkg["path"]
    if pkg.get("pyc_only") and not force_pyc:
        print(f"  SKIP {pkg['entry']}: archive contains only .pyc files (pass --force-pyc-revert to extract anyway)")
        return False

    if dry_run:
        tops = ", ".join(sorted(pkg.get("top_entries") or {name}))
        extra = ""
        if not pkg.get("dist_dirs"):
            ver = pkg.get("version") or "0.0.0"
            extra = f" + synthesized {name.replace('-', '_')}-{ver}.dist-info"
        print(f"  [dry-run] Would extract {pkg['entry']} ({tops}{extra}) -> {sd} and remove {pkg['entry']}")
        return True

    print(f"  Reverting {pkg['entry']} -> {sd}")
    extracted_files: list[str] = []
    top_targets: set[str] = set()

    try:
        with tempfile.TemporaryDirectory(prefix="pypkg-revert-", dir=sd) as stage:
            with zipfile.ZipFile(zip_path, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    arc = info.filename.replace("\\", "/").lstrip("/")
                    if not arc or ".." in arc.split("/"):
                        raise RuntimeError(f"unsafe archive member path: {info.filename!r}")
                    top_targets.add(arc.split("/", 1)[0])
                    dest = os.path.join(stage, arc)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    with zf.open(info, "r") as src_fh, open(dest, "wb") as dst_fh:
                        shutil.copyfileobj(src_fh, dst_fh)
                    extracted_files.append(arc)

            if not top_targets:
                print(f"  FAIL {pkg['entry']}: archive is empty")
                return False

            for top in sorted(top_targets):
                staged_item = os.path.join(stage, top)
                final_item = os.path.join(sd, top)
                if os.path.exists(final_item) or os.path.islink(final_item):
                    _rm(final_item)
                shutil.move(staged_item, final_item)

            has_dist_info = any(t.endswith((".dist-info", ".egg-info")) for t in top_targets)
            if not has_dist_info:
                dist_dir = _synthesize_dist_info(sd, pkg.get("dist_name") or name, pkg["version"], extracted_files)
                top_targets.add(dist_dir)

    except Exception as e:
        print(f"  FAIL reverting {pkg['entry']}: {e}")
        return False

    if _rm(zip_path):
        print(f"  restored {', '.join(sorted(top_targets))} and removed {pkg['entry']}")
    else:
        print(f"  restored {', '.join(sorted(top_targets))} (warning: could not delete {zip_path})")
    return True


def ensure_sitecustomize(sd: str, pl: str, *, dry_run: bool = False) -> bool:
    import os

    path = os.path.join(sd, "sitecustomize.py")
    marker = SITECUSTOMIZE_START.format(pylibs=pl)
    try:
        existing = ""
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                existing = fh.read()
        if marker in existing:
            return True
        if dry_run:
            print(f"[dry-run] Would add pypkg hook to sitecustomize.py in: {path}")
            return True
        with open(path, "w", encoding="utf-8") as fh:
            if existing.strip():
                fh.write(existing.rstrip() + "\n\n")
            fh.write(SITECUSTOMIZE_TEMPLATE.format(pylibs=pl))
        print(f"sitecustomize.py written to: {path}")
        return True
    except OSError as e:
        print(f"Could not write sitecustomize.py in {sd}: {e}")
        return False


def cleanup_sitecustomize_if_empty(sd: str, pl: str, *, dry_run: bool = False) -> None:
    """Remove pypkg's sitecustomize hook if no archives remain in pylibs."""
    import os

    if os.path.isdir(pl) and any(f.endswith((".zip", ".whl", ".egg")) for f in os.listdir(pl)):
        return
    path = os.path.join(sd, "sitecustomize.py")
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            content = fh.read()
    except OSError:
        return

    start_marker = SITECUSTOMIZE_START.format(pylibs=pl)
    end_marker = SITECUSTOMIZE_END.format(pylibs=pl)
    if start_marker not in content:
        return

    if end_marker in content:
        pattern = re.compile(r"\n*" + re.escape(start_marker) + r".*?" + re.escape(end_marker) + r"\n?", re.DOTALL)
        new_content = pattern.sub("\n", content).strip()
    else:
        idx = content.index(start_marker)
        new_content = content[:idx].strip()

    try:
        if dry_run:
            if not new_content:
                print(f"[dry-run] Would remove empty sitecustomize.py from: {path}")
            else:
                print(f"[dry-run] Would remove pypkg hook from: {path}")
            return
        if not new_content:
            os.remove(path)
            print(f"Removed empty sitecustomize.py from: {path}")
        else:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(new_content + "\n")
            print(f"Removed pypkg hook from: {path}")
    except OSError as e:
        print(f"Could not clean up sitecustomize.py in {sd}: {e}")


def process_package(
    sd: str,
    pl: str,
    pkg: dict[str, Any],
    use_pyc: bool,
    optimize: int,
    *,
    dry_run: bool = False,
) -> bool:
    import os

    name = pkg["name"]
    stem = f"{name}-{pkg['version']}" if pkg["version"] else name
    out_zip = os.path.join(pl, stem + ".zip")
    if dry_run:
        mode_desc = f".pyc (optimize={optimize})" if use_pyc else ".py sources"
        dists_note = f", remove {', '.join(pkg['dists'])}" if pkg.get("dists") else ""
        print(f"  [dry-run] Would pack {name} [{mode_desc}] -> {out_zip} and remove {pkg['entry']}{dists_note}")
        return True

    print(f"  Repacking {name} -> {out_zip}")
    try:
        if use_pyc:
            ok, n = build_zip_pyc(sd, pkg, out_zip, optimize)
        else:
            ok, n = build_zip_sources(sd, pkg, out_zip)
    except Exception as e:
        print(f"  FAIL {name}: {e}")
        _rm(out_zip)
        return False
    if not ok or n == 0:
        print(f"  FAIL {name}: zip incomplete, discarded")
        _rm(out_zip)
        return False
    print(f"  created {out_zip} ({n} entries)")
    err = test_zip_import(out_zip, name)
    if err:
        print(f"  import test FAILED for {name}: {err}")
        print(f"  -> NOT uninstalling {name} (the zip is not importable)")
        _rm(out_zip)
        return False
    print("  import test OK")
    removed = uninstall_pkg(sd, pkg)
    if removed:
        print(f"  uninstalled from site dir: {', '.join(removed)}")
    else:
        print(f"  (no site-dir entries removed for {name})")
    return True


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Repack pure-Python site-packages into zips, or revert them back.")
    ap.add_argument(
        "-f",
        "--file",
        metavar="FILE",
        help="read package names to process from FILE (one per line or "
        "comma separated, '#' comments) instead of prompting",
    )
    ap.add_argument(
        "-l",
        "--list",
        action="store_true",
        help="list available packages (or packed archives with --reverse) and exit without modifying anything",
    )
    ap.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="preview planned changes without writing, extracting, or deleting files",
    )
    ap.add_argument(
        "-r",
        "--reverse",
        "-R",
        "--revert",
        "-u",
        "--undo",
        dest="reverse",
        action="store_true",
        help="unpack zipped packages from pylibs back into site-packages and remove the zips",
    )
    ap.add_argument(
        "-F",
        "--force-pyc-revert",
        action="store_true",
        help="allow --revert to unpack .pyc-only zip archives (may break if Python version changed)",
    )
    ap.add_argument(
        "-p",
        "--pyc",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="write compiled .pyc into the zips instead of .py sources (default: --no-pyc, i.e. sources)",
    )
    ap.add_argument("-N", "--no-cache", action="store_true", help="do not read or write the scan cache")
    ap.add_argument(
        "-e", "--rescan", action="store_true", help="discard cached scan data for this site dir and rebuild it"
    )
    ap.add_argument(
        "-E", "--retry-failed", action="store_true", help="offer packages that failed in an earlier run again"
    )
    ap.add_argument(
        "-o",
        "--optimize",
        type=int,
        choices=(0, 1, 2),
        default=0,
        help="optimization level for --pyc (default 0; 2 strips docstrings/asserts)",
    )
    return ap.parse_args()


def _main() -> int:
    import os
    import sys

    args = parse_args()
    dry_run: bool = bool(args.dry_run)
    list_only: bool = bool(args.list)
    sd = site_dir()
    pl = pylibs_dir()
    print(f"System site dir: {sd}")
    print(f"Zip output dir:  {pl}")
    print(f"Interpreter:     {sys.version.split()[0]}")
    if dry_run and not list_only:
        print("Dry-run:         enabled (no files or cache will be modified)")

    cpath = cache_path()
    data: dict[str, Any] = {"version": CACHE_VERSION, "sites": {}}
    site_cache: Optional[dict[str, Any]] = None
    if not args.no_cache:
        data = load_cache(cpath)
        if args.rescan:
            data["sites"][sd] = {}
        site_cache = data["sites"].setdefault(sd, {})
        site_cache.setdefault("failed", {})
        site_cache.setdefault("pkgs", {})

    if args.reverse:
        print("Mode:            reverse / revert (unpack zips -> site-packages)")
        if list_only:
            packed = list_packed(pl)
            print_list_report(sd, pl, [], packed, reverse=True)
            return 0
        if args.file:
            packed = list_packed(pl)
            chosen = select_from_file(args.file, packed, reverse=True)
            if not chosen:
                return 0
            ok_count = 0
            for pkg in chosen:
                if revert_package(sd, pkg, force_pyc=args.force_pyc_revert, dry_run=dry_run):
                    ok_count += 1
            cleanup_sitecustomize_if_empty(sd, pl, dry_run=dry_run)
            if site_cache is not None and not dry_run:
                save_cache(cpath, data)
            print(f"\nDone: {ok_count}/{len(chosen)} reverted.")
            return 0 if ok_count == len(chosen) else 1

        any_failed = False
        while True:
            packed = list_packed(pl)
            chosen = select_packages(packed, f"Packed archives in {pl}:")
            if not chosen:
                break
            ok_count = 0
            for pkg in chosen:
                if revert_package(sd, pkg, force_pyc=args.force_pyc_revert, dry_run=dry_run):
                    ok_count += 1
            cleanup_sitecustomize_if_empty(sd, pl, dry_run=dry_run)
            if site_cache is not None and not dry_run:
                save_cache(cpath, data)
            print(f"\nDone: {ok_count}/{len(chosen)} reverted.")
            if ok_count != len(chosen):
                any_failed = True
        return 1 if any_failed else 0

    if list_only:
        allp = list_installed(sd, site_cache)
        packed = list_packed(pl)
        print_list_report(sd, pl, allp, packed, reverse=False)
        if site_cache is not None:
            save_cache(cpath, data)
        return 0

    if args.file:
        allp = list_installed(sd, site_cache)
        if args.retry_failed:
            for p in allp:
                p["failed"] = False
        chosen = select_from_file(args.file, allp, reverse=False)
        if not chosen:
            if site_cache is not None:
                save_cache(cpath, data, dry_run=dry_run)
            return 0
        if not dry_run:
            os.makedirs(pl, exist_ok=True)
        if not ensure_sitecustomize(sd, pl, dry_run=dry_run):
            return 1
        ok_count = 0
        for pkg in chosen:
            if process_package(sd, pl, pkg, args.pyc, args.optimize, dry_run=dry_run):
                ok_count += 1
                if site_cache is not None and not dry_run:
                    site_cache["failed"].pop(pkg["name"], None)
            else:
                if site_cache is not None and not dry_run:
                    site_cache["failed"][pkg["name"]] = pkg["fp"]
        if site_cache is not None:
            save_cache(cpath, data, dry_run=dry_run)
        print(f"\nDone: {ok_count}/{len(chosen)} repacked.")
        return 0 if ok_count == len(chosen) else 1

    any_failed = False
    retry_failed = bool(args.retry_failed)
    while True:
        allp = list_installed(sd, site_cache)
        if retry_failed:
            for p in allp:
                p["failed"] = False
        eligible = [p for p in allp if skip_reason(p) is None]
        skipped_count = len(allp) - len(eligible)
        note = (
            f"({skipped_count} ineligible/skipped packages hidden; run with --list to see all)" if skipped_count else ""
        )
        chosen = select_packages(eligible, f"Eligible pure-Python packages in {sd}:", hidden_note=note)
        if not chosen:
            if site_cache is not None:
                save_cache(cpath, data, dry_run=dry_run)
            break

        if not dry_run:
            os.makedirs(pl, exist_ok=True)
        if not ensure_sitecustomize(sd, pl, dry_run=dry_run):
            return 1

        ok_count = 0
        for pkg in chosen:
            if process_package(sd, pl, pkg, args.pyc, args.optimize, dry_run=dry_run):
                ok_count += 1
                if site_cache is not None and not dry_run:
                    site_cache["failed"].pop(pkg["name"], None)
            else:
                if site_cache is not None and not dry_run:
                    site_cache["failed"][pkg["name"]] = pkg["fp"]

        if site_cache is not None:
            save_cache(cpath, data, dry_run=dry_run)

        print(f"\nDone: {ok_count}/{len(chosen)} repacked.")
        if ok_count != len(chosen):
            any_failed = True
        # Only honor --retry-failed on the first pass unless user re-runs
        retry_failed = False

    return 1 if any_failed else 0


if __name__ == "__main__":
    raise SystemExit(_main())
