#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: resolve_reqs.py, a Python CLI that resolves
the full dependency tree of package specs by delegating to pip/uv/pip-tools
dry runs and emits lock files (requirements.txt, JSON, uv-style TOML, poetry,
conda, markdown, or a custom Jinja2 template) with drift check, diff, hash
verification, audit and license-policy gates.

PURPOSE & SCOPE
- Single-file executable utility for Linux/Termux; shebang line
  '#!/data/data/com.termux/files/usr/bin/env python'; Python 3.11+.
- Resolution is delegated to external resolver processes; parsing, filtering,
  formatting, verification and CI gating happen in-process.
- Diagnostics go to stderr; results go to stdout or --output.

CLI SURFACE (argparse, ArgumentDefaultsHelpFormatter, description
"Resolve package dependency trees into a lock file.")
- --version prints "resolve_reqs.py 2.0" (action="version").
- Positional: package (nargs="?").
- Inputs: -f/--file FILE (one spec per line); -o/--output (default
  "requirements.txt"); --config PYPROJECT (read deps from pyproject.toml).
- Output: --format {requirements,json,toml,uv,poetry,conda,markdown}
  (default "requirements"); --template FILE (Jinja2); --lock;
  --with-hashes {none,all,top,both} (default "none"); --no-pin; --group
  SUFFIX; --separate-dev (write <out> and <out>-dev); --top-level-only;
  --transitive-only; --url (emit 'name @ url'); --show-licenses;
  --show-size; --markers; --no-header; --json-out PATH ('-' = stdout).
- Resolver: --backend {pip,uv,pip-tools} (default "pip"); --index-url;
  --extra-index-url (repeatable); --pre; --constraint (repeatable);
  --platform {win,linux,macos}; --python-version; --min-python; --abi;
  --no-deps; --upgrade; --upgrade-package (repeatable); --resolve-from;
  --incremental; --frozen; --offline; --cache-dir; --timeout INT;
  --retries INT; --env-file (KEY=VALUE lines for pip backend).
- Selection: --extras (comma list merged into positional pkg); --include
  (repeatable fnmatch); --exclude (repeatable fnmatch); --skip-optional.
- Operations: --check (CI drift detection); --diff OLD_FILE; --audit;
  --vulnerable-exit; --license-check {allow,deny}; --license-list
  (default ""); --strict; --verify (hashes vs PyPI); --explain PKG;
  --why-not PKG==VER; --conflicts; --emit-marker-table.
- UX: -y/--yes; --backup; --stdout; --progress; --print-pip-command;
  --no-color; -v/--verbose; -q/--quiet.
- Accepted but inert (must stay parsed, no effect): --lock, --abi, --strict,
  --progress, --no-color; --markers is forwarded to the requirements
  formatter but ignored there.

FUNCTIONAL REQUIREMENTS
- Exit codes: 0 EXIT_OK; 1 EXIT_RESOLVE (resolver failure); 2 EXIT_ARG
  (argument/input error); 3 EXIT_DRIFT (--check mismatch); 4 EXIT_VULN
  (hash/license violation, or --vulnerable-exit after failed audit).
- main(argv: Sequence[str] | None = None) -> int; __main__ guard raises
  SystemExit(main()). Flow in order:
  1. --incremental with no --resolve-from and an existing --output implies
     --resolve-from <output>; any --resolve-from value is appended to the
     --constraint list.
  2. --conflicts eprints a note that pip dry-run reports do not expose
     resolver conflicts; --emit-marker-table eprints a note that it is only
     meaningful with --backend uv. Both are otherwise no-ops.
  3. --frozen: if --output does not exist, eprint "--frozen requires an
     existing <path>" and return 2; else rebuild a ResolveResult from the
     lock file, re-render, write, return 0.
  4. Collect specs (positional + -f file + --config); empty -> eprint
     "provide a package, -f FILE, or --config pyproject.toml", return 2.
  5. Resolve; --explain PKG and --why-not PKG==VER print their report to
     stdout and return 0 (short-circuit before writing).
  6. Render text. --diff OLD_FILE: missing file -> eprint "--diff file not
     found: <path>", return 2; else print diff_locks(old,
     {p.key: p.version}) and return 0.
  7. --check: --output missing -> eprint "<out> does not exist (drift)",
     return 3; existing content != rendered text -> eprint "drift detected
     in <out>", return 3; else eprint "<out> up to date", return 0.
     Comparison is byte-for-byte on the full rendered text (timestamp header
     included).
  8. --verify then --license-check; a nonzero rc from either returns
     immediately.
  9. Output path: --group inserts "-<group>" before the suffix. With
     --separate-dev, render and write <out> for requested packages and
     <out>-dev for the rest (two independent renders); otherwise one write.
 10. --audit runs pip-audit on the final output path after writing; nonzero
     rc -> eprint "pip-audit exit code <rc>"; return 4 only when
     --vulnerable-exit is set.
 11. --json-out: payload {"resolved": <len(packages)>, "specs": [...],
     "backend": <b>, "output": "<final path>"}; "-" prints compact
     json.dumps to stdout, otherwise atomic write of json.dumps(indent=2).
- Spec collection: positional package merged with --extras as "pkg[a,b]"
  only when the name contains no "["; -f file must exist (else
  SystemExit(EXIT_ARG)); --config feeds project.dependencies plus every
  optional-dependencies group.

PUBLIC INTERFACE
- Constants: EXIT_OK=0, EXIT_RESOLVE=1, EXIT_ARG=2, EXIT_DRIFT=3,
  EXIT_VULN=4, USER_AGENT="resolve_reqs.py/2.0 (+https://pypi.org/)".
- @dataclass Package: name: str, version: str, url: str = "", hashes:
  dict[str, str] = field(default_factory=dict), requires_dist: list[str] =
  field(default_factory=list), requires_python: str = "", license: str =
  "", summary: str = "", requested: bool = False, is_yanked: bool = False,
  direct: bool = False; property key -> canonical(name); property sha256 ->
  hashes.get("sha256").
- @dataclass ResolveResult: packages: list[Package], specs: list[str],
  python_version: str, platform: str, backend: str.
- canonical(name: str) -> str: packaging canonicalize_name when available,
  else re.sub(r"[-_.]+", "-", name).lower().
- dep_name(req_str: str) -> str | None: canonical name of a PEP 508
  requirement; via packaging Requirement, else first token of
  re.split(r"[\s\[<>=!~;()]", req_str, 1).
- eprint(*a, **kw) -> None: print() with file defaulting to sys.stderr.
- parse_pip_report(data: dict[str, Any]) -> list[Package]: iterate
  data["install"] (default []); skip items lacking metadata.name or
  metadata.version; url = download_info.url; hashes from
  download_info.archive_info.hashes dict, or archive_info.hash string
  "alg=val" split on first "="; requires_dist/requires_python/license/
  summary coerced from metadata; requested/is_yanked/direct from item keys
  "requested"/"is_yanked"/"is_direct" (bool()).
- parse_specs_file(path: Path) -> list[str]: lines with "#" comments cut,
  blanks dropped.
- parse_requirement_lines(text: str) -> list[str]: drop blank lines and
  lines starting with "#" or "-"; cut trailing " #" comments.
- _run(cmd: list[str], env: dict[str, str] | None = None, verbose: bool =
  False) -> subprocess.CompletedProcess[str]: subprocess.run with
  capture_output=True, text=True; verbose eprints "[cmd] <joined cmd>".
- _extract_json(out: str) -> str: stripped out when it starts with "{",
  else substring from the first "{"; no "{" -> SystemExit("no JSON report
  found in output:\n<out>").
- resolve_via_pip(specs, *, pre=False, constraints=(), index_url=None,
  extra_index_urls=(), extra_env=None, timeout=None, retries=None,
  cache_dir=None, offline=False, no_deps=False, upgrade=False,
  upgrade_package=(), verbose=False) -> dict[str, Any]: builds
  [sys.executable, -m, pip, install, --dry-run, --ignore-installed,
  --quiet, --disable-pip-version-check, --report, -] plus --pre, --no-deps,
  --upgrade, per-package "--upgrade <pkg>", "-c <file>" per constraint,
  --index-url, --extra-index-url per url, --timeout/--retries/--cache-dir
  when set, then specs; env = os.environ.copy() with PIP_NO_INDEX="1" when
  offline, then extra_env merged; nonzero rc -> eprint stderr +
  SystemExit(EXIT_RESOLVE); return json.loads(_extract_json(stdout)).
- resolve_via_uv(specs, *, pre=False, constraints=(), index_url=None,
  extra_index_urls=(), python_version=None, platform=None, upgrade=False,
  verbose=False) -> dict[str, Any]: shutil.which("uv") required (else
  SystemExit("backend 'uv' requested but 'uv' is not on PATH")); command
  [uv, pip, install, --dry-run, --ignore-installed, --quiet, --report, -]
  plus --prerelease=allow when pre, --constraint per file, --index-url,
  --extra-index-url, --python-version, --python-platform, --upgrade; same
  failure and JSON handling.
- resolve_via_pip_tools(specs, *, python_version=None, upgrade=False,
  verbose=False) -> list[Package]: shutil.which("pip-compile") required
  (else SystemExit("backend 'pip-tools' requested but 'pip-compile' is not
  on PATH")); write specs to a NamedTemporaryFile(mode "w", suffix ".in",
  delete=False); run [pip-compile, --quiet, --output-file=-, INFILE] plus
  optional --python-version and --upgrade; unlink temp file in finally;
  extract pairs with regex ^([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?\s*==\s*([^\s;#]+)
  into Package(name, version, requested=False).
- filter_packages(pkgs, *, include=(), exclude=(), top_only=False,
  transitive_only=False, skip_optional=False) -> list[Package]: top_only
  drops non-requested; transitive_only drops requested; skip_optional drops
  non-requested packages named pytest/tox/pre-commit (case-insensitive);
  include keeps only names matching at least one pattern, exclude drops
  matches; both use fnmatch.fnmatchcase on lowercased name vs lowercased
  pattern.
- format_requirements(pkgs, *, with_hashes: Literal['none','all','top',
  'both'] = 'none', no_pin=False, use_url=False, show_licenses=False,
  show_size=False, markers=False, header=None) -> str: optional header is
  emitted as one "<space>#<space><line>" per line plus a blank line; each
  package renders "name @ url" (use_url and url), bare "name" (no_pin), or
  "name==version"; optional trailing comment "  # license: <lic>; <summary
 [:60]>" (license part when show_licenses, summary part when show_size,
  joined by "; "); hash suffix " \" + newline + 4 spaces +
  "--hash=sha256:<sha256>" appended when with_hashes == "all", or "top" and
  requested, or "both" and (requested or sha256 present), and sha256 exists;
  output ends with a newline; markers accepted and ignored.
- format_json(res) -> str: json.dumps({"generated": datetime.now(UTC).
  isoformat(), python_version, platform, backend, specs, packages:
  [asdict(p) for p in res.packages]}, indent=2) + "\n".
- format_uv_toml(res) -> str: literal header lines: a comment line
  reading 'Mini uv.lock-style output produced by resolve_reqs.py' (prefixed
  by the comment character), "version = 1", 'requires-python = ">=<pv>"', a
  commented-out 'generated = "<utc iso>"', then blank; per package a
  "[[package]]" block with name, version, optional source = { url = "..." },
  hash = "sha256:<h>", requires-python, dependencies = ["<dep>", ...].
- format_poetry(res) -> str: "[tool.poetry.dependencies]" section with
  'python = "^<pv>"' and one 'name = "^<version>"' per requested package;
  blank line; "[tool.poetry.group.dev.dependencies]" with the rest.
- format_conda(res) -> str: "@EXPLICIT" then one "<url>#<sha256>" line per
  package having a url (hash appended only when present).
- format_markdown(res) -> str: table header "| Package | Version | Direct |
  License |", separator |---|---|---|---|, rows with "yes" or empty Direct
  cell.
- format_custom(res, template_path: str) -> str: SystemExit("--template
  requires jinja2") when jinja2 is missing; else render the template file
  with packages (list of asdict dicts), specs, python_version, platform,
  backend, generated (UTC iso).
- render_output(res, args) -> str: --template wins; then --format json/uv/
  poetry/conda/markdown; otherwise requirements format with header (None
  when --no-header) equal to "Generated by resolve_reqs.py on <utc iso>\n
  Specs: <specs joined ', '>\nBackend: <b>  Python: <pv>  Platform: <p>".
- load_pyproject(path: Path) -> dict[str, Any]: tomllib.loads of file text;
  falls back tomli, then {} when neither importable; parse failure ->
  eprint "failed to parse <path>: <e>" and return {}.
- specs_from_pyproject(data) -> list[str]: project.dependencies plus all
  optional-dependencies values.
- load_lockfile(path: Path) -> dict[str, str]: map canonical(name) ->
  version from "name==version" lines (same regex as pip-tools backend),
  skipping lines starting with "#", "-" or "@".
- diff_locks(old, new) -> str: sorted "Added:" entries "  + k==v", then
  "Removed:" "  - k==v", then "Upgraded:" "  ~ k: <old> -> <new>"; the
  string "(no changes)" when no section applies.
- explain(pkgs, target) -> str: "name==version" header (" (top-level)"
  suffix when requested) plus "  <- <requirer>==<ver> requires <dep>" lines
  for every package whose requires_dist canonicalizes to the target;
  "(no direct requirers)" fallback; "<target> not found in resolved tree"
  when absent.
- why_not(pkgs, arg) -> str: arg must contain "==" (else "--why-not
  expects PKG==VERSION"); when present: "<name> resolved at <v>, not
  <ver>.\nTo force it, rerun with --constraint 'file' or add a direct
  spec."; when absent: "<name> not present in the resolved tree".
- verify_hashes(pkgs) -> int: per package with a sha256, GET
  https://pypi.org/pypi/<name>/<version>/json with User-Agent header
  USER_AGENT and timeout 15; fetch error or sha256 not among
  urls[].digests.sha256 -> eprint "<n>==<v>: fetch failed: <e>" or
  "<n>==<v>: hash mismatch"; EXIT_VULN on any failure else EXIT_OK.
- run_audit(path: Path) -> int: "pip-audit" not on PATH -> eprint
  "pip-audit not on PATH; skipping" and 0; else returncode of
  [pip-audit, -r, <path>].
- license_check(res, mode: str, allow_list: str) -> int: allowed tokens =
  comma-split lowercased non-empty; packages with empty license skipped;
  mode "allow" flags packages whose lowercase license contains no allowed
  token, "deny" flags those containing any; violations -> eprint "License
  violations (<mode>):" then "  <name>==<ver>  (<license>)" per package,
  return EXIT_VULN; else EXIT_OK.
- build_parser() -> argparse.ArgumentParser; collect_specs(args) ->
  list[str]; detect_platform() -> str: "win" when sys.platform startswith
  "win", "macos" on darwin, else "linux"; do_resolve(args, specs) ->
  ResolveResult; write_output(text: str, output: Path, args) -> None;
  load_existing_as_result(path: Path) -> ResolveResult (packages from
  lockfile, specs [str(path)], backend "frozen", current interpreter
  version and detected platform); main(argv=None) -> int.

ARCHITECTURE & ALGORITHMS
- Hard third-party imports: dh.atomic_write (helper that writes text to a
  path atomically: temp file in the target directory, then replace) used for
  every non-stdout write; loguru.logger configured at import time via
  logger.remove() then logger.add(sys.stderr, level from env LOGURU_LEVEL
  default "INFO", format "<green>{time:HH:mm:ss}</green> | <level>{level:
  <8}</level> | <level>{message}</level>") and not otherwise called.
- Optional dependencies with graceful degradation: packaging (Requirement +
  canonicalize_name) -> boolean _HAVE_PACKAGING with regex fallbacks;
  tomllib -> tomli -> None; jinja2 Template -> _HAVE_JINJA gating
  format_custom.
- do_resolve(args, specs): eprint "[backend=<b>] specs=[<list>]" when
  --print-pip-command; dispatch uv (resolve_via_uv then parse_pip_report),
  pip-tools (resolve_via_pip_tools), pip (resolve_via_pip; --env-file lines
  parsed as KEY=VALUE skipping blanks and "#" comments, split on first "=",
  both sides stripped, merged over the copied environment); then
  filter_packages with include/exclude/top-level-only/transitive-only/
  skip-optional; sort packages by name.lower() unless --no-header;
  ResolveResult.python_version = --python-version or --min-python or
  "<major>.<minor>"; platform = --platform or detect_platform().
- write_output(text, output, args): --stdout or output "-" ->
  sys.stdout.write and return; when output exists and not --yes and not
  --quiet, prompt via input("<path> exists <emdash> overwrite? [y/N] ")
  where <emdash> is chr(8212); EOFError counts as "n"; answer not in
  ("y", "yes") -> SystemExit(EXIT_OK); --backup renames the existing file
  to "<stem><suffix>.bak" (with_suffix of suffix + ".bak") and eprints
  "backed up -> <bak>"; write via atomic_write then eprint
  "Wrote <output>".

EDGE CASES & ERROR HANDLING
- Missing -f file -> SystemExit(EXIT_ARG). Resolver subprocess failure ->
  its stderr echoed, exit 1. Report without JSON -> SystemExit with the
  "no JSON report found" message.
- --frozen without an existing output -> eprint + exit 2. --diff with a
  missing old file -> eprint + exit 2.
- Unparseable pyproject.toml -> warning to stderr, empty result.
- Overwrite prompt is suppressed by --yes or --quiet or non-tty EOF.

NON-FUNCTIONAL
- Determinism: package list sorted case-insensitively by name (unless
  --no-header); diff/check sections sorted; only timestamps and environment
  make outputs non-reproducible.
- All file writes atomic; --backup preserves the previous file.
- Runs on Python 3.11+ (datetime.UTC, tomllib); Termux-first shebang;
  no Windows-specific code.
- Exit status contract is load-bearing for CI use (--check, --verify,
  --license-check, --audit --vulnerable-exit)."""

from __future__ import annotations
import argparse
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING, Any, Literal

from dh import atomic_write
from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Sequence


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

# ---------------------------------------------------------------------------
# Optional dependencies
# ---------------------------------------------------------------------------
try:
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name as _canonicalize_name

    _HAVE_PACKAGING = True
except ImportError:  # pragma: no cover
    _HAVE_PACKAGING = False

try:
    import tomllib as _tomllib
except ImportError:  # pragma: no cover
    try:
        import tomli as _tomllib
    except ImportError:
        _tomllib = None

try:
    from jinja2 import Template as _JinjaTemplate

    _HAVE_JINJA = True
except ImportError:  # pragma: no cover
    _HAVE_JINJA = False

# ---------------------------------------------------------------------------
# Constants & helpers
# ---------------------------------------------------------------------------
EXIT_OK: int = 0
EXIT_RESOLVE: int = 1
EXIT_ARG: int = 2
EXIT_DRIFT: int = 3
EXIT_VULN: int = 4

USER_AGENT: str = "resolve_reqs.py/2.0 (+https://pypi.org/)"


def canonical(name: str) -> str:
    if _HAVE_PACKAGING:
        return _canonicalize_name(name)
    return re.sub(r"[-_.]+", "-", name).lower()


def dep_name(req_str: str) -> str | None:
    """Extract the canonical package name from a PEP 508 requirement string."""
    if _HAVE_PACKAGING:
        try:
            return canonical(Requirement(req_str).name)
        except Exception:
            return None
    first = re.split(r"[\s\[<>=!~;()]", req_str, 1)[0]
    return canonical(first) if first else None


def eprint(*a: Any, **kw: Any) -> None:
    kw.setdefault("file", sys.stderr)
    print(*a, **kw)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------
@dataclass
class Package:
    """Store name, version, url, hashes, requires_dist and related state."""

    name: str
    version: str
    url: str = ""
    hashes: dict[str, str] = field(default_factory=dict)
    requires_dist: list[str] = field(default_factory=list)
    requires_python: str = ""
    license: str = ""
    summary: str = ""
    requested: bool = False
    is_yanked: bool = False
    direct: bool = False

    @property
    def key(self) -> str:
        """Return the key."""
        return canonical(self.name)

    @property
    def sha256(self) -> str | None:
        """Return the sha256."""
        return self.hashes.get("sha256")


@dataclass
class ResolveResult:
    """Store packages, specs, python_version, platform, backend."""

    packages: list[Package]
    specs: list[str]
    python_version: str
    platform: str
    backend: str


# ---------------------------------------------------------------------------
# Parsing pip / uv JSON reports
# ---------------------------------------------------------------------------
def parse_pip_report(data: dict[str, Any]) -> list[Package]:
    """Parse pip report."""
    out: list[Package] = []
    for item in data.get("install", []) or []:
        meta = item.get("metadata", {}) or {}
        name = meta.get("name")
        version = meta.get("version")
        if not name or not version:
            continue
        di = item.get("download_info", {}) or {}
        ai = di.get("archive_info", {}) or {}
        hashes: dict[str, str] = {}
        if isinstance(ai.get("hashes"), dict):
            hashes = {str(k): str(v) for k, v in ai["hashes"].items()}
        elif ai.get("hash"):
            h = str(ai["hash"])
            if "=" in h:
                alg, val = h.split("=", 1)
                hashes[alg] = val
        out.append(
            Package(
                name=name,
                version=version,
                url=di.get("url", "") or "",
                hashes=hashes,
                requires_dist=list(meta.get("requires_dist") or []),
                requires_python=str(meta.get("requires_python") or ""),
                license=str(meta.get("license") or ""),
                summary=str(meta.get("summary") or ""),
                requested=bool(item.get("requested", False)),
                is_yanked=bool(item.get("is_yanked", False)),
                direct=bool(item.get("is_direct", False)),
            )
        )
    return out


def parse_specs_file(path: Path) -> list[str]:
    """Parse specs file."""
    specs: list[str] = []
    for line in path.read_text().splitlines():
        s = line.split("#", 1)[0].strip()
        if s:
            specs.append(s)
    return specs


def parse_requirement_lines(text: str) -> list[str]:
    """Extract requirement lines from a requirements.txt-ish blob."""
    out: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(("#", "-")):
            continue
        s = s.split(" #", 1)[0].strip()
        if s:
            out.append(s)
    return out


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------
def _run(cmd: list[str], env: dict[str, str] | None = None, verbose: bool = False) -> subprocess.CompletedProcess[str]:
    if verbose:
        eprint("[cmd]", " ".join(cmd))
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def _extract_json(out: str) -> str:
    out = out.strip()
    if out.startswith("{"):
        return out
    idx = out.find("{")
    if idx == -1:
        msg = f"no JSON report found in output:\n{out}"
        raise SystemExit(msg)
    return out[idx:]


def resolve_via_pip(
    specs: Sequence[str],
    *,
    pre: bool = False,
    constraints: Sequence[str] = (),
    index_url: str | None = None,
    extra_index_urls: Sequence[str] = (),
    extra_env: dict[str, str] | None = None,
    timeout: int | None = None,
    retries: int | None = None,
    cache_dir: str | None = None,
    offline: bool = False,
    no_deps: bool = False,
    upgrade: bool = False,
    upgrade_package: Sequence[str] = (),
    verbose: bool = False,
) -> dict[str, Any]:
    """Resolve via pip."""
    cmd: list[str] = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--dry-run",
        "--ignore-installed",
        "--quiet",
        "--disable-pip-version-check",
        "--report",
        "-",
    ]
    if pre:
        cmd.append("--pre")
    if no_deps:
        cmd.append("--no-deps")
    if upgrade:
        cmd.append("--upgrade")
    for up in upgrade_package:
        cmd.extend(["--upgrade", up])
    for c in constraints:
        cmd.extend(["-c", c])
    if index_url:
        cmd.extend(["--index-url", index_url])
    for u in extra_index_urls:
        cmd.extend(["--extra-index-url", u])
    if timeout is not None:
        cmd.extend(["--timeout", str(timeout)])
    if retries is not None:
        cmd.extend(["--retries", str(retries)])
    if cache_dir:
        cmd.extend(["--cache-dir", cache_dir])
    cmd.extend(specs)

    env = os.environ.copy()
    if offline:
        env["PIP_NO_INDEX"] = "1"
    if extra_env:
        env.update(extra_env)

    proc = _run(cmd, env=env, verbose=verbose)
    if proc.returncode != 0:
        eprint(proc.stderr)
        raise SystemExit(EXIT_RESOLVE)
    return json.loads(_extract_json(proc.stdout))


def resolve_via_uv(
    specs: Sequence[str],
    *,
    pre: bool = False,
    constraints: Sequence[str] = (),
    index_url: str | None = None,
    extra_index_urls: Sequence[str] = (),
    python_version: str | None = None,
    platform: str | None = None,
    upgrade: bool = False,
    verbose: bool = False,
) -> dict[str, Any]:
    """Resolve via uv."""
    uv = shutil.which("uv")
    if not uv:
        msg = "backend 'uv' requested but 'uv' is not on PATH"
        raise SystemExit(msg)
    cmd = [uv, "pip", "install", "--dry-run", "--ignore-installed", "--quiet", "--report", "-"]
    if pre:
        cmd.append("--prerelease=allow")
    for c in constraints:
        cmd.extend(["--constraint", c])
    if index_url:
        cmd.extend(["--index-url", index_url])
    for u in extra_index_urls:
        cmd.extend(["--extra-index-url", u])
    if python_version:
        cmd.extend(["--python-version", python_version])
    if platform:
        cmd.extend(["--python-platform", platform])
    if upgrade:
        cmd.append("--upgrade")
    cmd.extend(specs)
    proc = _run(cmd, verbose=verbose)
    if proc.returncode != 0:
        eprint(proc.stderr)
        raise SystemExit(EXIT_RESOLVE)
    return json.loads(_extract_json(proc.stdout))


def resolve_via_pip_tools(
    specs: Sequence[str], *, python_version: str | None = None, upgrade: bool = False, verbose: bool = False
) -> list[Package]:
    """Resolve via pip tools."""
    import tempfile

    pc = shutil.which("pip-compile")
    if not pc:
        msg = "backend 'pip-tools' requested but 'pip-compile' is not on PATH"
        raise SystemExit(msg)
    with tempfile.NamedTemporaryFile("w", suffix=".in", delete=False) as f:
        f.write("\n".join(specs) + "\n")
        infile = f.name
    try:
        cmd = [pc, "--quiet", "--output-file=-", infile]
        if python_version:
            cmd.extend(["--python-version", python_version])
        if upgrade:
            cmd.append("--upgrade")
        proc = _run(cmd, verbose=verbose)
        if proc.returncode != 0:
            eprint(proc.stderr)
            raise SystemExit(EXIT_RESOLVE)
        lines = parse_requirement_lines(proc.stdout)
    finally:
        os.unlink(infile)

    pkgs: list[Package] = []
    for line in lines:
        m = re.match(r"^([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?\s*==\s*([^\s;#]+)", line)
        if m:
            pkgs.append(Package(name=m.group(1), version=m.group(2), requested=False))
    return pkgs


# ---------------------------------------------------------------------------
# Filtering
# ---------------------------------------------------------------------------
def filter_packages(
    pkgs: Sequence[Package],
    *,
    include: Sequence[str] = (),
    exclude: Sequence[str] = (),
    top_only: bool = False,
    transitive_only: bool = False,
    skip_optional: bool = False,
) -> list[Package]:
    out: list[Package] = []
    for p in pkgs:
        if top_only and not p.requested:
            continue
        if transitive_only and p.requested:
            continue
        if skip_optional and not p.requested and p.name.lower() in {"pytest", "tox", "pre-commit"}:
            # conservative heuristic — real optional detection needs full marker eval
            continue
        if include and not any(fnmatch.fnmatchcase(p.name.lower(), pat.lower()) for pat in include):
            continue
        if exclude and any(fnmatch.fnmatchcase(p.name.lower(), pat.lower()) for pat in exclude):
            continue
        out.append(p)
    return out


# ---------------------------------------------------------------------------
# Output formatters
# ---------------------------------------------------------------------------
def format_requirements(
    pkgs: Sequence[Package],
    *,
    with_hashes: Literal["none", "all", "top", "both"] = "none",
    no_pin: bool = False,
    use_url: bool = False,
    show_licenses: bool = False,
    show_size: bool = False,
    markers: bool = False,
    header: str | None = None,
) -> str:
    """Format requirements."""
    lines: list[str] = []
    if header:
        lines.extend(f"# {ln}" for ln in header.splitlines())
        lines.append("")
    for p in pkgs:
        if use_url and p.url:
            line = f"{p.name} @ {p.url}"
        elif no_pin:
            line = p.name
        else:
            line = f"{p.name}=={p.version}"

        bits: list[str] = []
        if show_licenses and p.license:
            bits.append(f"license: {p.license}")
        if show_size and p.summary:
            bits.append(p.summary[:60])
        if bits:
            line = line + "  # " + "; ".join(bits)

        wants_hash = (
            with_hashes == "all"
            or (with_hashes == "top" and p.requested)
            or (with_hashes == "both" and (p.requested or p.sha256))
        )
        if wants_hash and p.sha256:
            line = line + f" \\\n    --hash=sha256:{p.sha256}"
        lines.append(line)
    return "\n".join(lines) + "\n"


def format_json(res: ResolveResult) -> str:
    """Format json."""
    return (
        json.dumps(
            {
                "generated": datetime.now(UTC).isoformat(),
                "python_version": res.python_version,
                "platform": res.platform,
                "backend": res.backend,
                "specs": res.specs,
                "packages": [asdict(p) for p in res.packages],
            },
            indent=2,
        )
        + "\n"
    )


def format_uv_toml(res: ResolveResult) -> str:
    """Format uv toml."""
    parts: list[str] = [
        "# Mini uv.lock-style output produced by resolve_reqs.py",
        "version = 1",
        f'requires-python = ">={res.python_version}"',
        f'# generated = "{datetime.now(UTC).isoformat()}"',
        "",
    ]
    for p in res.packages:
        parts.append("[[package]]")
        parts.append(f'name = "{p.name}"')
        parts.append(f'version = "{p.version}"')
        if p.url:
            parts.append(f'source = {{ url = "{p.url}" }}')
        if p.sha256:
            parts.append(f'hash = "sha256:{p.sha256}"')
        if p.requires_python:
            parts.append(f'requires-python = "{p.requires_python}"')
        if p.requires_dist:
            deps = ", ".join(f'"{d}"' for d in p.requires_dist)
            parts.append(f"dependencies = [{deps}]")
        parts.append("")
    return "\n".join(parts)


def format_poetry(res: ResolveResult) -> str:
    """Format poetry."""
    parts = ["[tool.poetry.dependencies]", f'python = "^{res.python_version}"']
    for p in res.packages:
        if p.requested:
            parts.append(f'{p.name} = "^{p.version}"')
    parts.extend(["", "[tool.poetry.group.dev.dependencies]"])
    for p in res.packages:
        if not p.requested:
            parts.append(f'{p.name} = "^{p.version}"')
    return "\n".join(parts) + "\n"


def format_conda(res: ResolveResult) -> str:
    """Format conda."""
    parts = ["@EXPLICIT"]
    for p in res.packages:
        if p.url:
            entry = p.url
            if p.sha256:
                entry += f"#{p.sha256}"
            parts.append(entry)
    return "\n".join(parts) + "\n"


def format_markdown(res: ResolveResult) -> str:
    """Format markdown."""
    parts = ["| Package | Version | Direct | License |", "|---|---|---|---|"]
    for p in res.packages:
        parts.append(f"| {p.name} | {p.version} | {'yes' if p.requested else ''} | {p.license} |")
    return "\n".join(parts) + "\n"


def format_custom(res: ResolveResult, template_path: str) -> str:
    """Format custom."""
    if not _HAVE_JINJA:
        msg = "--template requires jinja2"
        raise SystemExit(msg)
    tpl = _JinjaTemplate(Path(template_path).read_text())
    return tpl.render(
        packages=[asdict(p) for p in res.packages],
        specs=res.specs,
        python_version=res.python_version,
        platform=res.platform,
        backend=res.backend,
        generated=datetime.now(UTC).isoformat(),
    )


def render_output(res: ResolveResult, args: argparse.Namespace) -> str:
    """Render output."""
    if args.template:
        return format_custom(res, args.template)
    if args.format == "json":
        return format_json(res)
    if args.format == "uv":
        return format_uv_toml(res)
    if args.format == "poetry":
        return format_poetry(res)
    if args.format == "conda":
        return format_conda(res)
    if args.format == "markdown":
        return format_markdown(res)

    header = None
    if not args.no_header:
        header = (
            f"Generated by resolve_reqs.py on "
            f"{datetime.now(UTC).isoformat()}\n"
            f"Specs: {', '.join(res.specs)}\n"
            f"Backend: {res.backend}  Python: {res.python_version}  "
            f"Platform: {res.platform}"
        )
    return format_requirements(
        res.packages,
        with_hashes=args.with_hashes,
        no_pin=args.no_pin,
        use_url=args.url,
        show_licenses=args.show_licenses,
        show_size=args.show_size,
        markers=args.markers,
        header=header,
    )


# ---------------------------------------------------------------------------
# pyproject.toml integration
# ---------------------------------------------------------------------------
def load_pyproject(path: Path) -> dict[str, Any]:
    """Load pyproject."""
    if _tomllib is None:
        return {}
    try:
        return _tomllib.loads(path.read_text())
    except Exception as e:
        eprint(f"failed to parse {path}: {e}")
        return {}


def specs_from_pyproject(data: dict[str, Any]) -> list[str]:
    specs: list[str] = []
    proj = data.get("project", {}) or {}
    for d in proj.get("dependencies", []) or []:
        specs.append(d)
    for items in (proj.get("optional-dependencies", {}) or {}).values():
        for d in items or []:
            specs.append(d)
    return specs


# ---------------------------------------------------------------------------
# Diff / check / explain / verify / audit
# ---------------------------------------------------------------------------
def load_lockfile(path: Path) -> dict[str, str]:
    """Load lockfile."""
    result: dict[str, str] = {}
    for line in path.read_text().splitlines():
        s = line.strip()
        if not s or s.startswith(("#", "-", "@")):
            continue
        m = re.match(r"^([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?\s*==\s*([^\s;#]+)", s)
        if m:
            result[canonical(m.group(1))] = m.group(2)
    return result


def diff_locks(old: dict[str, str], new: dict[str, str]) -> str:
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    bumped = sorted(k for k in set(old) & set(new) if old[k] != new[k])
    lines: list[str] = []
    if added:
        lines.append("Added:")
        lines.extend(f"  + {k}=={new[k]}" for k in added)
    if removed:
        lines.append("Removed:")
        lines.extend(f"  - {k}=={old[k]}" for k in removed)
    if bumped:
        lines.append("Upgraded:")
        lines.extend(f"  ~ {k}: {old[k]} -> {new[k]}" for k in bumped)
    return "\n".join(lines) if lines else "(no changes)"


def explain(pkgs: Sequence[Package], target: str) -> str:
    target_key = canonical(target)
    found: Package | None = None
    for p in pkgs:
        if p.key == target_key:
            found = p
            break
    if not found:
        return f"{target} not found in resolved tree"
    header = f"{found.name}=={found.version}" + (" (top-level)" if found.requested else "")
    requirers: list[str] = []
    for p in pkgs:
        for dep in p.requires_dist:
            if dep_name(dep) == target_key:
                requirers.append(f"  <- {p.name}=={p.version} requires {dep}")
    return "\n".join([header] + (requirers or ["  (no direct requirers)"]))


def why_not(pkgs: Sequence[Package], arg: str) -> str:
    if "==" not in arg:
        return "--why-not expects PKG==VERSION"
    name, ver = arg.split("==", 1)
    k = canonical(name)
    for p in pkgs:
        if p.key == k:
            return (
                f"{p.name} resolved at {p.version}, not {ver}.\n"
                f"To force it, rerun with --constraint 'file' or add a direct spec."
            )
    return f"{name} not present in the resolved tree"


def verify_hashes(pkgs: Sequence[Package]) -> int:
    """Verify hashes."""
    import urllib.request

    failures = 0
    for p in pkgs:
        if not p.sha256:
            continue
        url = f"https://pypi.org/pypi/{p.name}/{p.version}/json"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.load(r)
        except Exception as e:
            eprint(f"{p.name}=={p.version}: fetch failed: {e}")
            failures += 1
            continue
        digests = {
            u["digests"]["sha256"]
            for u in data.get("urls", [])
            if isinstance(u.get("digests"), dict) and "sha256" in u["digests"]
        }
        if p.sha256 not in digests:
            eprint(f"{p.name}=={p.version}: hash mismatch")
            failures += 1
    return EXIT_VULN if failures else EXIT_OK


def run_audit(path: Path) -> int:
    """Run audit."""
    aud = shutil.which("pip-audit")
    if not aud:
        eprint("pip-audit not on PATH; skipping")
        return 0
    return subprocess.run([aud, "-r", str(path)]).returncode


def license_check(res: ResolveResult, mode: str, allow_list: str) -> int:
    allowed = {x.strip().lower() for x in allow_list.split(",") if x.strip()}
    violations: list[Package] = []
    for p in res.packages:
        lic = (p.license or "").lower()
        if not lic:
            continue
        if (mode == "allow" and not any(a in lic for a in allowed)) or (
            mode == "deny" and any(a in lic for a in allowed)
        ):
            violations.append(p)
    if violations:
        eprint(f"License violations ({mode}):")
        for p in violations:
            eprint(f"  {p.name}=={p.version}  ({p.license})")
        return EXIT_VULN
    return EXIT_OK


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    """Build parser."""
    ap = argparse.ArgumentParser(
        description="Resolve package dependency trees into a lock file.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    ap.add_argument("--version", action="version", version="resolve_reqs.py 2.0")

    # inputs
    ap.add_argument("package", nargs="?", help="package to resolve")
    ap.add_argument("-f", "--file", help="file with one package per line")
    ap.add_argument("-o", "--output", default="requirements.txt")
    ap.add_argument("--config", help="pyproject.toml to read deps from")

    # output
    ap.add_argument(
        "--format",
        default="requirements",
        choices=["requirements", "json", "toml", "uv", "poetry", "conda", "markdown"],
    )
    ap.add_argument("--template", help="Jinja2 template file")
    ap.add_argument("--lock", action="store_true", help="write richer lock output")
    ap.add_argument("--with-hashes", default="none", choices=["none", "all", "top", "both"])
    ap.add_argument("--no-pin", action="store_true")
    ap.add_argument("--group", help="suffix for grouped output")
    ap.add_argument("--separate-dev", action="store_true", help="write <out> and <out>-dev")
    ap.add_argument("--top-level-only", action="store_true")
    ap.add_argument("--transitive-only", action="store_true")
    ap.add_argument("--url", action="store_true", help="emit 'name @ url'")
    ap.add_argument("--show-licenses", action="store_true")
    ap.add_argument("--show-size", action="store_true")
    ap.add_argument("--markers", action="store_true")
    ap.add_argument("--no-header", action="store_true")
    ap.add_argument("--json-out", help="write summary JSON (use '-' for stdout)")

    # resolver
    ap.add_argument("--backend", default="pip", choices=["pip", "uv", "pip-tools"])
    ap.add_argument("--index-url")
    ap.add_argument("--extra-index-url", action="append", default=[])
    ap.add_argument("--pre", action="store_true")
    ap.add_argument("--constraint", action="append", default=[])
    ap.add_argument("--platform", choices=["win", "linux", "macos"])
    ap.add_argument("--python-version")
    ap.add_argument("--min-python")
    ap.add_argument("--abi")
    ap.add_argument("--no-deps", action="store_true")
    ap.add_argument("--upgrade", action="store_true")
    ap.add_argument("--upgrade-package", action="append", default=[])
    ap.add_argument("--resolve-from")
    ap.add_argument("--incremental", action="store_true")
    ap.add_argument("--frozen", action="store_true")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--cache-dir")
    ap.add_argument("--timeout", type=int)
    ap.add_argument("--retries", type=int)
    ap.add_argument("--env-file")

    # selection
    ap.add_argument("--extras", help="comma-separated extras for positional pkg")
    ap.add_argument("--include", action="append", default=[])
    ap.add_argument("--exclude", action="append", default=[])
    ap.add_argument("--skip-optional", action="store_true")

    # operations
    ap.add_argument("--check", action="store_true", help="CI drift detection")
    ap.add_argument("--diff", metavar="OLD_FILE")
    ap.add_argument("--audit", action="store_true")
    ap.add_argument("--vulnerable-exit", action="store_true")
    ap.add_argument("--license-check", choices=["allow", "deny"])
    ap.add_argument("--license-list", default="")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--verify", action="store_true", help="verify hashes against PyPI")
    ap.add_argument("--explain", metavar="PKG")
    ap.add_argument("--why-not", metavar="PKG==VER")
    ap.add_argument("--conflicts", action="store_true")
    ap.add_argument("--emit-marker-table", action="store_true")

    # UX
    ap.add_argument("-y", "--yes", action="store_true")
    ap.add_argument("--backup", action="store_true")
    ap.add_argument("--stdout", action="store_true")
    ap.add_argument("--progress", action="store_true")
    ap.add_argument("--print-pip-command", action="store_true")
    ap.add_argument("--no-color", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("-q", "--quiet", action="store_true")
    return ap


def collect_specs(args: argparse.Namespace) -> list[str]:
    """Collect specs."""
    specs: list[str] = []
    if args.package:
        pkg = args.package
        if args.extras and "[" not in pkg:
            pkg = f"{pkg}[{args.extras}]"
        specs.append(pkg)
    if args.file:
        path = Path(args.file)
        if not path.is_file():
            raise SystemExit(EXIT_ARG)
        specs.extend(parse_specs_file(path))
    if args.config:
        specs.extend(specs_from_pyproject(load_pyproject(Path(args.config))))
    return specs


def detect_platform() -> str:
    """Detect platform."""
    if sys.platform.startswith("win"):
        return "win"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def do_resolve(args: argparse.Namespace, specs: Sequence[str]) -> ResolveResult:
    if args.print_pip_command:
        eprint(f"[backend={args.backend}] specs={list(specs)}")

    if args.backend == "uv":
        data = resolve_via_uv(
            specs,
            pre=args.pre,
            constraints=args.constraint,
            index_url=args.index_url,
            extra_index_urls=args.extra_index_url,
            python_version=args.python_version or args.min_python,
            platform=args.platform,
            upgrade=args.upgrade,
            verbose=args.verbose,
        )
        pkgs = parse_pip_report(data)
    elif args.backend == "pip-tools":
        pkgs = resolve_via_pip_tools(
            specs, python_version=args.python_version or args.min_python, upgrade=args.upgrade, verbose=args.verbose
        )
    else:
        extra_env: dict[str, str] = {}
        if args.env_file:
            for line in Path(args.env_file).read_text().splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                extra_env[k.strip()] = v.strip()
        data = resolve_via_pip(
            specs,
            pre=args.pre,
            constraints=args.constraint,
            index_url=args.index_url,
            extra_index_urls=args.extra_index_url,
            extra_env=extra_env,
            timeout=args.timeout,
            retries=args.retries,
            cache_dir=args.cache_dir,
            offline=args.offline,
            no_deps=args.no_deps,
            upgrade=args.upgrade,
            upgrade_package=args.upgrade_package,
            verbose=args.verbose,
        )
        pkgs = parse_pip_report(data)

    pkgs = filter_packages(
        pkgs,
        include=args.include,
        exclude=args.exclude,
        top_only=args.top_level_only,
        transitive_only=args.transitive_only,
        skip_optional=args.skip_optional,
    )
    if not args.no_header:
        pkgs.sort(key=lambda p: p.name.lower())

    return ResolveResult(
        packages=pkgs,
        specs=list(specs),
        python_version=(args.python_version or args.min_python or f"{sys.version_info.major}.{sys.version_info.minor}"),
        platform=args.platform or detect_platform(),
        backend=args.backend,
    )


def write_output(text: str, output: Path, args: argparse.Namespace) -> None:
    """Write output."""
    if args.stdout or str(output) == "-":
        sys.stdout.write(text)
        return
    if output.exists() and not args.yes and not args.quiet:
        try:
            ans = input(f"{output} exists — overwrite? [y/N] ").strip().lower()
        except EOFError:
            ans = "n"
        if ans not in ("y", "yes"):
            raise SystemExit(EXIT_OK)
    if args.backup and output.exists():
        bak = output.with_suffix(output.suffix + ".bak")
        output.rename(bak)
        eprint(f"backed up -> {bak}")
    atomic_write(output, text)
    eprint(f"Wrote {output}")


def load_existing_as_result(path: Path) -> ResolveResult:
    """Used by --frozen: read an existing lock file and reformat it."""
    data = load_lockfile(path)
    pkgs = [Package(name=n, version=v) for n, v in data.items()]
    return ResolveResult(
        packages=pkgs,
        specs=[str(path)],
        python_version=f"{sys.version_info.major}.{sys.version_info.minor}",
        platform=detect_platform(),
        backend="frozen",
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command-line interface."""
    args = build_parser().parse_args(argv)

    # implicit incremental: use existing output as a constraint seed
    if args.incremental and not args.resolve_from and Path(args.output).exists():
        args.resolve_from = args.output
    if args.resolve_from:
        args.constraint.append(args.resolve_from)

    # --conflicts / --emit-marker-table are honest no-ops with explanation
    if args.conflicts:
        eprint(
            "note: pip's dry-run report does not expose resolver conflicts; "
            "install pip>=24 or use --backend pip-tools for verbose conflict output"
        )
    if args.emit_marker_table:
        eprint("note: --emit-marker-table is meaningful only with a multi-platform resolver (use --backend uv)")

    # --frozen: skip resolution
    if args.frozen:
        if not Path(args.output).exists():
            eprint(f"--frozen requires an existing {args.output}")
            return EXIT_ARG
        res = load_existing_as_result(Path(args.output))
        text = render_output(res, args)
        write_output(text, Path(args.output), args)
        return EXIT_OK

    specs = collect_specs(args)
    if not specs:
        eprint("provide a package, -f FILE, or --config pyproject.toml")
        return EXIT_ARG

    if args.verbose:
        eprint(f"specs: {specs}")

    res = do_resolve(args, specs)

    # --explain short-circuit
    if args.explain:
        print(explain(res.packages, args.explain))
        return EXIT_OK

    if args.why_not:
        print(why_not(res.packages, args.why_not))
        return EXIT_OK

    text = render_output(res, args)

    # --diff
    if args.diff:
        other = Path(args.diff)
        if not other.exists():
            eprint(f"--diff file not found: {other}")
            return EXIT_ARG
        old = load_lockfile(other)
        new = {p.key: p.version for p in res.packages}
        print(diff_locks(old, new))
        return EXIT_OK

    # --check drift detection
    if args.check:
        out = Path(args.output)
        if not out.exists():
            eprint(f"{out} does not exist (drift)")
            return EXIT_DRIFT
        if out.read_text() != text:
            eprint(f"drift detected in {out}")
            return EXIT_DRIFT
        eprint(f"{out} up to date")
        return EXIT_OK

    # --verify hashes
    if args.verify:
        rc = verify_hashes(res.packages)
        if rc != EXIT_OK:
            return rc

    # license policy
    if args.license_check:
        rc = license_check(res, args.license_check, args.license_list)
        if rc != EXIT_OK:
            return rc

    # write (with optional group / separate-dev handling)
    output = Path(args.output)
    if args.group:
        output = output.with_name(f"{output.stem}-{args.group}{output.suffix}")

    if args.separate_dev:
        main_pkgs = [p for p in res.packages if p.requested]
        dev_pkgs = [p for p in res.packages if not p.requested]
        main_res = ResolveResult(main_pkgs, res.specs, res.python_version, res.platform, res.backend)
        dev_res = ResolveResult(dev_pkgs, res.specs, res.python_version, res.platform, res.backend)
        write_output(render_output(main_res, args), output, args)
        dev_out = output.with_name(f"{output.stem}-dev{output.suffix}")
        write_output(render_output(dev_res, args), dev_out, args)
    else:
        write_output(text, output, args)

    # --audit (post-write, because pip-audit wants a file)
    if args.audit:
        rc = run_audit(output)
        if rc != 0:
            eprint(f"pip-audit exit code {rc}")
            if args.vulnerable_exit:
                return EXIT_VULN

    # summary JSON
    if args.json_out:
        payload = {"resolved": len(res.packages), "specs": res.specs, "backend": res.backend, "output": str(output)}
        if args.json_out == "-":
            print(json.dumps(payload))
        else:
            atomic_write(Path(args.json_out), json.dumps(payload, indent=2))

    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
