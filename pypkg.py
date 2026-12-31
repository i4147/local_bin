#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: pypkg.py, a site-packages manager that repacks installed
pure-Python packages into zip archives stored under a pylibs directory (wired onto sys.path via a
sitecustomize.py hook it installs), and can revert those zips back into site-packages.

PURPOSE & SCOPE
- Single-file interactive CLI, argparse description "Repack pure-Python site-packages into zips,
  or revert them back.".
- Two modes: forward (pack eligible installed packages into zips, verify importability, then
  uninstall the loose files) and reverse/revert (unpack zips from pylibs back into site-packages
  and delete the archives).
- Stdlib only (argparse, base64, hashlib, json, os, re, shutil, site, sys, sysconfig, typing,
  zipfile; py_compile, subprocess and tempfile imported lazily where used).
- Target Linux and Termux/Android, Python 3.11+; first line is the Termux env-python shebang.

FUNCTIONAL REQUIREMENTS - PATHS AND ENVIRONMENT
- pylibs_dir(): $PYPKG_PYLIBS if set, else ~/pylibs, returned as an absolute path.
- site_dir(): $PYPKG_SITE_DIR if set (absolutized); else the sysconfig "purelib" path when it is
  an existing directory; else the first existing entry of site.getsitepackages(); else
  $PREFIX/lib/python{major}.{minor}/site-packages when it exists; otherwise abort with
  SystemExit("could not locate a system site dir (sysconfig gave {purelib!r})").
- cache_path(): $PYPKG_CACHE if set (absolutized), else ($XDG_CACHE_HOME or ~/.cache) joined with
  "pypkg/cache.json".
- norm(name): re.sub(r"[-_.]+", "-", name).strip().lower() (PEP 503 normalization).
- PROTECTED normalized names are never offered or touched: pip, setuptools, pkg-resources,
  wheel, distutils-hack, sitecustomize, usercustomize, _virtualenv.

FUNCTIONAL REQUIREMENTS - CLI SURFACE (parse_args, no argv parameter)
- -f/--file FILE: read package names to process from FILE (one per line or comma separated, with
  '#' comments) instead of prompting.
- -l/--list: list available packages (or packed archives with --reverse) and exit without
  modifying anything.
- -n/--dry-run: preview planned changes without writing, extracting, or deleting files.
- -r/--reverse (aliases -R/--revert, -u/--undo, all dest="reverse"): unpack zipped packages from
  pylibs back into site-packages and remove the zips.
- -F/--force-pyc-revert: allow --revert to unpack .pyc-only zip archives.
- -p/--pyc: argparse.BooleanOptionalAction, default False; write compiled .pyc into the zips
  instead of .py sources.
- -N/--no-cache: do not read or write the scan cache.
- -e/--rescan: discard cached scan data for this site dir and rebuild it.
- -E/--retry-failed: offer packages that failed in an earlier run again.
- -o/--optimize: int, choices (0, 1, 2), default 0; optimization level for --pyc.
- Entry point: _main() -> int; __main__ guard raises SystemExit(_main()).

FUNCTIONAL REQUIREMENTS - STARTUP OUTPUT AND CACHE
- Print "System site dir: {sd}", "Zip output dir:  {pl}", "Interpreter:     {sys.version
  first token}"; when dry-run and not --list also "Dry-run:         enabled (no files or cache
  will be modified)".
- Cache file holds {"version": CACHE_VERSION (3), "sites": {site_dir: {...}}} with per-site keys
  "dists", "pkgs", "failed". load_cache returns the empty skeleton on OSError/ValueError or when
  version/sites are invalid. save_cache(path, data, dry_run=False) is a no-op in dry-run;
  otherwise writes via a "{path}.tmp{pid}" temp file and os.replace, printing
  "(could not write cache {path}: {e})" on OSError. --no-cache disables both loading and saving
  (cache object None); --rescan replaces the site's entry with a fresh dict.

FUNCTIONAL REQUIREMENTS - SCANNING SITE-PACKAGES (list_installed)
- Distribution metadata: every *.dist-info / *.egg-info directory in sd yields name/version
  (dirname minus suffix, rpartition on "-"), top-level names (from top_level.txt lines; else
  from RECORD first path components, skipping "..", *-info and .data entries and stripping a
  .py suffix; else {name with - replaced by _}), an editable flag (direct_url.json containing
  dir_info.editable true), and mtime_ns; results are cached by directory mtime.
- Editable markers scanned separately: *.egg-link stems, __editable__.<name>(-version)?.pth
  filenames, __editable___<name>_finder references inside .pth import lines, and .pth path lines
  pointing at directories outside sd (adds both the target basename and the .pth stem).
- Package entries: directory entries of sd that are .py module files or directories, skipping
  names starting with "__", "bin", protected names, and .dist-info/.egg-info/.egg-link/.pth/.pyc
  suffixes. For each, compute editable = symlinked OR name in editable markers OR any owning
  dist editable OR any owning dist name in markers; multi_top = any owning dist has more than
  one distinct normalized top OR owns more than one of the entries seen; fingerprint fp =
  [lstat mtime_ns, [[dist dir, dist mtime] ...], editable, multi_top]. npy/nbin/namespace come
  from the cache when fp matches, else from analyze() (count of .py files and of binary files -
  extensions .so/.pyd/.dylib/.dll/.exe or containing ".so." - via a sorted walk that skips
  __pycache__ and .pyc/.pyo) plus is_namespace (module -> False; directory without __init__.py
  -> True; __init__.py whose first 4096 chars match declare_namespace|extend_path -> True).
- A package dict has keys: entry, name, fp, version (first owning dist's or ""), dist_names
  (normalized dist names set), dists (owning dist dirs), path, is_module, editable, multi_top,
  pure (nbin == 0), namespace, failed (cached fingerprint equals fp), npy, nbin. Only entries
  with npy > 0 are kept. Prints "Scanned {total} entries ({hits} from cache)" when a cache
  object is passed. Unreadable sd aborts with SystemExit("cannot list site dir {sd}: {e}").
- skip_reason precedence: "editable install", "multiple top-level directories/modules", "contains
  compiled files, not pure-Python", "namespace package", "name contains '_' or '-'",
  "failed in a previous run (use --retry-failed)", else None (eligible).

FUNCTIONAL REQUIREMENTS - SCANNING PYLIBS (list_packed)
- Every *.zip / *.whl / *.egg file in pl (sorted): open with zipfile, count non-directory
  entries, collect *.dist-info/*.egg-info top dirs separately from other top-level entries, note
  has_py / has_pyc / pyc_only (pyc without py). Inferred package name = the first sorted
  non-"__" top-level entry with a trailing .py/.pyc stripped, else the filename stem's name
  part. Unreadable archives print "  ! skipping unreadable archive {fname}: {e}" and are
  skipped. Result dicts: entry, name, dist_name, version, path, dist_names (normalized filename
  name and inferred name), dist_dirs, top_entries, has_py, has_pyc, pyc_only, count.

FUNCTIONAL REQUIREMENTS - SELECTION AND LISTING
- print_list_report: forward mode prints (after a blank line) "Eligible pure-Python packages in
  {sd}:" with lines "  {i:2d}. {name:<28} {version or '?':<12} py files: {npy}", then a
  "Skipped / ineligible packages:" block with "  -  {name:<28} {version or '?':<12} ({reason})",
  then "Currently packed in {pl}:" with "  *  {entry}" lines. Reverse mode prints "Packed
  archives in {pl} (target site dir: {sd}):" with lines "  {i:2d}. {name:<28} {version or
  '?':<12} entries: {count:<4} [{pyc-only|source (.py)|other}] -> {entry}". Empty lists print
  "  (none found)".
- select_packages (interactive): numbered list "  {i:2d}. {name:<30} {version or '?':<14}
  {extra}" where extra is "py files: {npy}" for installed packages or "entries: {count}" plus
  " [pyc-only]" for archives; optional hidden_note line; prompt loop
  "Enter numbers/names separated by commas, 'a' = all, or blank (Enter) to exit: ". Blank or
  EOF/interrupt returns []; "a"/"all" returns everything; comma tokens resolve via find_pkg
  (1-based index for digits; normalized name/entry match; then dist_names membership) with
  "(not recognized: {tok})" feedback; no valid tokens re-prompts with "  Nothing selected.".
- select_from_file(path, allp, reverse=False): read the file (SystemExit "cannot read {path}:
  {e}" on OSError); per line drop '#' comments, split on [,\s]+, trim each token at the first of
  = < > ! ~ ; [ @; digits are ignored; unknown tokens print "  skip {tok}: not found in
  {site_dir or pylibs_dir}"; forward mode also skips ineligible ones with "  skip {tok}:
  {reason}"; results deduplicated.

FUNCTIONAL REQUIREMENTS - PACKING (forward)
- process_package: target zip is {pl}/{name}-{version}.zip (or {name}.zip without a version).
  Dry-run prints "  [dry-run] Would pack {name} [{.pyc (optimize=N) or .py sources}] ->
  {out_zip} and remove {entry}{', remove ' + dists when present}" and returns True. Real run
  prints "  Repacking {name} -> {out_zip}", builds the zip in a TemporaryDirectory
  (prefix="pypkg-") next to the output, then atomically os.replace's it into place:
  - Sources mode: a single-module package writes name.py; a package directory writes every
    walked file under name/{relpath}. Matching .dist-info/.egg-info directories of owning dists
    are embedded afterwards.
  - --pyc mode: each .py is compiled with py_compile.compile(..., doraise=True,
    optimize=optimize) into a staged .pyc and stored as the .py path with a .pyc suffix;
    non-.py files are copied verbatim; compile failures print "  ! compile failed for {arc}:
    {e}" and fail the package.
  - Empty or failed builds print "  FAIL {name}: zip incomplete, discarded" (or the exception)
    and the partial zip is removed.
- Import verification: test_zip_import runs a subprocess [sys.executable, "-c", code] with the
  zip prepended to sys.path, imports the package, asserts the module's __file__ starts with the
  zip path, and prints "IMPORT_OK {file}"; env has PYTHONNOUSERSITE=1 and no PYTHONPATH,
  timeout 120 s, cwd = tempfile.gettempdir(). Failure returns the last four non-empty
  stderr/stdout lines joined with "; " (or "exit code N"); success returns None. On failure the
  zip is deleted, "  import test FAILED for {name}: {err}" and "  -> NOT uninstalling {name}
  (the zip is not importable)" are printed, and the package is not uninstalled.
- On success "  import test OK" then uninstall_pkg removes the loose install: the package
  path (rmtree for plain directories, os.remove otherwise), __pycache__/{name}.*.pyc for
  single modules, and each owning dist-info directory that no longer has any top-level entry
  left in sd; prints "  uninstalled from site dir: {list}" or "  (no site-dir entries removed
  for {name})". Removal errors print "  ! could not remove {path}: {e}".
- Before any real packing, pl is created (os.makedirs exist_ok) and ensure_sitecustomize runs:
  sd/sitecustomize.py gets the managed block appended unless the start marker is already
  present; the block is a template formatted with the pylibs path (both plain and via !r)
  consisting of: marker comment line "# pypkg-managed: {pylibs}", imports of os as _os and sys
  as _sys, a blank line, "_DIR = {pylibs!r}", an if _os.path.isdir(_DIR): block that iterates
  sorted(_os.listdir(_DIR), reverse=True) and for entries ending in .zip/.whl/.egg that are
  files inserts their full path at sys.path position 0 when not already on sys.path, and the end
  marker comment "# end-pypkg-managed: {pylibs}". Prints "sitecustomize.py written to: {path}";
  OSError prints "Could not write sitecustomize.py in {sd}: {e}" and fails the run (exit 1).

FUNCTIONAL REQUIREMENTS - REVERTING (reverse)
- revert_package unpacks an archive into sd via a staging TemporaryDirectory
  (prefix="pypkg-revert-") inside sd: every member path is normalized (backslashes to slashes,
  leading slashes stripped) and rejected with RuntimeError "unsafe archive member path:
  {name!r}" when it contains a ".." component; extracted tops are moved over existing entries
  (existing entries removed first); when the archive carries no .dist-info/.egg-info directory a
  minimal one is synthesized (see below); finally the zip file is removed. Messages:
  "  Reverting {entry} -> {sd}", "  FAIL {entry}: archive is empty", "  FAIL reverting
  {entry}: {e}", "  restored {sorted tops} and removed {entry}" (or a warning variant when the
  zip could not be deleted). pyc-only archives are skipped with "  SKIP {entry}: archive
  contains only .pyc files (pass --force-pyc-revert to extract anyway)" unless -F. Dry-run
  prints "  [dry-run] Would extract {entry} ({tops}{ + synthesized <dist-info> note}) -> {sd}
  and remove {entry}".
- Synthesized dist-info (_synthesize_dist_info): directory {name with - -> _}-{version or
  0.0.0}.dist-info containing METADATA ("Metadata-Version: 2.1", "Name:", "Version:" lines),
  WHEEL ("Wheel-Version: 1.0", "Generator: pypkg-revert", "Root-Is-Purelib: true",
  "Tag: py3-none-any"), top_level.txt (top path components of the extracted files with .py/.pyc
  stripped, "__"-prefixed excluded, falling back to the dist name), INSTALLER ("pypkg"), and a
  RECORD with sha256/urlsafe-base64 (padding stripped) hashes and sizes for each existing file
  plus "{dist}/RECORD,," for itself.
- After each revert round, cleanup_sitecustomize_if_empty removes the managed block from
  sitecustomize.py when no .zip/.whl/.egg remains in pylibs: the block between the start and
  end markers is cut (regex, DOTALL) and the file rewritten, or deleted entirely when nothing
  else remains ("Removed empty sitecustomize.py from: {path}" / "Removed pypkg hook from:
  {path}"); dry-run prints the matching "[dry-run] Would ..." messages.

FUNCTIONAL REQUIREMENTS - MAIN FLOW (_main)
- Reverse mode prints "Mode:            reverse / revert (unpack zips -> site-packages)".
  --list prints the packed report and exits 0. --file processes the selection once, then prints
  "\nDone: {ok}/{len} reverted." (exit 0 only when all succeeded). Interactive mode loops:
  list packed archives, select, revert selection, clean up sitecustomize, save cache, print the
  Done line; loop ends on an empty selection; exit 1 if any round failed.
- Forward --list prints the forward report (eligible + skipped + packed), saves the cache, and
  exits 0. Forward --file: scan, optionally clear failed flags (--retry-failed), select from
  file, pack each (recording per-package failures in the cache "failed" map keyed by name with
  the fingerprint), save cache, print "\nDone: {ok}/{len} repacked.", exit 0 only when all
  succeeded. Interactive forward mode loops the same way over eligible packages (hidden note
  "({n} ineligible/skipped packages hidden; run with --list to see all)" when any), with
  --retry-failed honored only on the first pass.
- Cache saves are always dry-run-aware; failures never abort the run, they only mark the cache
  and the exit code.

PUBLIC INTERFACE
- Top-level functions (exact signatures):
  - norm(name: str) -> str; pylibs_dir() -> str; site_dir() -> str
  - is_binary(fname: str) -> bool; iter_files(path: str) -> Iterable[tuple[str, str]]
  - analyze(path: str) -> tuple[int, int]; cache_path() -> str
  - load_cache(path: str) -> dict[str, Any]; save_cache(path: str, data: dict[str, Any], *,
    dry_run: bool = False) -> None
  - is_namespace(path: str, is_module: bool) -> bool; skip_reason(p: dict[str, Any]) ->
    Optional[str]
  - _is_dist_editable(dist_dir: str) -> bool; _scan_editable_markers(sd: str) -> set[str]
  - read_dists(sd: str, cached: Optional[dict[str, Any]] = None) -> dict[str, dict[str, Any]]
  - list_installed(sd: str, cache: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]
  - list_packed(pl: str) -> list[dict[str, Any]]
  - print_list_report(sd: str, pl: str, allp: list[dict[str, Any]], packed: list[dict[str,
    Any]], reverse: bool) -> None
  - find_pkg(pkgs: list[dict[str, Any]], tok: str) -> Optional[dict[str, Any]]
  - select_packages(pkgs: list[dict[str, Any]], title: str, hidden_note: str = "") ->
    list[dict[str, Any]]
  - select_from_file(path: str, allp: list[dict[str, Any]], reverse: bool = False) ->
    list[dict[str, Any]]
  - _write_dist_info_into_zip(sd: str, pkg: dict[str, Any], zf: zipfile.ZipFile) -> None
  - build_zip_pyc(sd: str, pkg: dict[str, Any], out_zip: str, optimize: int) -> tuple[bool, int]
  - build_zip_sources(sd: str, pkg: dict[str, Any], out_zip: str) -> tuple[bool, int]
  - test_zip_import(zip_path: str, name: str) -> Optional[str]
  - _rm(path: str) -> bool; uninstall_pkg(sd: str, pkg: dict[str, Any]) -> list[str]
  - _synthesize_dist_info(sd: str, pkg_name: str, version: str, installed_files: list[str])
    -> str
  - revert_package(sd: str, pkg: dict[str, Any], force_pyc: bool = False, dry_run: bool = False)
    -> bool
  - ensure_sitecustomize(sd: str, pl: str, *, dry_run: bool = False) -> bool
  - cleanup_sitecustomize_if_empty(sd: str, pl: str, *, dry_run: bool = False) -> None
  - process_package(sd: str, pl: str, pkg: dict[str, Any], use_pyc: bool, optimize: int, *,
    dry_run: bool = False) -> bool
  - parse_args() -> argparse.Namespace; _main() -> int
- Module constants: PROTECTED (set of normalized names listed above); SITECUSTOMIZE_START /
  SITECUSTOMIZE_END ("# pypkg-managed: {pylibs}" / "# end-pypkg-managed: {pylibs}"); the
  SITECUSTOMIZE_TEMPLATE format string described above; CACHE_VERSION = 3; _NS_RE =
  re.compile(r"declare_namespace|extend_path").

EDGE CASES & ERROR HANDLING
- Never touches protected packages, "__"-prefixed entries, or the "bin" directory; packed
  archives are matched back to their dist names via normalized names.
- Unreadable site dir aborts; unreadable archives, failed compiles, failed import tests, and
  failed removals degrade to per-item messages and a nonzero exit code instead of crashing.
- Unsafe archive members (".." components) abort the single revert with a FAIL message.
- Dry-run covers every mutation: no zip creation, no extraction, no deletion, no cache writes,
  and prints exactly what would happen.
- Cache is keyed by fingerprints (mtimes, dist layout, flags) so edits between runs invalidate
  stale entries; a version bump resets the whole cache.
- Interactive prompt treats EOF and Ctrl-C as "exit with nothing selected".

NON-FUNCTIONAL
- Deterministic ordering: directory walks and listings are sorted; Done lines and cache
  contents are derived from sorted structures.
- Zip writes are staged in a temp directory and moved into place with os.replace; the cache is
  written atomically (temp file + os.replace).
- Import verification runs in a clean subprocess (PYTHONNOUSERSITE, no PYTHONPATH, 120 s
  timeout) so user-site interference is excluded.
- Performance: filesystem scans reuse an on-disk cache; zips use ZIP_DEFLATED; everything is
  single-process."""

from __future__ import annotations
import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import site
import sys
import sysconfig
from typing import Any, Iterable, Optional
import zipfile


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

    d = os.environ.get("PYPKG_PYLIBS") or os.path.expanduser("~/pylibs")
    return os.path.abspath(d)


def site_dir() -> str:

    d = os.environ.get("PYPKG_SITE_DIR")
    if d:
        return os.path.abspath(d)

    p = sysconfig.get_paths().get("purelib")
    if p and os.path.isdir(p):
        return p
    try:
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
    msg = f"could not locate a system site dir (sysconfig gave {p!r})"
    raise SystemExit(msg)


def is_binary(fname: str) -> bool:
    return fname.endswith((".so", ".pyd", ".dylib", ".dll", ".exe")) or ".so." in fname


def iter_files(path: str) -> Iterable[tuple[str, str]]:

    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in sorted(dirs) if d != "__pycache__"]
        for f in sorted(files):
            if f.endswith((".pyc", ".pyo")):
                continue
            src = os.path.join(root, f)
            yield src, os.path.relpath(src, path)


def analyze(path: str) -> tuple[int, int]:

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

    p = os.environ.get("PYPKG_CACHE")
    if p:
        return os.path.abspath(p)
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "pypkg", "cache.json")


def load_cache(path: str) -> dict[str, Any]:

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
                        first = first.removesuffix(".py")
                        tops.add(first)
        except OSError:
            pass
        if not tops:
            tops = {name.replace("-", "_")}
        editable = _is_dist_editable(d)
        out[e] = {"name": name, "version": ver, "tops": tops, "editable": editable, "mtime": mt}
    return out


def list_installed(sd: str, cache: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:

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
        msg = f"cannot list site dir {sd}: {e}"
        raise SystemExit(msg)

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
        msg = f"cannot read {path}: {e}"
        raise SystemExit(msg)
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

    for d in pkg.get("dists", []):
        dist_path = os.path.join(sd, d)
        if not os.path.isdir(dist_path):
            continue
        for src, rel in iter_files(dist_path):
            zf.write(src, os.path.join(d, rel))


def build_zip_pyc(sd: str, pkg: dict[str, Any], out_zip: str, optimize: int) -> tuple[bool, int]:

    import py_compile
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

    import subprocess
    import tempfile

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
                        msg = f"unsafe archive member path: {info.filename!r}"
                        raise RuntimeError(msg)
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
    sd: str, pl: str, pkg: dict[str, Any], use_pyc: bool, optimize: int, *, dry_run: bool = False
) -> bool:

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
            elif site_cache is not None and not dry_run:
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
            elif site_cache is not None and not dry_run:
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
